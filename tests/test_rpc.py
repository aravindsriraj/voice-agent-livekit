import json

from roofing_demo.booking import BookingStore
from roofing_demo.server import perform_booking_request


def test_booking_rpc_requires_the_session_capability(tmp_path):
    store = BookingStore(tmp_path / "calendar.sqlite3")
    session = store.create_session()["id"]
    request = {
        "action": "offer",
        "slot_id": "slot-1",
        "address": "14 Oak Lane",
        "project": "replacement",
        "zip_code": "78704",
        "turn": 1,
    }
    rejected = perform_booking_request(
        store, session, "room-secret", json.dumps(request)
    )
    assert rejected["status"] == "unauthorized"
    assert len(store.snapshot(session)["events"]) == 1
    accepted = perform_booking_request(
        store, session, "room-secret", json.dumps({**request, "token": "room-secret"})
    )
    assert accepted["status"] == "offer_ready"


def test_booking_rpc_rejects_untyped_action(tmp_path):
    store = BookingStore(tmp_path / "calendar.sqlite3")
    session = store.create_session()["id"]
    request = json.dumps({"token": "room-secret", "action": "book", "offer_id": "demo"})
    assert perform_booking_request(store, session, "room-secret", request) == {
        "status": "invalid_request"
    }
