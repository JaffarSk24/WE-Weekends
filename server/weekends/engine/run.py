"""The engine loop.

Every few minutes: make sure today's shared searches exist for every
(departure airport, country) pair that some active user needs, then send the
digest to each user whose hour has come. Searches are cached, so a restart
costs nothing and a new user's first digest arrives within minutes.

    python -m weekends.engine.run            # the loop (container command)
    python -m weekends.engine.run --dry-run CHAT_ID   # print one digest
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sys
import time
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .. import config as config_module
from ..db import Database
from ..models import GEO, load_settings
from ..telegram import Telegram
from ..users import Users
from . import digest as dg
from .aviasales import SITE as AVIASALES
from .aviasales import Aviasales, for_party
from .calendar import UserCalendar
from .entry import allowed, status
from .hotels import Hotels, StayQuery, compare_link, tripadvisor_keys
from .kiwi import Itinerary, Kiwi, kdate
from .locate import Locator
from .places import Exclusions
from .rail import Rail
from .rail import estimate as rail_estimate
from .road import Road, km_between
from .ryanair import Ryanair, party_price
from .score import Candidate, evaluate, score
from .stayforlong import ALL_INCLUSIVE, Offer, Stayforlong
from .store import Store
from .tracked import Match, Tracked, hotel_country, hotel_name, nearest, short_name
from .weather import WeatherSource
from .why import TX as WHY
from .why import reasons
from .wow import WowFeed

log = logging.getLogger("weekends.engine")
TZ = ZoneInfo("Europe/Bratislava")
DATA = Path(__file__).resolve().parents[1] / "data"
SEARCH_FROM_HOUR = 3
MAX_ITEMS = {"weekends": 3, "diamonds": 5, "vacation": 5}
DUE = {"daily": {1, 2, 3, 4, 5, 6, 7}, "3w": {1, 3, 5}, "2w": {1, 4}}


@lru_cache(maxsize=1)
def destinations() -> dict[str, dict]:
    path = DATA / "destinations.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def maps_link(a: tuple[float, float], b: tuple[float, float], how: str) -> str:
    """The way from a to b on Google Maps, by car (driving) or by public transport (transit)."""
    return f"https://www.google.com/maps/dir/?api=1&origin={a[0]:.5f},{a[1]:.5f}&destination={b[0]:.5f},{b[1]:.5f}&travelmode={how}"


def place_tags(iata: str) -> tuple[str, ...]:
    """What a destination is good for: sea, mountains, sights. A city the
    reference data has no tags for is taken as a city to see."""
    return tuple((destinations().get(iata) or {}).get("tags") or ()) or ("sights",)


def wanted_place(tags: tuple[str, ...], priorities: dict) -> bool:
    """A place is offered only for something the user cares about: one of its
    kinds is at least "a little" interesting. "Not interesting" leaves out
    the places that have nothing else to offer."""
    return any(priorities.get(t, 0) > 0 for t in tags)


def city_name(iata: str, fallback: str, lang: str) -> str:
    d = destinations().get(iata) or {}
    return (d.get("names") or {}).get(lang) or d.get("city") or fallback


def allowed_countries(s: dict) -> dict[str, str]:
    """Country code -> entry status, for every country the user wants and may enter."""
    wanted = set(s["geography"]["include"])
    for group in s["geography"]["groups"]:
        wanted |= set(GEO["groups"].get(group, []))
    wanted -= set(s["geography"]["exclude"])
    out = {}
    for country in wanted:
        entry = status(s["profile"]["citizenship"], s["profile"]["eu_residence"], country)
        if allowed(entry):
            out[country] = entry
    return out


def _flight_cost(f: Itinerary) -> float:
    """Price plus a penalty for a late outbound or an early return, so a
    flight that keeps the first and the last day wins when it costs a little
    more."""
    late_out = f.depart.hour >= 12
    early_back = 3 <= f.ret_depart.hour < 17
    return f.price + 60 * late_out + 60 * early_back


CHEAPER_BY = 50  # a cheaper but worse-timed flight is mentioned from this saving on
LOST_HOUR_EUR = 20  # half a lost day (7 h) outweighs 140€
SHIFT_DAYS = 3
FLEX_PAIRS = 3
GROUND_KMH = 95  # straight-line km an hour of driving can cover at most, to ask the road only for places in reach
MIN_DRIVE_KM = 40  # nearer than this is no trip
TRAIN_KM = 650  # weekend cities by train: this far at most in a straight line
TRAIN_CITIES = 10  # the nearest of them
TRAIN_WEEKENDS = 3
FLEX_GROUND_STARTS = 6  # start days of a flexible holiday by car or train priced with the hotels  # date pairs of a flexible holiday priced with the hotels
MAX_DELIVERY_TRIES = 6  # ticks, five minutes apart
WATCH_MIN_STAYS = 6  # fewer stay lookups than this say nothing about the sources


def holiday_loss(f: Itinerary) -> float:
    """Hours of the holiday spent on the way: landing after 08:00 on the first
    day and taking off before 21:00 on the last one. A night flight loses
    nothing: arriving at 03:30 the family waits for check-in, a 00:25 flight
    home after the checkout day still leaves the whole last day."""
    lost = max(0.0, (f.arrive - datetime.combine(f.arrive.date(), datetime.min.time()).replace(hour=8)).total_seconds() / 3600)
    if f.ret_depart.hour >= 5:
        lost += max(0.0, (datetime.combine(f.ret_depart.date(), datetime.min.time()).replace(hour=21) - f.ret_depart).total_seconds() / 3600)
    return lost


def _holiday_cost(f: Itinerary) -> float:
    return f.price + LOST_HOUR_EUR * holiday_loss(f)


@lru_cache(maxsize=1)
def hotel_facts() -> list[dict]:
    """Resort hotels with their official stars, review score, all inclusive,
    water park and kids' facilities, as Booking.com lists them
    (data/hotel_facts.json, built by scripts/build_hotel_facts.py). These
    facts rarely change; prices for the user's dates come from Xotelo daily."""
    path = DATA / "hotel_facts.json"
    return json.loads(path.read_text()) if path.exists() else []


AQUA_WORDS = ("aqua park", "aquapark", "water park", "waterpark", "waterworld", "water world", "aqua collection", "land of legends")
MAX_SUGGEST = 5
MESSAGE_ROOM = 3800  # Telegram takes 4096 characters
MIN_SUGGEST_REVIEWS = 20


def has_aquapark(h: dict) -> bool:
    name = h["name"].lower()
    return bool(h.get("aqua")) or any(w in name for w in AQUA_WORDS)


def kiwi_url(f: Itinerary) -> str:
    return f.url if f.url.startswith("https://") else "https://www.kiwi.com/"


def stay_dates(f: Itinerary) -> tuple[date, date]:
    """Hotel dates for a holiday flight pair: from the landing day, to the day
    of the flight home, or the day before it when that flight leaves after
    midnight. A night flight never adds a hotel night."""
    out = f.ret_depart.date() - timedelta(days=1) if f.ret_depart.hour < 5 else f.ret_depart.date()
    return f.arrive.date(), out


def party_of(s: dict, mode: str) -> tuple[int, int, int, tuple[int, ...]]:
    """(adults, children 2-11, infants, ages of everyone under 18)."""
    if mode != "family":
        return 1, 0, 0, ()
    return family_party(s["budgets"]["family"])


def family_party(fam: dict) -> tuple[int, int, int, tuple[int, ...]]:
    ages = tuple(fam["children"])
    adults = fam["adults"] + sum(1 for a in ages if a >= 12)
    children = sum(1 for a in ages if 2 <= a <= 11)
    infants = sum(1 for a in ages if a < 2)
    return adults, children, infants, ages


def grown(adults: int, ages: tuple[int, ...]) -> int:
    """The real adults. Airlines seat everyone from 12 as an adult, so the
    flight party counts teenagers there; a hotel takes them as children by
    age, and counting them in both would add a guest."""
    return adults - sum(1 for a in ages if a >= 12)


class Block(str):
    """A message of the holiday block, with the buttons to go under it."""
    buttons: list[list[dict]] | None = None


def settings_mark(s: dict) -> str:
    """Tells whether the settings behind the trips changed. The holiday block
    and the hour of the digest have no part in them."""
    part = {k: v for k, v in s.items() if k not in ("digest", "blocks", "rating")} | {k: v for k, v in s["blocks"].items() if k != "vacation"}
    return hashlib.sha256(json.dumps(part, sort_keys=True).encode()).hexdigest()[:16]


class Undelivered(Exception):
    """Telegram accepted none of the messages of a digest."""


class Engine:
    def __init__(self, cfg: config_module.Config, db: Database, tg: Telegram) -> None:
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.kiwi = Kiwi(db)
        self.ryanair = Ryanair(db)
        self.aviasales = Aviasales(db, cfg.travelpayouts_token)
        self.sfl = Stayforlong(db)
        self.hotels = Hotels(db, self.sfl)
        self.weather = WeatherSource(db)
        self.store = Store(db)
        self.wow = WowFeed()
        self.road = Road(db)
        self.rail = Rail(db)
        self.tracked = Tracked(db, locate=Locator(db, self.sfl, self.road))
        self.pool: dict[str, dict[str, Itinerary]] = defaultdict(dict)
        self.searched: dict[tuple[str, str], dict] = {}  # what each airport and country was searched with today
        self.pool_day: date | None = None
        self.stays: dict[str, int] = defaultdict(int)  # where today's stay prices came from
        self.holiday: dict[str, int] = defaultdict(int)  # tracked holiday hotels asked for a price, and priced
        self.missed: dict[str, tuple[int, float | None]] = {}  # by mode, in the last pick: trips held back as already sent, the cheapest over budget
        self.outcome: dict[str, tuple[bool, bool]] = {}  # by mode, in the last build: something found, the user told why not
        self.warned_day = ""
        self.undelivered: dict[tuple[int, str], int] = {}

    # ---------------------------------------------------------------- users
    def users(self) -> list[tuple[int, str, dict]]:
        with self.db.tx() as con:
            rows = con.execute(
                "SELECT chat_id, lang, settings FROM users WHERE status = 'active' AND paused = 0 AND settings != ''"
            ).fetchall()
        out = []
        for row in rows:
            try:
                s = json.loads(load_settings(row["settings"]).model_dump_json())
            except ValueError:
                continue
            out.append((int(row["chat_id"]), row["lang"], s))
        return out

    def _stopped(self, chat_id: int, gone: bool = False) -> bool:
        """Whether the user stopped the search. Asked again on the way: a run
        lasts minutes, and the stop has to hold from the moment it is pressed.
        With gone, an account deleted meanwhile counts too."""
        with self.db.tx() as con:
            row = con.execute("SELECT paused FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
        return gone if row is None else bool(row["paused"])

    # ------------------------------------------------------------- searches
    def ensure_searches(self, users: list[tuple[int, str, dict]], today: date) -> None:
        if self.pool_day != today:
            self.pool.clear()
            self.searched.clear()
            self.pool_day = today
            self.stays.clear()
            self.holiday.clear()
            self.kiwi.purge()
            self.ryanair.purge()
            self.aviasales.purge()
        need: dict[tuple[str, str], dict] = {}
        who: dict[tuple[str, str], set[int]] = defaultdict(set)
        for chat_id, _, s in users:
            countries = allowed_countries(s)
            cal = UserCalendar(s)
            family = s["budgets"]["family"]["enabled"]
            school = cal.upcoming_school_ranges(today, 150) if family else []
            for origin in s["profile"]["origins"]:
                for country in countries:
                    n = need.setdefault((origin, country), {"horizon": 30, "nmin": 7, "nmax": 1, "school": set()})
                    n["horizon"] = max(n["horizon"], s["trip"]["horizon_days"])
                    n["nmin"] = min(n["nmin"], s["trip"]["nights_min"])
                    n["nmax"] = max(n["nmax"], s["trip"]["nights_max"])
                    n["school"].update(school[:4])
                    who[(origin, country)].add(chat_id)
        for pair, n in sorted(need.items()):
            done = self.searched.get(pair)
            if done and done["horizon"] >= n["horizon"] and done["nmin"] <= n["nmin"] and done["nmax"] >= n["nmax"] and done["school"] >= n["school"]:
                continue  # searched today at least this widely; a new user who needs more gets a wider search
            if all(self._stopped(chat_id) for chat_id in who[pair]):
                continue  # everyone who needed it has stopped the search meanwhile
            self._search_pair(pair[0], pair[1], n, today)
            self.searched[pair] = n

    def _search(self, country: str = "", **args) -> list[Itinerary]:
        """Direct flights from Kiwi; when Kiwi gives no answer at all (it
        refused or failed), the same search on Ryanair's fare finder, which
        knows only its own flights but keeps the digest going, and on
        Aviasales, where a token is set, for the other airlines. Kiwi's last
        answer to the same search, if there is one, comes first."""
        failed = getattr(self.kiwi, "failed", 0)
        found = self.kiwi.search(country, **args)
        if found or getattr(self.kiwi, "failed", 0) == failed or not hasattr(self, "ryanair"):
            return found
        return self._other_search(country, args)

    def _only_ryanair(self, t: dict) -> str:
        """Said after "no direct flights" while Kiwi refuses: then only
        Ryanair was asked, and other airlines may well fly there."""
        return t["ryanair_only"] if getattr(self.kiwi, "refused", False) and not self.aviasales.on else ""

    def _other_search(self, country: str, args: dict) -> list[Itinerary]:
        origin, to = str(args.get("flyFrom", "")), str(args.get("flyTo", ""))
        if len(origin) != 3:
            return []
        day = lambda key: datetime.strptime(args[key], "%d/%m/%Y").date()  # noqa: E731
        out_from = day("departureDate")
        out_to = day("departureDateTo") if args.get("departureDateTo") else out_from
        nights = (int(args["nights_in_dst_from"]), int(args["nights_in_dst_to"])) if args.get("nights_in_dst_from") is not None else None
        if args.get("returnDate"):
            back_from, back_to = day("returnDate"), day("returnDateTo") if args.get("returnDateTo") else day("returnDate")
        else:
            back_from, back_to = out_from + timedelta(days=(nights or (1, 1))[0]), out_to + timedelta(days=(nights or (7, 7))[1])
        dest = to if len(to) == 3 else None
        found: list[Itinerary] = []
        # the finder gives the cheapest trip per place in a window: a long window is asked week by week, or one weekend would stand for all
        step = timedelta(days=7)
        start = out_from
        while start <= out_to:
            end = min(out_to, start + step - timedelta(days=1))
            found += self.ryanair.round_trips(origin, start, end, max(back_from, start), min(back_to, end + timedelta(days=(nights or (7, 7))[1])),
                                              nights, dest)
            start += step
            if len(found) > 400 or (start - out_from).days > 190:
                break
        weekdays = lambda key: {(int(x) - 1) % 7 for x in str(args[key]).split(",")} if args.get(key) else None  # noqa: E731  Kiwi's Sunday is 0
        ours = self.aviasales.round_trips(origin, out_from, out_to, back_from, back_to, nights, dest,
                                          weekdays("fly_days"), weekdays("ret_fly_days")) if hasattr(self, "aviasales") else []
        for it in ours:
            place = destinations().get(it.dest)
            if place:
                found.append(replace(it, city=place["city"], country=str(place["country"]).upper()))
        adults, children, infants = int(args.get("adults", 1)), int(args.get("children", 0)), int(args.get("infants", 0))
        out = []
        for it in {it.key: it for it in found}.values():  # neighbouring windows may bring the same trip
            if len(to) == 2 and it.country != to.upper():
                continue
            if args.get("dtime_to") is not None and it.depart.hour > int(args["dtime_to"]):
                continue
            if args.get("ret_dtime_from") is not None and it.ret_depart.hour < int(args["ret_dtime_from"]):
                continue
            if args.get("fly_days") and (it.depart.weekday() + 1) % 7 not in {int(x) for x in str(args["fly_days"]).split(",")}:
                continue  # Kiwi counts days from Sunday = 0
            if args.get("ret_fly_days") and (it.ret_depart.weekday() + 1) % 7 not in {int(x) for x in str(args["ret_fly_days"]).split(",")}:
                continue
            if it.url.startswith(AVIASALES):
                out.append(replace(for_party(it, adults, children, infants), country=country or it.country))
                continue
            out.append(Itinerary(**{**it.__dict__, "country": country or it.country, "price": party_price(it.price, adults, children, infants)}))
        return out

    def _add(self, items: list[Itinerary]) -> None:
        for it in items:
            known = self.pool[it.origin].get(it.key)
            if known is None or it.price < known.price:
                self.pool[it.origin][it.key] = it
            self.store.record_price(f"{it.origin}-{it.dest}", f"{it.depart:%Y-%m}", it.depart.date().isoformat(), it.price)

    def _search_pair(self, origin: str, country: str, n: dict, today: date) -> None:
        cities = self.store.route_cities(origin, country)
        failed_before = getattr(self.kiwi, "failed", 0)
        if cities is None:
            found = self._search(country, flyFrom=origin, flyTo=country, departureDate=kdate(today + timedelta(days=1)),
                                     departureDateTo=kdate(today + timedelta(days=180)), nights_in_dst_from=1, nights_in_dst_to=7,
                                     one_for_city=True)
            cities = len({it.dest for it in found})
            if getattr(self.kiwi, "failed", 0) == failed_before:  # an outage is not "no flights there": asked again next time
                self.store.set_route(origin, country, cities)
            self._add(found)
        if not cities:
            return
        bags = {"adults": 1, "adults_hand_bags": [0], "adults_hold_bags": [0]}
        window = {"flyFrom": origin, "flyTo": country, "departureDate": kdate(today + timedelta(days=2)),
                  "departureDateTo": kdate(today + timedelta(days=min(180, n["horizon"])))}
        weekend = {"nights_in_dst_from": 1, "nights_in_dst_to": 4, "fly_days": "4,5,6", "ret_fly_days": "0,1"}
        self._add(self._search(country, **window, **bags, **weekend))
        self._add(self._search(country, **window, **bags, **weekend, one_for_city=True))
        self._add(self._search(country, **window, **bags, nights_in_dst_from=n["nmin"], nights_in_dst_to=n["nmax"], one_for_city=True))
        for a, b in sorted(n["school"]):
            start = max(a - timedelta(days=3), today + timedelta(days=2))
            self._add(self._search(country, flyFrom=origin, flyTo=country, departureDate=kdate(start), departureDateTo=kdate(b),
                                       nights_in_dst_from=2, nights_in_dst_to=6, one_for_city=True, **bags))

    # -------------------------------------------------------------- digests
    def due_blocks(self, s: dict, weekday: int, first: bool) -> list[str]:
        out = []
        for name in ("weekends", "diamonds", "wow", "vacation"):
            block = s["blocks"][name]
            if not block["enabled"]:
                continue
            days = DUE.get(block["freq"], {s["digest"]["weekly_day"]})
            if first or weekday in days:
                out.append(name)
        return out

    def _family_price(self, it: Itinerary, s: dict) -> float | None:
        if it.url.startswith(("https://www.ryanair.com/", AVIASALES)):
            adults, children, infants, _ = party_of(s, "family")
            return party_price(it.price, adults, children, infants)  # a child pays a seat as an adult, an infant a fee
        if it.mode == "car":
            return it.price  # the car costs the same whoever sits in it
        if it.mode == "train":
            adults, _, _, ages = party_of(s, "family")
            d = destinations()[it.dest]
            go, back = self._rail_pair(s, (d["city"], (d["lat"], d["lon"])), it.depart.replace(minute=0), it.ret_depart.replace(minute=0),
                                       grown(adults, ages), ages)
            return round(go.price + back.price, 2) if go and back else None
        adults, children, infants, _ = party_of(s, "family")
        found = self._search(it.country, flyFrom=it.origin, flyTo=it.dest, departureDate=kdate(it.depart.date()),
                                 returnDate=kdate(it.ret_depart.date()), adults=adults, children=children, infants=infants,
                                 adults_hand_bags=[0] * adults, adults_hold_bags=[0] * adults,
                                 children_hand_bags=[0] * children or None, children_hold_bags=[0] * children or None)
        for f in found:
            if f.depart == it.depart and f.ret_depart == it.ret_depart:
                return f.price
        return None

    def _stay(self, c: Candidate, s: dict, lang: str, ex: Exclusions, avoid: tuple[str, ...]) -> None:
        adults, _, _, ages = party_of(s, c.mode)
        d = destinations().get(c.it.dest) or {}
        q = StayQuery(city=d.get("city") or c.it.city, country=c.it.country, iata=c.it.dest, lat=d.get("lat"), lon=d.get("lon"),
                      checkin=c.it.checkin, checkout=c.it.checkout, adults=adults if c.mode == "family" else 1,
                      children=tuple(a for a in ages if a < 12) if c.mode == "family" else (),
                      min_rating=s["stay"]["min_rating"], min_reviews=s["stay"]["min_reviews"],
                      breakfast=s["stay"]["breakfast"], min_stars=s["stay"]["min_stars"], lang=lang,
                      exclude=tuple(ex.patterns), avoid=avoid)
        stay = self.hotels.cheapest(q)
        self.stays[stay.source] += 1
        c.hotel_price, c.hotel_name, c.hotel_rating, c.hotel_reviews = stay.price, stay.name, stay.rating, stay.reviews
        c.hotel_url, c.hotel_source, c.hotel_approx, c.hotel_place = stay.url, stay.source, stay.approx, stay.place
        c.hotel_seller, c.hotel_compare = stay.seller, stay.compare

    def _weather(self, c: Candidate) -> None:
        d = destinations().get(c.it.dest) or {}
        if d.get("lat") is not None:
            c.weather = self.weather.get(d["lat"], d["lon"], c.it.arrive.date(), c.it.ret_depart.date())

    def _pool_for(self, s: dict, mode: str, today: date) -> list[Itinerary]:
        if mode != "diamond" and s["blocks"]["weekends"].get("transport", "air") != "air":
            return self._ground_pool(s, today)
        return [it for o in s["profile"]["origins"] for it in self.pool.get(o, {}).values()]

    def _fitting(self, s: dict, mode: str, today: date, found: list[Itinerary], ratings: dict[str, tuple[int, int]]) -> list[Candidate]:
        """The trips among found that pass the user's settings, before anything
        is asked about a stay or a family's price."""
        cal = UserCalendar(s)
        countries = allowed_countries(s)
        ex = Exclusions(s["geography"]["exclude_places"])
        family = mode == "family"
        budget = s["budgets"]["family"]["budget_eur"] if family else s["budgets"]["solo"]["budget_eur"]
        nights = (s["trip"]["nights_min"], s["trip"]["nights_max"])
        transfer = (50 if family else 30) if s["budgets"]["include_transfer"] else 0
        if mode != "diamond" and s["blocks"]["weekends"].get("transport", "air") != "air":
            transfer = 0  # by car or by train from home: no airport transfer
        pool = [it for it in found if it.country in countries and not ex.destination(it.dest, city_name(it.dest, it.city, "en"))]
        cands = []
        for it in pool:
            r = evaluate(it, cal, family, nights, today, s["trip"]["horizon_days"])
            if r is None:
                continue
            if mode == "diamond":
                if it.price > s["blocks"]["diamonds"]["max_price_eur"] or r[2] not in ("morning", "evening_before") or r[3] not in ("evening", "before_work"):
                    continue
            elif not family and it.price + transfer > budget:
                continue
            tags = place_tags(it.dest)
            if mode != "diamond" and not wanted_place(tags, s["priorities"]):  # cheap tickets go anywhere, trips where the user wants
                continue
            c = Candidate(it=it, mode=mode, flight_price=it.price, entry=countries[it.country],
                          tags=tags, workdays_lost=r[0],
                          school_days_lost=r[1], out_slot=r[2], ret_slot=r[3], transfer=0 if mode == "diamond" else transfer)
            c.usual = self.store.usual_price(f"{it.origin}-{it.dest}", f"{it.depart:%Y-%m}")
            c.penalty = score(c, s, budget if mode != "diamond" else s["blocks"]["diamonds"]["max_price_eur"], ratings)
            cands.append(c)
        return cands

    def pick(self, chat_id: int, s: dict, lang: str, mode: str, today: date, again: bool = False) -> list[Candidate]:
        """The best trips of one kind. With again, those already sent count
        too: the user asked for everything there is right now."""
        ex = Exclusions(s["geography"]["exclude_places"])
        family = mode == "family"
        budget = s["budgets"]["family"]["budget_eur"] if family else s["budgets"]["solo"]["budget_eur"]
        ratings = self.store.ratings(chat_id)
        avoid = tuple(k[6:] for k, (v, _) in ratings.items() if k.startswith("hotel:") and v < 0)
        sent = {} if again else self.store.last_sent(chat_id)
        held, over = 0, None
        cands = self._fitting(s, mode, today, self._pool_for(s, mode, today), ratings)
        cands.sort(key=lambda c: (c.penalty, c.flight_price))
        limit = MAX_ITEMS["diamonds" if mode == "diamond" else "weekends"]
        chosen: list[Candidate] = []
        seen_dest: set[str] = set()
        checks = 0
        for c in cands:
            if len(chosen) >= limit or checks >= 15:
                break
            if c.it.dest in seen_dest:
                continue
            # compared on the one-person fare, which every mode starts from
            prev = sent.get(f"{mode}:{c.it.key}")
            if prev is not None and c.it.price > prev * 0.9:
                held += 1
                continue
            checks += 1
            if family:
                price = self._family_price(c.it, s)
                if price is None:
                    continue
                c.flight_price = price
            if mode != "diamond":
                self._stay(c, s, lang, ex, avoid)
                self._weather(c)
                if c.total > budget:
                    over = min(over or c.total, c.total)
                    continue
                c.penalty = score(c, s, budget, ratings)
                if c.hotel_price is None:
                    c.penalty += 30  # a trip with a known total beats one without
                elif c.hotel_source == "estimate":
                    c.penalty += 8  # and a real price beats an estimate
            seen_dest.add(c.it.dest)
            chosen.append(c)
        chosen.sort(key=lambda c: (c.penalty, c.total))
        self.missed[mode] = (held, over)
        return chosen

    def _nothing(self, chat_id: int, lang: str, s: dict, mode: str, today: date, now: bool) -> str:
        """Why there are no trips of this kind and what would bring them: said
        when the user asked right now, otherwise once digests keep coming
        empty (three in a row, or two over a week), and at most once a week."""
        n, since, told = self.store.misses(chat_id, mode, settings_mark(s))
        n += 1
        if not now:
            days = (today - date.fromisoformat(since)).days if since else 0
            if not (n >= 3 or (n >= 2 and days >= 7)) or (told and (today - date.fromisoformat(told)).days < 7):
                return ""
        t = WHY[lang]
        found = self._pool_for(s, mode, today)
        ratings = self.store.ratings(chat_id)
        countries = allowed_countries(s)
        ground = mode != "diamond" and s["blocks"]["weekends"].get("transport", "air") != "air"
        held, over = self.missed.get(mode, (0, None))
        lines = [t["now"] if now else t["row"].format(n=n),
                 *reasons(lang, s, mode, today, ground, bool(countries), any(it.country in countries for it in found), held, over,
                          lambda other: self._fitting(other, mode, today, found, ratings))]
        if not ground and self._only_ryanair(dg.TX[lang]):
            lines.append(t["ryanair"])
        return dg.e("\n".join(lines))

    def _geos_for(self, country: str) -> list[str]:
        """TripAdvisor areas of the destination cities of one country."""
        keys = tripadvisor_keys()
        return [keys[code] for code, d in destinations().items() if d.get("country", "").lower() == country and code in keys]

    def _tracked_flight(self, s: dict, airport: str, country: str, start: date, end: date, party: tuple[int, int, int]) -> tuple[Itinerary | None, Itinerary | None]:
        """(the flight that keeps most of the holiday, a clearly cheaper one
        if there is one). Kiwi returns at most 15 pairs sorted by price, so
        the well-timed ones are asked for separately: an outbound before noon
        (night flights included) and a return after 16:00."""
        adults, children, infants = party
        found: dict[str, Itinerary] = {}
        for origin in s["profile"]["origins"]:
            for times in ({}, {"dtime_to": 11}, {"ret_dtime_from": 16}):
                for f in self._search(country.upper(), flyFrom=origin, flyTo=airport, departureDate=kdate(start), returnDate=kdate(end),
                                          adults=adults, children=children, infants=infants,
                                          adults_hand_bags=[0] * adults, adults_hold_bags=[0] * adults, **times):
                    if f.dest == airport:
                        found.setdefault(f.key, f)
        if not found:
            return None, None
        best = min(found.values(), key=_holiday_cost)
        cheapest = min(found.values(), key=lambda f: f.price)
        return best, (cheapest if cheapest.price <= best.price - CHEAPER_BY else None)

    def _shifted(self, s: dict, m, start: date, end: date, party: tuple[int, int, int], price_of) -> list[tuple[Itinerary, int | None]]:
        """Direct flights a few days around the holiday when the exact dates
        have none or only ones that burn a day: up to two date pairs closest
        to the wanted ones, each with the hotel's price for the new dates."""
        adults, children, infants = party
        country = hotel_country(m)
        airport = self._airport(m)
        if not airport:
            return []
        nights = (end - start).days
        found: dict[str, Itinerary] = {}
        for origin in s["profile"]["origins"]:
            for f in self._search(country.upper(), flyFrom=origin, flyTo=airport,
                                      departureDate=kdate(start - timedelta(days=SHIFT_DAYS)), departureDateTo=kdate(start + timedelta(days=SHIFT_DAYS)),
                                      returnDate=kdate(end - timedelta(days=SHIFT_DAYS)), returnDateTo=kdate(end + timedelta(days=SHIFT_DAYS)),
                                      nights_in_dst_from=max(1, nights - 2), nights_in_dst_to=nights + 2,
                                      adults=adults, children=children, infants=infants,
                                      adults_hand_bags=[0] * adults, adults_hold_bags=[0] * adults):
                if f.dest == airport and (stay_dates(f) != (start, end)):
                    found.setdefault(f.key, f)
        by_dates: dict[tuple[date, date], Itinerary] = {}
        for f in sorted(found.values(), key=_holiday_cost):
            by_dates.setdefault(stay_dates(f), f)
        ranked = sorted(by_dates.items(), key=lambda kv: (abs((kv[0][0] - start).days) + abs((kv[0][1] - end).days), _holiday_cost(kv[1])))
        out = []
        for (ci, co), f in ranked[:2]:
            out.append((f, price_of(ci, co)))
        return out

    def _airport(self, m) -> str | None:
        country = hotel_country(m)
        if m.lat is None:
            return None
        return nearest(m.lat, m.lon, {c: d for c, d in destinations().items() if d.get("country", "").lower() == country})

    def _flight_lines(self, s: dict, lang: str, m, start: date, end: date, party: tuple[int, int, int], guests: int, hotel_total: float,
                      price_of=None, transport: str = "air", ages: tuple[int, ...] = ()) -> list[str]:
        """The flight under a hotel: the pair that keeps most of the holiday,
        a clearly cheaper one, and nearby dates when the exact ones have no
        direct flight or only ones that burn half a day or more. By train or
        by car: the journey from home and its cost instead."""
        t = dg.TX[lang]
        if transport == "car":
            return self._car_lines(s, lang, m, hotel_total)
        if transport == "train":
            return self._train_lines(s, lang, m, start, end, grown(party[0], ages), ages, hotel_total)
        airport = self._airport(m)
        if not airport:
            return []
        country = hotel_country(m)
        lines = []
        f, cheaper = self._tracked_flight(s, airport, country, start, end, party)
        if f:
            lines.append(t["vac_flight"].format(url=dg.e(kiwi_url(f)), air=dg.e(f.airlines), dest=dg.e(f.dest),
                                                o=dg.e(f"{f.depart:%H:%M}"), r=dg.e(f"{f.ret_depart:%H:%M}"), p=round(f.price)))
            if cheaper:
                lines.append(t["vac_cheaper"].format(url=dg.e(kiwi_url(cheaper)), air=dg.e(cheaper.airlines),
                                                     o=dg.e(f"{cheaper.depart:%H:%M}"), r=dg.e(f"{cheaper.ret_depart:%H:%M}"), p=round(cheaper.price)))
            lines.append(t["vac_total"].format(t=round(hotel_total + f.price)))
        else:
            lines.append(t["vac_no_direct"].format(dest=dg.e(airport)) + self._only_ryanair(t))
        if f is None or holiday_loss(f) >= 6:
            if price_of is None:
                def price_of(ci: date, co: date) -> int | None:
                    priced = self.tracked.price(m.key, ci.isoformat(), co.isoformat(), guests, (co - ci).days)
                    return round(priced[0]) if priced else None
            shifted = [(g, p) for g, p in self._shifted(s, m, start, end, party, price_of) if f is None or holiday_loss(g) < holiday_loss(f) / 2]
            if shifted:
                lines.append(t["vac_shift_head"])
            for g, priced in shifted:
                ci, co = stay_dates(g)
                n = (co - ci).days
                line = t["vac_shift"].format(url=dg.e(kiwi_url(g)), a=dg.e(dg.day(lang, ci)), b=dg.e(dg.day(lang, co)), n=f"{n} {dg.plural(lang, n)}",
                                             air=dg.e(g.airlines), o=dg.e(f"{g.depart:%H:%M}"), r=dg.e(f"{g.ret_depart:%H:%M}"), p=round(g.price))
                if priced:
                    delta = round(priced - hotel_total)
                    line += t["vac_shift_hotel"].format(h=priced, d=(f"+{delta}" if delta > 0 else str(delta)), t=round(priced + g.price))
                else:
                    line += t["vac_shift_noprice"]
                lines.append(line)
        return lines

    def _home(self, s: dict) -> tuple[float, float] | None:
        home = s["profile"].get("home")
        return (home["lat"], home["lon"]) if home else None

    def _car_lines(self, s: dict, lang: str, m, hotel_total: float) -> list[str]:
        """The road from home to the hotel and the fuel or the electricity for
        it there and back, priced by the countries it runs through."""
        t = dg.TX[lang]
        here = self._home(s)
        if here is None:
            return [t["vac_no_home"]]
        route = self.road.route(here, (m.lat, m.lon)) if m.lat is not None else None
        car = s["profile"]["car"]
        one_way = self.road.cost(car, route, s["profile"]["home"]["country"]) if route else None
        if one_way is None:
            return [t["vac_no_road"]]
        url = maps_link(here, (m.lat, m.lon), "driving")
        return [t["vac_car"].format(url=dg.e(url), km=round(route["km"]), h=dg.e(dg.duration(lang, route["hours"])),
                                    fuel=dg.e(t["fuel"][car["fuel"]]), p=round(one_way * 2)),
                t["vac_total_way"].format(t=round(hotel_total + one_way * 2)), t["car_note"]]

    def _train_lines(self, s: dict, lang: str, m, start: date, end: date, adults: int, ages: tuple[int, ...], hotel_total: float) -> list[str]:
        """The train from home to the town nearest the hotel and back, with
        its price for the party."""
        t = dg.TX[lang]
        here = self._home(s)
        airport = self._airport(m) if m.lat is not None else None
        if here is None or airport is None:
            return [t["vac_no_home"] if here is None else t["vac_no_train"]]
        d = destinations()[airport]
        out, back = self._rail_pair(s, (d["city"], (d["lat"], d["lon"])), datetime.combine(start, datetime.min.time()).replace(hour=6),
                                    datetime.combine(end, datetime.min.time()).replace(hour=9), adults, ages)
        if out is None or back is None:
            # no timetable for these dates yet (the railways publish it a few months ahead): a fare from the distance
            home = s["profile"]["home"]
            a = self.rail.station(home["name"].split(",")[0].strip(), here)
            b = self.rail.station(d["city"], (d["lat"], d["lon"]))
            if a is None or b is None:
                return [t["vac_no_train"]]
            fare = 2 * rail_estimate((a["latitude"] / 1e6, a["longitude"] / 1e6), (b["latitude"] / 1e6, b["longitude"] / 1e6), adults, ages)
            return [t["vac_train_est"].format(url=dg.e(maps_link(here, (d["lat"], d["lon"]), "transit")), p=round(fare)),
                    t["vac_total_way"].format(t=round(hotel_total + fare))]
        changes = f"{out.changes}/{back.changes}"
        chg = t["train_chg"].format(n=changes) if changes != "0/0" else ""
        url = maps_link(here, (d["lat"], d["lon"]), "transit")
        price = out.price + back.price
        return [t["vac_train"].format(url=dg.e(url), trains=dg.e(", ".join(dict.fromkeys(f"{out.trains}, {back.trains}".split(", ")))),
                                      o=dg.e(f"{out.depart:%d.%m %H:%M}"), r=dg.e(f"{back.depart:%d.%m %H:%M}"), chg=dg.e(chg), p=round(price),
                                      approx=t["approx_fare"] if out.approx or back.approx else ""),
                t["vac_total_way"].format(t=round(hotel_total + price))]

    def _rail_pair(self, s: dict, place: tuple[str, tuple[float, float]], out_after: datetime, back_after: datetime, adults: int,
                   ages: tuple[int, ...]):
        """The train there and the train back between home and a place."""
        home = s["profile"]["home"]
        here = (home["lat"], home["lon"])
        a = self.rail.station(home["name"].split(",")[0].strip(), here)
        b = self.rail.station(place[0], place[1])
        if a is None or b is None or a["number"] == b["number"]:
            return None, None
        out = self.rail.journey(a, b, out_after, adults, ages)
        back = self.rail.journey(b, a, back_after, adults, ages) if out else None
        return out, back

    def _ground_pool(self, s: dict, today: date) -> list[Itinerary]:
        """Weekend trips from home by car or by train, shaped like flights so
        the same rules rank them: the cities within reach, each weekend of
        the horizon (by train the next four), out on Friday after work, back
        on Sunday."""
        w = s["blocks"]["weekends"]
        home = s["profile"].get("home")
        if not home:
            return []
        here = (home["lat"], home["lon"])
        countries = allowed_countries(s)
        places = {c: (d["lat"], d["lon"]) for c, d in destinations().items()
                  if d.get("lat") is not None and str(d.get("country", "")).upper() in countries}
        fridays = [today + timedelta(days=(4 - today.weekday()) % 7 + 7 * k) for k in range(26)]
        fridays = [f for f in fridays if f > today and (f - today).days <= s["trip"]["horizon_days"]]
        out: list[Itinerary] = []
        if w["transport"] == "car":
            reach = w["max_drive_hours"]
            near = {c: p for c, p in places.items() if km_between(here, p) <= reach * GROUND_KMH}
            roads = self.road.around(here, near) if near else {}
            car = s["profile"]["car"]
            for code, (km, hours) in sorted(roads.items()):
                if hours > reach or km < MIN_DRIVE_KM:
                    continue
                one_way = self.road.cost(car, self.road.route(here, near[code]), home["country"])
                if one_way is None:
                    continue
                d = destinations()[code]
                for fri in fridays:
                    start = datetime.combine(fri, datetime.min.time()).replace(hour=17)
                    back = datetime.combine(fri + timedelta(days=2), datetime.min.time()).replace(hour=15)
                    out.append(Itinerary(origin="HOME", dest=code, city=d["city"], country=str(d["country"]).upper(), price=round(one_way * 2, 2),
                                         depart=start, arrive=start + timedelta(hours=hours), ret_depart=back, back=back + timedelta(hours=hours),
                                         airline=car["fuel"], flights="", url=maps_link(here, near[code], "driving"), image="",
                                         mode="car", km=km, hours=hours))
            return out
        near = sorted((km_between(here, p), c) for c, p in places.items() if MIN_DRIVE_KM <= km_between(here, p) <= TRAIN_KM)[:TRAIN_CITIES]
        for _, code in near:
            d = destinations()[code]
            for fri in fridays[:TRAIN_WEEKENDS]:
                go, back = self._rail_pair(s, (d["city"], places[code]), datetime.combine(fri, datetime.min.time()).replace(hour=15),
                                           datetime.combine(fri + timedelta(days=2), datetime.min.time()).replace(hour=13), 1, ())
                if go is None or back is None:
                    continue
                trains = ", ".join(dict.fromkeys(f"{go.trains}, {back.trains}".split(", ")))
                out.append(Itinerary(origin="HOME", dest=code, city=d["city"], country=str(d["country"]).upper(), price=round(go.price + back.price, 2),
                                     depart=go.depart, arrive=go.arrive, ret_depart=back.depart, back=back.arrive, airline=trains[:40], flights="",
                                     url=maps_link(here, places[code], "transit"), image="", mode="train", approx=go.approx or back.approx,
                                     changes=f"{go.changes}/{back.changes}"))
        return out

    def _flex_dates(self, s: dict, v: dict, lang: str, matches: list, first: date, last: date, party: tuple[int, int, int], stay_adults: int,
                    ages: tuple[int, ...], chat_id: int | None, full: bool) -> tuple[date, date] | None:
        """The cheapest stay of the wanted length inside a period: the
        direct flights of the period are grouped by their dates, and the
        three cheapest date pairs are priced with the tracked hotels. The
        choice is kept until the next full summary, so the daily price
        messages speak of the same dates."""
        nights = v["flex_nights"]
        if (last - first).days < nights:
            return None
        kept = None if full else self.store.note(f"flex:{chat_id}:{v.get('id', '')}:{last}:{nights}")
        if kept:
            a, b = (date.fromisoformat(x) for x in kept.split(":"))
            if a > first:
                return a, b
        adults, children, infants = party
        if v.get("transport", "air") != "air":
            # by car or train the way costs about the same any day: the hotels decide, a few start days across the period
            span = (last - first).days - nights
            starts = sorted({first + timedelta(days=round(span * k / (FLEX_GROUND_STARTS - 1))) for k in range(FLEX_GROUND_STARTS)})
            pairs = [(d, d + timedelta(days=nights)) for d in starts]
            best, best_cost = None, 0.0
            for ci, co in pairs:
                cost = 0.0
                for m in matches:
                    country = hotel_country(m)
                    ref = self.sfl.resolve(m.url, v["hotel_names"].get(m.url) or m.name, m.lat, m.lon, country)
                    total = self._holiday_price(m.key if m.status == "found" else "", ref, lang, v, ci, co, stay_adults, ages)[2]
                    cost += total if total is not None else 1e6
                if best is None or cost < best_cost:
                    best, best_cost = (ci, co), cost
            if best:
                self.store.set_note(f"flex:{chat_id}:{v.get('id', '')}:{last}:{nights}", f"{best[0]}:{best[1]}")
            return best
        targets = [(hotel_country(m).upper(), self._airport(m)) for m in matches if m.status == "found" and m.lat is not None]
        targets = list(dict.fromkeys(t for t in targets if t[1])) or [(c, c) for c in v["countries"]]
        found: dict[str, Itinerary] = {}
        for origin in s["profile"]["origins"]:
            for country, to in targets:
                for times in ({}, {"dtime_to": 11, "ret_dtime_from": 16}):
                    for f in self._search(country, flyFrom=origin, flyTo=to, departureDate=kdate(first), departureDateTo=kdate(last - timedelta(days=nights)),
                                              nights_in_dst_from=nights - 1, nights_in_dst_to=nights + 1, adults=adults, children=children, infants=infants,
                                              adults_hand_bags=[0] * adults, adults_hold_bags=[0] * adults, **times):
                        ci, co = stay_dates(f)
                        if first <= ci and co <= last and (co - ci).days == nights:
                            found.setdefault(f.key, f)
        by_dates: dict[tuple[date, date], float] = {}
        for f in sorted(found.values(), key=_holiday_cost):
            by_dates.setdefault(stay_dates(f), _holiday_cost(f))
        best, best_cost = None, 0.0
        for (ci, co), flight in sorted(by_dates.items(), key=lambda kv: kv[1])[:FLEX_PAIRS]:
            cost = flight
            for m in matches:
                country = hotel_country(m)
                ref = self.sfl.resolve(m.url, v["hotel_names"].get(m.url) or m.name, m.lat, m.lon, country)
                total = self._holiday_price(m.key if m.status == "found" else "", ref, lang, v, ci, co, stay_adults, ages)[2]
                cost += total if total is not None else 0
            if best is None or cost < best_cost:
                best, best_cost = (ci, co), cost
        if best:
            self.store.set_note(f"flex:{chat_id}:{v.get('id', '')}:{last}:{nights}", f"{best[0]}:{best[1]}")
        return best

    def _holiday_price(self, key: str, ref: tuple[str, str] | None, lang: str, v: dict, ci: date, co: date, adults: int, ages: tuple[int, ...]
              ) -> tuple[tuple[float, str, float | None] | None, Offer | None, int | None]:
        """(the TripAdvisor price, the Stayforlong rate, the price the total
        is counted with). With free cancellation or paying later asked for,
        the total takes the Stayforlong rate that meets it: TripAdvisor does
        not say how its prices are paid."""
        priced = self.tracked.price(key, ci.isoformat(), co.isoformat(), adults + len(ages), (co - ci).days) if key else None
        offer = self.sfl.best(ref[0], ref[1], lang, ci.isoformat(), co.isoformat(), adults, ages, all_inclusive=v["suggest"]["all_inclusive"],
                              free_cancellation=v.get("free_cancellation", False), pay_later=v.get("pay_later", False)) if ref else None
        strict = v.get("free_cancellation") or v.get("pay_later")
        totals = ([offer.total] if offer else []) + ([round(priced[0])] if priced and not (strict and offer) else [])
        return priced, offer, (min(totals) if totals else None)

    def _price_of(self, key: str, ref: tuple[str, str] | None, lang: str, v: dict, adults: int, ages: tuple[int, ...]):
        """The hotel's price for other dates, for the nearby flights."""
        return lambda ci, co: self._holiday_price(key, ref, lang, v, ci, co, adults, ages)[2]

    def _offer_lines(self, lang: str, v: dict, ref: tuple[str, str] | None, offer: Offer | None) -> list[str]:
        """The Stayforlong rate under a hotel: its total, board and how it is
        paid, or why there is none when conditions were asked for."""
        t = dg.TX[lang]
        if offer is None:
            if ref and (v.get("free_cancellation") or v.get("pay_later")):
                return [t["vac_sfl_none"]]
            return []
        board = t["all_inclusive"] if offer.board in ALL_INCLUSIVE else t.get(f"board_{offer.board.lower()}", "")
        until = dg.e(f"{date.fromisoformat(offer.until[:10]):%d.%m}") if offer.until else ""
        if offer.free_cancellation:
            terms = t["vac_sfl_free"].format(d=until) if until else t["vac_sfl_free_open"]
        elif offer.pay_later:
            terms = t["vac_sfl_deposit"].format(n=offer.pay_now, d=until) if until else t["vac_sfl_deposit_open"].format(n=offer.pay_now)
        else:
            terms = t["vac_sfl_now"]
        return [t["vac_sfl"].format(url=dg.e(offer.url), p=offer.total, board=dg.e(f", {board}" if board else ""), terms=terms)]

    def _suggestions(self, s: dict, lang: str, start: date, end: date, party: tuple[int, int, int], ages: tuple[int, ...], ex: Exclusions,
                     shown: list[tuple[str, str]] | None = None, trip: dict | None = None) -> list[str]:
        """Hotels picked by the user's rules from the hotel facts: countries
        of the holiday, stars, all inclusive, water park, review score, and a
        price for the whole stay within the limit, from TripAdvisor or
        Stayforlong, whichever is lower. Cheapest first, a water park counts
        as a tenth off. Each comes with its flight and the total."""
        v = trip if trip is not None else s["blocks"]["vacation"]
        rule = v["suggest"]
        t = dg.TX[lang]
        adults = grown(party[0], ages)  # for the hotel; the flight party keeps teenagers as adults
        nights = (end - start).days
        countries = {c.lower() for c in v["countries"]}
        tracked = set(v.get("hotels") or [])
        picked = []
        for h in hotel_facts():
            if h["cc"] not in countries or h["url"] in tracked or not (h.get("ta") or h.get("sfl")):
                continue
            if (h.get("stars") or 0) < rule["min_stars"] or (h.get("score") or 0) < rule["min_rating"] or (h.get("reviews") or 0) < MIN_SUGGEST_REVIEWS:
                continue
            if (rule["all_inclusive"] and not h.get("ai")) or (rule["aquapark"] and not has_aquapark(h)):
                continue
            if ex.hits(h["name"]) or ex.hits(h.get("city", "")):
                continue
            ref = tuple(h["sfl"].split(":", 1)) if h.get("sfl") else None
            priced, offer, total = self._holiday_price(h.get("ta", ""), ref, lang, v, start, end, adults, ages)
            if total is None or total > rule["max_hotel_eur"]:
                continue
            picked.append((total * (0.9 if has_aquapark(h) else 1.0), h, ref, priced, offer, total))
        picked.sort(key=lambda x: x[0])
        if not picked:
            return [t["vac_suggest_none"]]
        booking_q = f"?checkin={start}&checkout={end}&group_adults={adults}&group_children={len(ages)}&no_rooms=1&selected_currency=EUR" + "".join(f"&age={a}" for a in ages)
        lines = [t["vac_suggest_head"]]
        for _, h, ref, priced, offer, total in picked[:MAX_SUGGEST]:
            marks = [f"{h['stars']}★"] + ([t["aquapark"]] if has_aquapark(h) else []) + ([t["all_inclusive"]] if h.get("ai") else [])
            line = t["vac_suggest"].format(url=dg.e(h["url"] + booking_q), name=dg.e(h["name"]), city=dg.e(h.get("city", "")),
                                           marks=dg.e(" · ".join(marks)), score=h["score"], reviews=h["reviews"])
            if priced:
                line += t["vac_price"].format(p=priced[0], n=f"{nights} {dg.plural(lang, nights)}", src=dg.e(priced[1]))
                if priced[2]:
                    line += t["vac_booking"].format(p=priced[2])
            line += t["compare"].format(url=dg.e(compare_link(short_name(h["name"]), h.get("city", ""), start, end, adults, ages, lang)))
            m = Match(url=h["url"], status="found", key=h.get("ta", ""), name=h["name"], lat=h["lat"], lon=h["lon"])
            group = [line, *self._offer_lines(lang, v, ref, offer),
                     *self._flight_lines(s, lang, m, start, end, party, adults + len(ages), total, self._price_of(h.get("ta", ""), ref, lang, v, adults, ages),
                                         v.get("transport", "air"), ages)]
            if len("\n".join(lines + group)) > MESSAGE_ROOM:  # whole hotels only, never a cut tag
                break
            lines += group
            if shown is not None:
                shown.append((h["name"], h["url"]))
        return lines

    def vacation(self, s: dict, lang: str, today: date, full: bool = True, sent: dict[str, float] | None = None,
                 chat_id: int | None = None) -> tuple[list[str], list[tuple[str, float]]]:
        """Every trip of the holiday block on its own: its dates, transport,
        party, places, hotels and suggestions."""
        blocks: list[str] = []
        items: list[tuple[str, float]] = []
        for trip in s["blocks"]["vacation"]["trips"]:
            b, i = self._trip(s, trip, lang, today, full, sent or {}, chat_id)
            blocks += b
            items += i
        return blocks, items

    def _trip(self, s: dict, v: dict, lang: str, today: date, full: bool, sent: dict[str, float],
              chat_id: int | None) -> tuple[list[str], list[tuple[str, float]]]:
        """The holiday block. full: everything (on the user's day). Otherwise
        only tracked hotels whose price moved by 3% or more since it was last
        sent, or that were never sent, so a price change is never missed. A
        hotel with a price alert keeps quiet until its price is at or under
        it. With a chat, suggested hotels get a button to track them."""
        sent_items: list[tuple[str, float]] = []
        t = dg.TX[lang]
        ex = Exclusions(list(s["geography"]["exclude_places"]) + list(v.get("exclude_places") or []))
        transport = v.get("transport", "air")
        mode = "family" if v["party"] == "family" else "solo"
        adults, children, infants, ages = family_party(v.get("family") or s["budgets"]["family"]) if mode == "family" else party_of(s, mode)
        stay_adults = grown(adults, ages)
        guests = stay_adults + len(ages)
        matches = []
        for url in v["hotels"]:
            if ex.hits(url.rsplit("/", 1)[-1].replace("-", " ")):
                continue
            country = url.split("/hotel/", 1)[-1][:2] if "/hotel/" in url else ""
            m = self.tracked.resolve(url, v["hotel_names"].get(url, ""), self._geos_for(country) if country else [])
            if m.status != "found":  # a hotel taken over from the suggestions is known by its facts, with its TripAdvisor key
                fact = next((h for h in hotel_facts() if h["url"] == url and h.get("ta")), None)
                if fact:
                    m = Match(url=url, status="found", key=fact["ta"], name=fact["name"], lat=fact["lat"], lon=fact["lon"])
            matches.append(m)
        blocks = []
        for opt in [{"start": v["start"], "end": v["end"]}]:
            start, end = date.fromisoformat(str(opt["start"])), date.fromisoformat(str(opt["end"]))
            period = ""
            if v.get("flexible") and (end - start).days > v["flex_nights"]:
                # the dates are a period: the cheapest stay of the wanted length inside it
                period = t["vac_flex"].format(n=f"{v['flex_nights']} {dg.plural(lang, v['flex_nights'])}", a=dg.day(lang, start), b=dg.day(lang, end))
                best = self._flex_dates(s, v, lang, matches, max(start, today + timedelta(days=2)), end, (adults, children, infants), stay_adults, ages,
                                        chat_id, full)
                if best is None:
                    if full:
                        blocks.append(f"🌴 <b>{dg.e(v.get('name') or t['vacation'])}</b>\n{dg.e(period)}\n{dg.e(t['vac_flex_none'] + self._only_ryanair(t))}")
                    continue
                start, end = best
            if start <= today:
                continue
            nights = (end - start).days
            who = (t["family"] + dg.party(lang, stay_adults, len(ages))) if mode == "family" else t["solo"]
            label = f"{t['vacation']} «{v['name']}»" if v.get("name") else t["vacation"]
            title = f"🌴 <b>{dg.e(label)}: {dg.e(t['vac_option'].format(a=dg.day(lang, start), b=dg.day(lang, end), who=who))}</b>"
            lines = [title if full else f"{title}\n<i>{dg.e(t['vac_changed'])}</i>"]
            if period:
                lines.append(f"<i>{dg.e(period)}</i>")
            booking_q = f"?checkin={start}&checkout={end}&group_adults={stay_adults}&group_children={len(ages)}&no_rooms=1&selected_currency=EUR" + "".join(f"&age={a}" for a in ages)
            for m in matches:
                if m.url.startswith("https://www.booking.com/hotel/"):
                    link = dg.e(m.url + booking_q)
                else:  # a hotel given by its TripAdvisor address: Booking.com searched by its name for the dates
                    link = dg.e("https://www.booking.com/searchresults.html" + booking_q + "&" + urlencode({"ss": f"{m.name} {m.place}".strip()}))
                country = hotel_country(m)
                slug = hotel_name(m.url)
                name = m.name if m.status in ("found", "located") and m.name else (v["hotel_names"].get(m.url) or slug)
                ref = self.sfl.resolve(m.url, v["hotel_names"].get(m.url) or name, m.lat, m.lon, country, m.place)
                priced, offer, total = self._holiday_price(m.key if m.status == "found" else "", ref, lang, v, start, end, stay_adults, ages)
                rating = t["stay_rating"].format(r=f"{m.rating:.1f}", c=m.reviews) if m.status == "found" else ""
                self.holiday["asked"] += 1
                self.holiday["priced"] += total is not None
                if m.lat is None and ref:  # TripAdvisor does not know the hotel: Stayforlong says where it stands
                    spot = self.sfl.position(m.url)
                    if spot:
                        m = replace(m, lat=spot[0], lon=spot[1])
                if total is None:
                    if not full:
                        continue
                    if m.status == "not_found":
                        lines.append(t["vac_hotel_unknown"].format(url=link, name=dg.e(slug)))
                    elif m.status == "located":
                        lines.append(f'🏨 <a href="{link}">{dg.e(name)}</a>: ' + t["vac_hotel_noprice"].split(": ", 1)[-1])
                    else:
                        lines.append(t["vac_hotel_noprice"].format(url=link, name=dg.e(m.name), rating=dg.e(rating)))
                    continue
                price_key = m.key if m.status == "found" else f"sfl{ref[0] if ref else ''}"
                key = f"vac:{price_key}:{start}:{end}:{guests}"
                prev = sent.get(key)
                alert = (v.get("price_alerts") or {}).get(m.url)
                if not full:
                    moved = prev is None or abs(total - prev) >= prev * 0.03
                    news = prev is None or prev > alert or total <= prev * 0.97 if alert else False
                    if alert and (total > alert or not news):
                        continue  # over the wanted price; or under it as already said, or dearer than last said
                    if not alert and not moved:
                        continue
                sent_items.append((key, float(total)))
                usual = self.store.usual_price(f"hotel:{price_key}:{guests}", f"{start}:{end}")
                self.store.record_price(f"hotel:{price_key}:{guests}", f"{start}:{end}", today.isoformat(), total)
                line = f'🏨 <a href="{link}">{dg.e(name)}</a>' + (f" ({dg.e(rating)})" if rating else "")
                if priced:
                    line += t["vac_price"].format(p=priced[0], n=f"{nights} {dg.plural(lang, nights)}", src=dg.e(priced[1]))
                    if priced[2]:
                        line += t["vac_booking"].format(p=priced[2])
                line += t["compare"].format(url=dg.e(compare_link(short_name(name), "", start, end, stay_adults, ages, lang)))
                change = ""
                if alert and total <= alert:
                    change = t["vac_alert"].format(p=alert)
                if prev is not None and abs(total - prev) >= prev * 0.03:
                    change += t["vac_was"].format(p=round(prev))
                elif usual and total < usual * 0.97:
                    change += t["cheaper"].format(x=round(100 * (1 - total / usual)))
                offer_lines = self._offer_lines(lang, v, ref, offer)
                if offer and offer.total == total and offer_lines:
                    offer_lines[-1] += change  # the change belongs to the price the total is counted with
                else:
                    line += change
                lines.append(line)
                lines += offer_lines
                lines += self._flight_lines(s, lang, m, start, end, (adults, children, infants), guests, total,
                                            self._price_of(m.key if m.status == "found" else "", ref, lang, v, stay_adults, ages), transport, ages)
            if not full:
                if len(lines) > 1:
                    blocks.append("\n".join(lines))
                continue
            flights = []
            for origin in s["profile"]["origins"] if transport == "air" else []:  # other direct flights: by air only
                for country in v["countries"]:
                    for times in ({}, {"dtime_to": 11, "ret_dtime_from": 16}, {"dtime_to": 6, "ret_dtime_from": 16}):  # one per city: the cheapest, the well-timed, the night ones
                        flights += self._search(country, flyFrom=origin, flyTo=country, departureDate=kdate(start), returnDate=kdate(end),
                                                    adults=adults, children=children, infants=infants, one_for_city=True,
                                                    adults_hand_bags=[0] * adults, adults_hold_bags=[0] * adults, **times)
            flights = [f for f in flights if not ex.destination(f.dest, city_name(f.dest, f.city, "en"))]
            flights.sort(key=_holiday_cost)
            cheapest: dict[str, Itinerary] = {}
            for f in flights:  # one line per destination: the pair that keeps most of the holiday
                cheapest.setdefault(f.dest, f)
            if cheapest:
                lines.append(t["vac_flights"])
            for f in list(cheapest.values())[:MAX_ITEMS["vacation"]]:
                name = city_name(f.dest, f.city, lang)
                url = f.url if f.url.startswith("https://") else "https://www.kiwi.com/"
                lines.append(f'{dg.flag(f.country)} <a href="{dg.e(url)}">{dg.e(name)}</a> {dg.e(f.dest)}, {dg.e(f.airlines)}: '
                             f"{dg.e(dg.when(lang, f.depart))} / {dg.e(dg.when(lang, f.ret_depart))} · <b>{round(f.price)}€</b>")
            if v["countries"] and not flights and transport == "air" and not matches:  # with hotels each one has said it already
                lines.append(t["vac_no_flights"] + self._only_ryanair(t))
            blocks.append("\n".join(lines))
            if v["suggest"]["enabled"]:  # a message of its own, it is long with the flights
                shown: list[tuple[str, str]] = []
                block = Block("\n".join([title] + self._suggestions(s, lang, start, end, (adults, children, infants), ages, ex, shown, v)))
                if chat_id is not None and shown:
                    block.buttons = []
                    for name, url in shown:  # one button a hotel: it joins the tracked ones
                        button_id = secrets.token_hex(6)
                        self.store.button(button_id, chat_id, f"track:{v.get('id', '')}:{url}")
                        block.buttons.append([{"text": f"➕ {short_name(name)}"[:60], "callback_data": f"t:{button_id}"}])
                blocks.append(block)
        return blocks, sent_items

    def build(self, chat_id: int, lang: str, s: dict, today: date, first: bool,
              now: bool = False) -> tuple[list[tuple[str, list[list[dict]] | None]], list[tuple[str, float]]]:
        """One message per trip with its own buttons, like a conversation. now:
        the user asked for a digest right away."""
        t = dg.TX[lang]
        due = self.due_blocks(s, today.isoweekday(), first)
        adults, _, _, ages = party_of(s, "family")
        adults = grown(adults, ages)
        sections: list[tuple[str, str, list[Candidate]]] = []
        self.outcome = {}
        if "weekends" in due:
            if s["budgets"]["solo"]["enabled"]:
                sections.append((f"{t['weekends']} · {t['solo']}", "solo", self.pick(chat_id, s, lang, "solo", today, now)))
            if s["budgets"]["family"]["enabled"]:
                sections.append((f"{t['weekends']} · {t['family']}", "family", self.pick(chat_id, s, lang, "family", today, now)))
        if "diamonds" in due:
            sections.append((t["diamonds"], "diamond", self.pick(chat_id, s, lang, "diamond", today, now)))
        messages: list[tuple[str, list[list[dict]] | None]] = []
        sent_items: list[tuple[str, float]] = []
        sent_before = self.store.last_sent(chat_id)
        for title, mode, items in sections:
            why = "" if items else self._nothing(chat_id, lang, s, mode, today, now)
            self.outcome[mode] = (bool(items), bool(why))
            if why:
                messages.append((f"<b>━ {dg.e(title)}</b>\n\n{why}",
                                 [[{"text": WHY[lang]["button"], "web_app": {"url": f"{self.cfg.web_url}?lang={lang}"}}]]))
            for i, c in enumerate(items):
                name = city_name(c.it.dest, c.it.city, lang)
                text = dg.item_text(lang, c, name, adults, len(ages), new=f"{c.mode}:{c.it.key}" not in sent_before)
                if i == 0:
                    text = f"<b>━ {dg.e(title)}</b>\n\n{text}"
                aspects = {"country": f"country:{c.it.country}", "city": f"city:{c.it.dest}",
                           "out": f"out:{c.out_slot}", "back": f"back:{c.ret_slot}"}
                ids = {key: secrets.token_hex(6) for key in aspects}
                for key, aspect in aspects.items():
                    self.store.button(ids[key], chat_id, aspect)
                if c.hotel_name:
                    ids["stay"] = secrets.token_hex(6)
                    self.store.button(ids["stay"], chat_id, f"hotel:{c.hotel_name}")
                parts = dg.pieces(text)
                messages += [(part, None) for part in parts[:-1]] + [(parts[-1], dg.buttons(lang, ids, c.mode))]
                sent_items.append((f"{c.mode}:{c.it.key}", c.it.price))
        if "wow" in due:
            cap = s["blocks"]["wow"]["max_per_person_night"] * 7
            deals = [d for d in self.wow.deals() if f"wow:{d.id}" not in sent_before and d.price is not None and d.price <= cap][:4]  # a letter without a price is news, not an offer
            if deals:
                lines = [f"<b>━ {dg.e(t['wow'])}</b>"]
                for d in deals:
                    lines.append(f'🔥 <a href="{dg.e(d.url)}">{dg.e(d.agency)}</a>: {dg.e(d.title)} · {t["from"]} {d.price}€')
                    sent_items.append((f"wow:{d.id}", float(d.price)))
                messages += [(part, None) for part in dg.pieces("\n\n".join(lines))]
        if s["blocks"]["vacation"]["enabled"] and not self._stopped(chat_id):
            # the full block on its day, otherwise only hotel price changes
            blocks, vac_items = self.vacation(s, lang, today, full="vacation" in due, sent=sent_before, chat_id=chat_id)
            for block in blocks:
                parts = dg.pieces(block)
                messages += [(part, None) for part in parts[:-1]] + [(parts[-1], getattr(block, "buttons", None))]
            sent_items += vac_items
        return messages, sent_items

    def send_digest(self, chat_id: int, lang: str, s: dict, today: date, first: bool, now: bool = False) -> int:
        self.outcome = {}
        messages, sent_items = self.build(chat_id, lang, s, today, first, now)
        if self._stopped(chat_id, gone=True):
            return 0
        if not messages:
            self._note_outcome(chat_id, s, today, now)
            return 0
        t = dg.TX[lang]
        d = today.strftime("%d.%m.%Y")
        head = "head" if not getattr(self.kiwi, "refused", False) else "head_aviasales" if self.aviasales.on else "head_ryanair"
        head = f"<b>{dg.e(t['title'].format(d=d))}</b>\n<i>{dg.e(t[head].format(d=d))}</i>"
        foot = t["footer"].format(url=f"{self.cfg.web_url}?lang={lang}")
        if s["profile"]["citizenship"] is None:
            foot = t["no_citizenship"] + "\n" + foot
        delivered = 0
        for text, keyboard in [(head, None), *messages, (dg.e(foot), None)]:
            if self.tg.send(chat_id, text, keyboard):
                delivered += 1
            time.sleep(0.05)
        if not delivered:
            raise Undelivered
        self.store.mark_sent(chat_id, sent_items)
        self._note_outcome(chat_id, s, today, now)
        return len(sent_items)

    def _note_outcome(self, chat_id: int, s: dict, today: date, now: bool) -> None:
        for mode, (found, told) in self.outcome.items():
            if found:
                self.store.note_find(chat_id, mode)
            else:
                self.store.note_miss(chat_id, mode, settings_mark(s), today.isoformat(), told, count=not now)

    def serve_asked(self, now: datetime | None = None) -> None:
        """Digests the users asked for right now, all blocks at once. One that
        comes before the hour of the day's digest stands in for it."""
        accounts = Users(self.db, self.cfg.max_active_users)
        for chat_id in accounts.asked():
            today = (now or datetime.now(TZ)).date()
            mine = [u for u in self.users() if u[0] == chat_id]
            if not mine:  # stopped or gone meanwhile
                accounts.answered(chat_id, 0, run=False)
                continue
            _, lang, s = mine[0]
            items = 0
            try:
                self.ensure_searches(mine, today)
                items = self.send_digest(chat_id, lang, s, today, True, True)
                if items and not self.store.digest_sent(chat_id, today.isoformat()):
                    self.store.mark_digest(chat_id, today.isoformat(), items)
            except Undelivered:
                log.warning("digest on request not delivered")
            except Exception:
                log.exception("digest on request failed")
            accounts.answered(chat_id, items)

    # ------------------------------------------------------------------ loop
    def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(TZ)
        today = now.date()
        if now.hour < SEARCH_FROM_HOUR:
            return
        users = self.users()
        if not users:
            return
        self.ensure_searches(users, today)
        day = today.isoformat()
        for chat_id, lang, s in users:
            self.serve_asked()  # nobody who asked waits for everyone's digests
            if now.hour < s["digest"]["hour"] or self.store.digest_sent(chat_id, day):
                continue
            if self._stopped(chat_id, gone=True):
                continue
            first = not self._ever_sent(chat_id)
            try:
                items = self.send_digest(chat_id, lang, s, today, first)
            except Undelivered:
                # Telegram took none of the messages: tried again on the next
                # ticks, then given up for the day (a user who blocked the bot).
                self.undelivered[(chat_id, day)] = self.undelivered.get((chat_id, day), 0) + 1
                log.warning("digest not delivered, attempt %d", self.undelivered[(chat_id, day)])
                if self.undelivered[(chat_id, day)] >= MAX_DELIVERY_TRIES:
                    self.store.mark_digest(chat_id, day, 0)
                continue
            except Exception:
                log.exception("digest failed for one user")
                continue
            self.store.mark_digest(chat_id, day, items)
        self._watch(users, day)
        log.info("tick done: users=%d kiwi_calls=%d hotel_calls=%d", len(users), self.kiwi.calls, self.hotels.calls)

    def _watch(self, users: list[tuple[int, str, dict]], day: str) -> None:
        """Tell the owner, once a day, when the sources stop answering: no
        flights at all, or most stays priced by estimate only. A source that
        changes its answers raises no error, so nothing else would show it."""
        owner = self.cfg.owner_chat_id
        if not owner or self.warned_day == day or self._stopped(owner):
            return
        lang = next((lang for chat_id, lang, _ in users if chat_id == owner), "en")
        t = dg.TX[lang]
        asked = sum(self.stays.values())
        real = asked - self.stays["estimate"] - self.stays["link"]
        text = ""
        if self.searched and not any(self.pool.values()):
            text = t["watch_flights"]
        elif asked >= WATCH_MIN_STAYS and real * 2 < asked:
            text = t["watch_stays"].format(real=real, asked=asked)
        elif self.holiday["asked"] >= 2 and not self.holiday["priced"]:
            text = t["watch_holiday"].format(asked=self.holiday["asked"])
        if text:
            self.warned_day = day
            log.warning("sources: flights=%d stays=%s", sum(len(v) for v in self.pool.values()), dict(self.stays))
            self.tg.send(owner, text)

    def _ever_sent(self, chat_id: int) -> bool:
        with self.db.tx() as con:
            return con.execute("SELECT 1 FROM digests WHERE chat_id = ? AND items > 0", (chat_id,)).fetchone() is not None


class PrintTelegram:
    """Stand-in used by --dry-run: prints instead of sending."""

    def send(self, chat_id, text, buttons=None):
        print(text)
        print("buttons:", [[b["text"] for b in row] for row in (buttons or [])])
        print("-" * 60)
        return {"message_id": 1}

    def call(self, method, **params):
        return {}


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request would flood the log
    cfg = config_module.load()
    db = Database(cfg.db_path)
    if len(argv) >= 2 and argv[0] == "--dry-run":
        engine = Engine(cfg, db, PrintTelegram())  # type: ignore[arg-type]
        # nothing was sent: what is only printed here must still reach the user, and an empty digest is not one of theirs
        engine.store.mark_sent = lambda *args: None
        engine._note_outcome = lambda *args: None  # type: ignore[method-assign]
        chat_id = int(argv[1])
        users = [u for u in engine.users() if u[0] == chat_id]
        if not users:
            print("no such active configured user")
            return
        today = datetime.now(TZ).date()
        engine.ensure_searches(users, today)
        _, lang, s = users[0]
        engine.send_digest(chat_id, lang, s, today, first=True)
        print("kiwi calls:", engine.kiwi.calls, "hotel calls:", engine.hotels.calls)
        return
    engine = Engine(cfg, db, Telegram(cfg.bot_token, cfg.telegram_ipv4))
    while True:
        try:
            engine.tick()
            engine.store.cleanup()
        except Exception:
            log.exception("tick failed")
        for _ in range(30):  # the next tick in five minutes, a request within ten seconds
            time.sleep(10)
            try:
                engine.serve_asked()
            except Exception:
                log.exception("requests failed")


if __name__ == "__main__":
    main(sys.argv[1:])
