"""Aviasales Data API: round trips its visitors found in the last 48 hours,
all airlines together. The second opinion next to Ryanair's fare finder while
Kiwi does not answer: prices are not live, so the digest says to check them.

Free, but needs a Travelpayouts token (TRAVELPAYOUTS_TOKEN). Without one the
source is off. Links open the same dates on Aviasales and carry no partner id.

One request brings a whole month of trips from an airport, cheapest first,
and is cached for half a day, so a day costs a few dozen requests at most."""
from __future__ import annotations

import json
import logging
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
PAUSE = 0.5
TTL = 12 * 3600
PAGE = 1000
AIRLINES = {"W6": "Wizz Air", "W4": "Wizz Air", "W9": "Wizz Air", "5W": "Wizz Air", "OS": "Austrian", "LH": "Lufthansa", "EW": "Eurowings", "VY": "Vueling",
            "U2": "easyJet", "EC": "easyJet", "DS": "easyJet", "PC": "Pegasus", "VF": "AJet", "TK": "Turkish Airlines", "XQ": "SunExpress", "A3": "Aegean",
            "LX": "Swiss", "SN": "Brussels Airlines", "KL": "KLM", "AF": "Air France", "HV": "Transavia", "TO": "Transavia", "IB": "Iberia", "BT": "airBaltic",
            "TP": "TAP", "AZ": "ITA Airways", "LO": "LOT", "BA": "British Airways", "SK": "SAS", "DY": "Norwegian", "D8": "Norwegian", "FZ": "flydubai",
            "EK": "Emirates", "JU": "Air Serbia", "OU": "Croatia Airlines", "FI": "Icelandair", "AY": "Finnair", "QS": "Smartwings", "FB": "Bulgaria Air"}


def booking_link(it: Itinerary, adults: int = 1, children: int = 0, infants: int = 0) -> str:
    """The same route, dates and party on Aviasales: /search/VIE1102PMI140221."""
    party = f"{adults}{children or ''}" if not infants else f"{adults}{children}{infants}"
    return f"{SITE}{it.origin}{it.depart:%d%m}{it.dest}{it.ret_depart:%d%m}{party}"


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
        with db.tx() as con:
            con.execute("CREATE TABLE IF NOT EXISTS aviasales_cache (key TEXT PRIMARY KEY, body TEXT NOT NULL, fetched_at INTEGER NOT NULL)")

    def round_trips(self, origin: str, out_from: date, out_to: date, back_from: date, back_to: date, nights: tuple[int, int] | None = None,
                    dest: str | None = None) -> list[Itinerary]:
        if not self.on:
            return []
        found: dict[str, Itinerary] = {}
        for out_month in months(out_from, out_to):
            for back_month in months(max(back_from, date.fromisoformat(out_month + "-01")), back_to):
                if nights and (date.fromisoformat(back_month + "-01") - date.fromisoformat(out_month + "-01")).days > 31 + nights[1]:
                    break
                for item in self._month(origin, dest, out_month, back_month):
                    if item.get("airline") in ("FR", "RK"):
                        continue  # Ryanair's own prices come from Ryanair
                    it = parse(item)
                    if (it and it.origin == origin and out_from <= it.depart.date() <= out_to and back_from <= it.ret_depart.date() <= back_to
                            and (dest is None or it.dest == dest)
                            and (nights is None or nights[0] <= (it.ret_depart.date() - it.depart.date()).days <= nights[1])):
                        known = found.get(it.key)
                        if known is None or it.price < known.price:
                            found[it.key] = it
        return list(found.values())

    def _month(self, origin: str, dest: str | None, out_month: str, back_month: str) -> list[dict]:
        params = {"origin": origin, "departure_at": out_month, "return_at": back_month, "one_way": "false", "direct": "true", "currency": "eur",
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
        try:
            self.calls += 1
            r = self.client.get(PRICES, params=params)
            if r.status_code in (401, 403, 429):  # refused: no use asking again soon
                self._quiet_until = time.time() + 3600
            r.raise_for_status()
            items = r.json().get("data") or []
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("aviasales failed: %s", exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__)
            return old
        finally:
            self._last = time.monotonic()
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO aviasales_cache (key, body, fetched_at) VALUES (?, ?, ?)", (key, json.dumps(items), int(time.time())))
        return items

    def purge(self, older_than_days: int = 2) -> None:
        with self.db.tx() as con:
            con.execute("DELETE FROM aviasales_cache WHERE fetched_at < ?", (int(time.time()) - older_than_days * 86400,))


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
        code = str(item.get("airline", ""))
        it = Itinerary(origin=item.get("origin_airport") or item["origin"], dest=dest, city=dest, country="", price=float(item["price"]),
                       depart=out.replace(tzinfo=None), arrive=landed.replace(tzinfo=None), ret_depart=back.replace(tzinfo=None), back=home.replace(tzinfo=None),
                       airline=AIRLINES.get(code, code), flights=f"{code}{item.get('flight_number', '')}", url="", image="", ret_airline="")
        return Itinerary(**{**it.__dict__, "url": booking_link(it)}) if it.price > 0 and it.ret_depart > it.arrive else None
    except (KeyError, TypeError, ValueError):
        return None


def for_party(it: Itinerary, adults: int, children: int, infants: int) -> Itinerary:
    return Itinerary(**{**it.__dict__, "price": party_price(it.price, adults, children, infants), "url": booking_link(it, adults, children, infants)})
