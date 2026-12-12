"""The mod check (#270): a watched start, held-back mods and the recovery plans."""
import json
from pathlib import Path

import pytest

import config
from services import instance_service, mod_check

A = "6A1CFB5E36619D29"
B = "615806DC6C57AF02"
ID = 41

FATAL = (
    "12:00:01.000 ENGINE       : Addon dirs:\n"
    "12:00:05.000 ENGINE    (E): Cannot create game!\n"
    "12:00:05.100 ENGINE    (E): Unable to initialize the game\n"
)
ONLINE = (
    "12:00:01.000 ENGINE       : Addon dirs:\n"
    "12:00:20.000 BACKEND      : Server registered with address: 203.0.113.9:2001\n"
    "12:00:20.400 DEFAULT      : Entered online game state.\n"
)


def _idir() -> Path:
    return Path(config.settings.data_dir) / "instances" / str(ID)


def _mod(mid: str, version: str, name: str = "Mod") -> None:
    folder = _idir() / "workshop" / "addons" / f"{name}_{mid}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ServerData.json").write_text(json.dumps({"revision": {"version": version}}))


_runs = [0]


def _run(text: str) -> None:
    _runs[0] += 1
    log = _idir() / "profile" / "logs" / f"logs_2026-12-12_12-00-{_runs[0]:02d}"
    log.mkdir(parents=True, exist_ok=True)
    (log / "console.log").write_text(text)


@pytest.fixture()
def server(monkeypatch):
    import shutil

    shutil.rmtree(_idir(), ignore_errors=True)
    monkeypatch.setattr(mod_check.time, "sleep", lambda s: None)
    monkeypatch.setattr(instance_service, "wants_running", lambda i: True)
    monkeypatch.setattr(instance_service, "container_status", lambda i, *a: "exited")
    state = {"restarts": [], "blamed": []}

    def failures(i):
        return {"mods": [{"modId": m, "name": f"N{m[:2]}", "needs": []} for m in state["blamed"]]}

    monkeypatch.setattr(instance_service, "mod_failures", failures)
    yield state
    shutil.rmtree(_idir(), ignore_errors=True)


def _restarts(state, *outcomes):
    """Each restart writes the next outcome's log (and runs `on` first)."""
    plan = list(outcomes)

    def restart(i, update_mods=False):
        state["restarts"].append(update_mods)
        step = plan.pop(0)
        if callable(step.get("on")):
            step["on"]()
        _run(step["log"])

    return restart


# --------------------------------------------------------------------------- #
# Pure parts
# --------------------------------------------------------------------------- #

def test_outcome_reads_the_start_from_its_log():
    assert mod_check.outcome(ONLINE) == "online"
    assert mod_check.outcome(FATAL) == "failed"
    assert mod_check.outcome("12:00:01.000 ENGINE       : Addon dirs:\n") is None


def test_changed_mods_needs_an_old_version_to_go_back_to():
    before = {"versions": {A: "1.0", B: "2.0"}}
    assert mod_check.changed_mods(before, {A: "1.1", B: "2.0", "C": "3.0"}) == {A: ("1.0", "1.1")}


def test_holds_the_blamed_updated_mod_or_else_every_updated_one():
    changed = {A: ("1.0", "1.1"), B: ("2.0", "2.1")}
    assert set(mod_check.holds_for(changed, {B, "X"}, {})) == {B}
    assert set(mod_check.holds_for(changed, {"X"}, {})) == {A, B}
    held = mod_check.holds_for(changed, {A}, {A: "Admin Tools"})[A]
    assert held["version"] == "1.0" and held["bad"] == "1.1" and held["name"] == "Admin Tools"


def test_holds_are_kept_per_server_and_released():
    mod_check.set_holds(ID, {A: {"version": "1.0", "bad": "1.1", "name": "A"}})
    mod_check.set_holds(ID, {B: {"version": "2.0", "bad": "2.1", "name": "B"}})
    assert set(mod_check.holds(ID)) == {A, B}
    assert mod_check.clear_holds(ID, [A]) == [A]
    assert set(mod_check.holds(ID)) == {B}
    assert mod_check.clear_holds(ID) == [B] and mod_check.holds(ID) == {}


# --------------------------------------------------------------------------- #
# The watch
# --------------------------------------------------------------------------- #

def test_a_start_that_comes_online_is_left_alone(server, monkeypatch):
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _mod(A, "1.1")
    _run(ONLINE)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server))
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
    assert server["restarts"] == [] and mod_check.holds(ID) == {}


def test_rollback_holds_the_updated_mod_the_log_blames(server, monkeypatch):
    _mod(A, "1.0", "Admin")
    _mod(B, "2.0", "Other")
    before = mod_check.snapshot(ID)
    _mod(A, "1.1", "Admin")      # the scheduled restart updated both
    _mod(B, "2.1", "Other")
    _run(FATAL)
    server["blamed"] = [A]
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(
        server, {"log": ONLINE, "on": lambda: _mod(A, "1.0", "Admin")}))

    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
    assert server["restarts"] == [True]           # an update start: held mods pinned old
    held = mod_check.holds(ID)
    assert set(held) == {A} and held[A]["version"] == "1.0" and held[A]["bad"] == "1.1"
    kinds = [e["kind"] for e in mod_check.state(ID)["events"]]
    assert kinds == ["recovered", "held"]         # newest first


def test_rollback_holds_every_updated_mod_when_the_first_hold_was_not_enough(server, monkeypatch):
    _mod(A, "1.0", "Admin")
    _mod(B, "2.0", "Other")
    before = mod_check.snapshot(ID)
    _mod(A, "1.1", "Admin")
    _mod(B, "2.1", "Other")
    _run(FATAL)
    server["blamed"] = [A]
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(
        server, {"log": FATAL, "on": lambda: _mod(A, "1.0", "Admin")},
        {"log": ONLINE, "on": lambda: _mod(B, "2.0", "Other")}))

    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
    assert server["restarts"] == [True, True]
    assert set(mod_check.holds(ID)) == {A, B}


def test_rollback_with_nothing_updated_only_reports(server, monkeypatch):
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _run(FATAL)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server))
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "failed"
    assert server["restarts"] == []
    assert mod_check.state(ID)["events"][0]["kind"] == "failed"


def test_a_failed_start_on_a_new_game_build_is_tried_with_the_newest_mods(server, monkeypatch):
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _run(FATAL)
    monkeypatch.setattr(mod_check, "_newer_available", lambda i: True)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server, {"log": FATAL}))
    assert mod_check.watch(ID, mod_check.PLAN_NEWER, before) == "failed"
    assert server["restarts"] == [True]
    kinds = [e["kind"] for e in mod_check.state(ID)["events"]]
    assert kinds == ["failed", "newer"]


def test_a_new_game_build_with_nothing_newer_is_not_restarted_for_nothing(server, monkeypatch):
    # Every mod locked (or already the newest): one more start would fail the same way.
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _run(FATAL)
    monkeypatch.setattr(mod_check, "_newer_available", lambda i: False)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server))
    assert mod_check.watch(ID, mod_check.PLAN_NEWER, before) == "failed"
    assert server["restarts"] == []
    assert "nothing newer" in mod_check.state(ID)["events"][0]["text"]


def test_holds_that_did_not_help_are_let_go(server, monkeypatch):
    # Seen on a real host: another mod stopped the server, not the update.
    _mod(A, "1.0", "Admin")
    before = mod_check.snapshot(ID)
    _mod(A, "1.1", "Admin")
    _run(FATAL)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(
        server, {"log": FATAL, "on": lambda: _mod(A, "1.0", "Admin")}))
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "failed"
    assert server["restarts"] == [True]
    assert mod_check.holds(ID) == {}
    assert [e["kind"] for e in mod_check.state(ID)["events"]] == ["failed", "held"]


def test_a_deleted_server_takes_its_mod_check_with_it(server):
    mod_check.set_holds(ID, {A: {"version": "1.0", "bad": "1.1"}})
    mod_check.add_event(ID, "held", "x")
    mod_check.forget(ID)
    assert mod_check.holds(ID) == {} and mod_check.state(ID)["events"] == []


def test_the_watch_stops_when_the_server_is_stopped(server, monkeypatch):
    before = mod_check.snapshot(ID)
    monkeypatch.setattr(instance_service, "wants_running", lambda i: False)
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "gone"


def test_a_hold_is_released_once_a_newer_release_runs(server, monkeypatch):
    mod_check.set_holds(ID, {A: {"version": "1.0", "bad": "1.1", "name": "A"}})
    before = mod_check.snapshot(ID)
    _mod(A, "1.2")
    _run(ONLINE)
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
    assert mod_check.holds(ID) == {}


def test_a_scheduled_restart_pins_held_mods(monkeypatch):
    """The hold reaches config.json through the normal start path."""
    cfg = {"game": {"mods": [{"modId": A, "name": "Admin"}]}}
    mod_check.set_holds(ID, {A: {"version": "1.0", "bad": "1.1", "name": "Admin"}})

    class Inst:
        id = ID
        name = "s"

    monkeypatch.setattr(instance_service.mod_versions, "latest_versions",
                        lambda ids: {i: "1.1" for i in ids})
    instance_service._pin_mod_versions(Inst, cfg, instance_service.mod_versions.MODE_UPDATE)
    assert cfg["game"]["mods"][0]["version"] == "1.0"


def test_a_failure_the_crash_monitor_gave_up_on_is_still_acted_on(server, monkeypatch):
    """Seen on a real host: three fast failed starts, the monitor stopped the
    server (desired state stopped), and the watch took that for a user's stop."""
    from services import start_guard

    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _mod(A, "1.1")
    _run(FATAL)
    monkeypatch.setattr(instance_service, "wants_running", lambda i: False)
    monkeypatch.setattr(instance_service, "container_status", lambda i, *a: "running")
    monkeypatch.setattr(start_guard, "given_up", lambda i: {"attempts": 3})
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(
        server, {"log": ONLINE, "on": lambda: _mod(A, "1.0")}))
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
    assert set(mod_check.holds(ID)) == {A}


def test_a_server_restarting_after_a_fatal_error_counts_as_failed_at_once(server, monkeypatch):
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    _run(FATAL)
    _run(FATAL)       # Docker's restart policy already started it again
    monkeypatch.setattr(instance_service, "container_status", lambda i, *a: "running")
    clock = iter(range(0, 10000, 1))
    monkeypatch.setattr(mod_check.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server))
    assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "failed"


def test_an_update_the_failed_start_never_downloaded_is_still_held(server, monkeypatch):
    """Seen on a real host: the start failed before it fetched the new release,
    so the disk still had the old one; the update it was asked for counts."""
    _mod(A, "1.0")
    before = mod_check.snapshot(ID)
    mod_check.note_pins(ID, {"updated": [(A, "1.0", "1.1")]})
    _run(FATAL)
    monkeypatch.setattr(instance_service, "restart_instance", _restarts(server, {"log": ONLINE}))
    try:
        assert mod_check.watch(ID, mod_check.PLAN_ROLLBACK, before) == "online"
        assert mod_check.holds(ID)[A]["bad"] == "1.1"
    finally:
        mod_check._asked.clear()
