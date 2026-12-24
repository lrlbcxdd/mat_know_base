import pytest


@pytest.fixture(autouse=True)
def isolated_usage_ledger(tmp_path, monkeypatch):
    """Synthetic model tests must never create real accounting records."""
    monkeypatch.setenv("MKB_COST_LEDGER_PATH", str(tmp_path / "usage.sqlite3"))
    monkeypatch.setenv("MKB_AGENT_TRACE_DIR", str(tmp_path / "agent_traces"))
