import json
import time
from datetime import date, datetime, timedelta

from conftest import login

from weekends.engine import digest as dg
from weekends.engine.calendar import UserCalendar, outbound_slot, return_slot
from weekends.engine.entry import status
from weekends.engine.kiwi import Itinerary, parse
from weekends.engine.run import Engine, allowed_countries, party_of
from weekends.engine.score import Candidate, evaluate, score
from weekends.models import UserSettings


def settings(**changes):
    s = json.loads(UserSettings().model_dump_json())
    for path, value in changes.items():
        target = s
        keys = path.split("__")
        for k in keys[:-1]:
            target = target[k]
        target[keys[-1]] = value
    return s


def itin(depart, back, price=40.0, dest="NAP", country="IT", ret_depart=None):
    depart = datetime.fromisoformat(depart)
    back = datetime.fromisoformat(back)
    ret_depart = datetime.fromisoformat(ret_depart) if ret_depart else back - timedelta(hours=1, minutes=30)
    return Itinerary(origin="BTS", dest=dest, city="Naples", country=country, price=price, depart=depart,
                     arrive=depart + timedelta(hours=2), ret_depart=ret_depart, back=back, airline="Wizz Air",
                     flights="W61/W62", url="https://www.kiwi.com/x", image="")


def test_workdays_lost_rules():
    cal = UserCalendar(settings())
    # Friday 18:00 out, Sunday 22:00 back: nothing lost
    assert cal.workdays_lost(datetime(2026, 11, 13, 18), datetime(2026, 11, 15, 22)) == 0
    # Friday 08:00 out, Monday 11:00 back: Friday and Monday lost
    assert cal.workdays_lost(datetime(2026, 11, 13, 8), datetime(2026, 11, 16, 11)) == 2
    # 24 December is a public holiday in Slovakia: Thursday out early costs nothing
    assert cal.workdays_lost(datetime(2026, 12, 24, 6), datetime(2026, 12, 24, 23)) == 0
    # a custom workweek: Saturday is a workday for this user
    cal6 = UserCalendar(settings(calendar__workdays=[1, 2, 3, 4, 5, 6]))
    assert cal6.workdays_lost(datetime(2026, 11, 14, 8), datetime(2026, 11, 15, 22)) == 1


def test_school_days_by_region():
    s = settings(calendar__school={"mode": "region", "region": "SK-KI", "manual": []})
    cal = UserCalendar(s)
    assert not cal.is_school_day(date(2027, 2, 23))  # Košice spring holidays
    assert cal.is_school_day(date(2027, 3, 2))  # Bratislava's week, school in Košice
    assert UserCalendar(settings(calendar__school={"mode": "region", "region": "SK-BL", "manual": []})).is_school_day(date(2027, 2, 23))


def test_slots():
    cal = UserCalendar(settings())
    assert outbound_slot(datetime(2026, 11, 14, 6, 30), cal) == "morning"
    assert outbound_slot(datetime(2026, 11, 13, 18, 0), cal) == "evening_before"
    assert outbound_slot(datetime(2026, 11, 14, 19, 0), cal) == "day_lost"
    assert return_slot(datetime(2026, 11, 15, 20), datetime(2026, 11, 15, 22), cal) == "evening"
    assert return_slot(datetime(2026, 11, 16, 6), datetime(2026, 11, 16, 7, 30), cal) == "before_work"


def test_entry_rules():
    assert status("RU", "SK", "AT") == "residence"
    assert status("RU", "SK", "GB") == "visa"
    assert status("RU", "SK", "MK") == "residence"
    assert status("RU", "SK", "TR") == "free"
    assert status("RU", "SK", "EG") == "on_arrival"
    assert status("RU", None, "AT") == "visa"
    assert status("SK", None, "GB") in ("eta", "free")
    assert status("SK", None, "FR") == "free"
    assert status(None, None, "GB") == "unknown"


def test_allowed_countries_drop_visa_and_exclusions():
    s = settings(profile__citizenship="RU", profile__eu_residence="SK", geography__groups=["EUROPE"], geography__exclude=["IT"])
    allowed = allowed_countries(s)
    assert "GB" not in allowed and "IE" not in allowed and "IT" not in allowed
    assert allowed["MK"] == "residence" and allowed["ME"] == "free"


def test_party():
    s = settings(budgets__family={"enabled": True, "adults": 2, "children": [8, 1, 13], "budget_eur": 900})
    assert party_of(s, "family") == (3, 1, 1, (8, 1, 13))
    assert party_of(s, "solo") == (1, 0, 0, ())


def test_evaluate_filters():
    today = date(2026, 11, 1)
    cal = UserCalendar(settings(calendar__max_lost_workdays=0, calendar__busy=[{"start": "2026-11-20", "end": "2026-11-22", "scope": "all"}]))
    ok = itin("2026-11-13T18:00", "2026-11-15T22:00")
    assert evaluate(ok, cal, False, (1, 4), today, 90)
    assert evaluate(itin("2026-11-13T08:00", "2026-11-15T22:00"), cal, False, (1, 4), today, 90) is None  # loses Friday
    assert evaluate(itin("2026-11-20T18:00", "2026-11-22T22:00"), cal, False, (1, 4), today, 90) is None  # busy
    assert evaluate(ok, cal, False, (3, 4), today, 90) is None  # too short


def test_score_prefers_sea_and_respects_weights():
    s = settings()
    cal = UserCalendar(s)
    def cand(tags, price):
        it = itin("2026-11-13T18:00", "2026-11-15T22:00", price=price)
        r = evaluate(it, cal, False, (1, 4), date(2026, 11, 1), 90)
        return Candidate(it=it, mode="solo", flight_price=price, entry="free", tags=tags, workdays_lost=r[0],
                         school_days_lost=r[1], out_slot=r[2], ret_slot=r[3])
    sea, city = cand(("sea",), 60), cand(("sights",), 50)
    assert score(sea, s, 300, {}) < score(city, s, 300, {})
    s["rating"]["weights"]["price"] = 10
    s["priorities"]["sea"] = 1
    assert score(sea, s, 300, {}) > score(city, s, 300, {})


def test_parse_drops_connections():
    item = {"price": 50, "bookingUrl": "https://kiwi.com/b", "imageId": "x",
            "outbound": {"stops": 1, "departureTime": "2026-11-13T18:00:00", "arrivalTime": "2026-11-13T20:00:00", "segments": [{"from": "BTS", "to": "NAP", "toCity": "Naples", "carrier": "W6", "flightNumber": "1"}]},
            "inbound": {"stops": 0, "departureTime": "2026-11-15T20:00:00", "arrivalTime": "2026-11-15T22:00:00", "segments": [{"from": "NAP", "to": "BTS", "carrier": "W6", "flightNumber": "2"}]}}
    assert parse(item) is None
    item["outbound"]["stops"] = 0
    it = parse(item)
    assert it and it.dest == "NAP" and it.nights == 2


def test_night_arrival_needs_bed_from_the_evening_before():
    it = itin("2026-11-13T23:30", "2026-11-15T22:00")
    it = Itinerary(**{**it.__dict__, "arrive": datetime(2026, 11, 14, 1, 30)})
    assert it.checkin == date(2026, 11, 13)


def test_digest_escapes_everything():
    it = itin("2026-11-13T18:00", "2026-11-15T22:00")
    it = Itinerary(**{**it.__dict__, "airline": "<b>Evil</b>", "url": 'https://x.example/"><script>'})
    c = Candidate(it=it, mode="solo", flight_price=40, entry="evisa", tags=(), workdays_lost=0, school_days_lost=0,
                  out_slot="evening_before", ret_slot="evening", hotel_url="https://booking.com/?a=1&b=2", transfer=30)
    text = dg.item_text("ru", c, "<i>Napoli</i>")
    assert "<script>" not in text and "<b>Evil</b>" not in text and "<i>Napoli</i>" not in text
    assert "&amp;b=2" in text
    assert "электронная виза" in text


def test_plural():
    assert [dg.plural("ru", n) for n in (1, 2, 5, 11, 21)] == ["ночь", "ночи", "ночей", "ночей", "ночь"]


class FakeKiwi:
    calls = 0

    def __init__(self, items):
        self.items = items

    def search(self, country="", **args):
        self.calls += 1
        out = [Itinerary(**{**i.__dict__, "country": country}) for i in self.items if args.get("flyTo") in (country, i.dest) and i.country in ("", country)]
        if args.get("returnDate"):
            out = [i for i in out if i.depart.strftime("%d/%m/%Y") == args["departureDate"]]
            n = args["adults"] + args.get("children", 0) + args.get("infants", 0)
            return [Itinerary(**{**i.__dict__, "price": i.price * n}) for i in out]
        return out

    def purge(self):
        pass


def test_engine_end_to_end(env):
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["profile"]["citizenship"] = "SK"
    s["geography"]["groups"] = []
    s["geography"]["include"] = ["IT"]
    s["calendar"]["max_lost_workdays"] = 1
    s["budgets"]["family"] = {"enabled": True, "adults": 2, "children": [8], "budget_eur": 500}
    s["blocks"]["vacation"] = {"enabled": True, "countries": ["IT"],
                               "date_options": [{"start": "2027-05-24", "end": "2027-06-04"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"]}
    assert client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"}).status_code == 200

    cfg = app.state.cfg
    engine = Engine(cfg, app.state.db, tg)
    fri = date.today() + timedelta(days=(4 - date.today().weekday()) % 7 + 7)
    good = itin(f"{fri}T18:30", f"{fri + timedelta(days=2)}T22:10", price=45, dest="NAP")
    bad = itin(f"{fri}T07:00", f"{fri + timedelta(days=3)}T15:00", price=20, dest="BGY")  # loses two workdays
    vac = itin("2027-05-24T06:00", "2027-06-04T22:00", price=300, dest="BRI")
    engine.kiwi = FakeKiwi([good, bad, vac])

    class FakeTracked:
        def resolve(self, url, alias="", geos=None):
            from weekends.engine.tracked import Match
            if "lonicera" in url:
                return Match(url=url, status="found", key="g1-d2", name="Lonicera Resort & Spa Hotel", rating=4.4, reviews=2500, lat=36.6, lon=31.8)
            return Match(url=url, status="not_found")

        def price(self, key, checkin, checkout, guests, nights):
            return (3531, "Booking.com", None)

    engine.tracked = FakeTracked()
    users = engine.users()
    assert users and users[0][0] == 42
    engine.ensure_searches(users, date.today())
    before = len(tg.sent)
    engine.send_digest(42, "ru", users[0][2], date.today(), first=True)
    text = "\n".join(m[1] for m in tg.sent[before:])
    assert "NAP" in text and "BGY" not in text
    assert "семья" in text and "135€" in text  # family price: 45 x 3 people
    assert "Lonicera Resort &amp; Spa Hotel" in text and "≈3531€" in text and "checkin=2027-05-24" in text
    assert "бронируете вы сами" in text
    buttons = [b for m in tg.sent[before:] for row in (m[2] or []) for b in row]
    assert any(b["callback_data"].startswith("r:") for b in buttons)
    # pressing 👎 stores a rating for that city
    assert [b["text"] for b in buttons[:6]] == ["👎 страна", "👎 город", "👎 жильё", "👎 рейс туда", "👎 рейс обратно", "👍 нравится"] or \
        [b["text"] for b in buttons[:5]] == ["👎 страна", "👎 город", "👎 рейс туда", "👎 рейс обратно", "👍 нравится"]
    data = next(b["callback_data"] for b in buttons if b["text"] == "👎 город")
    app.state.bot.handle({"callback_query": {"id": "1", "data": data, "from": {"id": 42},
                                             "message": {"message_id": 5, "chat": {"id": 42, "type": "private"}}}})
    assert engine.store.ratings(42)["city:NAP"][0] == -1
    # the same trip is not sent twice at the same price
    before = len(tg.sent)
    engine.send_digest(42, "ru", users[0][2], date.today(), first=False)
    assert "NAP" not in "\n".join(m[1] for m in tg.sent[before:])


def test_exclusions_match_whole_words():
    from weekends.engine.places import Exclusions, place_of
    ex = Exclusions(["kemer", "side", "palermo"])
    assert ex.hits("Rixos_Sungate-Kemer_Turkish_Mediterranean_Coast")
    assert not ex.hits("Seaside_Resort-Belek_Serik")
    assert ex.destination("PMO", "Palermo") and not ex.destination("NAP", "Naples")
    assert place_of("Rixos Sungate Kemer Turkish Mediterranean Coast") == "kemer"


def test_excluded_places_are_validated(env):
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["geography"]["exclude_places"] = ["kemer"]
    assert client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    s["geography"]["exclude_places"] = ["atlantis"]
    assert client.put("/v1/settings", json={"version": 1, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"}).status_code == 422


def test_tracked_hotel_matching():
    from weekends.engine.tracked import similarity, slug_words
    country, slug = slug_words("https://www.booking.com/hotel/tr/lonicera-resort-spa.html")
    assert country == "tr"
    assert similarity(slug, "Lonicera Resort & Spa Hotel") >= 0.99
    assert similarity(slug, "Lonicera World Hotel") < 0.75
    assert similarity(slug_words("https://www.booking.com/hotel/tr/letoonia-golf-resort.html")[1], "Selectum Family Resort Belek") == 0
    assert similarity(["selectum", "family", "resort", "belek"], "Selectum Family Resort Belek") >= 0.99


def test_rating_buttons_tick_and_untick(env):
    _, tg, app = env
    bot = app.state.bot
    bot.store.button("aaaaaaaaaaaa", 42, "city:NAP")
    keyboard = [[{"text": "👎 город", "callback_data": "r:aaaaaaaaaaaa:-1"}], [{"text": "👍 нравится", "callback_data": "r:aaaaaaaaaaaa:1"}]]
    def press(data, rows):
        bot.handle({"callback_query": {"id": "1", "data": data, "from": {"id": 42},
                                       "message": {"message_id": 7, "chat": {"id": 42, "type": "private"}, "reply_markup": {"inline_keyboard": rows}}}})
        return next(p["reply_markup"]["inline_keyboard"] for m, p in reversed(tg.calls) if m == "editMessageReplyMarkup")
    rows = press("r:aaaaaaaaaaaa:-1", keyboard)
    assert rows[0][0]["text"] == "✓ 👎 город" and bot.store.ratings(42)["city:NAP"][0] == -1
    rows = press("r:aaaaaaaaaaaa:1", rows)  # the opposite vote replaces the first
    assert rows[0][0]["text"] == "👎 город" and rows[1][0]["text"] == "✓ 👍 нравится" and bot.store.ratings(42)["city:NAP"][0] == 1
    rows = press("r:aaaaaaaaaaaa:1", rows)  # second press takes it back
    assert rows[1][0]["text"] == "👍 нравится" and "city:NAP" not in bot.store.ratings(42)


def test_holiday_updates_only_on_price_change(env):
    from datetime import date
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "countries": [],
                               "date_options": [{"start": "2027-05-24", "end": "2027-06-04"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"]}
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    engine = Engine(app.state.cfg, app.state.db, tg)
    price = {"v": 3531}

    class T:
        def resolve(self, url, alias="", geos=None):
            from weekends.engine.tracked import Match
            return Match(url=url, status="found", key="g1-d2", name="Lonicera", rating=4.4, reviews=10)

        def price(self, *a):
            return (price["v"], "Booking.com", None)

    engine.tracked = T()
    s = engine.users()[0][2]
    blocks, items = engine.vacation(s, "ru", date(2026, 11, 1), full=False, sent={})
    assert blocks and items  # never sent before: goes out
    sent = dict(items)
    assert engine.vacation(s, "ru", date(2026, 11, 2), full=False, sent=sent)[0] == []  # same price: quiet
    price["v"] = 3300
    blocks, _ = engine.vacation(s, "ru", date(2026, 11, 3), full=False, sent=sent)
    assert blocks and "было 3531€" in blocks[0]


def test_holiday_other_flights_keep_the_first_and_last_day(env):
    from datetime import date
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "countries": ["TR"], "hotels": [],
                               "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}]}
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    late = itin("2027-05-27T10:50", "2027-06-06T23:10", price=778, dest="AYT", country="TR", ret_depart="2027-06-06T21:40")
    late = Itinerary(**{**late.__dict__, "arrive": datetime(2027, 5, 27, 14, 5), "airline": "Pegasus"})
    night = itin("2027-05-27T00:25", "2027-06-06T23:10", price=781, dest="AYT", country="TR", ret_depart="2027-06-06T21:40")
    night = Itinerary(**{**night.__dict__, "arrive": datetime(2027, 5, 27, 3, 40), "airline": "SunExpress"})

    class K:
        def search(self, country="", **args):
            # one result per city, the cheapest one in the asked window: 10:50 still fits "before 11"
            return [night] if args.get("dtime_to") == 6 else [late]

    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.kiwi = K()
    blocks, _ = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 2), full=True, sent={})
    assert "SunExpress" in blocks[0] and "Pegasus" not in blocks[0]


class RouteKiwi:
    """Answers exact-date searches with `exact` and range searches with `shifted`."""

    def __init__(self, exact, shifted=()):
        self.exact, self.shifted = list(exact), list(shifted)

    def search(self, country="", **args):
        pool = self.shifted if args.get("departureDateTo") else self.exact
        out = [i for i in pool if i.dest == args.get("flyTo")]
        if "dtime_to" in args:
            out = [i for i in out if i.depart.hour <= args["dtime_to"]]
        if "ret_dtime_from" in args:
            out = [i for i in out if i.ret_depart.hour >= args["ret_dtime_from"]]
        return out


class PriceTracked:
    def __init__(self, prices):
        self.prices = prices

    def price(self, key, checkin, checkout, guests, nights):
        p = self.prices.get((key, checkin, checkout))
        return (p, "Booking.com", None) if p else None


def holiday_engine(kiwi, tracked=None, sfl=None):
    from weekends.engine import run
    engine = Engine.__new__(Engine)
    engine.kiwi, engine.tracked, engine.sfl = kiwi, tracked or PriceTracked({}), sfl or run.Stayforlong(None)
    return engine


def test_holiday_flight_keeps_the_first_and_last_day():
    from weekends.engine.run import holiday_loss, stay_dates
    late = itin("2027-05-27T10:50", "2027-06-06T23:10", price=778, dest="AYT", ret_depart="2027-06-06T21:40")
    late = Itinerary(**{**late.__dict__, "arrive": datetime(2027, 5, 27, 14, 5), "airline": "Pegasus"})
    night = itin("2027-05-27T00:25", "2027-06-06T23:10", price=781, dest="AYT", ret_depart="2027-06-06T21:40")
    night = Itinerary(**{**night.__dict__, "arrive": datetime(2027, 5, 27, 3, 40), "airline": "SunExpress"})
    early_back = itin("2027-05-27T00:25", "2027-06-06T10:30", price=600, dest="AYT", ret_depart="2027-06-06T09:00")
    early_back = Itinerary(**{**early_back.__dict__, "arrive": datetime(2027, 5, 27, 3, 40)})
    assert holiday_loss(night) == 0 and holiday_loss(late) > 6
    assert stay_dates(night) == (date(2027, 5, 27), date(2027, 6, 6))
    after_midnight = Itinerary(**{**night.__dict__, "ret_depart": datetime(2027, 6, 7, 0, 20)})
    assert stay_dates(after_midnight) == (date(2027, 5, 27), date(2027, 6, 6)) and holiday_loss(after_midnight) == 0
    engine = holiday_engine(RouteKiwi([late, night, early_back]))
    best, cheaper = engine._tracked_flight({"profile": {"origins": ["BTS"]}}, "AYT", "tr", date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0))
    assert best.airline == "SunExpress" and best.ret_depart.hour == 21
    assert cheaper is early_back  # 181€ cheaper but loses the last day: mentioned, not chosen


def test_holiday_without_direct_flights_offers_nearby_dates():
    from weekends.engine.tracked import Match
    shifted = itin("2027-05-26T11:25", "2027-06-06T12:30", price=601, dest="CFU", country="GR", ret_depart="2027-06-06T20:55")
    m = Match(url="https://www.booking.com/hotel/gr/canvas-by-mitsis-messonghi.html", status="found", key="g1-d2", name="Canvas", lat=39.48, lon=19.93)
    tracked = PriceTracked({("g1-d2", "2026-05-26", "2027-06-06"): 1, ("g1-d2", "2027-05-26", "2027-06-06"): 2277})
    engine = holiday_engine(RouteKiwi([], [shifted]), tracked)
    lines = engine._flight_lines({"profile": {"origins": ["BTS"]}}, "ru", m, date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0), 3, 2080)
    text = "\n".join(lines)
    assert "прямых рейсов в CFU" in text and "сдвинуть даты" in text
    assert "26.05" in text and "601€" in text and "≈2277€ (+197€" in text and "≈2878€" in text


def test_hotel_suggestions_follow_the_rules(monkeypatch):
    from weekends.engine import run
    from weekends.engine.places import Exclusions
    facts = [
        {"url": "https://www.booking.com/hotel/tr/a.html", "name": "Aqua Resort", "cc": "tr", "city": "Belek", "lat": 36.85, "lon": 31.05,
         "stars": 5, "score": 8.8, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d1"},
        {"url": "https://www.booking.com/hotel/tr/b.html", "name": "Plain Resort", "cc": "tr", "city": "Belek", "lat": 36.85, "lon": 31.05,
         "stars": 5, "score": 8.9, "reviews": 900, "ai": True, "aqua": False, "ta": "g1-d2"},
        {"url": "https://www.booking.com/hotel/tr/c.html", "name": "Four Star", "cc": "tr", "city": "Side", "lat": 36.77, "lon": 31.39,
         "stars": 4, "score": 9.0, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d3"},
        {"url": "https://www.booking.com/hotel/tr/d.html", "name": "Kemer Palace", "cc": "tr", "city": "Kemer", "lat": 36.6, "lon": 30.55,
         "stars": 5, "score": 9.0, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d4"},
    ]
    monkeypatch.setattr(run, "hotel_facts", lambda: facts)
    prices = {(h["ta"], "2027-05-27", "2027-06-06"): 2500 for h in facts}
    engine = holiday_engine(RouteKiwi([]), PriceTracked(prices))
    s = settings(blocks__vacation__countries=["TR"], blocks__vacation__suggest={"enabled": True, "max_hotel_eur": 3000, "min_stars": 5,
                                                                                "all_inclusive": True, "aquapark": True, "min_rating": 8.5})
    lines = engine._suggestions(s, "ru", date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0), (8,), Exclusions(["kemer"]))
    text = "\n".join(lines)
    assert "Aqua Resort" in text and "5★ · аквапарк · всё включено" in text and "≈2500€" in text and "checkin=2027-05-27" in text
    assert "Plain Resort" not in text and "Four Star" not in text and "Kemer Palace" not in text
    assert "первой линии" in text
    s["blocks"]["vacation"]["suggest"]["max_hotel_eur"] = 2000
    assert engine._suggestions(s, "ru", date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0), (8,), Exclusions([]))[0].startswith("✨ Под ваши")


def sfl_rate(total, board="AI", policy="NOR", pay_now=0, until="2027-05-15", prime=False):
    return {"summary": {"total_with_fees": {"amount": total}}, "board_group_code": board, "payment_policy": policy, "pay_rate": pay_now,
            "cancellation_policies": [{"amount": pay_now, "from": until}] if policy != "NRF" else [], "is_prime": prime, "currency": "EUR", "rooms": 1}


def sfl_client(handler):
    import httpx
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_stayforlong_rates_follow_the_conditions(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import stayforlong
    monkeypatch.setattr(stayforlong, "PAUSE", 0)
    asked = []

    def handler(request):
        asked.append(request.url)
        return httpx.Response(200, json={"40494": {"availability": [
            sfl_rate(2260), sfl_rate(2190, policy="SFL", pay_now=114), sfl_rate(2000, board="RO", policy="NRF", pay_now=2000),
            sfl_rate(1500, prime=True)]}})

    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s.sqlite")), sfl_client(handler))
    args = ("40494", "tr/selectum-family-resort-belek_serik", "ru", "2027-05-27", "2027-06-06", 2, (8,))
    best = sfl.best(*args, all_inclusive=True)
    assert (best.total, best.policy, best.pay_now) == (2190, "SFL", 114)  # Prime needs a membership, room only is not all inclusive
    assert "childrenAges=8" in str(asked[0]) and best.url.endswith("checkIn=2027-05-27&checkOut=2027-06-06&children=8")
    assert sfl.best(*args, all_inclusive=True, free_cancellation=True).total == 2260
    assert sfl.best(*args, all_inclusive=True, pay_later=True).total == 2190
    assert sfl.best(*args).total == 2000
    assert len(asked) == 1  # the rates are cached for all users with the same stay


def test_stayforlong_search_finds_the_same_hotel(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import stayforlong
    monkeypatch.setattr(stayforlong, "PAUSE", 0)
    asteria = {"ID": "40523", "Slug": "asteria-family-resort-belek", "CitySlug": "serik", "Country": "tr", "Type": "hotel",
               "Text": "Asteria Family Resort Belek", "Coordinate": {"lat": 36.851, "lon": 31.051}}
    selectum = {**asteria, "ID": "40494", "Slug": "selectum-family-resort-belek", "Text": "Selectum Family Resort Belek"}
    hits = {"v": [asteria, selectum]}
    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s.sqlite")), sfl_client(lambda r: httpx.Response(200, json=hits["v"])))
    assert sfl.search("Selectum Family Resort Belek", 36.85, 31.05, "tr") == ("40494", "tr/selectum-family-resort-belek_serik")
    hits["v"] = [asteria]
    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s2.sqlite")), sfl_client(lambda r: httpx.Response(200, json=hits["v"])))  # searches are kept a month
    assert sfl.search("Selectum Family Resort Belek", 36.85, 31.05, "tr") is None
    assert sfl.search("Selectum Family Resort Belek", 36.85, 31.05, "gr") is None


class OfferSfl:
    def __init__(self, offers):
        self.offers = offers

    def resolve(self, *a, **kw):
        return ("40494", "tr/x_serik")

    def position(self, url):
        return None

    def best(self, sfl_id, path, lang, checkin, checkout, adults, ages, all_inclusive=False, free_cancellation=False, pay_later=False):
        ok = [o for o in self.offers if (not free_cancellation or o.free_cancellation) and (not pay_later or o.pay_later)]
        return min(ok, key=lambda o: o.total) if ok else None


def test_holiday_counts_the_stayforlong_price(monkeypatch):
    from weekends.engine import run
    from weekends.engine.places import Exclusions
    from weekends.engine.stayforlong import Offer
    facts = [{"url": "https://www.booking.com/hotel/tr/a.html", "name": "Aqua Resort", "cc": "tr", "city": "Belek", "lat": 36.85, "lon": 31.05,
              "stars": 5, "score": 8.8, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d1", "sfl": "40494:tr/a_serik"},
             {"url": "https://www.booking.com/hotel/tr/b.html", "name": "Only There", "cc": "tr", "city": "Side", "lat": 36.77, "lon": 31.39,
              "stars": 5, "score": 8.9, "reviews": 900, "ai": True, "aqua": True, "sfl": "40495:tr/b_side"}]
    monkeypatch.setattr(run, "hotel_facts", lambda: facts)
    deposit = Offer(total=2190, board="AI", policy="SFL", pay_now=114, until="2027-05-15", url="https://www.stayforlong.com/sk-sk/hotel/tr/a_serik")
    engine = holiday_engine(RouteKiwi([]), PriceTracked({("g1-d1", "2027-05-27", "2027-06-06"): 4200}), OfferSfl([deposit]))
    s = settings(blocks__vacation__countries=["TR"], blocks__vacation__suggest={"enabled": True, "max_hotel_eur": 3000, "min_stars": 5,
                                                                                "all_inclusive": True, "aquapark": True, "min_rating": 8.5})
    text = "\n".join(engine._suggestions(s, "ru", date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0), (8,), Exclusions([])))
    # 4200€ on TripAdvisor is over the limit, 2190€ on Stayforlong is not; a hotel TripAdvisor has no prices for gets in too
    assert "Aqua Resort" in text and "≈4200€" in text and "Stayforlong</a> ≈2190€, всё включено · сейчас 114€ без возврата, остальное до 15.05" in text
    assert "Only There" in text
    s["blocks"]["vacation"]["free_cancellation"] = True
    s["blocks"]["vacation"]["suggest"]["max_hotel_eur"] = 5000
    text = "\n".join(engine._suggestions(s, "ru", date(2027, 5, 27), date(2027, 6, 6), (2, 1, 0), (8,), Exclusions([])))
    assert "тарифов на ваших условиях" in text and "Only There" not in text  # no free cancellation: only the TripAdvisor price is left


def test_holiday_price_change_is_marked_on_the_counted_price(env):
    from datetime import date

    from weekends.engine.stayforlong import Offer
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "countries": [],
                               "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"]}
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    engine = Engine(app.state.cfg, app.state.db, tg)

    class T:
        def resolve(self, url, alias="", geos=None):
            from weekends.engine.tracked import Match
            return Match(url=url, status="found", key="g1-d2", name="Lonicera", rating=4.4, reviews=10)

        def price(self, *a):
            return (3210, "Booking.com", None)

    engine.tracked = T()
    engine.sfl = OfferSfl([Offer(total=1480, board="AI", policy="SFL", pay_now=73, until="2027-05-14", url="https://www.stayforlong.com/x")])
    key = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 4), full=False, sent={})[1][0][0]
    blocks, items = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 4), full=False, sent={key: 3300.0})
    hotel, sfl = blocks[0].split("\n")[2:4]
    assert "≈3210€" in hotel and "было" not in hotel
    assert "≈1480€" in sfl and sfl.endswith("(было 3300€)") and dict(items)[key] == 1480


def test_stayforlong_asks_for_no_children_and_keeps_no_odd_answer(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import stayforlong
    monkeypatch.setattr(stayforlong, "PAUSE", 0)
    asked = []

    def handler(request):
        asked.append(request.url)
        if "childrenByRoom" not in str(request.url):
            return httpx.Response(200, json={"defaults": {}})  # what the gateway answers without it
        return httpx.Response(200, json={"40494": {"availability": [sfl_rate(1750)]}})

    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s.sqlite")), sfl_client(handler))
    assert sfl.best("40494", "tr/x_serik", "en", "2027-05-27", "2027-06-06", 1, ()).total == 1750
    assert "childrenByRoom=0" in str(asked[0]) and "childrenAges" not in str(asked[0])
    monkeypatch.setattr(stayforlong, "GATEWAY", "https://gw.example")
    odd = stayforlong.Stayforlong(Database(str(tmp_path / "o.sqlite")), sfl_client(lambda r: httpx.Response(200, json={"defaults": {}})))
    assert odd.offers("1", "2027-05-27", "2027-06-06", 1, ()) == []
    with odd.db.tx() as con:
        assert con.execute("SELECT COUNT(*) FROM sfl_cache").fetchone()[0] == 0


def test_holiday_has_its_own_family(env):
    from datetime import date

    from weekends.models import UserSettings
    old = UserSettings.model_validate({"budgets": {"family": {"enabled": False, "adults": 2, "children": [8]}},
                                       "blocks": {"vacation": {"date_options": [{"start": "2027-05-27", "end": "2027-06-06"}]}}})
    assert old.blocks.vacation.trips[0].family.adults == 2 and old.blocks.vacation.trips[0].family.children == [8]  # taken over once
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["budgets"]["family"] = {**s["budgets"]["family"], "enabled": False, "adults": 1, "children": []}
    s["blocks"]["vacation"] = {"enabled": True, "party": "family", "family": {"adults": 3, "children": [8, 1]},
                               "countries": [], "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"]}
    assert client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    engine = Engine(app.state.cfg, app.state.db, tg)
    asked = []

    class T:
        def resolve(self, url, alias="", geos=None):
            from weekends.engine.tracked import Match
            return Match(url=url, status="found", key="g1-d2", name="Lonicera", rating=4.4, reviews=10)

        def price(self, key, checkin, checkout, guests, nights):
            asked.append(guests)
            return (3000, "Booking.com", None)

    engine.tracked = T()
    blocks, _ = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 5), full=False, sent={})
    assert "3 взр. + 2 реб." in blocks[0] and asked == [5]  # its own family, family weekends off


def stay_query(**kw):
    from weekends.engine.hotels import StayQuery
    base = dict(city="Naples", country="IT", iata="NAP", lat=40.85, lon=14.27, checkin=date(2026, 12, 11), checkout=date(2026, 12, 13),
                adults=2, children=(8,), min_rating=8.0, min_reviews=100, breakfast="any", min_stars=0, lang="ru")
    return StayQuery(**{**base, **kw})


def test_xotelo_prices_hotels_without_a_price_hint(tmp_path):
    import httpx
    from conftest import REAL_XOTELO

    from weekends.db import Database
    from weekends.engine.hotels import Hotels
    rates = {"h1": [], "h2": [{"code": "Agoda", "rate": 100}], "h3": [{"code": "BookingCom", "rate": 80}], "h4": [{"code": "Agoda", "rate": 90}],
             "h5": [{"code": "Agoda", "rate": 10}]}
    asked = []

    def handler(request):
        if request.url.path.endswith("/list"):  # as Xotelo answers now: no price_ranges at all
            return httpx.Response(200, json={"result": {"list": [
                {"key": k, "name": f"Hotel {k}", "accommodation_type": "Hotel", "review_summary": {"rating": 4.5, "count": 900},
                 "price_ranges": None, "url": f"https://www.tripadvisor.com/Hotel_Review-g1-d1-Reviews-Hotel_{k}-Naples.html"} for k in rates]}})
        asked.append(request.url.params["hotel_key"])
        return httpx.Response(200, json={"result": {"rates": rates[request.url.params["hotel_key"]]}})

    hotels = Hotels(Database(str(tmp_path / "h.sqlite")))
    hotels.client = httpx.Client(transport=httpx.MockTransport(handler))
    stay = REAL_XOTELO(hotels, stay_query(), "g1")
    assert (stay.name, stay.price, stay.source, stay.seller) == ("Hotel h5", 20, "xotelo", "")
    assert sorted(asked) == ["h1", "h2", "h3", "h4", "h5"]  # asked together


def test_stay_always_gets_a_price(tmp_path, monkeypatch):
    from weekends.db import Database
    from weekends.engine import hotels as hm
    from weekends.engine.hotels import Hotels, Stay
    q = stay_query()

    class Around:
        def __init__(self, stay):
            self.stay = stay

        def around(self, q):
            return self.stay

    found = Stay(name="Sea View", price=420, rating=8.7, reviews=60, url="https://www.stayforlong.com/x", source="stayforlong")
    got = Hotels(Database(str(tmp_path / "a.sqlite")), Around(found)).cheapest(q)  # Xotelo has nothing: Stayforlong
    assert (got.name, got.price, got.source) == ("Sea View", 420, "stayforlong") and "google.com/travel/search?q=Sea+View+Naples" in got.compare
    monkeypatch.setattr(hm, "stay_baseline", lambda: {"cities": {"NAP": 100}, "countries": {"IT": 90}, "all": 80})
    guess = Hotels(Database(str(tmp_path / "b.sqlite")), Around(None)).cheapest(q)
    assert (guess.source, guess.price, guess.approx) == ("estimate", 270, True) and guess.url.startswith("https://www.booking.com/searchresults.html?")  # 100 a night, a third more for the child
    assert hm.estimate(stay_query(iata="XXX", adults=1, children=())) == 153  # the country's price, most of a double for one
    assert hm.estimate(stay_query(iata="XXX", country="ZZ")) == 216
    monkeypatch.setattr(hm, "stay_baseline", lambda: {})
    assert Hotels(Database(str(tmp_path / "c.sqlite")), Around(None)).cheapest(q).price is None


def test_stayforlong_around_a_city(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import stayforlong
    monkeypatch.setattr(stayforlong, "PAUSE", 0)
    asked = []

    def prop(name, total, rating, comments, room="Double room"):
        return {"name": name, "selling_rate": total, "currency": "EUR", "rating": rating, "comments": comments, "slug": name.lower().replace(" ", "-"),
                "rooms": [{"room_name": room}], "property_location": {"city": "Naples", "city_slug": "naples", "country_code": "it"}}

    def handler(request):
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"metadata": {}, "properties": [
            prop("Bunk House", 60, 9.5, 500, "Bed in 10-bed dorm"), prop("Few Reviews", 150, 9.0, 5), prop("Low Score", 160, 7.0, 400),
            prop("Old Town Kemer", 170, 9.0, 400), prop("Sea View", 420, 8.7, 60), prop("Grand", 500, 9.1, 900)]})

    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s.sqlite")), sfl_client(handler))
    from weekends.engine.places import Exclusions
    stay = sfl.around(stay_query(exclude=tuple(Exclusions(["kemer"]).patterns)))
    assert (stay.name, stay.price, stay.source, stay.reviews) == ("Sea View", 420, "stayforlong", 60)
    assert stay.url.startswith("https://www.stayforlong.com/sk-sk/hotel/it/sea-view_naples?adults=2&checkIn=2026-12-11")
    body = asked[0]
    assert body["rooms"] == [{"adults": 2, "children": [8]}] and body["rating"] == 8 and body["accommodations"] == ["HOTEL"]
    assert sfl.around(stay_query(exclude=tuple(Exclusions(["kemer"]).patterns))).price == 420 and len(asked) == 1  # cached


def test_estimated_stay_is_said_to_be_one():
    from weekends.engine.digest import item_text
    from weekends.engine.score import Candidate
    it = itin("2026-12-11T18:30", "2026-12-13T22:10", price=45, dest="NAP")
    c = Candidate(it=it, mode="solo", flight_price=45, entry="free", tags=[], workdays_lost=0, school_days_lost=0, out_slot="evening", ret_slot="evening",
                  hotel_price=170, hotel_url="https://www.booking.com/searchresults.html?ss=Naples",
                  hotel_source="estimate", hotel_approx=True)
    text = item_text("ru", c, "Неаполь")
    assert "жильё ≈170€ за 2 ночи" in text and "обычная цена" in text and "Итого ≈215€</b> с оценкой жилья" in text
    assert "не нашли" not in text


def test_owner_hears_when_a_source_goes_quiet(env):
    from conftest import OWNER
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.pool["BTS"]["k"] = itin("2026-12-11T18:30", "2026-12-13T22:10")
    engine.stays.update({"xotelo": 5, "estimate": 3})
    engine._watch([(OWNER, "ru", {})], "2026-11-10")
    assert not tg.sent  # most stays have a real price
    engine.stays.update({"xotelo": 1, "estimate": 9})
    engine._watch([(OWNER, "ru", {})], "2026-11-10")
    engine._watch([(OWNER, "ru", {})], "2026-11-10")
    assert len(tg.sent) == 1 and tg.sent[0][0] == OWNER and "только для 1 из 10" in tg.sent[0][1]  # once a day
    engine.pool.clear()
    engine.searched[("BTS", "IT")] = {}
    engine._watch([(OWNER, "ru", {})], "2026-11-11")
    assert "поиск рейсов" in tg.sent[1][1]


def test_long_messages_are_split_between_lines():
    from weekends.engine.digest import pieces
    line = '🏨 <a href="https://www.booking.com/hotel/tr/x.html?checkin=2027-05-27">Hotel</a> · ≈2000€'
    parts = pieces("\n".join([line] * 120))
    assert len(parts) > 1 and all(len(p) <= 3900 for p in parts)
    assert "\n".join(parts) == "\n".join([line] * 120)  # nothing lost, no tag cut through
    assert all(p.count("<a ") == p.count("</a>") for p in parts)
    assert pieces("short") == ["short"] and len(pieces("<b>" + "x" * 5000 + "</b>")[0]) == 3900


def test_stay_line_names_the_seller_and_the_children_caveat():
    from weekends.engine.digest import item_text
    from weekends.engine.score import Candidate
    it = itin("2026-12-11T18:30", "2026-12-13T22:10", price=45, dest="NAP")
    c = Candidate(it=it, mode="family", flight_price=45, entry="free", tags=[], workdays_lost=0, school_days_lost=0, out_slot="evening",
                  ret_slot="evening", hotel_price=322, hotel_name="Hotel Duo", hotel_rating=8.4, hotel_reviews=3200,
                  hotel_url="https://www.booking.com/x", hotel_source="xotelo", hotel_approx=True, hotel_seller="Vio.com")
    text = item_text("ru", c, "Неаполь", 2, 1)
    assert "322€ за 2 ночи, Vio.com · с детьми цена может отличаться" in text


def test_estimates_learn_from_prices_found(tmp_path, monkeypatch):
    from weekends.db import Database
    from weekends.engine import hotels as hm
    from weekends.engine.hotels import Hotels, Stay
    monkeypatch.setattr(hm, "stay_baseline", lambda: {"cities": {"NAP": 100}, "all": 80})
    q = stay_query(children=())

    class Around:
        stay = None

        def around(self, q):
            return self.stay

    hotels = Hotels(Database(str(tmp_path / "a.sqlite")), Around())
    assert hotels.cheapest(q).price == 200  # nothing seen yet: the baseline, 100 a night for two
    for total in (300, 320, 340):
        Around.stay = Stay(name="H", price=total, rating=9, reviews=50, url="u", source="stayforlong")
        hotels.cheapest(q)
    Around.stay = None
    guess = hotels.cheapest(q)
    assert (guess.source, guess.price) == ("estimate", 320)  # the middle of what was really found, 160 a night


def test_stayforlong_looks_further_when_the_first_hotels_do_not_fit(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import stayforlong
    monkeypatch.setattr(stayforlong, "PAUSE", 0)
    asked = []

    def prop(i, total, rating):
        return {"id": i, "name": f"Hotel {i}", "selling_rate": total, "currency": "EUR", "rating": rating, "comments": 200, "slug": f"hotel-{i}",
                "rooms": [{"room_name": "Double"}], "property_location": {"city": "Naples", "city_slug": "naples", "country_code": "it"}}

    def handler(request):
        body = json.loads(request.content)
        asked.append(body.get("excludedIDs"))
        first = [prop(i, 100 + i, 7.0) for i in range(1, 16)]
        return httpx.Response(200, json={"properties": first if not body.get("excludedIDs") else [prop(99, 400, 9.0)]})

    sfl = stayforlong.Stayforlong(Database(str(tmp_path / "s.sqlite")), sfl_client(handler))
    stay = sfl.around(stay_query())
    assert (stay.name, stay.price) == ("Hotel 99", 400) and asked == [None, list(range(1, 16))]


def test_hotel_known_only_to_stayforlong_gets_its_flights(env):
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "countries": [], "party": "solo",
                               "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}],
                               "hotels": ["https://www.booking.com/hotel/tr/new-place.html"]}
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    engine = Engine(app.state.cfg, app.state.db, tg)
    from weekends.engine.stayforlong import Offer
    from weekends.engine.tracked import Match

    class T:
        def resolve(self, url, alias="", geos=None):
            return Match(url=url, status="not_found")

    class S(OfferSfl):
        def position(self, url):
            return (36.86, 31.05)  # Belek: the nearest airport is Antalya

    engine.tracked = T()
    engine.sfl = S([Offer(total=1480, board="AI", policy="NOR", pay_now=0, until="2027-05-14", url="https://www.stayforlong.com/x")])
    night = itin("2027-05-27T00:25", "2027-06-06T23:10", price=259, dest="AYT", country="TR", ret_depart="2027-06-06T21:40")
    engine.kiwi = RouteKiwi([night])
    blocks, _ = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 11), full=True, sent={})
    assert "New Place" in blocks[0] and "≈1480€" in blocks[0] and "AYT" in blocks[0] and "Итого с перелётом ≈1739€" in blocks[0]
    assert engine.holiday == {"asked": 1, "priced": 1}


def test_owner_hears_when_holiday_hotels_lose_their_prices(env):
    from conftest import OWNER
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.pool["BTS"]["k"] = itin("2026-12-11T18:30", "2026-12-13T22:10")
    engine.holiday.update({"asked": 3, "priced": 1})
    engine._watch([(OWNER, "ru", {})], "2026-11-11")
    assert not tg.sent
    engine.holiday.update({"asked": 3, "priced": 0})
    engine._watch([(OWNER, "ru", {})], "2026-11-11")
    assert len(tg.sent) == 1 and "ни для одного из 3" in tg.sent[0][1]


def test_teenagers_are_hotel_children_not_extra_adults(env):
    from weekends.engine.run import grown
    assert grown(3, (8, 13)) == 2 and grown(1, ()) == 1
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "party": "family", "family": {"adults": 2, "children": [8, 13]},
                               "countries": [], "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"]}
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    engine = Engine(app.state.cfg, app.state.db, tg)
    asked = []

    class T:
        def resolve(self, url, alias="", geos=None):
            from weekends.engine.tracked import Match
            return Match(url=url, status="found", key="g1-d2", name="Lonicera", rating=4.4, reviews=10)

        def price(self, key, checkin, checkout, guests, nights):
            asked.append(guests)
            return (3000, "Booking.com", None)

    class S(OfferSfl):
        def best(self, sfl_id, path, lang, checkin, checkout, adults, ages, **kw):
            asked.append((adults, ages))
            return None

    engine.tracked, engine.sfl = T(), S([])
    blocks, _ = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 11), full=False, sent={})
    assert asked == [4, (2, (8, 13))]  # four guests, not five
    assert "2 взр. + 2 реб." in blocks[0] and "group_adults=2&amp;group_children=2" in blocks[0] and "age=8&amp;age=13" in blocks[0]


def test_a_flight_search_outage_does_not_close_a_country(env):
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)

    class Down:
        failed = 0

        def search(self, country="", **args):
            self.failed += 1
            return []

    engine.kiwi = Down()
    need = {"horizon": 30, "nmin": 2, "nmax": 3, "school": set()}
    engine._search_pair("BTS", "IT", need, date(2026, 11, 11))
    assert engine.store.route_cities("BTS", "IT") is None  # not remembered as "no flights there" for a week

    class Empty(Down):
        def search(self, country="", **args):
            return []

    engine.kiwi = Empty()
    engine._search_pair("BTS", "IT", need, date(2026, 11, 11))
    assert engine.store.route_cities("BTS", "IT") == 0


def test_a_wider_need_searches_again_the_same_day(env):
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    seen = []
    engine._search_pair = lambda origin, country, n, today: seen.append(n["horizon"])
    engine.pool_day = date(2026, 11, 11)
    user = settings(geography__groups=[], geography__include=["IT"])
    engine.ensure_searches([(1, "ru", user)], date(2026, 11, 11))
    engine.ensure_searches([(1, "ru", user)], date(2026, 11, 11))
    wider = settings(geography__groups=[], geography__include=["IT"], trip__horizon_days=120)
    engine.ensure_searches([(1, "ru", user), (2, "ru", wider)], date(2026, 11, 11))
    assert len(seen) == 2 * len(user["profile"]["origins"]) and seen[-1] == 120


def test_digest_nobody_received_is_tried_again(env):
    from weekends.engine import run
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.ensure_searches = lambda users, today: None
    engine.build = lambda *a: ([("text", None)], [("solo:k", 40.0)])
    sent = tg.send
    tg.send = lambda chat_id, text, buttons=None: None  # Telegram is down
    now = datetime(2026, 11, 11, 20, 0, tzinfo=run.TZ)
    engine.tick(now)
    assert not engine.store.digest_sent(42, "2026-11-11") and not engine.store.last_sent(42)
    tg.send = sent
    engine.tick(now)
    assert engine.store.digest_sent(42, "2026-11-11") and "solo:k" in engine.store.last_sent(42)


def test_family_fare_is_compared_with_the_usual_fare_for_one():
    from weekends.engine.digest import item_text
    from weekends.engine.score import Candidate
    it = itin("2026-12-11T18:30", "2026-12-13T22:10", price=40, dest="NAP")
    c = Candidate(it=it, mode="family", flight_price=120, entry="free", tags=[], workdays_lost=0, school_days_lost=0, out_slot="evening",
                  ret_slot="evening", hotel_price=300, hotel_name="H", hotel_rating=8.4, hotel_reviews=300, hotel_url="https://x", usual=80)
    assert "дешевле обычного на 50%" in item_text("ru", c, "Неаполь", 2, 1) or "50%" in item_text("ru", c, "Неаполь", 2, 1)


def test_the_lower_of_two_sources_wins_and_every_seller_is_one_link_away(tmp_path, monkeypatch):
    from weekends.db import Database
    from weekends.engine.hotels import Hotels, Stay, compare_link
    # the very parameter Google Hotels made for 27.05-06.06.2027, two adults and a child of 8
    link = compare_link("Selectum Family Resort", "Belek", date(2027, 5, 27), date(2027, 6, 6), 2, (8,), "ru")
    assert "ts=CAESEAoCCAMKAggDCgQIAhAIEAEaIAoCGgASGhIUCgcI6w8QBRgbEgcI6w8QBhgGGAoyAggBKgkKBToDRVVSGgA" in link and "q=Selectum+Family+Resort+Belek" in link

    class Around:
        def __init__(self, price):
            self.price = price

        def around(self, q):
            return Stay(name="Sea View", price=self.price, rating=8.7, reviews=60, url="https://www.stayforlong.com/x", source="stayforlong", seller="Stayforlong")

    xotelo = Stay(name="Hotel Kennedy", price=190, rating=8.8, reviews=214, url="https://www.booking.com/x", source="xotelo", seller="Agoda.com")
    monkeypatch.setattr(Hotels, "_xotelo", lambda self, q, location: xotelo)
    assert Hotels(Database(str(tmp_path / "a.sqlite")), Around(150)).cheapest(stay_query()).name == "Sea View"
    kept = Hotels(Database(str(tmp_path / "b.sqlite")), Around(250)).cheapest(stay_query())
    assert (kept.name, kept.seller) == ("Hotel Kennedy", "Agoda.com") and "q=Hotel+Kennedy+Naples" in kept.compare


def holiday_user(env, **vacation):
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "party": "solo", "countries": [],
                               "date_options": [{"start": "2027-05-27", "end": "2027-06-06"}],
                               "hotels": ["https://www.booking.com/hotel/tr/lonicera-resort-spa.html"], **vacation}
    r = client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    engine = Engine(app.state.cfg, app.state.db, tg)
    return engine, engine.users()[0][2]


class OnePrice:
    def __init__(self, price):
        self.price_now = price

    def resolve(self, url, alias="", geos=None):
        from weekends.engine.tracked import Match
        return Match(url=url, status="found", key="g1-d2", name="Lonicera", rating=4.4, reviews=10, lat=36.6, lon=31.8)

    def price(self, key, checkin, checkout, guests, nights):
        return (self.price_now(checkin) if callable(self.price_now) else self.price_now, "Booking.com", None)


def test_price_alert_keeps_quiet_until_the_price_is_reached(env):
    url = "https://www.booking.com/hotel/tr/lonicera-resort-spa.html"
    engine, s = holiday_user(env, price_alerts={url: 2000})
    engine.tracked = OnePrice(2500)
    day = date(2026, 11, 11)
    assert engine.vacation(s, "ru", day, full=False, sent={})[0] == []  # over the wanted price: nothing, though never sent
    full, items = engine.vacation(s, "ru", day, full=True, sent={})
    assert "≈2500€" in full[0] and "порога" not in full[0]  # the full summary shows it anyway
    engine.tracked = OnePrice(1900)
    blocks, items = engine.vacation(s, "ru", day, full=False, sent={items[0][0]: 2500.0})
    assert "≈1900€" in blocks[0] and "🎯 не дороже вашего порога 2000€" in blocks[0] and "(было 2500€)" in blocks[0]
    assert engine.vacation(s, "ru", day, full=False, sent=dict(items))[0] == []  # said once, the same price again is not news
    engine.tracked = OnePrice(1700)
    assert "≈1700€" in engine.vacation(s, "ru", day, full=False, sent=dict(items))[0][0]  # a further drop is
    engine.tracked = OnePrice(1950)
    assert engine.vacation(s, "ru", day, full=False, sent={items[0][0]: 1700.0})[0] == []  # dearer again, though under the price: no news


def test_suggested_hotel_can_be_tracked_with_a_button(env, monkeypatch):
    from weekends.engine import run
    client, tg, app = env
    url = "https://www.booking.com/hotel/tr/aqua-resort.html"
    facts = [{"url": url, "name": "Aqua Resort - All Inclusive", "cc": "tr", "city": "Belek", "lat": 36.85, "lon": 31.05,
              "stars": 5, "score": 8.8, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d1"}]
    monkeypatch.setattr(run, "hotel_facts", lambda: facts)
    engine, s = holiday_user(env, countries=["TR"], hotels=[],
                             suggest={"enabled": True, "max_hotel_eur": 3000, "min_stars": 5, "all_inclusive": True, "aquapark": True, "min_rating": 8.5})
    engine.tracked = OnePrice(2500)
    engine.kiwi = RouteKiwi([])
    blocks, _ = engine.vacation(s, "ru", date(2026, 11, 11), full=True, sent={}, chat_id=42)
    block = next(b for b in blocks if "Aqua Resort" in b)
    assert "все продавцы</a>" in block and [[b["text"] for b in row] for row in block.buttons] == [["➕ Aqua Resort"]]
    data = block.buttons[0][0]["callback_data"]
    query = {"id": "q1", "from": {"id": 42, "is_bot": False, "language_code": "ru"}, "data": data,
             "message": {"message_id": 7, "chat": {"id": 42, "type": "private"}, "reply_markup": {"inline_keyboard": block.buttons}}}
    app.state.bot.handle({"callback_query": query})
    assert engine.users()[0][2]["blocks"]["vacation"]["trips"][0]["hotels"] == [url]
    assert tg.calls[-1][0] == "editMessageReplyMarkup" and tg.calls[-1][1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "✓ Aqua Resort"
    assert "Добавлен" in tg.calls[-2][1]["text"]
    app.state.bot.handle({"callback_query": query})
    assert "уже отслеживается" in tg.calls[-2][1]["text"] and engine.users()[0][2]["blocks"]["vacation"]["trips"][0]["hotels"] == [url]
    # tracked without a TripAdvisor match of its own: known by its facts, so it is priced at once
    engine.tracked.resolve = lambda u, alias="", geos=None: run.Match(url=u, status="not_found")
    blocks, _ = engine.vacation(engine.users()[0][2], "ru", date(2026, 11, 11), full=True, sent={})
    assert "Aqua Resort" in blocks[0] and "≈2500€" in blocks[0]
    other = {**query, "from": {"id": 43, "is_bot": False}, "message": {**query["message"], "chat": {"id": 43, "type": "private"}}}
    app.state.bot.handle({"callback_query": other})  # someone else's button does nothing
    assert "could not be added" in tg.calls[-1][1]["text"]


def test_flexible_dates_pick_the_cheapest_stay_in_the_period(env):
    engine, s = holiday_user(env, flexible=True, flex_nights=7, date_options=[{"start": "2027-06-01", "end": "2027-06-30"}])
    early = itin("2027-06-03T00:25", "2027-06-10T23:10", price=300, dest="AYT", country="TR", ret_depart="2027-06-10T21:40")
    late = itin("2027-06-20T00:25", "2027-06-27T23:10", price=320, dest="AYT", country="TR", ret_depart="2027-06-27T21:40")
    wrong = itin("2027-06-05T00:25", "2027-06-09T23:10", price=100, dest="AYT", country="TR", ret_depart="2027-06-09T21:40")  # four nights

    class Period:
        def search(self, country="", **args):
            if args.get("departureDateTo"):
                return [early, late, wrong]
            day = args["departureDate"]
            return [f for f in (early, late) if f.depart.strftime("%d/%m/%Y") == day]

    engine.kiwi = Period()
    engine.tracked = OnePrice(lambda checkin: 2000 if checkin == "2027-06-03" else 1500)  # the later week is much cheaper to stay
    blocks, items = engine.vacation(s, "ru", date(2026, 11, 11), full=True, sent={}, chat_id=42)
    assert "20.06 (вс) - 27.06 (вс)" in blocks[0] and "Гибкие даты: самые выгодные 7 ночей в периоде 1.06 (вт) - 30.06 (ср)" in blocks[0]
    assert "≈1500€" in blocks[0] and "Итого с перелётом ≈1820€" in blocks[0]
    engine.tracked = OnePrice(lambda checkin: 100 if checkin == "2027-06-03" else 1400)
    blocks, _ = engine.vacation(s, "ru", date(2026, 11, 12), full=False, sent=dict(items), chat_id=42)
    assert "20.06 (вс) - 27.06 (вс)" in blocks[0] and "≈1400€" in blocks[0]  # between summaries the chosen dates stay
    s["blocks"]["vacation"]["trips"][0]["flexible"] = False
    assert "1.06 (вт) - 30.06 (ср)" in engine.vacation(s, "ru", date(2026, 11, 11), full=True, sent={})[0][0]  # exact dates as before


def trips_user(env, trips, **profile):
    client, tg, app = env
    token = login(client, app, tg, 42)
    s = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["settings"]
    s["blocks"]["vacation"] = {"enabled": True, "freq": "weekly", "trips": trips}
    s["profile"].update(profile)
    r = client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    engine = Engine(app.state.cfg, app.state.db, tg)
    return engine, engine.users()[0][2]


HOME = {"name": "Trnava, Slovensko", "lat": 48.377, "lon": 17.586, "country": "SK"}


def test_each_trip_keeps_its_own_settings(env, monkeypatch):
    from weekends.engine import run
    url_a, url_b = "https://www.booking.com/hotel/tr/a-resort.html", "https://www.booking.com/hotel/gr/b-resort.html"
    facts = [{"url": "https://www.booking.com/hotel/tr/kemer-palace.html", "name": "Kemer Palace", "cc": "tr", "city": "Kemer", "lat": 36.6,
              "lon": 30.55, "stars": 5, "score": 9.0, "reviews": 900, "ai": True, "aqua": True, "ta": "g1-d9"}]
    monkeypatch.setattr(run, "hotel_facts", lambda: facts)
    engine, s = trips_user(env, [
        {"name": "Турция", "start": "2027-05-27", "end": "2027-06-06", "party": "family", "family": {"adults": 2, "children": [8]},
         "hotels": [url_a], "countries": ["TR"], "suggest": {"enabled": True, "max_hotel_eur": 5000, "min_stars": 5, "all_inclusive": True,
                                                              "aquapark": False, "min_rating": 8.5}},
        {"name": "Новый год", "start": "2027-01-03", "end": "2027-01-06", "party": "solo", "hotels": [url_b], "countries": ["TR"],
         "exclude_places": ["kemer"], "suggest": {"enabled": False}}])
    engine.tracked = OnePrice(1500)
    engine.kiwi = RouteKiwi([])
    blocks, _ = engine.vacation(s, "ru", date(2026, 11, 15), full=True, sent={}, chat_id=42)
    text = "\n\n".join(blocks)
    assert "Отпуск «Турция»: 27.05 (чт) - 6.06 (вс), семья на 2 взр. + 1 реб." in text and "Отпуск «Новый год»: 3.01 (вс) - 6.01 (ср), один" in text
    assert text.count("Подобрали по вашим условиям") == 1  # suggestions only where they are on
    assert "Kemer Palace" in text  # suggested for the first trip; the second one excludes Kemer and has no suggestions anyway


def test_places_of_a_kind_marked_not_interesting_are_left_out(env):
    from weekends.engine.run import place_tags, wanted_place
    sea_only = {"sea": 3, "mountains": 0, "sights": 0}
    assert wanted_place(("sea", "sights"), sea_only) and not wanted_place(("sights",), sea_only) and not wanted_place(("mountains", "sights"), sea_only)
    assert place_tags("ZZZ") == ("sights",)  # a city with no tags is a city to see
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    fri = date.today() + timedelta(days=(4 - date.today().weekday()) % 7 + 7)
    sea = itin(f"{fri}T18:30", f"{fri + timedelta(days=2)}T22:10", price=45, dest="NAP")
    city = itin(f"{fri}T18:30", f"{fri + timedelta(days=2)}T22:10", price=30, dest="MXP")
    engine.pool["BTS"] = {sea.key: sea, city.key: city}
    s = settings(geography__groups=[], geography__include=["IT"], priorities=sea_only)
    engine.hotels.cheapest = lambda q: __import__("weekends.engine.hotels", fromlist=["Stay"]).Stay(
        name="H", price=100, rating=8.5, reviews=200, url="u", source="xotelo")
    picked = [c.it.dest for c in engine.pick(42, s, "ru", "solo", date.today())]
    assert picked == ["NAP"]
    s["priorities"]["sights"] = 1
    assert sorted(c.it.dest for c in engine.pick(42, s, "ru", "solo", date.today())) == ["MXP", "NAP"]


class FakeRoad:
    def __init__(self, km=862.0, hours=9.4, cost=95.9):
        self.km, self.hours, self.one_way = km, hours, cost

    def route(self, a, b):
        return {"km": self.km, "hours": self.hours, "countries": [["SK", 61], ["AT", 274], ["SI", 61], ["HR", 466]]}

    def cost(self, car, route, home_country):
        return self.one_way

    def around(self, home, places):
        return {c: (300.0, 3.2) if c == "VIE" else (900.0, 9.0) for c in places}


def test_holiday_by_car_counts_the_fuel_there_and_back(env):
    from weekends.engine.tracked import Match
    engine, s = trips_user(env, [{"start": "2027-07-04", "end": "2027-07-14", "party": "solo", "transport": "car",
                                  "hotels": ["https://www.booking.com/hotel/hr/sea-view.html"]}], home=HOME, car={"fuel": "diesel", "per_100": 6.0})

    class T(OnePrice):
        def resolve(self, url, alias="", geos=None):
            return Match(url=url, status="found", key="g1-d2", name="Sea View", rating=4.5, reviews=900, lat=43.51, lon=16.44)

    engine.tracked = T(1200)
    engine.road = FakeRoad()
    text = engine.vacation(s, "ru", date(2026, 11, 15), full=True, sent={})[0][0]
    assert "🚗" in text and "862 км, ≈9 ч 24 мин в одну сторону</a> · дизель туда и обратно ≈192€" in text
    assert "Итого с дорогой ≈1392€" in text and "прибавить 15%" in text and "google.com/maps/dir" in text
    assert "Другие прямые рейсы" not in text
    s["profile"]["home"] = None
    assert "укажите в настройках адрес" in engine.vacation(s, "ru", date(2026, 11, 15), full=True, sent={})[0][0]


def test_holiday_by_train_counts_the_fares_for_the_party(env):
    from weekends.engine.rail import Journey
    from weekends.engine.tracked import Match
    engine, s = trips_user(env, [{"start": "2027-07-04", "end": "2027-07-14", "party": "family", "family": {"adults": 2, "children": [8]},
                                  "transport": "train", "hotels": ["https://www.booking.com/hotel/it/lido.html"]}], home=HOME)

    class T(OnePrice):
        def resolve(self, url, alias="", geos=None):
            return Match(url=url, status="found", key="g1-d2", name="Lido", rating=4.5, reviews=900, lat=45.43, lon=12.33)

    asked = []

    class R:
        def station(self, name, near):
            return {"number": hash(name) % 1000, "name": name, "latitude": int(near[0] * 1e6), "longitude": int(near[1] * 1e6)}

        def journey(self, a, b, after, adults, ages):
            asked.append((after.date().isoformat(), adults, ages))
            return Journey(depart=after.replace(hour=18, minute=50), arrive=after.replace(hour=23), changes=1, trains="REX, NJ", price=71.5, approx=False)

    engine.tracked, engine.rail = T(2000), R()
    text = engine.vacation(s, "ru", date(2026, 11, 15), full=True, sent={})[0][0]
    assert "🚆" in text and "REX, NJ" in text and "143€ на всех" in text and "Итого с дорогой ≈2143€" in text
    assert asked == [("2027-07-04", 2, (8,)), ("2027-07-14", 2, (8,))]
    R.journey = lambda self, a, b, after, adults, ages: None  # no timetable published for these dates yet
    text = engine.vacation(s, "ru", date(2026, 11, 15), full=True, sent={})[0][0]
    assert "расписания на эти даты ещё нет, оценка по расстоянию" in text and "Итого с дорогой" in text


def test_weekends_by_car_and_by_train_from_home(env):
    from weekends.engine.rail import Journey
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.road = FakeRoad(cost=24.5)
    today = date(2026, 11, 15)
    s = settings(geography__groups=[], geography__include=["AT", "IT"], profile__home=HOME, trip__horizon_days=30,
                 blocks__weekends={"enabled": True, "freq": "daily", "transport": "car", "max_drive_hours": 5})
    pool = engine._ground_pool(s, today)
    assert pool and {it.dest for it in pool} == {"VIE"}  # Italy is beyond five hours
    first = min(pool, key=lambda it: it.depart)
    assert (first.mode, first.price, first.depart.weekday(), first.depart.hour, first.ret_depart.weekday()) == ("car", 49.0, 4, 17, 6)

    class R:
        def station(self, name, near):
            return {"number": hash(name) % 1000, "name": name, "latitude": int(near[0] * 1e6), "longitude": int(near[1] * 1e6)}

        def journey(self, a, b, after, adults, ages):
            return Journey(depart=after.replace(minute=50), arrive=after.replace(hour=after.hour + 1, minute=50), changes=0, trains="REX",
                           price=5.9 * (adults + len([x for x in ages if x >= 15])), approx=False)

    engine.rail = R()
    s["blocks"]["weekends"]["transport"] = "train"
    pool = engine._ground_pool(s, today)
    vie = [it for it in pool if it.dest == "VIE"]
    assert len(vie) == 3 and vie[0].mode == "train" and vie[0].price == 11.8 and vie[0].depart.hour == 15

    from weekends.engine.digest import item_text
    from weekends.engine.score import Candidate
    c = Candidate(it=vie[0], mode="solo", flight_price=11.8, entry="free", tags=("sights",), workdays_lost=0, school_days_lost=0,
                  out_slot="evening", ret_slot="evening", hotel_price=200, hotel_name="H", hotel_rating=8.5, hotel_reviews=300, hotel_url="u")
    assert "🚆" in item_text("ru", c, "Вена") and "12€" in item_text("ru", c, "Вена")
    s["blocks"]["weekends"]["transport"] = "car"
    drive = min(engine._ground_pool(s, today), key=lambda it: it.depart)
    car = Candidate(it=drive, mode="solo", flight_price=drive.price, entry="free", tags=("sights",), workdays_lost=0, school_days_lost=0,
                    out_slot="evening", ret_slot="evening", hotel_price=200, hotel_name="H", hotel_rating=8.5, hotel_reviews=300, hotel_url="u")
    text = item_text("ru", car, "Вена")
    assert "🚗" in text and "300 км, ≈3 ч 12 мин в одну сторону" in text and "бензин туда и обратно ≈49€" in text and "15%" in text


def test_route_is_priced_by_the_countries_it_runs_through(tmp_path):
    from weekends.db import Database
    from weekends.engine import road
    assert road.country_at(48.15, 17.11) == "SK" and road.country_at(48.21, 16.37) == "AT" and road.country_at(45.81, 15.98) == "HR"
    line = [(48.2, 17.6 - i * 0.05) for i in range(20)]  # from near Trnava westwards into Austria
    parts = road.by_country(line)
    assert [c for c, _ in parts][:2] == ["SK", "AT"]
    r = road.Road(Database(str(tmp_path / "r.sqlite")))
    r.prices = lambda: {"petrol": {"SK": 1.7, "AT": 1.6}, "diesel": {}, "electric": {"SK": 0.2}, "fuel_date": "2026-11-09"}
    route = {"km": 100.0, "hours": 1.2, "countries": [["SK", 40.0], ["AT", 50.0], ["CH", 10.0]]}  # Switzerland: no price, the tank from Austria
    assert r.cost({"fuel": "petrol", "per_100": 10, "price": None}, route, "SK") == round(4 * 1.7 + 5 * 1.6 + 1 * 1.6, 2)
    assert r.cost({"fuel": "petrol", "per_100": 10, "price": 2.0}, route, "SK") == 20.0  # the user's own price wins
    assert r.cost({"fuel": "electric", "per_100": 20, "price": None}, route, "SK") == round(20 * 0.2, 2)


def test_train_fares_come_from_the_shop_or_an_estimate(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import rail
    monkeypatch.setattr(rail, "PAUSE", 0)
    sent = []

    def handler(request):
        path = request.url.path
        if path.endswith("/init"):
            return httpx.Response(200, json={"accessToken": "t", "sessionId": "s", "supportId": "x", "sessionTimeout": 2400})
        if path.endswith("/stations"):
            return httpx.Response(200, json=[{"number": 1, "name": "Far", "latitude": 40000000, "longitude": 10000000},
                                             {"number": 5600207, "name": "Bratislava hl.st.", "latitude": 48158908, "longitude": 17106463}])
        if path.endswith("/travelActions"):
            return httpx.Response(200, json={"travelActions": [{"id": "ta", "entrypoint": {"id": "timetable"}}]})
        if path.endswith("/timetable"):
            sent.append(json.loads(request.content)["passengers"])
            return httpx.Response(200, json={"connections": [
                {"id": "c1", "from": {"departure": "2026-12-11T15:02:00.000"}, "to": {"arrival": "2026-12-11T16:30:00.000"}, "switches": 0,
                 "sections": [{"category": {"displayName": "Bus"}}]},
                {"id": "c2", "from": {"departure": "2026-12-11T15:50:00.000"}, "to": {"arrival": "2026-12-11T16:58:00.000"}, "switches": 0,
                 "sections": [{"category": {"displayName": "REX"}}]}]})
        return httpx.Response(200, json={"offers": [{"connectionId": "c1", "price": 18.3}, {"connectionId": "c2", "price": 11.8}]})

    r = rail.Rail(Database(str(tmp_path / "t.sqlite")), httpx.Client(transport=httpx.MockTransport(handler)))
    a = r.station("Bratislava", (48.15, 17.11))
    assert a["number"] == 5600207  # the far namesake is no station of the place
    j = r.journey(a, a | {"number": 2}, datetime(2026, 12, 11, 15), 2, (8,))
    assert (j.trains, j.price, j.approx) == ("REX", 11.8, False)  # the train, not the bus
    assert [p["type"] for p in sent[0]] == ["ADULT", "ADULT", "CHILD"] and sent[0][2]["birthDate"].startswith("2017")
    assert rail.estimate((48.15, 17.11), (48.21, 16.37), 2, (8, 15)) == round(rail.km_between((48.15, 17.11), (48.21, 16.37)) * 1.25 * 0.065 * 3, 2)


TA_URL = "https://www.tripadvisor.com/Hotel_Review-g298663-d3700591-Reviews-Vogue_Hotel_Supreme-Torba_Bodrum_District_Mugla_Province_Turkish_Aegean_Coast.html"


def test_tripadvisor_links_are_taken_as_they_are():
    from weekends.models import _booking_url
    assert _booking_url(TA_URL) == TA_URL
    assert _booking_url(TA_URL.replace("www.tripadvisor.com", "www.tripadvisor.co.uk") + "?m=19905#REVIEWS") == TA_URL
    assert _booking_url(TA_URL.replace("www.tripadvisor.com", "www.tripadvisor.de")) == TA_URL
    for bad in ("https://www.tripadvisor.com/Restaurant_Review-g298663-d1-Reviews-X-Y.html", "https://evil.tripadvisor.com.example/Hotel_Review-g1-d2-Reviews-X-Y.html",
                "http://www.tripadvisor.com/Hotel_Review-g1-d2-Reviews-X-Y.html"):
        try:
            _booking_url(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_tripadvisor_link_needs_no_matching(tmp_path):
    from weekends.db import Database
    from weekends.engine.tracked import Tracked, hotel_country, hotel_name, ta_key
    assert ta_key(TA_URL) == "g298663-d3700591" and hotel_name(TA_URL) == "Vogue Hotel Supreme"
    tracked = Tracked(Database(str(tmp_path / "t.sqlite")))
    asked = []

    def hotels(geo, budget):
        asked.append(geo)
        return iter([{"key": "g298663-d1", "name": "Vogue Hotel Supreme Istanbul", "geo": {"latitude": 41.0, "longitude": 28.97}},
                     {"key": "g298663-d3700591", "name": "Vogue Hotel Supreme Bodrum", "review_summary": {"rating": 4.5, "count": 2100},
                      "geo": {"latitude": 37.0857, "longitude": 27.4535}}])

    tracked._hotels = hotels
    m = tracked.resolve(TA_URL)
    assert (m.status, m.key, m.name, m.reviews) == ("found", "g298663-d3700591", "Vogue Hotel Supreme Bodrum", 2100)
    assert asked == ["g298663"] and hotel_country(m) == "tr" and m.ta_url == TA_URL


def test_booking_hotel_is_matched_only_near_its_place(tmp_path):
    from weekends.db import Database
    from weekends.engine.tracked import Tracked
    url = "https://www.booking.com/hotel/it/atlantic-lignano-sabbiadoro.html"
    spot = {"lat": 45.6798, "lon": 13.1296, "name": "Hotel Atlantic", "place": "Lignano Sabbiadoro"}
    tracked = Tracked(Database(str(tmp_path / "t.sqlite")), locate=lambda u, alias, country: spot)
    bologna = {"key": "g187801-d1", "name": "Hotel Atlantic Bologna", "geo": {"latitude": 44.501, "longitude": 11.343}, "url": "https://www.tripadvisor.com/b"}
    lignano = {"key": "g194773-d2", "name": "Hotel Atlantic", "geo": {"latitude": 45.6801, "longitude": 13.1290},
               "review_summary": {"rating": 4.3, "count": 410}, "url": "https://www.tripadvisor.com/Hotel_Review-g194773-d2-Reviews-Hotel_Atlantic-L.html"}
    tracked.near_geos = lambda country, here: ["g194773"]
    tracked._hotels = lambda geo, budget: iter([bologna] + ([lignano] if geo == "g194773" else []))
    m = tracked.resolve(url)
    assert (m.status, m.key, m.place) == ("found", "g194773-d2", "Lignano Sabbiadoro") and m.ta_url.startswith("https://www.tripadvisor.com/Hotel_Review")
    # TripAdvisor knows only the namesake far away: the place is kept, the namesake is not taken
    other = Tracked(Database(str(tmp_path / "u.sqlite")), locate=lambda u, alias, country: spot)
    other.near_geos = lambda country, here: []
    other._hotels = lambda geo, budget: iter([bologna])
    m = other.resolve(url)
    assert (m.status, m.key, m.lat, m.place) == ("located", "", 45.6798, "Lignano Sabbiadoro")


def test_hotel_place_comes_from_stayforlong_with_its_town(tmp_path):
    from weekends.db import Database
    from weekends.engine.locate import Locator

    class S:
        def suggest(self, keyword):
            return [{"Type": "hotel", "Country": "it", "Text": "Hotel Atlantic", "Description": "Lignano Sabbiadoro, Lignano Sabbiadoro, Friuli",
                     "Coordinate": {"lat": 45.679817, "lon": 13.129571}},
                    {"Type": "hotel", "Country": "it", "Text": "Hotel Atlantic", "Description": "Bologna, Bologna, Emilia-Romagna",
                     "Coordinate": {"lat": 44.5, "lon": 11.34}}]

    place = Locator(Database(str(tmp_path / "l.sqlite")), S())("https://www.booking.com/hotel/it/atlantic-hotel-lignano.html", "", "it")
    assert (place["lat"], place["place"], place["source"]) == (45.679817, "Lignano Sabbiadoro", "stayforlong")


def test_town_in_the_address_beats_a_namesake_of_the_typed_name(tmp_path):
    from weekends.db import Database
    from weekends.engine.locate import Locator

    class S:
        def suggest(self, keyword):
            return [{"ID": 1, "Type": "hotel", "Country": "it", "Text": "Hotel Croce di Malta", "Description": "Jesolo, Jesolo, Veneto",
                     "Coordinate": {"lat": 45.516, "lon": 12.68}},
                    {"ID": 2, "Type": "hotel", "Country": "it", "Text": "Hotel Croce Di Malta", "Description": "Lignano Pineta, Lignano Pineta, Lignano Sabbiadoro",
                     "Coordinate": {"lat": 45.665, "lon": 13.105}}]

    place = Locator(Database(str(tmp_path / "l.sqlite")), S())("https://www.booking.com/hotel/it/croce-di-malta-lignano-sabbiadoro.html",
                                                               "Hotel Croce di Malta", "it")
    assert place["place"] == "Lignano Pineta"


def test_a_tripadvisor_link_teaches_the_town(tmp_path):
    from weekends.db import Database
    from weekends.engine.tracked import Tracked
    tracked = Tracked(Database(str(tmp_path / "t.sqlite")), locate=lambda u, alias, country: {"lat": 45.665, "lon": 13.105, "name": "Hotel Croce Di Malta",
                                                                                             "place": "Lignano Pineta"})
    lignano = [{"key": "g194796-d529368", "name": "Hotel Atlantic", "geo": {"latitude": 45.6799, "longitude": 13.1295}},
               {"key": "g194796-d1450416", "name": "Croce di Malta", "geo": {"latitude": 45.6652, "longitude": 13.1053}}]
    tracked._hotels = lambda geo, budget: iter(lignano if geo == "g194796" else [])
    tracked._near["it"] = []  # the country list knows nothing around Lignano
    assert tracked.resolve("https://www.booking.com/hotel/it/croce-di-malta-lignano-sabbiadoro.html").status == "located"
    tracked.resolve("https://www.tripadvisor.com/Hotel_Review-g194796-d529368-Reviews-Hotel_Atlantic-Lignano_Sabbiadoro_Province_of_Udine.html")
    with tracked.db.tx() as con:
        con.execute("DELETE FROM hotel_map WHERE url LIKE '%booking%'")
    m = tracked.resolve("https://www.booking.com/hotel/it/croce-di-malta-lignano-sabbiadoro.html")
    assert (m.status, m.key) == ("found", "g194796-d1450416")  # the town learned from the link of its neighbour


def test_kiwi_refusal_is_not_asked_again_and_keeps_the_last_answer(tmp_path, monkeypatch):
    import httpx

    from weekends.db import Database
    from weekends.engine import kiwi as k
    kiwi = k.Kiwi(Database(str(tmp_path / "k.sqlite")))
    answer = {"itineraries": []}
    monkeypatch.setattr(k.Kiwi, "_post", lambda self, args: answer)
    kiwi.search("IT", flyFrom="BTS", flyTo="IT", departureDate="11/12/2026")
    with kiwi.db.tx() as con:
        con.execute("UPDATE kiwi_cache SET fetched_at = fetched_at - 30 * 3600")  # a day old: no longer fresh
    tries = []

    def refuse(self, args):
        tries.append(1)
        request = httpx.Request("POST", k.ENDPOINT)
        raise httpx.HTTPStatusError("refused", request=request, response=httpx.Response(403, request=request))

    monkeypatch.setattr(k.Kiwi, "_post", refuse)
    monkeypatch.setattr(k.time, "sleep", lambda s: None)
    assert kiwi.search("IT", flyFrom="BTS", flyTo="IT", departureDate="11/12/2026") == [] and kiwi.failed == 1  # the old answer, empty here
    assert kiwi.search("IT", flyFrom="BTS", flyTo="FR", departureDate="11/12/2026") == [] and len(tries) == 1  # refused once, then not asked
    with kiwi.db.tx() as con:
        assert con.execute("SELECT MAX(fetched_at) FROM kiwi_cache").fetchone()[0] < time.time() - 29 * 3600  # the old answer kept its age


def test_ryanair_stands_in_when_kiwi_gives_no_answer(env, monkeypatch):
    from weekends.engine import ryanair as ry
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    asked = []
    fri = itin("2026-12-11T18:50", "2026-12-14T19:35", price=43.58, dest="MXP", country="IT", ret_depart="2026-12-14T17:45")
    fri = Itinerary(**{**fri.__dict__, "airline": "Ryanair", "url": "https://www.ryanair.com/gb/en/trip/flights/select?x=1"})
    morning = Itinerary(**{**fri.__dict__, "dest": "TIA", "country": "AL", "depart": datetime(2026, 12, 12, 7, 0)})

    def trips(self, origin, out_from, out_to, back_from, back_to, nights=None, dest=None):
        asked.append((out_from, out_to, dest))
        return [fri, morning]

    monkeypatch.setattr(ry.Ryanair, "round_trips", trips)
    found = engine._search("IT", flyFrom="BTS", flyTo="IT", departureDate="02/12/2026", departureDateTo="30/12/2026", nights_in_dst_from=1,
                           nights_in_dst_to=4, fly_days="4,5,6", ret_fly_days="0,1", adults=2, children=1, infants=1)
    assert [it.dest for it in found] == ["MXP"]  # Italy only, and the Friday flight
    assert found[0].price == round(43.58 * 3 + 50, 2)  # a seat for each of three, the infant's fee both ways
    assert len(asked) == 5 and asked[0][:2] == (date(2026, 12, 2), date(2026, 12, 8))  # four weeks asked week by week
    from weekends.engine.ryanair import _parse
    sample = {"outbound": {"departureAirport": {"iataCode": "BTS"}, "arrivalAirport": {"iataCode": "TIA", "city": {"name": "Tirana", "countryCode": "al"}},
                           "departureDate": "2026-12-12T17:25:00", "arrivalDate": "2026-12-12T19:05:00", "flightNumber": "FR3637"},
              "inbound": {"departureDate": "2026-12-14T09:45:00", "arrivalDate": "2026-12-14T11:25:00", "flightNumber": "FR3638"},
              "summary": {"price": {"value": 29.98}}}
    it = _parse(sample)
    assert (it.dest, it.country, it.price, it.flights) == ("TIA", "AL", 29.98, "FR3637/FR3638") and "originIata=BTS" in it.url


def test_a_stopped_search_asks_nothing_and_sends_nothing(env):
    from weekends.engine import run
    client, tg, app = env
    head = {"Authorization": f"Bearer {login(client, app, tg, 42)}"}
    s = client.get("/v1/me", headers=head).json()["settings"]
    s["digest"]["hour"] = 9
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers=head)
    engine = Engine(app.state.cfg, app.state.db, tg)
    asked = []
    engine._search_pair = lambda *a: asked.append(a)
    engine.build = lambda *a: ([("text", None)], [("solo:k", 40.0)])
    now = datetime(2026, 11, 11, 10, 0, tzinfo=run.TZ)
    stale = engine.users()
    assert client.post("/v1/pause", json={"paused": True}, headers=head).json() == {"paused": True}
    before = len(tg.sent)
    engine.tick(now)
    assert engine.users() == [] and asked == [] and len(tg.sent) == before
    # stopped while a run was already going: the rest of it is dropped
    engine.users = lambda: stale
    engine.tick(now)
    assert asked == [] and len(tg.sent) == before and not engine.store.digest_sent(42, "2026-11-11")
    assert engine.send_digest(42, "ru", s, now.date(), first=False) == 0 and len(tg.sent) == before


def test_a_resumed_search_waits_for_the_next_hour(env):
    from weekends.engine import run
    client, tg, app = env
    head = {"Authorization": f"Bearer {login(client, app, tg, 42)}"}
    s = client.get("/v1/me", headers=head).json()["settings"]
    s["digest"]["hour"] = 9
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers=head)
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine.ensure_searches = lambda users, today: None
    engine.build = lambda *a: ([("text", None)], [("solo:k", 40.0)])
    users = app.state.bot.users
    users.set_paused(42, True)
    users.set_paused(42, False, now=datetime(2026, 11, 11, 15, 0, tzinfo=run.TZ))
    before = len(tg.sent)
    engine.tick(datetime(2026, 11, 11, 15, 5, tzinfo=run.TZ))
    assert len(tg.sent) == before  # today's hour passed while stopped
    engine.tick(datetime(2026, 11, 12, 9, 0, tzinfo=run.TZ))
    assert len(tg.sent) > before
    # resumed before the hour: the same day's digest comes as usual
    users.set_paused(42, True)
    users.set_paused(42, False, now=datetime(2026, 11, 13, 7, 0, tzinfo=run.TZ))
    before = len(tg.sent)
    engine.tick(datetime(2026, 11, 13, 9, 0, tzinfo=run.TZ))
    assert len(tg.sent) > before


def test_a_letter_without_a_price_is_no_package_offer(env):
    from datetime import UTC

    from weekends.engine.wow import Deal
    client, tg, app = env
    engine = Engine(app.state.cfg, app.state.db, tg)
    at = datetime(2026, 11, 10, tzinfo=UTC)
    deals = [Deal("a", "Two agencies merge", None, "Satur", "https://www.satur.sk/", at), Deal("b", "A week in Egypt", 399, "Satur", "https://www.satur.sk/", at)]
    engine.wow.deals = lambda: deals
    s = settings(blocks__weekends__enabled=False, blocks__diamonds__enabled=False)
    messages, sent = engine.build(42, "en", s, date(2026, 11, 11), first=True)
    assert len(messages) == 1 and "A week in Egypt · from 399€" in messages[0][0] and "merge" not in messages[0][0]
    assert sent == [("wow:b", 399.0)]


def test_no_flights_is_said_with_care_while_kiwi_refuses(env):
    client, tg, app = env
    login(client, app, tg, 42)
    engine = Engine(app.state.cfg, app.state.db, tg)
    engine._search = lambda *a, **k: []
    trip = {"id": "t1", "name": "", "start": "2027-06-01", "end": "2027-06-08", "transport": "air", "party": "solo", "countries": ["TR"], "hotels": []}
    s = json.loads(UserSettings.model_validate({"blocks": {"vacation": {"enabled": True, "trips": [trip]}}}).model_dump_json())
    text = lambda: engine.vacation(s, "en", date(2026, 11, 11))[0][0]  # noqa: E731
    assert text().endswith("no direct flights on these dates yet")
    engine.kiwi.refused = True
    assert text().endswith("(only Ryanair flights are visible for now)")
    engine.build = lambda *a: ([("text", None)], [])
    engine.send_digest(42, "en", s, date(2026, 11, 11), first=False)
    head = next(m for m in tg.sent if "WE Weekends ·" in str(m))
    assert "Ryanair and hotel prices" in str(head)


def test_a_dry_run_leaves_no_trace_of_sending(env, monkeypatch, capsys):
    from weekends.engine import run
    client, tg, app = env
    head = {"Authorization": f"Bearer {login(client, app, tg, 42)}"}
    s = client.get("/v1/me", headers=head).json()["settings"]
    client.put("/v1/settings", json={"version": 0, "lang": "ru", "settings": s}, headers=head)
    monkeypatch.setattr(run.config_module, "load", lambda: app.state.cfg)
    monkeypatch.setattr(run.Engine, "ensure_searches", lambda *a: None)
    monkeypatch.setattr(run.Engine, "build", lambda *a: ([("a trip", None)], [("solo:k", 40.0)]))
    run.main(["--dry-run", "42"])
    assert "a trip" in capsys.readouterr().out
    assert Engine(app.state.cfg, app.state.db, tg).store.last_sent(42) == {}


def account(env, **changes):
    client, tg, app = env
    head = {"Authorization": f"Bearer {login(client, app, tg, 42)}"}
    s = client.get("/v1/me", headers=head).json()["settings"]
    given = settings(**changes)
    s.update({k: given[k] for k in {path.split("__")[0] for path in changes}})
    assert client.put("/v1/settings", json={"version": 0, "lang": "en", "settings": s}, headers=head).status_code == 200
    return head


def flights(engine, *trips):
    engine.pool["BTS"] = {t.key: t for t in trips}
    engine.ensure_searches = lambda users, today: None


ONLY_WEEKENDS = {"blocks__diamonds__enabled": False, "blocks__wow__enabled": False, "blocks__vacation__enabled": False,
                 "geography__groups": [], "geography__include": ["IT"]}


def test_empty_digests_are_explained_after_three_and_then_once_a_week(env):
    client, tg, app = env
    account(env, **ONLY_WEEKENDS, trip__nights_min=7, trip__nights_max=8, budgets__solo={"enabled": True, "budget_eur": 500})
    engine = Engine(app.state.cfg, app.state.db, tg)
    start = date(2026, 11, 9)
    flights(engine, itin("2026-12-11T18:00", "2026-12-13T22:00"))
    s = engine.users()[0][2]
    told = []
    for k in range(11):
        before = len(tg.sent)
        engine.send_digest(42, "en", s, start + timedelta(days=k), False)
        text = "\n".join(m[1] for m in tg.sent[before:])
        if text:
            told.append(k)
    assert told == [2, 9]
    assert "Empty digests in a row: 10." in text or "Empty digests in a row: 10." in "\n".join(m[1] for m in tg.sent)
    everything = "\n".join(m[1] for m in tg.sent)
    assert "A trip of 7 nights or more takes at least 4 workdays, allowed: 1." in everything
    assert "Allow trips of 2-8 nights. New options: 1." in everything
    assert "workdays: 2" not in everything  # tried, and it brings nothing
    button = next(m[2] for m in tg.sent if m[2] and "web_app" in m[2][0][0])[0][0]
    assert button["text"] == "Open settings" and button["web_app"]["url"].endswith("?lang=en")
    # other settings, another count
    s["trip"]["nights_max"] = 9
    before = len(tg.sent)
    engine.send_digest(42, "en", s, start + timedelta(days=20), False)
    assert len(tg.sent) == before


def test_the_reason_names_the_price_when_only_the_price_is_wrong(env):
    client, tg, app = env
    account(env, **ONLY_WEEKENDS, budgets__solo={"enabled": True, "budget_eur": 60})
    engine = Engine(app.state.cfg, app.state.db, tg)
    trip = itin("2026-12-11T18:00", "2026-12-13T22:00", price=95)
    flights(engine, trip)
    s = engine.users()[0][2]
    today = date(2026, 11, 9)
    assert engine.pick(42, s, "en", "solo", today) == []
    transfer = 30 if s["budgets"]["include_transfer"] else 0
    assert f"The budget of 60€ is too low: the cheapest option checked costs {95 + transfer}€ without the stay." in engine._nothing(42, "en", s, "solo", today, True)
    # flights fit, the stay does not
    from weekends.engine.hotels import Stay
    engine.hotels.cheapest = lambda q: Stay(name="H", price=400, rating=8.5, reviews=200, url="u", source="xotelo")
    s["budgets"]["solo"]["budget_eur"] = 200
    assert engine.pick(42, s, "en", "solo", today) == []
    text = engine._nothing(42, "en", s, "solo", today, True)
    assert f"The budget of 200€ is too low: the cheapest option checked costs {495 + transfer}€." in text and text.count("•") == 1
    # already sent, and no cheaper since
    s["budgets"]["solo"]["budget_eur"] = 900
    engine.store.mark_sent(42, [(f"solo:{trip.key}", 95.0)])
    assert engine.pick(42, s, "en", "solo", today) == []
    assert "already sent" in engine._nothing(42, "en", s, "solo", today, True)
    assert [c.it.key for c in engine.pick(42, s, "en", "solo", today, again=True)] == [trip.key]
    # nothing flies there at all
    engine.pool.clear()
    engine.kiwi.refused = True
    engine.pick(42, s, "en", "solo", today)
    text = engine._nothing(42, "en", s, "solo", today, True)
    assert "No direct flights are visible" in text and "Only Ryanair flights are visible" in text
    s["geography"]["include"] = []
    assert "No country is chosen" in engine._nothing(42, "en", s, "solo", today, True)


def test_every_reason_exists_in_every_language():
    from weekends.engine.why import TX
    fields = lambda text: sorted(set(__import__("re").findall(r"{(\w+)}", text)))  # noqa: E731
    for lang in ("sk", "en"):
        assert TX[lang].keys() == TX["ru"].keys()
        for key, text in TX["ru"].items():
            assert fields(TX[lang][key]) == fields(text), (lang, key)


def test_a_digest_on_request(env):
    from weekends.engine import run
    client, tg, app = env
    head = account(env, **ONLY_WEEKENDS, budgets__solo={"enabled": True, "budget_eur": 900})
    engine = Engine(app.state.cfg, app.state.db, tg)
    now = datetime.now(run.TZ)
    fri = now.date() + timedelta(days=(4 - now.date().weekday()) % 7 + 7)
    trip = itin(f"{fri}T18:30", f"{fri + timedelta(days=2)}T22:10", price=45)
    flights(engine, trip)
    engine.store.mark_sent(42, [(f"solo:{trip.key}", 45.0)])
    ask = lambda: client.post("/v1/now", headers=head).json()  # noqa: E731
    assert client.get("/v1/me", headers=head).json()["now"] == "ready"
    assert ask() == {"result": "asked", "now": "pending"} and ask()["result"] == "pending"
    before = len(tg.sent)
    engine.serve_asked()
    assert "Naples" in "\n".join(m[1] for m in tg.sent[before:])  # sent before, and still an answer to "what is there now"
    assert engine.store.digest_sent(42, now.date().isoformat())  # stands in for the day's digest
    assert ask() == {"result": "done", "now": "done"}
    before = len(tg.sent)
    engine.serve_asked()
    assert len(tg.sent) == before
    assert app.state.bot.users.ask_now(42, now + timedelta(days=1)) == "asked"


def test_a_request_that_finds_nothing_can_be_repeated(env):
    client, tg, app = env
    head = account(env, **ONLY_WEEKENDS)
    engine = Engine(app.state.cfg, app.state.db, tg)
    flights(engine)
    for _ in range(3):
        assert client.post("/v1/now", headers=head).json()["result"] == "asked"
        before = len(tg.sent)
        engine.serve_asked()
        assert "There are no suitable trips right now" in "\n".join(m[1] for m in tg.sent[before:])
    assert client.post("/v1/now", headers=head).json()["result"] == "done"
    assert not engine._ever_sent(42)
    assert engine.store.misses(42, "solo", __import__("weekends.engine.run", fromlist=["x"]).settings_mark(engine.users()[0][2]))[0] == 0  # not one of the daily ones


def test_a_request_and_the_stop(env):
    client, tg, app = env
    head = account(env, **ONLY_WEEKENDS)
    engine = Engine(app.state.cfg, app.state.db, tg)
    flights(engine)
    assert client.post("/v1/now", headers=head).json()["result"] == "asked"
    client.post("/v1/pause", json={"paused": True}, headers=head)
    before = len(tg.sent)
    engine.serve_asked()
    assert len(tg.sent) == before and app.state.bot.users.asked() == []
    assert client.post("/v1/now", headers=head).json() == {"result": "stopped", "now": "ready"}
    from conftest import message, run_update
    run_update(app, message(42, "/now"))
    assert "/resume" in tg.sent[-1][1]
    assert client.post("/v1/now").status_code == 401
    app.state.bot.users.delete(42)
    assert app.state.bot.users.ask_now(42) == "missing"


def fare(**kw):
    return {"origin": "VIE", "destination": "PMI", "origin_airport": "VIE", "destination_airport": "PMI", "price": 62, "airline": "W4", "flight_number": "7631",
            "departure_at": "2027-02-05T18:10:00+01:00", "return_at": "2027-02-07T21:00:00+01:00", "transfers": 0, "return_transfers": 0, "duration": 290,
            "duration_to": 145, "duration_back": 145, "link": "/search/VIE0502PMI07021?t=x"} | kw


def test_an_aviasales_fare_becomes_a_trip():
    from weekends.engine.aviasales import booking_link, months, parse
    it = parse(fare())
    assert (it.origin, it.dest, it.airline, it.price, it.nights) == ("VIE", "PMI", "Wizz Air", 62.0, 2)
    assert it.arrive == datetime(2027, 2, 5, 20, 35) and it.back == datetime(2027, 2, 7, 23, 25)
    # another zone: landing by the clock over there, home by the clock here
    far = parse(fare(destination_airport="AYT", return_at="2027-02-07T21:00:00+03:00", duration_to=170, duration_back=180))
    assert far.arrive == datetime(2027, 2, 5, 23, 0) and far.back == datetime(2027, 2, 7, 22, 0)
    assert parse(fare(return_transfers=1)) is None and parse(fare(return_at=None)) is None and parse({}) is None
    assert it.url == "https://www.aviasales.com/search/VIE0502PMI07021?currency=eur" and booking_link(it, 2, 1).endswith("PMI070221?currency=eur") and booking_link(it, 2, 0, 1).endswith("PMI0702201?currency=eur")
    assert months(date(2026, 12, 31), date(2027, 2, 1)) == ["2026-12", "2027-01", "2027-02"]


def test_other_airlines_come_from_aviasales_while_kiwi_refuses(env, monkeypatch):
    from dataclasses import replace

    import httpx

    from weekends.engine import aviasales
    from weekends.engine.aviasales import Aviasales
    monkeypatch.setattr(aviasales, "PAUSE", 0)
    client, tg, app = env
    login(client, app, tg, 42)
    asked = []

    def answer(request):
        asked.append(dict(request.url.params))
        same = (request.url.params["departure_at"], request.url.params["return_at"]) == ("2027-02-05", "2027-02-07")
        return httpx.Response(200, json={"success": True, "data": [fare(), fare(airline="FR", price=20), fare(destination_airport="ZZZ")] if same else []})
    engine = Engine(replace(app.state.cfg, **{"travelpayouts_token": "t"}), app.state.db, tg)
    assert engine.aviasales.on and engine.aviasales.client.headers["X-Access-Token"] == "t" and not Engine(app.state.cfg, app.state.db, tg).aviasales.on
    engine.aviasales = Aviasales(app.state.db, "t", httpx.Client(transport=httpx.MockTransport(answer)))
    ask = {"flyFrom": "VIE", "flyTo": "ES", "departureDate": "01/02/2027", "departureDateTo": "20/02/2027", "nights_in_dst_from": 1, "nights_in_dst_to": 4}
    got = engine._search("ES", **ask)
    assert [(f.dest, f.price, f.airline, f.country, f.city) for f in got] == [("PMI", 62.0, "Wizz Air", "ES", "Palma")]
    n = len(asked)
    assert n and all(q["direct"] == "true" and q["one_way"] == "false" and q["currency"] == "eur" and "destination" not in q for q in asked)
    assert engine._search("ES", **ask) == got and len(asked) == n  # cached
    assert engine._search("IT", **{**ask, "flyTo": "IT"}) == [] and len(asked) == n  # one answer serves every country
    asked.clear()
    assert len(engine._search("ES", **ask, fly_days="4,5,6", ret_fly_days="0,1")) == 1 and not asked  # the same days, already known
    exact = engine._search("ES", flyFrom="VIE", flyTo="PMI", departureDate="05/02/2027", returnDate="07/02/2027", adults=2, children=1)
    assert [f.price for f in exact] == [186.0] and exact[0].url.endswith("VIE0502PMI070221?currency=eur") and asked[-1]["destination"] == "PMI"
    assert engine.kiwi.refused and engine._only_ryanair(dg.TX["ru"]) == ""
    engine.build = lambda *a: ([("text", None)], [])
    engine.send_digest(42, "en", settings(), date(2026, 11, 11), first=False)
    assert "found by Aviasales in the last two days" in "\n".join(m[1] for m in tg.sent)


def test_aviasales_is_asked_by_days_or_by_months():
    from weekends.engine.aviasales import PAIRS, Aviasales, parse
    ask = Aviasales._questions
    weekend = ask(date(2027, 2, 1), date(2027, 2, 14), date(2027, 2, 2), date(2027, 2, 18), (1, 4), {3, 4, 5}, {6, 0})
    assert len(weekend) == 12 and weekend[0] == ("2027-02-04", "2027-02-07") and weekend[-1] == ("2027-02-13", "2027-02-15")
    assert ask(date(2027, 2, 5), date(2027, 2, 5), date(2027, 2, 7), date(2027, 2, 7), None, None, None) == [("2027-02-05", "2027-02-07")]
    long = ask(date(2027, 1, 1), date(2027, 6, 29), date(2027, 1, 2), date(2027, 7, 6), (1, 7), None, None)
    assert len(long) < PAIRS and long[:2] == [("2027-01", "2027-01"), ("2027-01", "2027-02")]
    # the airline back is named by the link; Malta Air is Ryanair
    mixed = parse(fare(link="/search/x?t=FR18018606001801866900000105VIENAP&z=1"))
    assert mixed.airlines == "Wizz Air / Ryanair" and parse(fare(airline="MW")).airlines == "Ryanair"


def test_ryanair_inside_aviasales_is_skipped_and_an_outage_pauses(env):
    import httpx

    from weekends.engine.aviasales import Aviasales
    _, _, app = env
    link = "/search/x?t=FR18018606001801866900000105VIENAP"
    rows = [fare(airline="MW", link=link), fare(airline="FR", link=link, destination_airport="NAP"), fare(link=link, destination_airport="BCN")]
    day = (date(2027, 2, 5), date(2027, 2, 5), date(2027, 2, 7), date(2027, 2, 7))
    source = Aviasales(app.state.db, "t", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": rows}))))
    assert [f.dest for f in source.round_trips("VIE", *day)] == ["BCN"]
    asked = []

    def down(request):
        asked.append(1)
        raise httpx.ConnectTimeout("down")
    source = Aviasales(app.state.db, "t", httpx.Client(transport=httpx.MockTransport(down)))
    assert source.round_trips("BTS", date(2027, 2, 1), date(2027, 2, 20), date(2027, 2, 2), date(2027, 2, 24), (1, 4)) == [] and len(asked) == 3


def test_aviasales_that_refuses_is_left_alone(env):
    import httpx

    from weekends.engine.aviasales import Aviasales
    client, tg, app = env
    asked = []

    def refuse(request):
        asked.append(1)
        return httpx.Response(401, text="Unauthorized")
    source = Aviasales(app.state.db, "bad", httpx.Client(transport=httpx.MockTransport(refuse)))
    window = (date(2027, 2, 1), date(2027, 4, 20), date(2027, 2, 2), date(2027, 4, 24), (1, 4))
    assert source.round_trips("VIE", *window) == [] and len(asked) == 1
