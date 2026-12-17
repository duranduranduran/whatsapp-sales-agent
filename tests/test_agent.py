import pytest

from app.llm import LLMResponse
from app.prompt import state_of
from app.state import State


def test_state_is_injected_fresh_on_every_model_call(make_agent):
    scripts = {"c": [[
        {"tool": "search_catalog", "input": {"query": "earbuds"}},
        {"tool": "create_order", "input": {"items": [{"sku": "EB-100", "quantity": 1}]}},
        {"say": "Name and address?"},
    ]]}
    agent = make_agent(scripts)
    agent.handle_text("c", "earbuds please")
    seen = [state_of(s) for s in agent.llm.systems_seen]
    # Each call sees the state produced by the previous tool, within one turn.
    assert seen == [State.BROWSING, State.QUOTING, State.COLLECTING_DETAILS]
    assert '"sku": "EB-100"' in agent.llm.systems_seen[-1]


def test_tool_errors_are_returned_to_the_model_not_hidden(make_agent):
    agent = make_agent({"c": [[
        {"tool": "create_order", "input": {"items": [{"sku": "EB-100", "quantity": 1}]}},
        {"say": "Let me look that up first."},
    ]]})
    result = agent.handle_text("c", "one earbuds")
    assert [o.ok for o in result.tool_outcomes] == [False]
    assert result.state == State.BROWSING


def test_escalated_conversation_gets_no_bot_reply(make_agent):
    agent = make_agent({"c": [[{"tool": "request_human", "input": {"reason": "x"}}, {"say": "Connecting you."}], []]})
    agent.handle_text("c", "human please")
    result = agent.handle_text("c", "hello?")
    assert result.replies == [] and result.state == State.ESCALATED


def test_step_cap_hands_off(make_agent):
    loop = [{"tool": "search_catalog", "input": {"query": "x"}}] * 10
    agent = make_agent({"c": [loop]})
    result = agent.handle_text("c", "hi")
    assert result.state == State.ESCALATED
    assert result.replies  # the customer is told a person will follow up


def test_verify_payment_is_code_written_and_guarded(make_agent):
    agent = make_agent({"c": [[{"say": "hi"}]]})
    agent.handle_text("c", "hi")
    with pytest.raises(ValueError):
        agent.verify_payment("c")


def test_refusal_from_model_escalates(make_agent):
    agent = make_agent({})
    agent.llm.complete = lambda **kw: LLMResponse(text="", tool_calls=[], assistant_content=[], refused=True)
    result = agent.handle_text("c", "hola, necesito ayuda")
    assert result.state == State.ESCALATED
    assert "equipo" in result.replies[0]  # handoff in the customer's language
