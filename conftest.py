# Its presence makes pytest put the project root on sys.path, so tests can import backend, models, etc.
import pytest

from backend import config


@pytest.fixture(autouse=True)
def pilot_running(monkeypatch):
    """The live app ships with the pilot finished; the tests exercise the study loop, so they run as if it were open."""
    monkeypatch.setattr(config, "PILOT_OVER", False)
