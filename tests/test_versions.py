"""The version number, and the parts of the downloadable programs that can be
tested without building them. scripts/smoke_downloads.* test the built ones."""
import os
import re
import sys
from pathlib import Path

import pytest

import app

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import printbridge_agent as agent  # noqa: E402


def test_agent_and_server_have_the_same_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+", app.__version__)
    assert agent.__version__ == app.__version__


def test_console_shows_the_version(client):
    assert f"Version {app.__version__}" in client.get("/").text


def test_agent_without_a_terminal_reports_missing_settings(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["agent", "--server", "http://a"])
    monkeypatch.setattr(sys, "stdin", None)
    with pytest.raises(SystemExit) as stopped:
        agent.main()
    assert stopped.value.code == 2
    assert "--code is required" in capsys.readouterr().err


@pytest.mark.parametrize("original", [None, "/opt/lib"])
def test_packaged_agent_gives_system_tools_their_own_libraries(monkeypatch, original):
    monkeypatch.setattr(agent.platform, "system", lambda: "Linux")
    monkeypatch.setenv("SSL_CERT_FILE", "unchanged")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    else:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    agent.prepare_packaged_program()
    assert os.environ.get("LD_LIBRARY_PATH") == original
    assert os.environ["SSL_CERT_FILE"] == "unchanged"


def test_console_links_to_the_client_download(client):
    link = 'href="https://github.com/Evalote/PrintBridge/releases"'
    assert link in client.get("/").text
    assert link in client.get("/device").text
