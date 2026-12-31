"""Aviasales Data API: round trips its visitors found in the last 48 hours,
all airlines together. The second opinion next to Ryanair's fare finder while
Kiwi does not answer: prices are not live, so the digest says to check them.

Free, but needs a Travelpayouts token (TRAVELPAYOUTS_TOKEN). Without one the
source is off. Links open the same dates on Aviasales and carry no partner id.

A month asked whole brings only a few trips per place, an exact pair of days
brings them all, so a short search goes pair by pair and a long one by months.
Answers are for every country at once and are cached for half a day. The API
allows 600 requests a minute, this asks at most a few a second."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta

import httpx

from ..db import Database
from .kiwi import Itinerary
from .ryanair import party_price

log = logging.getLogger("weekends.aviasales")
PRICES = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
SITE = "https://www.aviasales.com/search/"
AGENT = "WE-Weekends/1.0 (+https://github.com/JaffarSk24/WE-Weekends)"
PAUSE = 0.2
TTL = 12 * 3600
PAGE = 1000
PAIRS = 160  # more pairs of days than this in one search: asked by months
RYANAIR = {"FR", "RK", "MW"}  # MW is Malta Air, which flies for Ryanair
BACK_CODE = re.compile(r"[?&]t=([A-Z0-9]{2})\d{10}")  # the airline that flies back is only in the link
AIRLINES = {"W6": "Wizz Air", "W4": "Wizz Air", "W9": "Wizz Air", "5W": "Wizz Air", "OS": "Austrian", "LH": "Lufthansa", "EW": "Eurowings", "VY": "Vueling",
            "U2": "easyJet", "EC": "easyJet", "DS": "easyJet", "PC": "Pegasus", "VF": "AJet", "TK": "Turkish Airlines", "XQ": "SunExpress", "A3": "Aegean",
            "LX": "Swiss", "SN": "Brussels Airlines", "KL": "KLM", "AF": "Air France", "HV": "Transavia", "TO": "Transavia", "IB": "Iberia", "BT": "airBaltic",
            "TP": "TAP", "AZ": "ITA Airways", "LO": "LOT", "BA": "British Airways", "SK": "SAS", "DY": "Norwegian", "D8": "Norwegian", "FZ": "flydubai",
            "EK": "Emirates", "JU": "Air Serbia", "OU": "Croatia Airlines", "FI": "Icelandair", "AY": "Finnair", "QS": "Smartwings", "FB": "Bulgaria Air",
            "FR": "Ryanair", "RK": "Ryanair", "MW": "Ryanair", "J2": "AZAL", "G9": "Air Arabia", "A9": "Georgian Airways", "SM": "Air Cairo", "XR": "Corendon",
            "EN": "Air Dolomiti", "EY": "Etihad", "QR": "Qatar Airways", "XZ": "Aeroitalia", "H4": "HiSky", "RO": "Tarom", "KM": "KM Malta Airlines",
            "LG": "Luxair", "2L": "Helvetic", "NO": "Neos"}


def booking_link(it: Itinerary, adults: int = 1, children: int = 0, infants: int = 0) -> str:
    """The same route, dates and party on Aviasales, in euros: /search/VIE1102PMI140221."""
    party = f"{adults}{children or ''}" if not infants else f"{adults}{children}{infants}"
    return f"{SITE}{it.origin}{it.depart:%d%m}{it.dest}{it.ret_depart:%d%m}{party}?currency=eur"


def months(first: date, last: date) -> list[str]:
    out, d = [], first.replace(day=1)
    while d <= last:
        out.append(f"{d:%Y-%m}")
        d = (d + timedelta(days=32)).replace(day=1)
    return out


class Aviasales:
    def __init__(self, db: Database, token: str, client: httpx.Client | None = None) -> None:
        self.db = db
        self.on = bool(token)
        self.client = client or httpx.Client(timeout=40.0, follow_redirects=False, headers={
            "User-Agent": AGENT, "Accept": "application/json", **({"X-Access-Token": token} if token else {})})
        self.calls = 0
        self._last = 0.0
        self._quiet_until = 0.0
        self._failures = 0
        with db.tx() as con:
            con.execute("CREATE TABLE IF NOT EXISTS aviasales_cache (key TEXT PRIMARY KEY, body TEXT NOT NULL, fetched_at INTEGER NOT NULL)")

    def round_trips(self, origin: str, out_from: date, out_to: date, back_from: date, back_to: date, nights: tuple[int, int] | None = None,
                    dest: str | None = None, out_days: set[int] | None = None, back_days: set[int] | None = None) -> list[Itinerary]:
        """`out_days` and `back_days`: weekdays, Monday is 0."""
        if not self.on:
            return []
        found: dict[str, Itinerary] = {}
        for out, back in self._questions(out_from, out_to, back_from, back_to, nights, out_days, back_days):
            for item in self._page(origin, dest, out, back):
                if {item.get("airline"), back_code(item)} <= RYANAIR:
                    continue  # Ryanair's own prices come from Ryanair
                it = parse(item)
                if (it and it.origin == origin and out_from <= it.depart.date() <= out_to and back_from <= it.ret_depart.date() <= back_to
                        and (dest is None or it.dest == dest)
                        and (nights is None or nights[0] <= (it.ret_depart.date() - it.depart.date()).days <= nights[1])):
                    known = found.get(it.key)
                    if known is None or it.price < known.price:
                        found[it.key] = it
        return list(found.values())

    @staticmethod
    def _questions(out_from: date, out_to: date, back_from: date, back_to: date, nights: tuple[int, int] | None,
                   out_days: set[int] | None, back_days: set[int] | None) -> list[tuple[str, str]]:
        """Pairs of days while they are few, pairs of months otherwise."""
        pairs: list[tuple[str, str]] = []
        day = out_from
        while day <= out_to and len(pairs) <= PAIRS:
            if out_days is None or day.weekday() in out_days:
                first = max(back_from, day + timedelta(days=nights[0] if nights else 0))
                last = min(back_to, day + timedelta(days=nights[1])) if nights else back_to
                while first <= last:
                    if back_days is None or first.weekday() in back_days:
                        pairs.append((day.isoformat(), first.isoformat()))
                    first += timedelta(days=1)
            day += timedelta(days=1)
        if len(pairs) <= PAIRS:
            return pairs
        out = []
        for a in months(out_from, out_to):
            for b in months(max(back_from, date.fromisoformat(a + "-01")), back_to):
                if nights and (date.fromisoformat(b + "-01") - date.fromisoformat(a + "-01")).days > 31 + nights[1]:
                    break
                out.append((a, b))
        return out

    def _page(self, origin: str, dest: str | None, out: str, back: str) -> list[dict]:
        params = {"origin": origin, "departure_at": out, "return_at": back, "one_way": "false", "direct": "true", "currency": "eur",
                  "sorting": "price", "limit": PAGE, "page": 1} | ({"destination": dest} if dest else {})
        key = json.dumps(params, sort_keys=True)
        with self.db.tx() as con:
            row = con.execute("SELECT body, fetched_at FROM aviasales_cache WHERE key = ?", (key,)).fetchone()
        old = json.loads(row["body"]) if row else []
        if (row and time.time() - row["fetched_at"] < TTL) or time.time() < self._quiet_until:
            return old
        wait = PAUSE - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        try:
            self.calls += 1
            r = self.client.get(PRICES, params=params)
            if r.status_code in (401, 403, 429):  # refused: no use asking again soon
                self._quiet_until = time.time() + 3600
            r.raise_for_status()
            items = r.json().get("data") or []
            self._failures = 0
        except (httpx.HTTPError, ValueError) as exc:
            self._failures += 1
            if self._failures >= 3:  # down: a search of a hundred pairs would wait for every one of them
                self._quiet_until = max(self._quiet_until, time.time() + 600)
                self._failures = 0
            log.warning("aviasales failed: %s", exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__)
            return old
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO aviasales_cache (key, body, fetched_at) VALUES (?, ?, ?)", (key, json.dumps(items), int(time.time())))
        return items

    def purge(self, older_than_days: int = 2) -> None:
        with self.db.tx() as con:
            con.execute("DELETE FROM aviasales_cache WHERE fetched_at < ?", (int(time.time()) - older_than_days * 86400,))


def back_code(item: dict) -> str:
    m = BACK_CODE.search(str(item.get("link", "")))
    return m[1] if m else str(item.get("airline", ""))


def parse(item: dict) -> Itinerary | None:
    """A trip with both flights direct. Times come as local ones with the
    zone of the place, the landings are counted from the flight times."""
    try:
        if item["transfers"] or item["return_transfers"]:
            return None
        out, back = datetime.fromisoformat(item["departure_at"]), datetime.fromisoformat(item["return_at"])
        landed = (out + timedelta(minutes=int(item["duration_to"]))).astimezone(back.tzinfo)
        home = (back + timedelta(minutes=int(item["duration_back"]))).astimezone(out.tzinfo)
        dest = item.get("destination_airport") or item["destination"]
        code, back_by = str(item.get("airline", "")), back_code(item)
        it = Itinerary(origin=item.get("origin_airport") or item["origin"], dest=dest, city=dest, country="", price=float(item["price"]),
                       depart=out.replace(tzinfo=None), arrive=landed.replace(tzinfo=None), ret_depart=back.replace(tzinfo=None), back=home.replace(tzinfo=None),
                       airline=AIRLINES.get(code, code), flights=f"{code}{item.get('flight_number', '')}", url="", image="", ret_airline=AIRLINES.get(back_by, back_by))
        return Itinerary(**{**it.__dict__, "url": booking_link(it)}) if it.price > 0 and it.ret_depart > it.arrive else None
    except (KeyError, TypeError, ValueError):
        return None


def for_party(it: Itinerary, adults: int, children: int, infants: int) -> Itinerary:
    return Itinerary(**{**it.__dict__, "price": party_price(it.price, adults, children, infants), "url": booking_link(it, adults, children, infants)})
