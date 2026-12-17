"""Load YAML conversation cases (evals/cases/*.yaml) as ScriptedLLM scripts.

A case is a list of steps. Inbound steps (`user` or `image`) are customer
messages and carry the `llm` steps the scripted model replays for that turn;
`staff` steps are staff actions (e.g. verify_payment) and are not model turns.
"""

from pathlib import Path

import yaml

CASES_DIR = Path(__file__).resolve().parent.parent / "evals" / "cases"


def load_case(path: Path) -> dict:
    case = yaml.safe_load(path.read_text())
    case.setdefault("id", path.stem)
    return case


def load_cases(directory: Path = CASES_DIR) -> list[dict]:
    return [load_case(p) for p in sorted(directory.glob("*.yaml"))]


def script_for(case: dict) -> list[list[dict]]:
    """One entry per inbound customer message, in order."""
    return [step.get("llm", []) for step in case["turns"] if "user" in step or "image" in step]
