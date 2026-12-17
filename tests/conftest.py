import os

# Importing app.main builds a module-level app; keep it off disk during tests.
os.environ.setdefault("DATABASE_PATH", ":memory:")
os.environ["LLM_MODE"] = "scripted"

import pytest

from app.agent import Agent
from app.catalog import Catalog
from app.llm import ScriptedLLM
from app.store import Store
from app.tools import ToolExecutor


@pytest.fixture
def store():
    return Store()


@pytest.fixture
def catalog():
    return Catalog.load()


@pytest.fixture
def executor(store, catalog):
    return ToolExecutor(store, catalog)


@pytest.fixture
def make_agent(store, catalog):
    def _make(scripts):
        return Agent(store, catalog, ScriptedLLM(scripts))
    return _make
