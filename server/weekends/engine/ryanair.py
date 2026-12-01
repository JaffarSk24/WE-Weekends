"""Ryanair's public fare finder, the second source of direct flights. It
answers when Kiwi does not: for an airport and a window of dates, the
cheapest round trip to every place Ryanair flies, with times and flight
numbers. Prices are for one seat; a child from two years pays the same and
an infant a fixed fee, so a party's price is counted from the seat.

The fare finder is asked a few times a day per airport, with a pause, under
the service's own name, and every answer is cached for half a day."""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from urllib.parse import urlencode

import httpx

from ..db import Database
from .kiwi import Itinerary

log = logging.getLogger("weekends.ryanair")
FARES = "https://services-api.ryanair.com/farfnd/v4/roundTripFares"
AGENT = "WE-Weekends/1.0 (+https://github.com/JaffarSk24/WE-Weekends)"
PAUSE = 1.0
TTL = 12 * 3600
INFANT_FEE = 25.0  # each way, an infant on a lap


def party_price(seat: float, adults: int, children: int, infants: int) -> float:
    """The price for a party from the price of one seat, there and back."""
    return round(seat * (adults + children) + 2 * INFANT_FEE * infants, 2)


def booking_link(it: Itinerary, adults: int = 1, children: int = 0, infants: int = 0) -> str:
    return "https://www.ryanair.com/gb/en/trip/flights/select?" + urlencode({
        "adults": adults, "teens": 0, "children": children, "infants": infants, "dateOut": it.depart.date().isoformat(),
        "dateIn": it.ret_depart.date().isoformat(), "isReturn": "true", "originIata": it.origin, "destinationIata": it.dest})


class Ryanair:
    def __init__(self, db: Database, client: httpx.Client | None = None) -> None:
        self.db = db
        self.client = client or httpx.Client(timeout=40.0, follow_redirects=False, headers={"User-Agent": AGENT, "Accept": "application/json"})
        self.calls = 0
        self._last = 0.0
        with db.tx() as con:
            con.execute("CREATE TABLE IF NOT EXISTS ryanair_cache (key TEXT PRIMARY KEY, body TEXT NOT NULL, fetched_at INTEGER NOT NULL)")

    def round_trips(self, origin: str, out_from: date, out_to: date, back_from: date, back_to: date, nights: tuple[int, int] | None = None,
                    dest: str | None = None) -> list[Itinerary]:
        """The cheapest round trip to each place (or to dest) leaving and
        coming back within the windows."""
        params = {"departureAirportIataCode": origin, "outboundDepartureDateFrom": out_from.isoformat(), "outboundDepartureDateTo": out_to.isoformat(),
                  "inboundDepartureDateFrom": back_from.isoformat(), "inboundDepartureDateTo": back_to.isoformat(), "currency": "EUR", "market": "en-gb"}
        if nights:
            params |= {"durationFrom": nights[0], "durationTo": nights[1]}
        if dest:
            params["arrivalAirportIataCode"] = dest
        key = "ry:" + json.dumps(params, sort_keys=True)
        with self.db.tx() as con:
            row = con.execute("SELECT body, fetched_at FROM ryanair_cache WHERE key = ?", (key,)).fetchone()
        if row and time.time() - row["fetched_at"] < TTL:
            fares = json.loads(row["body"])
        else:
            wait = PAUSE - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                self.calls += 1
                r = self.client.get(FARES, params=params)
                r.raise_for_status()
                fares = r.json().get("fares") or []
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("ryanair failed: %s", type(exc).__name__)
                return [] if row is None else [it for it in (_parse(f) for f in json.loads(row["body"])) if it]  # an old answer beats none
            finally:
                self._last = time.monotonic()
            with self.db.tx() as con:
                con.execute("INSERT OR REPLACE INTO ryanair_cache (key, body, fetched_at) VALUES (?, ?, ?)", (key, json.dumps(fares), int(time.time())))
        return [it for it in (_parse(f) for f in fares) if it]

    def purge(self, older_than_days: int = 3) -> None:
        with self.db.tx() as con:
            con.execute("DELETE FROM ryanair_cache WHERE fetched_at < ?", (int(time.time()) - older_than_days * 86400,))


def _parse(fare: dict) -> Itinerary | None:
    try:
        out, back = fare["outbound"], fare["inbound"]
        to = out["arrivalAirport"]
        it = Itinerary(
            origin=out["departureAirport"]["iataCode"], dest=to["iataCode"], city=(to.get("city") or {}).get("name") or to.get("name", ""),
            country=str((to.get("city") or {}).get("countryCode", "")).upper(), price=float(fare["summary"]["price"]["value"]),
            depart=datetime.fromisoformat(out["departureDate"]), arrive=datetime.fromisoformat(out["arrivalDate"]),
            ret_depart=datetime.fromisoformat(back["departureDate"]), back=datetime.fromisoformat(back["arrivalDate"]),
            airline="Ryanair", flights=f"{out.get('flightNumber', '')}/{back.get('flightNumber', '')}", url="", image="", ret_airline="Ryanair")
        return Itinerary(**{**it.__dict__, "url": booking_link(it)})
    except (KeyError, TypeError, ValueError):
        return None
