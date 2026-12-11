"""Transactional demo calendar and booking journal."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
DEMO_CALENDAR = "summit-demo-calendar"
ALLOWED_ZIPS = frozenset({"78702", "78704", "78745"})
LEAD = {"name": "Alex Morgan", "request": "Roofing estimate", "zip_code": "78704"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, fixture_id TEXT NOT NULL, offer TEXT
);
CREATE TABLE IF NOT EXISTS slots (
    fixture_id TEXT NOT NULL, id TEXT NOT NULL, starts_at TEXT NOT NULL,
    PRIMARY KEY (fixture_id, id)
);
CREATE TABLE IF NOT EXISTS bookings (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id), fixture_id TEXT NOT NULL,
    slot_id TEXT NOT NULL, offer_id TEXT NOT NULL, receipt TEXT NOT NULL,
    UNIQUE (fixture_id, slot_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    kind TEXT NOT NULL, data TEXT NOT NULL
);
"""


def demo_slots():
    day = datetime.now(CENTRAL).date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return [
        (f"slot-{index}", datetime(day.year, day.month, day.day, hour, tzinfo=CENTRAL))
        for index, hour in enumerate((10, 14, 16), start=1)
    ]


def slot_details(slot):
    starts_at = datetime.fromisoformat(slot["starts_at"])
    return {
        "slot_id": slot["id"],
        "starts_at": slot["starts_at"],
        "label": starts_at.strftime("%A, %B %d at %I:%M %p Central").replace(" 0", " "),
    }


class BookingStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _session(db, session_id):
        return db.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()

    @staticmethod
    def _event(db, session_id, kind, data):
        db.execute(
            "INSERT INTO events(session_id, kind, data) VALUES (?, ?, ?)",
            (session_id, kind, json.dumps(data)),
        )

    @staticmethod
    def _result(db, session_id, status, **fields):
        result = {"status": status, **fields}
        BookingStore._event(db, session_id, status, result)
        return result

    def create_session(self, *, fixture_id=None, shared_calendar=False):
        session_id = uuid4().hex
        with self._connection(write=True) as db:
            if fixture_id is None:
                fixture_id = DEMO_CALENDAR if shared_calendar else uuid4().hex
                db.executemany(
                    "INSERT OR IGNORE INTO slots VALUES (?, ?, ?)",
                    [
                        (
                            fixture_id,
                            f"{when:%Y%m%d-%H%M}" if shared_calendar else key,
                            when.isoformat(),
                        )
                        for key, when in demo_slots()
                    ],
                )
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, NULL)", (session_id, fixture_id)
            )
            self._event(db, session_id, "lead_received", LEAD)
        return self.snapshot(session_id)

    @staticmethod
    def _open_slots(db, fixture_id):
        rows = db.execute(
            """SELECT slots.id, slots.starts_at FROM slots
                LEFT JOIN bookings
                  ON bookings.fixture_id = slots.fixture_id AND bookings.slot_id = slots.id
                WHERE slots.fixture_id = ? AND slots.starts_at > ?
                  AND bookings.slot_id IS NULL ORDER BY starts_at""",
            (fixture_id, datetime.now(CENTRAL).isoformat()),
        )
        return [slot_details(row) for row in rows]

    def availability(self, session_id):
        with self._connection(write=True) as db:
            session = self._session(db, session_id)
            if session is None:
                return {"status": "unknown_session"}
            return self._result(
                db,
                session_id,
                "availability",
                slots=self._open_slots(db, session["fixture_id"]),
            )

    def offer(self, session_id, slot_id, address, project, turn, *, zip_code="78704"):
        address = " ".join(address.split())
        with self._connection(write=True) as db:
            session = self._session(db, session_id)
            if session is None:
                return {"status": "unknown_session"}
            if db.execute(
                "SELECT 1 FROM bookings WHERE session_id = ?", (session_id,)
            ).fetchone():
                return self._result(db, session_id, "already_booked")
            if zip_code not in ALLOWED_ZIPS:
                db.execute(
                    "UPDATE sessions SET offer = NULL WHERE id = ?", (session_id,)
                )
                return self._result(db, session_id, "outside_service_area")
            if (
                not address
                or len(address) > 150
                or project not in {"repair", "replacement", "inspection"}
            ):
                return self._result(db, session_id, "invalid_details")
            slot = db.execute(
                """SELECT id, starts_at FROM slots WHERE fixture_id = ? AND id = ? AND starts_at > ?
                AND NOT EXISTS (SELECT 1 FROM bookings WHERE fixture_id = ? AND slot_id = ?)""",
                (
                    session["fixture_id"],
                    slot_id,
                    datetime.now(CENTRAL).isoformat(),
                    session["fixture_id"],
                    slot_id,
                ),
            ).fetchone()
            if slot is None:
                return self._result(db, session_id, "slot_unavailable")
            details = {
                **slot_details(slot),
                "address": address,
                "zip_code": zip_code,
                "project": project,
            }
            if session["offer"]:
                existing = json.loads(session["offer"])
                if all(existing[key] == value for key, value in details.items()):
                    return existing
            result = self._result(
                db,
                session_id,
                "offer_ready",
                offer_id=uuid4().hex,
                review_turn=turn,
                **details,
            )
            db.execute(
                "UPDATE sessions SET offer = ? WHERE id = ?",
                (json.dumps(result), session_id),
            )
            return result

    def book(self, session_id, offer_id, turn):
        try:
            with self._connection(write=True) as db:
                session = self._session(db, session_id)
                if session is None:
                    return {"status": "unknown_session"}
                existing = db.execute(
                    "SELECT offer_id, receipt FROM bookings WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if existing:
                    if existing["offer_id"] == offer_id:
                        return json.loads(existing["receipt"])
                    return self._result(db, session_id, "already_booked")
                offer = json.loads(session["offer"]) if session["offer"] else None
                if not offer or offer["offer_id"] != offer_id:
                    return self._result(db, session_id, "stale_offer")
                if turn <= offer["review_turn"]:
                    return self._result(db, session_id, "needs_confirmation")
                if (
                    datetime.fromisoformat(offer["starts_at"]) <= datetime.now(CENTRAL)
                    or db.execute(
                        "SELECT 1 FROM bookings WHERE fixture_id = ? AND slot_id = ?",
                        (session["fixture_id"], offer["slot_id"]),
                    ).fetchone()
                ):
                    return self._result(
                        db,
                        session_id,
                        "slot_unavailable",
                        slots=self._open_slots(db, session["fixture_id"]),
                    )
                receipt = {
                    key: value
                    for key, value in offer.items()
                    if key not in {"status", "review_turn"}
                }
                receipt.update(
                    status="booked", confirmation_code=f"RF-{uuid4().hex[:6].upper()}"
                )
                db.execute(
                    "INSERT INTO bookings VALUES (?, ?, ?, ?, ?)",
                    (
                        session_id,
                        session["fixture_id"],
                        offer["slot_id"],
                        offer_id,
                        json.dumps(receipt),
                    ),
                )
                self._event(db, session_id, "booked", receipt)
                return receipt
        except sqlite3.Error:
            return {"status": "write_failed"}

    def snapshot(self, session_id):
        with self._connection() as db:
            session = self._session(db, session_id)
            if session is None:
                return None
            booking = db.execute(
                "SELECT receipt FROM bookings WHERE session_id = ?", (session_id,)
            ).fetchone()
            events = db.execute(
                "SELECT kind, data FROM events WHERE session_id = ? ORDER BY id",
                (session_id,),
            )
            return {
                "id": session_id,
                "fixture_id": session["fixture_id"],
                "lead": LEAD,
                "booking": json.loads(booking["receipt"]) if booking else None,
                "events": [
                    {"kind": row["kind"], "data": json.loads(row["data"])}
                    for row in events
                ],
            }
