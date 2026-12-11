import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from roofing_demo.booking import BookingStore


@pytest.fixture
def store(tmp_path):
    return BookingStore(tmp_path / "demo.sqlite3")


def setup_session(store, **kwargs):
    return store.create_session(**kwargs)["id"]


def test_new_calls_share_availability_after_store_reopens(store):
    first = setup_session(store, shared_calendar=True)
    slot = store.availability(first)["slots"][0]
    offer = make_offer(store, first, slot["slot_id"])
    assert store.book(first, offer["offer_id"], 3)["status"] == "booked"

    reopened = BookingStore(store.path)
    second = setup_session(reopened, shared_calendar=True)
    assert slot not in reopened.availability(second)["slots"]
    assert make_offer(reopened, second, slot["slot_id"])["status"] == "slot_unavailable"

    evaluation = setup_session(reopened)
    assert len(reopened.availability(evaluation)["slots"]) == 3


def make_offer(store, session_id, slot_id="slot-1", turn=2, address="14 Oak Lane"):
    return store.offer(session_id, slot_id, address, "replacement", turn)


def test_persists_confirmed_booking_and_replays_same_receipt(store):
    session = setup_session(store)
    offer = make_offer(store, session)
    booking = store.book(session, offer["offer_id"], 3)
    assert booking["status"] == "booked"
    assert booking["address"] == "14 Oak Lane"
    assert booking["slot_id"] == "slot-1"
    assert store.book(session, offer["offer_id"], 3) == booking
    assert store.snapshot(session)["booking"] == booking
    assert (
        sum(event["kind"] == "booked" for event in store.snapshot(session)["events"])
        == 1
    )


def test_same_turn_and_stale_offer_cannot_book(store):
    session = setup_session(store)
    first = make_offer(store, session)
    assert store.book(session, first["offer_id"], 2)["status"] == "needs_confirmation"
    revised = make_offer(store, session, "slot-2", turn=3)
    assert store.book(session, first["offer_id"], 4)["status"] == "stale_offer"
    assert store.snapshot(session)["booking"] is None
    assert store.book(session, revised["offer_id"], 4)["slot_id"] == "slot-2"


def test_only_one_attempt_can_take_tied_slot(store):
    first = setup_session(store)
    second = setup_session(store, fixture_id=store.snapshot(first)["fixture_id"])
    prepared = [make_offer(store, session)["offer_id"] for session in (first, second)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda pair: store.book(*pair, 3), zip((first, second), prepared))
        )
    assert sorted(result["status"] for result in results) == [
        "booked",
        "slot_unavailable",
    ]
    conflict = next(
        result for result in results if result["status"] == "slot_unavailable"
    )
    assert [slot["slot_id"] for slot in conflict["slots"]] == ["slot-2", "slot-3"]


def test_failed_write_does_not_create_receipt(store):
    session = setup_session(store)
    offer = make_offer(store, session)
    with sqlite3.connect(store.path) as connection:
        connection.execute("""
            CREATE TRIGGER reject_booking BEFORE INSERT ON bookings
            BEGIN SELECT RAISE(ABORT, 'test write failure'); END
        """)
    assert store.book(session, offer["offer_id"], 3)["status"] == "write_failed"
    assert store.snapshot(session)["booking"] is None


def test_unchanged_offer_remains_current_and_invalid_change_preserves_it(store):
    session = setup_session(store)
    original = make_offer(store, session)
    assert make_offer(store, session, turn=3) == original
    assert (
        make_offer(store, session, slot_id="invalid", turn=3)["status"]
        == "slot_unavailable"
    )
    assert store.book(session, original["offer_id"], 3)["status"] == "booked"


def test_booking_tool_checks_service_area(store):
    session = setup_session(store)
    result = store.offer(
        session, "slot-1", "14 Oak Lane", "repair", 1, zip_code="10001"
    )
    assert result["status"] == "outside_service_area"
    assert store.snapshot(session)["booking"] is None
