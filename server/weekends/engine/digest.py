"""The messages. One message per trip, with its own rating buttons; a short
note on top and the disclaimer at the end. Everything taken from outside
(city and hotel names, airlines, links) is escaped for Telegram HTML."""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from ..models import GEO
from .score import Candidate

DATA = Path(__file__).resolve().parents[1] / "data"

TX = {
    "ru": {
        "title": "WE Weekends · {d}",
        "head": "Цены Kiwi и отелей на {d}. Итого включает билеты туда и обратно для всех, жильё на все ночи и резерв на трансфер (оценка). У Ryanair и Wizz Air напрямую те же рейсы часто дешевле, сравните перед покупкой.",
        "head_ryanair": "Цены Ryanair и отелей на {d}. Рейсы других авиакомпаний временно не видны: их источник не отвечает. Итого включает билеты туда и обратно для всех, жильё на все ночи и резерв на трансфер (оценка).",
        "head_aviasales": "Цены Ryanair и отелей на {d}. Цены других авиакомпаний Aviasales нашёл за последние двое суток, они могли измениться: проверьте по ссылке перед покупкой. Итого включает билеты туда и обратно для всех, жильё на все ночи и резерв на трансфер (оценка).",
        "ryanair_only": " (сейчас видны только рейсы Ryanair)",
        "weekends": "Выходные", "solo": "один", "family": "семья", "diamonds": "Бриллианты: билеты без отеля",
        "vacation": "Отпуск", "wow": "Горящие пакеты", "from": "от",
        "nights": "ночей: {n}",
        "flight": "🛫 <a href=\"{url}\">{air}</a> {dest}, туда {o}, обратно {r} · {p}€{who}",
        "who_family": " на всех",
        "train": "🚆 <a href=\"{url}\">{trains}</a>, туда {o}, обратно {r}{chg} · {p}€{who}",
        "train_chg": ", пересадок {n}",
        "car": "🚗 <a href=\"{url}\">{km} км, ≈{h} в одну сторону</a> · {fuel} туда и обратно ≈{p}€",
        "car_note": "   ℹ точный прогноз дать невозможно: на расход влияет множество факторов. Советуем прибавить 15% к расчётной цене.",
        "fuel": {"petrol": "бензин", "diesel": "дизель", "electric": "электричество"},
        "hours": "{h} ч {m} мин",
        "approx_fare": " (оценка по расстоянию)",
        "vac_train": "   🚆 <a href=\"{url}\">{trains}</a>, туда {o}, обратно {r}{chg} · {p}€ на всех{approx}",
        "vac_car": "   🚗 <a href=\"{url}\">{km} км, ≈{h} в одну сторону</a> · {fuel} туда и обратно ≈{p}€",
        "vac_no_train": "   🚆 поездом до этого места маршрут не нашёлся",
        "vac_train_est": "   🚆 <a href=\"{url}\">поезд</a>: расписания на эти даты ещё нет, оценка по расстоянию ≈{p}€ на всех туда и обратно",
        "vac_total_way": "   💶 <b>Итого с дорогой ≈{t}€</b>",
        "vac_no_home": "   🚗 укажите в настройках адрес, откуда выезжаете, и расход машины",
        "vac_no_road": "   🚗 дорогу до этого места построить не удалось",
        "stay": "🏨 <a href=\"{url}\">{name}</a>{place} ({rating}) · {p}€ за {n}",
        "stay_rating": "TripAdvisor {r} из 5, отзывов: {c}",
        "stay_nights": {1: "ночь", 2: "ночи", 5: "ночей"},
        "watch_flights": "⚠ WE Weekends: поиск рейсов сегодня не вернул ни одного варианта. Проверьте источник рейсов.",
        "watch_stays": "⚠ WE Weekends: точная цена жилья нашлась только для {real} из {asked} поездок, остальные по оценке. Похоже, источник цен отелей перестал отвечать.",
        "stay_approx": " · с детьми цена может отличаться",
        "compare": " · <a href=\"{url}\">все продавцы</a>",
        "vac_alert": " 🎯 не дороже вашего порога {p}€",
        "vac_flex": "Гибкие даты: самые выгодные {n} в периоде {a} - {b}",
        "vac_flex_none": "В этом периоде пока нет прямых рейсов на нужное число ночей.",
        "watch_holiday": "⚠ WE Weekends: ни для одного из {asked} отслеживаемых отелей отпуска сегодня не нашлось цены. Похоже, источник цен отелей перестал отвечать.",
        "stay_estimate": "🏨 жильё ≈{p}€ за {n}: это обычная цена хорошего отеля в городе, точной на эти даты пока нет. <a href=\"{url}\">Варианты на Booking</a>",
        "stay_rating_guests": "Stayforlong {r} из 10, отзывов: {c}",
        "stay_rating_booking": "Booking {r} из 10, отзывов: {c}",
        "total_estimate": "💶 <b>Итого ≈{t}€</b> с оценкой жилья",
        "stay_none": "🏨 цену жилья не нашли: <a href=\"{url}\">варианты на Booking</a> на ваши даты",
        "transfer": "🚕 трансфер туда и обратно ~{x}€ (оценка)",
        "total": "💶 <b>Итого {t}€</b>",
        "total_no_stay": "💶 <b>Билеты и трансфер {t}€</b>, жильё сверху",
        "total_diamond": "💶 <b>{t}€ за оба билета</b>",
        "party": " на {a} взр.{k}",
        "party_kids": " + {n} реб.",
        "new": " · новое", "cheaper": " · дешевле обычного на {x}%",
        "weather_f": "🌤 прогноз: до {t}°C, дождливых дней {r} из {n}",
        "weather_y": "🌡 в эти дни год назад: до {t}°C, дождливых дней {r} из {n}",
        "entry": {"evisa": "🛂 нужна электронная виза", "on_arrival": "🛂 виза по прилёте", "eta": "🛂 нужна электронная регистрация заранее", "residence": "🛂 без визы по виду на жительство в ЕС", "unknown": ""},
        "lost": "Рабочих дней теряется: {n}",
        "school": "учебных дней пропускает ребёнок: {n}",
        "slots": {"morning": "вылет рано утром", "evening_before": "вылет вечером после работы", "midday": "вылет днём", "day_lost": "вылет поздно, день уходит на дорогу",
                  "before_work": "прилёт утром прямо к работе", "evening": "обратно вечером", "afternoon": "обратно днём", "ret_day_lost": "обратно утром, последний день уходит на дорогу"},
        "btn_country": "👎 страна", "btn_city": "👎 город", "btn_stay": "👎 жильё", "btn_out": "👎 рейс туда", "btn_back": "👎 рейс обратно", "btn_up": "👍 нравится",
        "vac_price": " · ≈{p}€ за {n}, {src}",
        "vac_sfl": "   🛏 <a href=\"{url}\">Stayforlong</a> ≈{p}€{board} · {terms}",
        "vac_sfl_free": "бесплатная отмена до {d}, оплата тогда же", "vac_sfl_free_open": "бесплатная отмена, оплата позже",
        "vac_sfl_deposit": "сейчас {n}€ без возврата, остальное до {d}", "vac_sfl_deposit_open": "сейчас {n}€ без возврата, остальное позже",
        "vac_sfl_now": "оплата сразу, без возврата",
        "vac_sfl_none": "   🛏 Stayforlong: тарифов на ваших условиях оплаты и отмены нет",
        "board_ro": "без питания", "board_bb": "завтраки", "board_hb": "полупансион", "board_fb": "полный пансион",
        "vac_booking": ", на Booking.com ≈{p}€",
        "vac_hotel_noprice": "🏨 <a href=\"{url}\">{name}</a> ({rating}): на эти даты цен пока нет",
        "vac_hotel_unknown": "🏨 <a href=\"{url}\">{name}</a>: не нашли этот отель для цен, укажите его текущее название в настройках",
        "vac_flight": "   🛫 <a href=\"{url}\">{air}</a> {dest}, туда {o}, обратно {r} · {p}€ на всех",
        "vac_total": "   💶 <b>Итого с перелётом ≈{t}€</b>",
        "vac_no_direct": "   🛫 прямых рейсов в {dest} на эти даты пока нет",
        "vac_cheaper": "   💸 дешевле, но теряется время отпуска: <a href=\"{url}\">{air}</a>, туда {o}, обратно {r} · {p}€",
        "vac_shift_head": "   📅 Прямые рейсы, если сдвинуть даты:",
        "vac_shift": "   • <a href=\"{url}\">{a} - {b}</a>, {n}: {air}, туда {o}, обратно {r} · {p}€",
        "vac_shift_hotel": "; отель ≈{h}€ ({d}€ к вашим датам), итого ≈{t}€",
        "vac_shift_noprice": "; цены отеля на эти даты пока нет",
        "vac_changed": "Изменились цены ваших отелей. Полная сводка с рейсами придёт в ваш день.",
        "vac_was": " (было {p}€)",
        "vac_suggest_head": "✨ Подобрали по вашим условиям. Не все отели стоят на первой линии, а в Испании многие без своего пляжа (лежак на городском около 20€ в день): проверяйте в карточке отеля.",
        "vac_suggest": "🏨 <a href=\"{url}\">{name}</a>, {city}: {marks}, Booking {score} ({reviews} отзывов)",
        "vac_suggest_none": "✨ Под ваши условия подбора отелей на эти даты пока ничего не нашлось.",
        "aquapark": "аквапарк", "all_inclusive": "всё включено",
        "vac_flights": "Другие прямые рейсы на эти даты:",
        "vac_option": "{a} - {b}, {who}", "vac_hotels": "Ваши отели на эти даты:", "vac_no_flights": "прямых рейсов на эти даты пока нет",
        "tickets": "билеты",
        "footer": "Это только рекомендации: бронируете вы сами, цены могут измениться. Настройки: {url}",
        "no_citizenship": "Укажите гражданство в настройках, чтобы не видеть стран, куда нужна виза.",
        "days": ["пн", "вт", "ср", "чт", "пт", "сб", "вс"],
    },
    "sk": {
        "title": "WE Weekends · {d}",
        "head": "Ceny Kiwi a hotelov k {d}. Spolu zahŕňa letenky tam a späť pre všetkých, ubytovanie na všetky noci a rezervu na transfer (odhad). Priamo u Ryanair a Wizz Air sú tie isté lety často lacnejšie, porovnajte pred kúpou.",
        "head_ryanair": "Ceny Ryanair a hotelov k {d}. Lety iných aerolínií dočasne nevidíme: ich zdroj neodpovedá. Spolu zahŕňa letenky tam a späť pre všetkých, ubytovanie na všetky noci a rezervu na transfer (odhad).",
        "head_aviasales": "Ceny Ryanair a hotelov k {d}. Ceny iných aerolínií našiel Aviasales za posledné dva dni a mohli sa zmeniť: pred kúpou ich overte cez odkaz. Spolu zahŕňa letenky tam a späť pre všetkých, ubytovanie na všetky noci a rezervu na transfer (odhad).",
        "ryanair_only": " (momentálne vidíme len lety Ryanair)",
        "weekends": "Víkendy", "solo": "sólo", "family": "rodina", "diamonds": "Diamanty: letenky bez hotela",
        "vacation": "Dovolenka", "wow": "Last minute balíky", "from": "od",
        "nights": "nocí: {n}",
        "flight": "🛫 <a href=\"{url}\">{air}</a> {dest}, tam {o}, späť {r} · {p}€{who}",
        "who_family": " pre všetkých",
        "train": "🚆 <a href=\"{url}\">{trains}</a>, tam {o}, späť {r}{chg} · {p}€{who}",
        "train_chg": ", prestupov {n}",
        "car": "🚗 <a href=\"{url}\">{km} km, ≈{h} jedným smerom</a> · {fuel} tam a späť ≈{p}€",
        "car_note": "   ℹ presný odhad nie je možný: spotrebu ovplyvňuje veľa faktorov. Odporúčame pripočítať 15% k vypočítanej cene.",
        "fuel": {"petrol": "benzín", "diesel": "nafta", "electric": "elektrina"},
        "hours": "{h} h {m} min",
        "approx_fare": " (odhad podľa vzdialenosti)",
        "vac_train": "   🚆 <a href=\"{url}\">{trains}</a>, tam {o}, späť {r}{chg} · {p}€ pre všetkých{approx}",
        "vac_car": "   🚗 <a href=\"{url}\">{km} km, ≈{h} jedným smerom</a> · {fuel} tam a späť ≈{p}€",
        "vac_no_train": "   🚆 vlakom sme trasu na toto miesto nenašli",
        "vac_train_est": "   🚆 <a href=\"{url}\">vlak</a>: cestovný poriadok na tieto dni ešte nie je, odhad podľa vzdialenosti ≈{p}€ pre všetkých tam a späť",
        "vac_total_way": "   💶 <b>Spolu s cestou ≈{t}€</b>",
        "vac_no_home": "   🚗 zadajte v nastaveniach adresu, odkiaľ vyrážate, a spotrebu auta",
        "vac_no_road": "   🚗 cestu na toto miesto sa nepodarilo nájsť",
        "stay": "🏨 <a href=\"{url}\">{name}</a>{place} ({rating}) · {p}€ za {n}",
        "stay_rating": "TripAdvisor {r} z 5, recenzií: {c}",
        "stay_nights": {1: "noc", 2: "noci", 5: "nocí"},
        "watch_flights": "⚠ WE Weekends: hľadanie letov dnes nevrátilo ani jednu možnosť. Skontrolujte zdroj letov.",
        "watch_stays": "⚠ WE Weekends: presnú cenu ubytovania sme našli len pre {real} z {asked} ciest, ostatné sú odhad. Zdroj cien hotelov zrejme prestal odpovedať.",
        "stay_approx": " · s deťmi sa cena môže líšiť",
        "compare": " · <a href=\"{url}\">všetci predajcovia</a>",
        "vac_alert": " 🎯 do vašej hranice {p}€",
        "vac_flex": "Flexibilné dátumy: najvýhodnejších {n} v období {a} - {b}",
        "vac_flex_none": "V tomto období zatiaľ nie sú priame lety na požadovaný počet nocí.",
        "watch_holiday": "⚠ WE Weekends: pre žiadny z {asked} sledovaných hotelov dovolenky sme dnes nenašli cenu. Zdroj cien hotelov zrejme prestal odpovedať.",
        "stay_estimate": "🏨 ubytovanie ≈{p}€ za {n}: je to bežná cena dobrého hotela v meste, presnú na tieto dni zatiaľ nemáme. <a href=\"{url}\">Možnosti na Bookingu</a>",
        "stay_rating_guests": "Stayforlong {r} z 10, recenzií: {c}",
        "stay_rating_booking": "Booking {r} z 10, recenzií: {c}",
        "total_estimate": "💶 <b>Spolu ≈{t}€</b> s odhadom ubytovania",
        "stay_none": "🏨 cenu ubytovania sme nenašli: <a href=\"{url}\">možnosti na Bookingu</a> na vaše dátumy",
        "transfer": "🚕 transfer tam a späť ~{x}€ (odhad)",
        "total": "💶 <b>Spolu {t}€</b>",
        "total_no_stay": "💶 <b>Letenky a transfer {t}€</b>, ubytovanie navyše",
        "total_diamond": "💶 <b>{t}€ za obe letenky</b>",
        "party": " pre {a} dosp.{k}",
        "party_kids": " + {n} deti",
        "new": " · nové", "cheaper": " · o {x}% lacnejšie ako zvyčajne",
        "weather_f": "🌤 predpoveď: do {t}°C, daždivých dní {r} z {n}",
        "weather_y": "🌡 v tieto dni pred rokom: do {t}°C, daždivých dní {r} z {n}",
        "entry": {"evisa": "🛂 treba elektronické vízum", "on_arrival": "🛂 vízum po prílete", "eta": "🛂 treba vopred elektronickú registráciu", "residence": "🛂 bez víza na pobyt v EÚ", "unknown": ""},
        "lost": "Stratené pracovné dni: {n}",
        "school": "vynechané školské dni: {n}",
        "slots": {"morning": "odlet skoro ráno", "evening_before": "odlet večer po práci", "midday": "odlet cez deň", "day_lost": "odlet neskoro, deň padne na cestu",
                  "before_work": "prílet ráno rovno do práce", "evening": "späť večer", "afternoon": "späť cez deň", "ret_day_lost": "späť ráno, posledný deň padne na cestu"},
        "btn_country": "👎 krajina", "btn_city": "👎 mesto", "btn_stay": "👎 ubytovanie", "btn_out": "👎 let tam", "btn_back": "👎 let späť", "btn_up": "👍 páči sa",
        "vac_price": " · ≈{p}€ za {n}, {src}",
        "vac_sfl": "   🛏 <a href=\"{url}\">Stayforlong</a> ≈{p}€{board} · {terms}",
        "vac_sfl_free": "bezplatné zrušenie do {d}, platba v ten deň", "vac_sfl_free_open": "bezplatné zrušenie, platba neskôr",
        "vac_sfl_deposit": "teraz {n}€ nevratne, zvyšok do {d}", "vac_sfl_deposit_open": "teraz {n}€ nevratne, zvyšok neskôr",
        "vac_sfl_now": "platba hneď, bez vrátenia",
        "vac_sfl_none": "   🛏 Stayforlong: sadzby s vašimi podmienkami platby a zrušenia nie sú",
        "board_ro": "bez stravy", "board_bb": "raňajky", "board_hb": "polpenzia", "board_fb": "plná penzia",
        "vac_booking": ", na Booking.com ≈{p}€",
        "vac_hotel_noprice": "🏨 <a href=\"{url}\">{name}</a> ({rating}): na tieto dni zatiaľ nie sú ceny",
        "vac_hotel_unknown": "🏨 <a href=\"{url}\">{name}</a>: hotel sme pre ceny nenašli, zadajte v nastaveniach jeho súčasný názov",
        "vac_flight": "   🛫 <a href=\"{url}\">{air}</a> {dest}, tam {o}, späť {r} · {p}€ pre všetkých",
        "vac_total": "   💶 <b>Spolu s letom ≈{t}€</b>",
        "vac_no_direct": "   🛫 priame lety do {dest} v tieto dni zatiaľ nie sú",
        "vac_cheaper": "   💸 lacnejšie, ale prídete o čas dovolenky: <a href=\"{url}\">{air}</a>, tam {o}, späť {r} · {p}€",
        "vac_shift_head": "   📅 Priame lety, ak posuniete dátumy:",
        "vac_shift": "   • <a href=\"{url}\">{a} - {b}</a>, {n}: {air}, tam {o}, späť {r} · {p}€",
        "vac_shift_hotel": "; hotel ≈{h}€ ({d}€ oproti vašim dátumom), spolu ≈{t}€",
        "vac_shift_noprice": "; ceny hotela na tieto dni zatiaľ nie sú",
        "vac_changed": "Zmenili sa ceny vašich hotelov. Úplný prehľad s letmi príde vo váš deň.",
        "vac_was": " (predtým {p}€)",
        "vac_suggest_head": "✨ Vybrali sme podľa vašich podmienok. Nie všetky hotely sú v prvej línii a v Španielsku mnohé nemajú vlastnú pláž (ležadlo na mestskej asi 20€ na deň): overte si to v karte hotela.",
        "vac_suggest": "🏨 <a href=\"{url}\">{name}</a>, {city}: {marks}, Booking {score} ({reviews} recenzií)",
        "vac_suggest_none": "✨ Podľa vašich podmienok výberu hotelov sme na tieto dni zatiaľ nič nenašli.",
        "aquapark": "aquapark", "all_inclusive": "all inclusive",
        "vac_flights": "Ďalšie priame lety v tieto dni:",
        "vac_option": "{a} - {b}, {who}", "vac_hotels": "Vaše hotely v tieto dni:", "vac_no_flights": "priame lety v tieto dni zatiaľ nie sú",
        "tickets": "letenky",
        "footer": "Sú to len odporúčania: rezervujete si sami, ceny sa môžu zmeniť. Nastavenia: {url}",
        "no_citizenship": "Zadajte v nastaveniach občianstvo, aby sme vynechali krajiny s vízami.",
        "days": ["po", "ut", "st", "št", "pi", "so", "ne"],
    },
    "en": {
        "title": "WE Weekends · {d}",
        "head": "Kiwi and hotel prices as of {d}. Total covers return flights for everyone, the stay for all nights and a transfer reserve (an estimate). Ryanair and Wizz Air often sell the same flights cheaper directly, compare before buying.",
        "head_ryanair": "Ryanair and hotel prices as of {d}. Flights of other airlines are not visible for now: their source does not answer. Total covers return flights for everyone, the stay for all nights and a transfer reserve (an estimate).",
        "head_aviasales": "Ryanair and hotel prices as of {d}. Prices of other airlines were found by Aviasales in the last two days and may have changed: check them by the link before buying. Total covers return flights for everyone, the stay for all nights and a transfer reserve (an estimate).",
        "ryanair_only": " (only Ryanair flights are visible for now)",
        "weekends": "Weekends", "solo": "solo", "family": "family", "diamonds": "Diamonds: flights without a hotel",
        "vacation": "Holiday", "wow": "Last-minute packages", "from": "from",
        "nights": "nights: {n}",
        "flight": "🛫 <a href=\"{url}\">{air}</a> {dest}, out {o}, back {r} · {p}€{who}",
        "who_family": " for everyone",
        "train": "🚆 <a href=\"{url}\">{trains}</a>, out {o}, back {r}{chg} · {p}€{who}",
        "train_chg": ", {n} changes",
        "car": "🚗 <a href=\"{url}\">{km} km, ≈{h} one way</a> · {fuel} there and back ≈{p}€",
        "car_note": "   ℹ no exact forecast is possible: many things change the consumption. We suggest adding 15% to the calculated price.",
        "fuel": {"petrol": "petrol", "diesel": "diesel", "electric": "electricity"},
        "hours": "{h} h {m} min",
        "approx_fare": " (estimated from the distance)",
        "vac_train": "   🚆 <a href=\"{url}\">{trains}</a>, out {o}, back {r}{chg} · {p}€ for everyone{approx}",
        "vac_car": "   🚗 <a href=\"{url}\">{km} km, ≈{h} one way</a> · {fuel} there and back ≈{p}€",
        "vac_no_train": "   🚆 no train route to this place was found",
        "vac_train_est": "   🚆 <a href=\"{url}\">train</a>: no timetable for these dates yet, estimated from the distance ≈{p}€ for everyone there and back",
        "vac_total_way": "   💶 <b>Total with the way there ≈{t}€</b>",
        "vac_no_home": "   🚗 set the address you leave from and your car's consumption in the settings",
        "vac_no_road": "   🚗 no road to this place could be found",
        "stay": "🏨 <a href=\"{url}\">{name}</a>{place} ({rating}) · {p}€ for {n}",
        "stay_rating": "TripAdvisor {r} of 5, {c} reviews",
        "stay_nights": {1: "night", 2: "nights", 5: "nights"},
        "watch_flights": "⚠ WE Weekends: the flight search returned nothing today. Check the flight source.",
        "watch_stays": "⚠ WE Weekends: an exact stay price was found for only {real} of {asked} trips, the rest are estimates. The hotel price source seems to have stopped answering.",
        "stay_approx": " · may differ with children",
        "compare": " · <a href=\"{url}\">all sellers</a>",
        "vac_alert": " 🎯 at or under your price of {p}€",
        "vac_flex": "Flexible dates: the best-priced {n} within {a} - {b}",
        "vac_flex_none": "No direct flights for that many nights in this period yet.",
        "watch_holiday": "⚠ WE Weekends: none of the {asked} tracked holiday hotels got a price today. The hotel price source seems to have stopped answering.",
        "stay_estimate": "🏨 stay ≈{p}€ for {n}: the usual price of a good hotel in the city, no exact one for these dates yet. <a href=\"{url}\">Options on Booking</a>",
        "stay_rating_guests": "Stayforlong {r} of 10, {c} reviews",
        "stay_rating_booking": "Booking {r} of 10, {c} reviews",
        "total_estimate": "💶 <b>Total ≈{t}€</b> with an estimated stay",
        "stay_none": "🏨 no stay price found: <a href=\"{url}\">options on Booking</a> for your dates",
        "transfer": "🚕 transfer both ways ~{x}€ (estimate)",
        "total": "💶 <b>Total {t}€</b>",
        "total_no_stay": "💶 <b>Flights and transfer {t}€</b>, stay extra",
        "total_diamond": "💶 <b>{t}€ for both flights</b>",
        "party": " for {a} adults{k}",
        "party_kids": " + {n} kids",
        "new": " · new", "cheaper": " · {x}% cheaper than usual",
        "weather_f": "🌤 forecast: up to {t}°C, rainy days {r} of {n}",
        "weather_y": "🌡 these days last year: up to {t}°C, rainy days {r} of {n}",
        "entry": {"evisa": "🛂 e-visa needed", "on_arrival": "🛂 visa on arrival", "eta": "🛂 travel authorisation needed in advance", "residence": "🛂 visa-free with an EU residence permit", "unknown": ""},
        "lost": "Workdays lost: {n}",
        "school": "school days missed: {n}",
        "slots": {"morning": "early morning departure", "evening_before": "leaves in the evening after work", "midday": "daytime departure", "day_lost": "late departure, the day goes on travel",
                  "before_work": "lands in the morning, straight to work", "evening": "back in the evening", "afternoon": "back in the afternoon", "ret_day_lost": "back in the morning, the last day goes on travel"},
        "btn_country": "👎 country", "btn_city": "👎 city", "btn_stay": "👎 stay", "btn_out": "👎 outbound", "btn_back": "👎 return flight", "btn_up": "👍 like",
        "vac_price": " · ≈{p}€ for {n}, {src}",
        "vac_sfl": "   🛏 <a href=\"{url}\">Stayforlong</a> ≈{p}€{board} · {terms}",
        "vac_sfl_free": "free cancellation until {d}, paid then", "vac_sfl_free_open": "free cancellation, paid later",
        "vac_sfl_deposit": "{n}€ now, non-refundable, the rest by {d}", "vac_sfl_deposit_open": "{n}€ now, non-refundable, the rest later",
        "vac_sfl_now": "paid at once, non-refundable",
        "vac_sfl_none": "   🛏 Stayforlong: no rates with your payment and cancellation terms",
        "board_ro": "room only", "board_bb": "breakfast", "board_hb": "half board", "board_fb": "full board",
        "vac_booking": ", on Booking.com ≈{p}€",
        "vac_hotel_noprice": "🏨 <a href=\"{url}\">{name}</a> ({rating}): no prices for these dates yet",
        "vac_hotel_unknown": "🏨 <a href=\"{url}\">{name}</a>: we could not find this hotel for prices, enter its current name in the settings",
        "vac_flight": "   🛫 <a href=\"{url}\">{air}</a> {dest}, out {o}, back {r} · {p}€ for everyone",
        "vac_total": "   💶 <b>Total with flights ≈{t}€</b>",
        "vac_no_direct": "   🛫 no direct flights to {dest} on these dates yet",
        "vac_cheaper": "   💸 cheaper, but costs holiday time: <a href=\"{url}\">{air}</a>, out {o}, back {r} · {p}€",
        "vac_shift_head": "   📅 Direct flights if you move the dates:",
        "vac_shift": "   • <a href=\"{url}\">{a} - {b}</a>, {n}: {air}, out {o}, back {r} · {p}€",
        "vac_shift_hotel": "; hotel ≈{h}€ ({d}€ vs your dates), total ≈{t}€",
        "vac_shift_noprice": "; no hotel prices for these dates yet",
        "vac_changed": "Prices of your hotels changed. The full summary with flights comes on your day.",
        "vac_was": " (was {p}€)",
        "vac_suggest_head": "✨ Picked by your rules. Not every hotel is on the seafront, and in Spain many have no beach of their own (a public-beach sunbed is about 20€ a day): check the hotel page.",
        "vac_suggest": "🏨 <a href=\"{url}\">{name}</a>, {city}: {marks}, Booking {score} ({reviews} reviews)",
        "vac_suggest_none": "✨ Nothing matches your hotel rules on these dates yet.",
        "aquapark": "water park", "all_inclusive": "all inclusive",
        "vac_flights": "Other direct flights on these dates:",
        "vac_option": "{a} - {b}, {who}", "vac_hotels": "Your hotels on these dates:", "vac_no_flights": "no direct flights on these dates yet",
        "tickets": "tickets",
        "footer": "Recommendations only: you book yourself, prices may change. Settings: {url}",
        "no_citizenship": "Set your citizenship in the settings to skip countries that need a visa.",
        "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    },
}


@lru_cache(maxsize=1)
def _countries() -> dict:
    return json.loads((DATA / "countries.json").read_text(encoding="utf-8"))


def country_name(code: str, lang: str) -> str:
    return _countries().get(lang, {}).get(code, code)


def place_name(pid: str, lang: str) -> str:
    place = GEO.get("places", {}).get(pid) or {}
    return place.get(lang) or place.get("en") or ""


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def flag(country: str) -> str:
    if len(country) != 2 or not country.isalpha():
        return "🌍"
    return "".join(chr(0x1F1E6 + ord(ch) - 65) for ch in country.upper())


def _plural(forms: dict, lang: str, n: int) -> str:
    if lang == "ru":
        if n % 10 == 1 and n % 100 != 11:
            return forms[1]
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return forms[2]
        return forms[5]
    if lang == "sk":
        return forms[1] if n == 1 else forms[2] if 2 <= n <= 4 else forms[5]
    return forms[1] if n == 1 else forms[2]


def plural(lang: str, n: int) -> str:
    return _plural(TX[lang]["stay_nights"], lang, n)


def day(lang: str, d: date) -> str:
    return f"{d.day}.{d.month:02d} ({TX[lang]['days'][d.weekday()]})"


def when(lang: str, d: datetime) -> str:
    return f"{TX[lang]['days'][d.weekday()]} {d:%d.%m} {d:%H:%M}"


def party(lang: str, adults: int, kids: int) -> str:
    t = TX[lang]
    return t["party"].format(a=adults, k=t["party_kids"].format(n=kids) if kids else "")


def pieces(text: str, limit: int = 3900) -> list[str]:
    """A long message as several that Telegram takes (4096 characters at
    most), cut between lines, so a tag is never cut through and nothing is
    lost. A single line longer than the limit loses its markup and its end."""
    out, part = [], ""
    for line in text.split("\n"):
        if len(line) > limit:
            line = re.sub(r"<[^>]*>", "", line)[:limit]
        if part and len(part) + 1 + len(line) > limit:
            out.append(part)
            part = line
        else:
            part = f"{part}\n{line}" if part else line
    if part:
        out.append(part)
    return out


def duration(lang: str, hours: float) -> str:
    h, m = divmod(round(hours * 60), 60)
    return TX[lang]["hours"].format(h=h, m=m)


def item_text(lang: str, c: Candidate, city_name: str, adults: int = 1, kids: int = 0, new: bool = True) -> str:
    t = TX[lang]
    it = c.it
    icon = "💎" if c.mode == "diamond" else ("🌊" if "sea" in c.tags else "⛰" if "mountains" in c.tags else "🏙")
    lines = [f"{icon} <b>{e(city_name)}, {e(country_name(it.country, lang))}</b>  {e(day(lang, it.depart.date()))} - {e(day(lang, it.back.date()))}, {t['nights'].format(n=it.nights)}"]
    out = f"{it.depart:%H:%M}→{it.arrive:%H:%M}"
    back = f"{it.ret_depart:%H:%M}→{it.back:%H:%M}"
    url = it.url if it.url.startswith("https://") else "https://www.kiwi.com/"
    who = t["who_family"] if c.mode == "family" else ""
    if it.mode == "train":
        chg = t["train_chg"].format(n=it.changes) if it.changes not in ("", "0/0") else ""
        lines.append(t["train"].format(url=e(url), trains=e(it.airline or "ÖBB"), o=e(out), r=e(back), chg=e(chg), p=round(c.flight_price), who=who)
                     + (t["approx_fare"] if it.approx else ""))
    elif it.mode == "car":
        lines.append(t["car"].format(url=e(url), km=round(it.km), h=e(duration(lang, it.hours)), fuel=e(t["fuel"].get(it.airline, it.airline)),
                                     p=round(c.flight_price)))
        lines.append(t["car_note"].strip())
    else:
        lines.append(t["flight"].format(url=e(url), air=e(it.airline or t["tickets"]), dest=e(it.dest), o=e(out), r=e(back), p=round(c.flight_price), who=who))
    if c.mode != "diamond":
        if c.hotel_source == "estimate":
            lines.append(t["stay_estimate"].format(url=e(c.hotel_url), p=round(c.hotel_price or 0), n=f"{it.nights} {plural(lang, it.nights)}"))
        elif c.hotel_price is not None:
            if c.hotel_source == "stayforlong":
                rating = t["stay_rating_guests"].format(r=f"{c.hotel_rating or 0:.1f}", c=c.hotel_reviews or 0)
            elif c.hotel_source == "booking":
                rating = t["stay_rating_booking"].format(r=f"{c.hotel_rating or 0:.1f}", c=c.hotel_reviews or 0)
            else:
                rating = t["stay_rating"].format(r=f"{(c.hotel_rating or 0) / 2:.1f}", c=c.hotel_reviews or 0)
            place = f", {e(place_name(c.hotel_place, lang))}" if c.hotel_place else ""
            line = t["stay"].format(url=e(c.hotel_url), name=e(c.hotel_name), place=place, rating=e(rating),
                                    p=round(c.hotel_price), n=f"{it.nights} {plural(lang, it.nights)}")
            if c.hotel_seller:
                line += f", {e(c.hotel_seller)}"
            if c.hotel_approx:
                line += t["stay_approx"]
            if c.hotel_compare:
                line += t["compare"].format(url=e(c.hotel_compare))
            lines.append(line)
        else:
            lines.append(t["stay_none"].format(url=e(c.hotel_url)))
        if c.transfer:
            lines.append(t["transfer"].format(x=round(c.transfer)))
    if c.weather:
        lines.append(t["weather_f" if c.weather.forecast else "weather_y"].format(t=round(c.weather.tmax), r=c.weather.rain_days, n=c.weather.days))
    if t["entry"].get(c.entry):
        lines.append(t["entry"][c.entry])
    who_total = party(lang, adults, kids) if c.mode == "family" else ""
    if c.mode == "diamond":
        total = t["total_diamond"].format(t=round(c.flight_price))
    elif c.hotel_source == "estimate":
        total = t["total_estimate"].format(t=round(c.total)) + who_total
    elif c.hotel_price is not None:
        total = t["total"].format(t=round(c.total)) + who_total
    else:
        total = t["total_no_stay"].format(t=round(c.total))
    if c.usual and it.price < c.usual * 0.9:  # one adult's fare on both sides
        total += t["cheaper"].format(x=round(100 * (1 - it.price / c.usual)))
    elif new:
        total += t["new"]
    lines.append(total)
    facts = [t["lost"].format(n=c.workdays_lost), t["slots"][c.out_slot],
             t["slots"]["ret_day_lost" if c.ret_slot == "day_lost" else c.ret_slot]]
    if c.mode == "family" and c.school_days_lost:
        facts.append(t["school"].format(n=c.school_days_lost))
    lines.append("; ".join(facts))
    return "\n".join(lines)


def buttons(lang: str, ids: dict[str, str], mode: str) -> list[list[dict]]:
    """ids maps an aspect (country, city, stay, out, back) to its stored
    button id. Outbound and return flights are separate signals."""
    t = TX[lang]
    down = lambda key: {"text": t[f"btn_{key}"], "callback_data": f"r:{ids[key]}:-1"}  # noqa: E731
    row1 = [down("country"), down("city")]
    if mode != "diamond" and "stay" in ids:
        row1.append(down("stay"))
    return [row1, [down("out"), down("back")], [{"text": t["btn_up"], "callback_data": f"r:{ids['city']}:1"}]]
