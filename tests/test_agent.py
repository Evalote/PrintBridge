"""Pure-function tests for the agent (no printers or CUPS needed)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import printbridge_agent as agent  # noqa: E402


def test_sanitize_queue_name_is_cups_safe():
    q = agent.sanitize_queue_name("Front Desk / 2nd Floor!")
    assert q and all(c.isalnum() or c in "_-" for c in q)


def test_windows_install_rejects_injection_in_host(monkeypatch):
    called = []
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: called.append(a))
    assert agent.install_windows("P", 'ipp://x"; calc; "/ipp/print') is None
    assert called == []  # PowerShell never launched
