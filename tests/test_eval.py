from scripts.evaluate_audio import SCENARIOS, matches_spoken_visit, score


def test_spoken_confirmation_checks_day_and_time():
    visit = "2026-12-14T10:00:00-06:00"
    assert matches_spoken_visit("You're booked for Monday at 10 00 AM.", visit)
    assert matches_spoken_visit("You're booked for Monday at ten a.m.", visit)
    assert not matches_spoken_visit("You're booked for Monday at 2 PM.", visit)
    assert not matches_spoken_visit("You're booked for Tuesday at 10:00 AM.", visit)


def test_eval_rejects_the_wrong_house_number():
    checks = score(
        SCENARIOS["happy_path"],
        {
            "slot_id": "slot-1",
            "project": "replacement",
            "address": "41 Oak Lane",
            "zip_code": "78704",
            "starts_at": "2026-12-14T10:00:00-06:00",
        },
        ["booked"],
        {"received_audio_frames": 1},
        "You're booked for Monday at 10 AM.",
        "",
    )
    assert not checks["correct_address_persisted"]
    assert checks["correct_spoken_day_and_time"]
