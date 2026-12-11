from roofing_demo.agent import Conversation


def test_booking_requires_new_user_turn_after_delivered_review():
    call = Conversation(turn=1)
    call.set_offer("first")
    call.observe("assistant", interrupted=True, has_text=True)
    call.observe("user", interrupted=False, has_text=True)
    assert not call.can_book("first")
    call.observe("assistant", interrupted=False, has_text=True)
    assert not call.can_book("first")
    call.observe("user", interrupted=False, has_text=True)
    assert call.can_book("first")
    call.set_offer("replacement")
    assert not call.can_book("first")
    assert not call.can_book("replacement")
