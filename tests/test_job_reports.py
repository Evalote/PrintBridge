"""The Windows desktop app reporting print jobs, with a pretend print log and
the real server. scripts/e2e_desktop.py does it on real Windows."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import desktop_client as desktop  # noqa: E402
import job_reports  # noqa: E402
import printbridge_agent as agent  # noqa: E402


@pytest.fixture
def log(tmp_path, monkeypatch):
    """Windows' print log. log.add("Front_Desk", "Plan") prints something."""
    class Log(list):
        def add(self, queue, document, seconds_ago=0.0):
            self.append({"RecordId": len(self) + 1, "Queue": queue, "Document": document, "Pages": 2,
                         "TimeCreated": int((time.time() - seconds_ago) * 1000) + len(self)})

    entries = Log()
    monkeypatch.setattr(agent, "key_file", lambda: tmp_path / "agent" / "agent.json")
    monkeypatch.setattr(agent, "windows_print_events", lambda seconds: [
        e for e in reversed(entries) if e["TimeCreated"] / 1000 >= time.time() - seconds])
    return entries


def _pair(client, url, name):
    printer = client.post("/api/printers", json={"name": name}).json()
    agent.redeem_code(url, printer["quick_code"], "pc")
    return printer


def _reported(client):
    return sorted(j["job_name"] for j in client.get("/api/print-jobs").json())


def test_only_printbridge_printers_are_reported_and_each_job_once(client, live_url, log, monkeypatch):
    printer = _pair(client, live_url, "Front Desk")
    log.add("Microsoft Print to PDF", "Private")
    log.add("Front_Desk", "Plan")
    assert job_reports.report_new_jobs()
    [job] = client.get("/api/print-jobs").json()
    assert (job["printer_id"], job["job_name"], job["pages"], job["device_name"]) == (printer["id"], "Plan", 2, "pc")

    sent = []
    real = agent.post_json
    monkeypatch.setattr(agent, "post_json", lambda *a, **k: sent.append(a) or real(*a, **k))
    assert job_reports.report_new_jobs() and sent == []
    log.add("Front_Desk", "Letter")
    assert job_reports.report_new_jobs() and len(sent) == 1
    assert _reported(client) == ["Letter", "Plan"]


def test_jobs_wait_while_the_server_is_off(client, live_url, log, monkeypatch):
    _pair(client, live_url, "A")
    assert job_reports.report_new_jobs()
    log.add("A", "one")
    log.add("A", "two")
    with monkeypatch.context() as off:
        def refuse(*_, **__):
            raise agent.urllib.error.URLError("refused")
        off.setattr(agent.urllib.request, "urlopen", refuse)
        assert not job_reports.report_new_jobs()
    # Now it goes off halfway.
    with monkeypatch.context() as off:
        real = agent.post_json
        off.setattr(agent, "post_json", lambda s, p, job, key: real(s, p, job, key=key) if job["job_name"] == "one" else None)
        assert not job_reports.report_new_jobs()
    assert _reported(client) == ["one"]
    assert job_reports.report_new_jobs()
    assert _reported(client) == ["one", "two"]


def test_a_long_time_off_loses_nothing(client, live_url, log):
    _pair(client, live_url, "A")
    assert job_reports.report_new_jobs()
    progress = job_reports._load_progress()
    progress[live_url]["since"] -= 3 * 86400
    agent.write_private_json(job_reports.progress_file(), progress)
    log.add("A", "two days ago", seconds_ago=2 * 86400)
    assert job_reports.report_new_jobs()
    assert _reported(client) == ["two days ago"]


def test_renamed_and_deleted_printers(client, live_url, log):
    printer = _pair(client, live_url, "Old name")
    gone = _pair(client, live_url, "Gone")
    assert job_reports.report_new_jobs()
    client.patch(f"/api/printers/{printer['id']}", json={"name": "New name"}).raise_for_status()
    client.delete(f"/api/printers/{gone['id']}").raise_for_status()
    log.add("Gone", "nowhere to go")
    log.add("Old_name", "still counted")
    assert job_reports.report_new_jobs()
    assert _reported(client) == ["still counted"]


def test_clock_set_back_doesnt_stop_reports(client, live_url, log):
    _pair(client, live_url, "A")
    agent.write_private_json(job_reports.progress_file(), {live_url: {"since": time.time() + 86400, "queues": {}}})
    assert job_reports.report_new_jobs()
    time.sleep(0.01)
    log.add("A", "after")
    assert job_reports.report_new_jobs()
    assert _reported(client) == ["after"]


def test_revoked_computer_and_broken_progress_file(client, live_url, log):
    _pair(client, live_url, "A")
    job_reports.progress_file().write_text('{"x": 3}')
    client.post("/api/devices/1/revoke").raise_for_status()
    log.add("A", "refused")
    assert not job_reports.report_new_jobs()
    assert _reported(client) == []


def test_paired_printers_needs_the_computers_own_key(client):
    a, b = (client.post("/api/printers", json={"name": n}).json() for n in "AB")
    key = client.post("/api/pair", json={"code": a["quick_code"], "device_name": "pc"}).json()["device_key"]
    client.post("/api/pair", json={"code": b["quick_code"], "device_name": "other"})
    assert client.get("/api/agent/printers").status_code == 401
    mine = client.get("/api/agent/printers", headers={"Authorization": f"Bearer {key}"})
    assert mine.json() == [{"id": a["id"], "name": "A"}]


def test_only_the_installed_program_may_run_as_system(log, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(agent, "run_windows", lambda *a, **k: started.append(k["env"]["PB_PROGRAM"]) or
                        agent.subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(job_reports.platform, "system", lambda: "Windows")
    monkeypatch.setattr(agent, "_restrict_windows_folder", lambda folder: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    installed = str(tmp_path / "Program Files" / "PrintBridge" / "PrintBridge.exe")
    monkeypatch.setattr(sys, "executable", installed)
    agent.save_key("http://a:8000", "key")
    job_reports.set_up()  # the source code, not the program
    monkeypatch.setattr(agent, "PACKAGED", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Downloads" / "PrintBridge.exe"))
    job_reports.set_up()
    assert started == []
    monkeypatch.setattr(sys, "executable", installed)
    job_reports.set_up()
    assert started == [installed]
    agent.key_file().unlink()  # a computer without PrintBridge printers
    job_reports.set_up()
    assert started == [installed]


def test_printer_is_still_added_when_reporting_cant_be_set_up(monkeypatch):
    def refuse():
        raise agent.DriverError("access denied")
    monkeypatch.setattr(job_reports, "set_up", refuse)
    monkeypatch.setattr(agent, "ask_about_publisher", None)  # run_as_helper replaces it
    monkeypatch.setattr(desktop, "install", lambda *_: {"ok": True, "message": "", "note": None, "log": []})
    with desktop.socket.create_server(("127.0.0.1", 0)) as listener:
        desktop.run_as_helper("http://x", "ABC123", str(listener.getsockname()[1]), "token")
        result = desktop._read_result(listener.accept()[0], "token", print)
    assert result["ok"] and "access denied" in result["note"]


def test_installer_names_the_same_task():
    installer = (Path(__file__).resolve().parent.parent / "scripts" / "desktop_installer.iss").read_text()
    assert installer.count(f'/tn "{job_reports.TASK}"') == 1 and installer.count(f'/tn ""{job_reports.TASK}""') == 2
