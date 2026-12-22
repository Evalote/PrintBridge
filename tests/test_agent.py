"""Agent tests (no printers or CUPS needed)."""
import stat
import sys
from pathlib import Path

import pytest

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


@pytest.fixture
def key_path(tmp_path, monkeypatch):
    path = tmp_path / "agent" / "agent.json"
    monkeypatch.setattr(agent, "key_file", lambda: path)
    return path


def test_key_is_private_and_kept_per_server(key_path):
    agent.save_key("http://a:8000/", "key-a")
    agent.save_key("http://b:8000", "key-b")
    assert agent.load_key("http://a:8000") == "key-a"
    assert agent.load_key("http://b:8000/") == "key-b"
    assert agent.load_key("http://c:8000") is None
    if sys.platform != "win32":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_unreadable_key_file_is_treated_as_no_key(key_path):
    key_path.parent.mkdir()
    key_path.write_text("not json")
    assert agent.load_key("http://a:8000") is None


def test_agent_against_running_server(client, live_url, key_path, monkeypatch, capsys):
    """The real agent over real HTTP; only the OS print system is faked."""
    monkeypatch.setattr(agent, "install_printer", lambda printer, *_: "Q")
    monkeypatch.setattr(agent, "get_completed_jobs", lambda queue: [{"external_job_id": "Q-1", "job_name": "doc"}])

    def run(printer, *extra):
        monkeypatch.setattr(sys, "argv", ["agent", "--server", live_url, "--code", printer["quick_code"],
                                          "--device-name", "pc", *extra])
        agent.main()

    a, b = (client.post("/api/printers", json={"name": n}).json() for n in "AB")
    run(a)
    run(b)
    assert len(client.get("/api/devices").json()) == 1

    # First cycle reports the job; the computer is revoked before the second.
    monkeypatch.setattr(agent.time, "sleep", lambda s: client.post("/api/devices/1/revoke"))
    with pytest.raises(SystemExit) as stop:
        run(a, "--watch-jobs")
    assert stop.value.code == 1
    assert client.get("/api/print-jobs/summary").json()["total"] == 1
    assert "no longer accepts this computer" in capsys.readouterr().out


def test_silent_printer_falls_back_to_a_raw_queue(monkeypatch, capsys):
    """lpadmin waits for a printer that is switched off; that used to crash the agent."""
    def lpadmin(command, **kwargs):
        if "everywhere" in command:
            raise agent.subprocess.TimeoutExpired(command, kwargs["timeout"])
        return agent.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(agent.shutil, "which", lambda name: name)
    monkeypatch.setattr(agent.subprocess, "run", lpadmin)
    assert agent.install_linux_or_mac("P", "ipp://192.0.2.1/ipp/print") == "P"
    assert "no answer" in capsys.readouterr().out


def test_slow_windows_is_reported_instead_of_crashing(monkeypatch, capsys):
    def powershell(command, **kwargs):
        raise agent.subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(agent.subprocess, "run", powershell)
    assert agent.install_windows("P", "ipp://192.0.2.1/ipp/print") is None
    assert "took more than" in capsys.readouterr().out


COMPLETED = """\
Front_Desk-3            ann               1024   Tue Dec 22 22:15:05 2026
\tStatus: 
\tAlerts: processing-to-stop-point
\tqueued for Front_Desk
Front_Desk-2            ann               1024   Tue Dec 22 22:14:58 2026
\tStatus: 
\tAlerts: job-canceled-by-user
\tqueued for Front_Desk
Other-1                 ann               1024   Tue Dec 22 22:14:11 2026
\tStatus: 
\tAlerts: job-completed-successfully
\tqueued for Other
"""


def test_cups_history_skips_canceled_jobs_and_reads_dates_in_any_language(monkeypatch):
    def lpstat(command, **kwargs):
        assert kwargs["env"]["LC_ALL"] == "C"  # otherwise the date can't be read
        return agent.subprocess.CompletedProcess(command, 0, COMPLETED, "")

    monkeypatch.setattr(agent.shutil, "which", lambda name: name)
    monkeypatch.setattr(agent.subprocess, "run", lpstat)
    [job] = agent.get_completed_jobs_linux_mac("Front_Desk")
    assert job["external_job_id"] == "Front_Desk-3"
    assert job["completed_at"] == agent.datetime(2026, 12, 22, 22, 15, 5).timestamp()


def test_windows_history_asks_for_exactly_this_printer(monkeypatch):
    def powershell(command, **kwargs):
        assert "HP" not in " ".join(command) and kwargs["env"]["PB_QUEUE"] == "HP"
        event = {"RecordId": 7, "TimeCreated": 1797977705000, "Document": "Plan", "Pages": 2}
        return agent.subprocess.CompletedProcess(command, 0, agent.json.dumps(event), "")

    monkeypatch.setattr(agent.subprocess, "run", powershell)
    assert agent.get_completed_jobs_windows("HP") == [
        {"external_job_id": "HP-evt7", "job_name": "Plan", "pages": 2, "completed_at": 1797977705.0}]


def test_standard_windows_printer_uses_the_port_in_its_address(monkeypatch):
    def powershell(command, **kwargs):
        env = kwargs["env"]
        assert (env["PB_HOST"], env["PB_TCP"], env["PB_PORT"]) == ("10.0.0.5", "9101", "PB_10.0.0.5_9101")
        return agent.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(agent.subprocess, "run", powershell)
    assert agent.install_windows("Front Desk", "socket://10.0.0.5:9101") == "Front_Desk"
