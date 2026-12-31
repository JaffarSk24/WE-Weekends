"""Why a digest found nothing, and which single setting would change that.

Every advice is tried on today's flights first: a setting is only suggested
when changing it alone brings trips, so the user is never sent to change
something that would not help."""
from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import date

from .score import Candidate

MAX_LOST = 2  # the most workdays the settings page lets a trip take
MAX_ADVICE = 3

TX = {
    "ru": {
        "row": "Подряд пустых подборок: {n}. Что мешает:", "now": "Сейчас подходящих поездок нет. Что мешает:",
        "sent": "• Подходящее уже приходило, и цены с тех пор не упали. Повторю, когда что-то подешевеет, или пришлю всё сразу по команде /now.",
        "countries": "• Не выбрано ни одной страны, куда можно с вашим гражданством или ВНЖ. Добавьте страны на вкладке «Куда».",
        "home": "• Не указан адрес, откуда вы выезжаете. Добавьте его на вкладке «Откуда».",
        "flights": "• Из ваших аэропортов сейчас не видно прямых рейсов в выбранные страны. Добавьте аэропорт или страны.",
        "ground": "• В пределах досягаемости нет подходящих городов. Добавьте страны, увеличьте время в пути или выберите самолёт.",
        "nights_lost": "• Поездка от {n} ночей забирает не меньше {k} рабочих дней, а разрешено: {m}. Уменьшите число ночей или добавьте такую поездку в «Отпуск».",
        "budget": "• Бюджет {b}€ мал: самый дешёвый из проверенных вариантов стоит {x}€{stay}.", "budget_stay": " без жилья",
        "cap": "• Порог {b}€ низкий: самые дешёвые подходящие билеты стоят {x}€.",
        "workdays": "• Разрешите терять рабочих дней: {m}. Появятся варианты: {c}.",
        "nights": "• Разрешите поездки на {a}-{b} ночей. Появятся варианты: {c}.",
        "school": "• Все поездки забирают учебные дни. Если школу можно пропустить, отключите каникулы в «Календаре»: появятся варианты: {c}.",
        "busy": "• Всё подходящее попадает на ваши занятые даты.",
        "priorities": "• Нашлись только места, которые вы отметили как неинтересные. Измените интересы на вкладке «Куда»: появятся варианты: {c}.",
        "horizon": "• Смотрите дальше вперёд, на {d} дней: появятся варианты: {c}.",
        "none": "• Одной правкой не обойтись: смягчите сразу несколько условий, например ночи, рабочие дни и бюджет, или добавьте аэропорт.",
        "ryanair": "Сейчас видны только рейсы Ryanair, поэтому вариантов меньше обычного.",
        "button": "Открыть настройки",
    },
    "sk": {
        "row": "Prázdne výbery za sebou: {n}. Čo prekáža:", "now": "Teraz tu nie sú vhodné cesty. Čo prekáža:",
        "sent": "• Vhodné cesty už prišli a odvtedy nezlacneli. Pošlem ich znova, keď niečo zlacnie, alebo všetky naraz cez /now.",
        "countries": "• Nie je vybraná žiadna krajina, kam môžete s vaším občianstvom alebo pobytom. Pridajte krajiny na karte „Kam“.",
        "home": "• Chýba adresa, odkiaľ vyrážate. Pridajte ju na karte „Odkiaľ“.",
        "flights": "• Z vašich letísk teraz nevidno priame lety do vybraných krajín. Pridajte letisko alebo krajiny.",
        "ground": "• V dosahu nie sú vhodné mestá. Pridajte krajiny, predĺžte čas cesty alebo zvoľte lietadlo.",
        "nights_lost": "• Cesta od {n} nocí zaberie najmenej {k} pracovné dni, povolené: {m}. Znížte počet nocí alebo pridajte cestu do Dovolenky.",
        "budget": "• Rozpočet {b}€ nestačí: najlacnejšia z preverených možností stojí {x}€{stay}.", "budget_stay": " bez ubytovania",
        "cap": "• Hranica {b}€ je nízka: najlacnejšie vhodné letenky stoja {x}€.",
        "workdays": "• Povoľte stratiť pracovných dní: {m}. Pribudnú možnosti: {c}.",
        "nights": "• Povoľte cesty na {a}-{b} nocí. Pribudnú možnosti: {c}.",
        "school": "• Všetky cesty zaberajú školské dni. Ak sa dá škola vynechať, vypnite prázdniny v Kalendári: pribudnú možnosti: {c}.",
        "busy": "• Všetko vhodné pripadá na vaše obsadené dátumy.",
        "priorities": "• Našli sa iba miesta, ktoré ste označili ako nezaujímavé. Zmeňte záujmy na karte „Kam“: pribudnú možnosti: {c}.",
        "horizon": "• Pozerajte ďalej dopredu, na {d} dní: pribudnú možnosti: {c}.",
        "none": "• Jedna zmena nestačí: uvoľnite naraz viac podmienok, napríklad noci, pracovné dni a rozpočet, alebo pridajte letisko.",
        "ryanair": "Teraz vidno iba lety Ryanair, preto je možností menej než zvyčajne.",
        "button": "Otvoriť nastavenia",
    },
    "en": {
        "row": "Empty digests in a row: {n}. What stands in the way:", "now": "There are no suitable trips right now. What stands in the way:",
        "sent": "• The suitable trips were already sent, and they have not become cheaper. They come again when a price drops, or all at once with /now.",
        "countries": "• No country is chosen that your citizenship or residence lets you enter. Add countries on the \"Where\" tab.",
        "home": "• The address you leave from is missing. Add it on the \"From\" tab.",
        "flights": "• No direct flights are visible from your airports to the chosen countries. Add an airport or countries.",
        "ground": "• There are no suitable cities within reach. Add countries, allow a longer drive, or choose the plane.",
        "nights_lost": "• A trip of {n} nights or more takes at least {k} workdays, allowed: {m}. Lower the nights, or add such a trip under Holiday.",
        "budget": "• The budget of {b}€ is too low: the cheapest option checked costs {x}€{stay}.", "budget_stay": " without the stay",
        "cap": "• The limit of {b}€ is low: the cheapest suitable tickets cost {x}€.",
        "workdays": "• Allow this many lost workdays: {m}. New options: {c}.",
        "nights": "• Allow trips of {a}-{b} nights. New options: {c}.",
        "school": "• Every trip takes school days. If school can be missed, turn the school holidays off in the calendar. New options: {c}.",
        "busy": "• Everything suitable falls on your busy dates.",
        "priorities": "• Only places you marked as not interesting were found. Change the interests on the \"Where\" tab. New options: {c}.",
        "horizon": "• Look further ahead, {d} days. New options: {c}.",
        "none": "• One change is not enough: relax several conditions at once, such as nights, workdays and budget, or add an airport.",
        "ryanair": "Only Ryanair flights are visible at the moment, so there are fewer options than usual.",
        "button": "Open settings",
    },
}


def least_workdays(nights: int, workdays: list[int]) -> int:
    """The fewest full workdays any trip of so many nights takes, wherever in
    the week it starts: the days between the way out and the way back."""
    return min(sum((day + i) % 7 + 1 in workdays for i in range(nights - 1)) for day in range(7))


def reasons(lang: str, s: dict, mode: str, today: date, ground: bool, countries: bool, any_found: bool, sent: int, over: float | None,
            fitting: Callable[[dict], list[Candidate]]) -> list[str]:
    """What stands in the way of one kind of trips. fitting(settings) gives
    the trips today's flights hold under those settings; over is the cheapest
    total, stay included, that went past the budget."""
    t = TX[lang]
    if not countries:
        return [t["countries"]]
    if ground and not s["profile"].get("home"):
        return [t["home"]]
    if not any_found:
        return [t["ground" if ground else "flights"]]

    known = {c.it.key for c in fitting(s)}

    def tried(change: Callable[[dict], None]) -> list[Candidate]:
        other = copy.deepcopy(s)
        change(other)
        return [c for c in fitting(other) if c.it.key not in known]

    out: list[str] = []
    if sent:
        out.append(t["sent"])
    cap = mode == "diamond"
    solo = s["blocks"]["diamonds"] if cap else s["budgets"]["family" if mode == "family" else "solo"]
    key = "max_price_eur" if cap else "budget_eur"
    if over is not None:  # trips fit in everything but the price
        return [*out, t["budget"].format(b=round(solo[key]), x=round(over), stay="")]
    if not sent and mode != "family":  # a family's price is only known once asked for
        def rich(o: dict) -> None:
            (o["blocks"]["diamonds"] if cap else o["budgets"]["family" if mode == "family" else "solo"])[key] = 10 ** 6
        dear = tried(rich)
        if dear:
            x = min(c.total for c in dear)
            out.append(t["cap"].format(b=round(solo[key]), x=round(x)) if cap else t["budget"].format(b=round(solo[key]), x=round(x), stay=t["budget_stay"]))
    nmin, nmax, lost = s["trip"]["nights_min"], s["trip"]["nights_max"], s["calendar"]["max_lost_workdays"]
    least = least_workdays(nmin, s["calendar"]["workdays"])
    if least > lost:
        out.append(t["nights_lost"].format(n=nmin, k=least, m=lost))
    for m in range(lost + 1, MAX_LOST + 1):
        got = tried(lambda o, m=m: o["calendar"].update(max_lost_workdays=m))
        if got:
            out.append(t["workdays"].format(m=m, c=len(got)))
            break
    for a, b in [(n, nmax) for n in range(nmin - 1, 0, -1)] + [(nmin, n) for n in range(nmax + 1, nmax + 4) if n <= 14]:
        got = tried(lambda o, a=a, b=b: o["trip"].update(nights_min=a, nights_max=b))
        if got:
            out.append(t["nights"].format(a=a, b=b, c=len(got)))
            break
    if mode == "family" and s["calendar"]["school"]["mode"] != "none":
        got = tried(lambda o: o["calendar"]["school"].update(mode="none"))
        if got:
            out.append(t["school"].format(c=len(got)))
    if s["calendar"]["busy"] and tried(lambda o: o["calendar"].update(busy=[])):
        out.append(t["busy"])
    if not cap:
        got = tried(lambda o: o["priorities"].update({k: max(1, v) for k, v in o["priorities"].items()}))
        if got:
            out.append(t["priorities"].format(c=len(got)))
    if s["trip"]["horizon_days"] < 180:
        got = tried(lambda o: o["trip"].update(horizon_days=180))
        if got:
            out.append(t["horizon"].format(d=180, c=len(got)))
    return out[:MAX_ADVICE] or [t["none"]]
