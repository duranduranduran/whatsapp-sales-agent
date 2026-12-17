import pytest

from app.llm import ScriptedLLM
from app.scripts import load_cases, script_for
from evals.run import run_case

CASES = load_cases()


def test_case_count_and_languages():
    assert 20 <= len(CASES) <= 25
    assert sum(c.get("language") == "es" for c in CASES) >= 3


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_scripted_case(case):
    result = run_case(case, ScriptedLLM({case["customer"]: script_for(case)}))
    assert result.passed, result.failures
