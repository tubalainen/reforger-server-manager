"""Test boot (#270): a throwaway server that runs a server's mods read-only."""
import json
import shutil
from pathlib import Path

import pytest

import config
from services import mod_check, test_boot

A = "6A1CFB5E36619D29"
DEP = "615806DC6C57AF02"


def _mod(idir: Path, mid: str, version: str, name: str = "Mod", deps: tuple = ()) -> None:
    folder = idir / "workshop" / "addons" / f"{name}_{mid}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ServerData.json").write_text(json.dumps({"revision": {"version": version}}))
    dep_ids = " ".join(f'"{d}"' for d in ("58D0FB3206B6F859", *deps))
    (folder / "addon.gproj").write_text(f'GameProject {{\n ID "{name}"\n Dependencies {{\n  {dep_ids}\n }}\n}}\n')


@pytest.fixture()
def idir(tmp_path):
    return tmp_path / "instances" / "5"


def test_plan_pins_every_mod_to_the_disk_and_adds_its_dependencies(idir):
    _mod(idir, A, "1.0.5", "AdminTools", deps=(DEP,))
    _mod(idir, DEP, "9.0.2", "WCS_NATO")
    out = test_boot.plan({"game": {"mods": [{"modId": A, "name": "Admin Tools"}]}}, idir)
    assert out["missing"] == []
    assert out["mods"] == [
        {"modId": A, "name": "Admin Tools", "version": "1.0.5"},
        {"modId": DEP, "name": "WCS_NATO", "version": "9.0.2"},
    ]


def test_plan_lists_what_is_not_on_disk_instead_of_testing_it(idir):
    _mod(idir, A, "1.0.5", "AdminTools", deps=(DEP,))
    cfg = {"game": {"mods": [{"modId": A, "name": "Admin Tools", "version": "1.0.3"},
                             {"modId": "1111111111111111", "name": "New"}]}}
    missing = {m["modId"]: m for m in test_boot.plan(cfg, idir)["missing"]}
    assert missing[A]["version"] == "1.0.3" and missing[A]["on_disk"] == "1.0.5"   # lock ≠ disk
    assert missing["1111111111111111"]["on_disk"] is None                          # not downloaded
    assert missing[DEP]["dependency"] is True                                      # needed, absent


def test_the_test_config_hides_the_server_and_drops_rcon():
    cfg = {"bindPort": 2001, "publicAddress": "203.0.113.9", "rcon": {"port": 19999, "password": "x"},
           "game": {"name": "Everon", "password": "", "passwordAdmin": "secret", "visible": True,
                    "admins": ["7656119"], "mods": [{"modId": "X"}]}}
    out = test_boot.boot_config(cfg, [{"modId": A, "version": "1.0"}], "Everon", 47123)
    assert out["bindPort"] == out["publicPort"] == 47123 and "a2s" not in out
    game = out["game"]
    assert game["visible"] is False and game["admins"] == []
    assert game["password"] and game["password"] == game["passwordAdmin"] != "secret"
    assert game["mods"] == [{"modId": A, "version": "1.0"}]
    assert "rcon" not in out and "publicAddress" not in out
    assert cfg["game"]["visible"] is True          # the server's own config is untouched


# --------------------------------------------------------------------------- #
# A run against a fake Docker
# --------------------------------------------------------------------------- #

class _Container:
    def __init__(self, status="running"):
        self.status = status
        self.removed = False

    def remove(self, force=False):
        self.removed = True


class _Containers:
    def __init__(self, log_text, base, status="exited"):
        self.status = status
        self.log_text = log_text
        self.base = base
        self.created = []
        self.current = None

    def run(self, image, **kw):
        self.created.append(kw)
        log = self.base / "profile" / "logs" / "logs_2026-12-12_12-00-00"
        log.mkdir(parents=True, exist_ok=True)
        (log / "console.log").write_text(self.log_text)
        self.current = _Container(self.status)
        return self.current

    def get(self, name):
        from docker.errors import NotFound
        if self.current is None:
            raise NotFound("gone")
        return self.current

    def list(self, **kw):
        return []


@pytest.fixture()
def boot(monkeypatch):
    from services import docker_service, instance_service

    iid = 77
    real_idir = Path(config.settings.data_dir) / "instances" / str(iid)
    base = Path(config.settings.data_dir) / "testboot" / str(iid)
    shutil.rmtree(real_idir, ignore_errors=True)
    shutil.rmtree(base, ignore_errors=True)
    _mod(real_idir, A, "1.0.5", "AdminTools")

    class Inst:
        id = iid
        name = "Everon"
        branch = "stable"
        mem_limit_mb = None
        cpuset = ""

    cfg = {"game": {"name": "Everon", "mods": [{"modId": A, "name": "Admin Tools"}]}}
    monkeypatch.setattr(test_boot.time, "sleep", lambda s: None)
    monkeypatch.setattr(test_boot, "_clear_profile", lambda i: (base / "configs").mkdir(
        parents=True, exist_ok=True))
    monkeypatch.setattr(instance_service, "_desired_environment", lambda inst, launch: {
        "SERVER_PUBLIC_ADDRESS": "203.0.113.9", "ARMA_PARAMS": ""})
    monkeypatch.setattr(instance_service, "_run_target", lambda s, i: type(
        "T", (), {"content": None})())
    monkeypatch.setattr(instance_service, "_launch_of", lambda c: None)
    monkeypatch.setattr(test_boot.Session, "get", lambda self, model, key: Inst, raising=False)

    def go(log_text, status=None):
        containers = _Containers(log_text, base, status or "exited")
        monkeypatch.setattr(docker_service, "get_client", lambda: type(
            "C", (), {"containers": containers})())
        test_boot._current = {"instance_id": iid, "name": "Everon",
                              "started_at": "2026-12-12T12:00:00+00:00", "phase": "preparing"}
        test_boot._run(Inst, cfg)
        return containers, test_boot.result(iid)

    yield go
    test_boot._current = None
    shutil.rmtree(real_idir, ignore_errors=True)
    shutil.rmtree(base, ignore_errors=True)


def test_a_boot_that_comes_online_passes_and_is_removed(boot):
    containers, res = boot("12:00:20.400 DEFAULT      : Entered online game state.\n")
    assert res["result"] == "passed" and res["mod_count"] == 1
    kw = containers.created[0]
    assert kw["network_mode"] == "bridge" and kw["cpu_shares"] == test_boot.CPU_SHARES
    assert "SERVER_PUBLIC_ADDRESS" not in kw["environment"]
    assert test_boot.LABEL in kw["labels"]
    assert "reforger-manager.role" not in kw["labels"]
    assert "reforger-manager.instance_id" not in kw["labels"]
    read_only = {m["Target"]: m.get("ReadOnly", False) for m in kw["mounts"]}
    assert read_only["/reforger"] is True and read_only["/reforger/workshop"] is True
    assert read_only["/home/profile"] is False
    assert containers.current.removed
    assert test_boot._current is None                # the slot is free again


def test_a_boot_that_fails_names_the_mods(boot):
    log = ("12:00:01.000 ENGINE    (E): Addon 'AdminTools' dependency '615806DC6C57AF02' can't be added\n"
           "12:00:01.100 ENGINE    (E): Unable to initialize the game\n")
    _containers, res = boot(log)
    assert res["result"] == "failed"
    assert any(m["modId"] for m in res["mods"]) or res["fatal"]


def test_only_one_test_boot_runs_at_a_time(monkeypatch):
    from services import docker_service, instance_service

    monkeypatch.setattr(docker_service, "ping", lambda: True)
    monkeypatch.setattr(instance_service, "_rendered_template_config", lambda i: (
        type("I", (), {"name": "B", "branch": "stable"}), {}))
    monkeypatch.setattr(instance_service, "server_files_ready", lambda b: True)
    test_boot._current = {"instance_id": 1, "name": "Everon", "started_at": "", "phase": "loading"}
    try:
        with pytest.raises(test_boot.TestBootError, match="Everon"):
            test_boot.start(2)
        assert test_boot.status(2)["busy_with"] == {"instance_id": 1, "name": "Everon"}
    finally:
        test_boot._current = None


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #

def _login(client):
    r = client.post("/api/auth/login", json={"username": "testadmin", "password": "testpass-123"})
    assert r.status_code == 200


def test_api_mod_check_and_release(client):
    _login(client)
    assert client.get("/api/instances/999/mod-check").status_code == 404
    mod_check.set_holds(3, {A: {"version": "1.0", "bad": "1.1", "name": "Admin"}})
    r = client.delete(f"/api/instances/3/mod-holds?mod_id={A.lower()}")
    assert r.json() == {"released": [A]}
    assert mod_check.holds(3) == {}
    assert mod_check.state(3)["events"][0]["kind"] == "released"


def test_api_test_boot_needs_docker(client):
    _login(client)
    r = client.post("/api/instances/1/test-boot")
    assert r.status_code in (404, 409)


def test_a_test_server_whose_log_stops_growing_counts_as_hanging(boot, monkeypatch):
    # Seen on a real host: a broken mod file left the server at full CPU, silent.
    clock = iter(range(0, 100000, 50))
    monkeypatch.setattr(test_boot.time, "monotonic", lambda: next(clock))
    _containers, res = boot("12:00:01.000 ENGINE       : Addon dirs:\n"
                            "12:00:02.000  RESOURCES (E): Wrong GUID/name for resource\n",
                            status="running")
    assert res["result"] == "stalled"
    assert res["last_lines"] == ["12:00:01.000 ENGINE       : Addon dirs:"]
