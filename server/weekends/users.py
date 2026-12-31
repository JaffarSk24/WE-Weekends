"""Account operations shared by the web API and the bot."""
from __future__ import annotations

import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .db import Database
from .models import UserSettings, load_settings

TZ = ZoneInfo("Europe/Bratislava")
ASKS_A_DAY = 3  # digests on request: one that found something, or this many that did not


class VersionConflict(Exception):
    pass


class Users:
    def __init__(self, db: Database, max_active: int) -> None:
        self.db = db
        self.max_active = max_active

    def get(self, chat_id: int) -> dict | None:
        with self.db.tx() as con:
            row = con.execute("SELECT * FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
            if row is None:
                return None
            position = None
            if row["status"] == "waitlist":
                position = con.execute(
                    "SELECT COUNT(*) FROM users WHERE status = 'waitlist' AND created_at <= ?",
                    (row["created_at"],),
                ).fetchone()[0]
        settings = UserSettings()
        if row["settings"]:
            settings = load_settings(row["settings"])  # what no longer passes is taken out, the rest stays
        return {
            "status": row["status"],
            "waitlist_position": position,
            "paused": bool(row["paused"]),
            "now": self.ask_state(chat_id),
            "lang": row["lang"],
            "version": row["version"],
            "configured": bool(row["settings"]),
            "settings": json.loads(settings.model_dump_json()),
        }

    def save(self, chat_id: int, version: int, lang: str, settings: UserSettings) -> int:
        now = int(time.time())
        payload = settings.model_dump_json()
        with self.db.tx() as con:
            cur = con.execute(
                "UPDATE users SET settings = ?, lang = ?, version = version + 1, updated_at = ? WHERE chat_id = ? AND version = ?",
                (payload, lang, now, chat_id, version),
            )
            if cur.rowcount != 1:
                raise VersionConflict()
        return version + 1

    def track_hotel(self, chat_id: int, url: str, trip_id: str = "") -> str:
        """Adds a hotel to the tracked ones of a trip (the first one when the
        trip is not known), as the page would: added, known (already there),
        full (ten at most) or missing."""
        with self.db.tx() as con:
            row = con.execute("SELECT settings FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
            if row is None or not row["settings"]:
                return "missing"
            settings = load_settings(row["settings"])
            trips = settings.blocks.vacation.trips
            trip = next((x for x in trips if x.id == trip_id), trips[0] if trips else None)
            if trip is None:
                return "missing"
            if url in trip.hotels:
                return "known"
            if len(trip.hotels) >= 10:
                return "full"
            data = json.loads(settings.model_dump_json())
            next(x for x in data["blocks"]["vacation"]["trips"] if x["id"] == trip.id)["hotels"].append(url)
            payload = UserSettings.model_validate(data).model_dump_json()  # the same checks a save from the page passes
            con.execute("UPDATE users SET settings = ?, version = version + 1, updated_at = ? WHERE chat_id = ?", (payload, int(time.time()), chat_id))
        return "added"

    def set_paused(self, chat_id: int, paused: bool, now: datetime | None = None) -> bool:
        """Stops or resumes the search. After a resume the next digest comes
        at its usual hour: one whose hour passed while the search was stopped
        is not sent late."""
        now = now or datetime.now(TZ)
        with self.db.tx() as con:
            row = con.execute("SELECT paused, settings FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
            if row and row["paused"] and not paused and row["settings"] and now.hour >= load_settings(row["settings"]).digest.hour:
                con.execute("INSERT OR IGNORE INTO digests VALUES (?, ?, ?, 0)", (chat_id, now.date().isoformat(), int(now.timestamp())))
            cur = con.execute(
                "UPDATE users SET paused = ?, updated_at = ? WHERE chat_id = ?",
                (int(paused), int(time.time()), chat_id),
            )
            return cur.rowcount == 1

    # a digest on request: the page or the bot asks, the engine answers
    def ask_state(self, chat_id: int, now: datetime | None = None) -> str:
        """ready, pending (asked, not answered yet) or done (used up for today)."""
        day = (now or datetime.now(TZ)).date().isoformat()
        with self.db.tx() as con:
            row = con.execute("SELECT * FROM asks WHERE chat_id = ?", (chat_id,)).fetchone()
        if row is None:
            return "ready"
        if row["pending"]:
            return "pending"
        return "done" if row["day"] == day and (row["found"] or row["runs"] >= ASKS_A_DAY) else "ready"

    def ask_now(self, chat_id: int, now: datetime | None = None) -> str:
        """Asks for a digest right away: asked, or why not (missing settings,
        waitlist, stopped, pending, done)."""
        user = self.get(chat_id)
        if user is None or not user["configured"]:
            return "missing"
        if user["status"] != "active":
            return "waitlist"
        if user["paused"]:
            return "stopped"
        state = self.ask_state(chat_id, now)
        if state != "ready":
            return state
        day = (now or datetime.now(TZ)).date().isoformat()
        with self.db.tx() as con:
            con.execute("INSERT INTO asks VALUES (?, ?, 0, 0, 1) ON CONFLICT (chat_id) DO UPDATE SET pending = 1,"
                        " runs = CASE WHEN day = excluded.day THEN runs ELSE 0 END, found = 0, day = excluded.day", (chat_id, day))
        return "asked"

    def asked(self) -> list[int]:
        with self.db.tx() as con:
            return [r["chat_id"] for r in con.execute("SELECT chat_id FROM asks WHERE pending = 1 ORDER BY rowid")]

    def answered(self, chat_id: int, found: int, run: bool = True) -> None:
        """The request is dealt with. Without a run (the search was stopped
        meanwhile) it does not count."""
        with self.db.tx() as con:
            con.execute("UPDATE asks SET pending = 0, runs = runs + ?, found = ? WHERE chat_id = ?", (int(run), found, chat_id))

    def set_lang(self, chat_id: int, lang: str) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE users SET lang = ? WHERE chat_id = ?", (lang, chat_id))

    def delete(self, chat_id: int) -> bool:
        with self.db.tx() as con:
            cur = con.execute("DELETE FROM users WHERE chat_id = ?", (chat_id,))
            con.execute("DELETE FROM logins WHERE chat_id = ?", (chat_id,))
            # What the engine keeps about the user goes too: ratings, what was
            # sent, the buttons of old digests. Its tables exist once it has run.
            tables = {r["name"] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table, sql in (("sent", "DELETE FROM sent WHERE chat_id = ?"), ("ratings", "DELETE FROM ratings WHERE chat_id = ?"),
                               ("digests", "DELETE FROM digests WHERE chat_id = ?"), ("buttons", "DELETE FROM buttons WHERE chat_id = ?")):
                if table in tables:
                    con.execute(sql, (chat_id,))
            return cur.rowcount == 1

    def promote_waitlist(self) -> list[tuple[int, str]]:
        """Moves the oldest waitlisted users into free active slots and
        returns them so the bot can tell them."""
        with self.db.tx() as con:
            active = con.execute("SELECT COUNT(*) FROM users WHERE status = 'active'").fetchone()[0]
            free = self.max_active - active
            if free <= 0:
                return []
            rows = con.execute(
                "SELECT chat_id, lang FROM users WHERE status = 'waitlist' ORDER BY created_at LIMIT ?",
                (free,),
            ).fetchall()
            for row in rows:
                con.execute("UPDATE users SET status = 'active' WHERE chat_id = ?", (row["chat_id"],))
        return [(int(r["chat_id"]), r["lang"]) for r in rows]

    def stats(self) -> dict:
        with self.db.tx() as con:
            rows = con.execute("SELECT status, paused, COUNT(*) AS n FROM users GROUP BY status, paused").fetchall()
            configured = con.execute("SELECT COUNT(*) FROM users WHERE settings != ''").fetchone()[0]
            sessions = con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        out = {"active": 0, "waitlist": 0, "paused": 0, "configured": configured, "sessions": sessions}
        for row in rows:
            out[row["status"]] += row["n"]
            if row["paused"]:
                out["paused"] += row["n"]
        return out
