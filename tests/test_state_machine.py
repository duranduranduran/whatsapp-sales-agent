import pytest

from app.state import TRANSITIONS, State, can_transition


def test_happy_path_is_allowed():
    path = [State.BROWSING, State.QUOTING, State.COLLECTING_DETAILS, State.AWAITING_PAYMENT, State.CONFIRMED]
    for a, b in zip(path, path[1:]):
        assert can_transition(a, b)


@pytest.mark.parametrize("state", [s for s in State if s != State.ESCALATED])
def test_escalation_reachable_from_every_state(state):
    assert can_transition(state, State.ESCALATED)


def test_staying_in_place_is_always_allowed():
    for s in State:
        assert can_transition(s, s)


@pytest.mark.parametrize("a,b", [
    (State.BROWSING, State.COLLECTING_DETAILS),   # no ordering before quoting
    (State.BROWSING, State.CONFIRMED),
    (State.QUOTING, State.CONFIRMED),             # no confirmation without payment step
    (State.COLLECTING_DETAILS, State.CONFIRMED),
    (State.CONFIRMED, State.COLLECTING_DETAILS),  # confirmed orders are frozen
    (State.ESCALATED, State.BROWSING),            # the bot can't take a chat back
])
def test_forbidden_transitions(a, b):
    assert not can_transition(a, b)


def test_only_awaiting_payment_can_reach_confirmed():
    sources = {s for s, targets in TRANSITIONS.items() if State.CONFIRMED in targets}
    assert sources == {State.AWAITING_PAYMENT}
