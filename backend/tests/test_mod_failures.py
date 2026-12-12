"""The mods that stopped a server's last start, from its console.log (#270)."""
import json
from pathlib import Path

import pytest
from pak_helper import write_pak

import config
from services import instance_service, mod_failures, mod_versions

FIXTURE = Path(__file__).parent / "fixtures" / "console_missing_dependency.log"
# The compile of a real failed start (1.9.x), with the mod folders it mounted.
COMPILE_FIXTURE = Path(__file__).parent / "fixtures" / "console_script_compile.log"
RO_VEHICLES, RO_SOUNDS = "631C0CCC3F4506CB", "631B695913C7781F"
RO_SCRIPT = "scripts/Game/Player/RO_V_PlayerController.c"

SCOPES, NATO, RU, SOUNDS, WSCRIPTS = ("62A668F513428630", "615806DC6C57AF02", "615818DA7C0343FD",
                                      "631C3C1AEE9C90BC", "68F006D910E7546F")
CUSTOMIZE = "6AAAAAAAAAAAAAAA"  # the log names it, but lists no folder for it
# The user's host: folder EscapistsRHS_Customize_faction_6A42…, but its project
# (the .gproj ID the engine logs) is EscapistsWCSFORTEXCustomize.
FACTION = "6A424768653033B3"
BASE = "58D0FB3206B6F859"


def _gproj(name: str, *deps: str) -> str:
    # The shape of Bohemia's sample mods' project files.
    listed = " ".join(f'"{d}"' for d in deps)
    return (f'GameProject {{\n ID "{name}"\n GUID "0000000000000000"\n'
            f' Dependencies {{\n  {listed}\n }}\n}}\n')


def _real_log() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_a_real_failed_start_names_the_mod_and_its_missing_dependency():
    out = mod_failures.parse(_real_log())

    assert out["failed"] is True and out["online"] is False
    assert out["dependencies"] == [
        {"name": "WCS_Scopes", "modId": SCOPES, "missing": [NATO]},
        {"name": "EscapistsWCSFORTEXCustomize", "modId": None, "missing": [SCOPES]},
    ]
    # Only the warnings of the base game's compile: no script errors.
    assert out["script_errors"] == []
    assert "ENGINE    (E): Cannot create game!" in out["fatal"]
    assert any(f.startswith("ENGINE    (E): Addon loading failed") for f in out["fatal"])


def test_the_base_games_noise_is_not_a_failure():
    """The Rally missions' resource errors and the shutdown's leak report are on
    a healthy start too."""
    log = "\n".join(line for line in _real_log().splitlines()
                    if "(E)" not in line or "RESOURCES" in line)
    assert mod_failures.parse(log)["failed"] is False


def test_a_server_that_came_online_is_never_failed():
    """A mod may log errors and the server still be playable: that is not ours."""
    log = "\n".join([
        "10:00:00.000 ENGINE       : Addon dirs:",
        "10:00:01.000  SCRIPT       : SCRIPT       : Compiling Game scripts",
        "10:00:02.000  SCRIPT       : Module: Game; loaded 5722x files",
        "10:01:00.000 SCRIPT    (E): Virtual Machine Exception",
        "10:01:00.000 ENGINE    (E): Addon loading failed {X}",
        "10:02:00.000 DEFAULT      : Entered online game state.",
    ])
    out = mod_failures.parse(log)
    assert out["failed"] is False and out["online"] is True


def test_script_errors_come_from_the_compile_only():
    # The shape the wiki and forum describe; not yet seen in a real log (#270).
    log = "\n".join([
        "10:00:01.000  SCRIPT       : SCRIPT       : Compiling Game scripts",
        '10:00:01.500  SCRIPT    (W): @"scripts/Game/A.c,1": \'x\' is obsolete',
        '10:00:01.600  SCRIPT    (E): @"scripts/Game/ADM_Wing.c,12": Can\'t find variable \'GraphDialog\'',
        '10:00:01.700 SCRIPT    (E): Can\'t compile "Game" script module!',
        "10:00:02.000 ENGINE       : Game destroyed.",
        "10:00:03.000 SCRIPT    (E): runtime, after the compile",
    ])
    out = mod_failures.parse(log)
    assert out["failed"] is True
    assert out["script_errors"] == [
        'SCRIPT    (E): @"scripts/Game/ADM_Wing.c,12": Can\'t find variable \'GraphDialog\'',
        'SCRIPT    (E): Can\'t compile "Game" script module!',
    ]


def test_a_real_compile_failure_gives_the_file_the_engine_stopped_on():
    """The user's host: Realism Overhaul - Vehicles against a newer game (#270)."""
    out = mod_failures.parse(COMPILE_FIXTURE.read_text(encoding="utf-8"))

    assert out["failed"] is True and out["dependencies"] == []
    root, *rest = out["compile_errors"]
    assert root == {
        "file": RO_SCRIPT, "line": 24, "root": True,
        "message": "Undefined function 'CharacterControllerComponent.SetGamepadControlAircraft'",
    }
    # The base game's own file, twice: listed, but not what the engine stopped on.
    assert [(e["file"].rsplit("/", 1)[-1], e["line"], e["root"]) for e in rest] == [
        ("SCR_ScenarioUICommon.c", 452, False), ("SCR_ScenarioUICommon.c", 517, False)]
    # The warnings of the same compile are not errors.
    assert not any("obsolete" in e["message"] for e in out["compile_errors"])


def test_a_compile_that_passed_has_no_compile_errors():
    log = "\n".join([
        "10:00:01.000  SCRIPT       : SCRIPT       : Compiling Game scripts",
        '10:00:01.600  SCRIPT    (E): @"scripts/Game/A.c,12": something a start survives',
        "10:00:02.000  SCRIPT       : Module: Game; loaded 5722x files",
    ])
    assert mod_failures.parse(log)["compile_errors"] == []


def test_without_a_verdict_the_first_error_is_the_root():
    log = "\n".join([
        "10:00:01.000  SCRIPT       : SCRIPT       : Compiling Game scripts",
        '10:00:01.600  SCRIPT    (E): @"scripts/Game/A.c,12": first',
        '10:00:01.601  SCRIPT    (E): @"scripts/Game/B.c,3": second',
        '10:00:01.700 SCRIPT    (E): Can\'t compile "Game" script module!',
        "10:00:02.000 ENGINE       : Game destroyed.",
    ])
    assert [(e["file"], e["root"]) for e in mod_failures.parse(log)["compile_errors"]] == [
        ("scripts/Game/A.c", True), ("scripts/Game/B.c", False)]


def test_only_the_root_errors_file_blames_a_mod():
    errors = [
        {"file": "scripts/Game/A.c", "line": 1, "message": "m", "root": True},
        {"file": "scripts/Game/B.c", "line": 2, "message": "n", "root": False},
    ]
    owners = {"scripts/Game/A.c": ["X", "Y"], "scripts/Game/B.c": ["Z"]}
    x, y = mod_failures.script_failing_mods(errors, owners, {"X": "Mod X"})
    assert x["modId"] == "X" and x["name"] == "Mod X" and x["reason"] == "script"
    assert x["errors"] == [{"file": "scripts/Game/A.c", "line": 1, "message": "m"}]
    assert x["shared_with"] == [{"modId": "Y", "name": None}]
    assert y["modId"] == "Y" and y["knock_on"] is False and y["needs"] == []
    # The base game's file, or one no folder holds: nobody.
    assert mod_failures.script_failing_mods(errors, {}, {}) == []


def test_the_server_view_names_the_mod_whose_script_failed(server_dir):
    iid, idir = server_dir
    session = idir / "profile" / "logs" / "logs_2026-11-11_16-09-11"
    session.mkdir(parents=True)
    (session / "console.log").write_bytes(COMPILE_FIXTURE.read_bytes())
    addons = idir / "workshop" / "addons"
    write_pak(addons / f"RealismOverhaul-Vehicles_{RO_VEHICLES}" / "data.pak",
              [RO_SCRIPT, "scripts/Game/UserActions/RO_LockTransmissionGearUserAction.c"])
    write_pak(addons / f"RealismOverhaul-Sounds_{RO_SOUNDS}" / "data.pak", ["Sounds/a.acp"])
    (idir / "configs").mkdir(parents=True)
    (idir / "configs" / instance_service.CONFIG_FILENAME).write_text(json.dumps({"game": {"mods": [
        {"modId": RO_VEHICLES, "name": "Realism Overhaul - Vehicles"},
        {"modId": RO_SOUNDS, "name": "Realism Overhaul - Sounds"},
    ]}}))

    out = instance_service.mod_failures(iid)

    assert out["failed"] is True
    (mod,) = out["mods"]
    assert mod["modId"] == RO_VEHICLES and mod["name"] == "Realism Overhaul - Vehicles"
    assert mod["reason"] == "script" and mod["in_template"] is True
    assert mod["errors"][0]["file"] == RO_SCRIPT and mod["errors"][0]["line"] == 24
    assert mod["pulled_in_by"] == [] and mod["shared_with"] == []
    root, other, _ = out["compile_errors"]
    assert root["owners"] == [{"modId": RO_VEHICLES, "name": "Realism Overhaul - Vehicles"}]
    assert other["owners"] == []


def test_a_script_no_mod_folder_holds_names_no_mod(server_dir):
    iid, idir = server_dir
    session = idir / "profile" / "logs" / "logs_2026-11-11_16-09-11"
    session.mkdir(parents=True)
    (session / "console.log").write_bytes(COMPILE_FIXTURE.read_bytes())

    out = instance_service.mod_failures(iid)

    assert out["failed"] is True and out["mods"] == []
    assert out["compile_errors"][0]["file"] == RO_SCRIPT


def test_addon_names_cover_folder_and_project_file():
    names = mod_failures.addon_names(_real_log())
    assert names["wcsscopes"] == SCOPES
    # TaskForceMattockWeapons_5B3ED33ADA805340/TFMattockWeapons.gproj
    assert names["taskforcemattockweapons"] == names["tfmattockweapons"] == "5B3ED33ADA805340"


def test_failing_mods_list_every_missing_dependency_and_the_knock_on():
    parsed = mod_failures.parse(_real_log())
    on_disk = {SCOPES, SOUNDS, WSCRIPTS}
    listed = {mod_failures.name_key("Escapists WCS FORTEX Customize"): CUSTOMIZE}
    disk = {SCOPES: [NATO, RU, SOUNDS, WSCRIPTS]}

    out = mod_failures.failing_mods(parsed, on_disk, listed, disk, {SCOPES: "WCS_Scopes"})

    scopes, customize = out
    assert scopes["modId"] == SCOPES and scopes["knock_on"] is False
    assert [(n["modId"], n["state"]) for n in scopes["needs"]] == [
        (NATO, "not_installed"), (RU, "not_installed")]
    assert customize["modId"] == CUSTOMIZE and customize["knock_on"] is True
    assert customize["needs"] == [{"modId": SCOPES, "name": "WCS_Scopes", "state": "failed"}]


def test_a_project_file_not_called_addon_is_read(tmp_path):
    folder = tmp_path / "TaskForceMattockWeapons_5B3ED33ADA805340"
    folder.mkdir()
    (folder / "TFMattockWeapons.gproj").write_text(
        'GameProject {\n Dependencies {\n  "58D0FB3206B6F859" "5614BBCCBB55ED1C"\n }\n}\n')
    assert mod_versions.gproj_dependencies(folder) == ["58D0FB3206B6F859", "5614BBCCBB55ED1C"]


@pytest.fixture
def server_dir(tmp_path, monkeypatch, logged_in):
    spec = {"name": "t", "scenario_id": "{ABC}Missions/x.conf"}
    tid = logged_in.post("/api/templates", json=spec).json()["id"]
    iid = logged_in.post("/api/instances", json={"name": "srv", "template_id": tid}).json()["id"]
    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    return iid, tmp_path / "instances" / str(iid)


def test_the_server_view_on_the_users_host(server_dir, monkeypatch):
    """As on the user's host (#270): WCS_Scopes is in no template, the server
    fetched it for a template mod whose project name differs from its folder."""
    iid, idir = server_dir
    session = idir / "profile" / "logs" / "logs_2026-11-08_03-30-12"
    session.mkdir(parents=True)
    (session / "console.log").write_bytes("﻿".encode() + _real_log().encode())
    addons = idir / "workshop" / "addons"
    for folder, gproj in (
        (f"WCS_Scopes_{SCOPES}", _gproj("WCS_Scopes", BASE, WSCRIPTS, NATO, RU)),
        (f"WCS_Weapon_Scripts_{WSCRIPTS}", _gproj("WCS_Weapon_Scripts", BASE)),
        (f"EscapistsRHS_Customize_faction_{FACTION}", _gproj("EscapistsWCSFORTEXCustomize", SCOPES)),
    ):
        (addons / folder).mkdir(parents=True)
        (addons / folder / "addon.gproj").write_text(gproj)
    (idir / "configs").mkdir(parents=True)
    (idir / "configs" / instance_service.CONFIG_FILENAME).write_text(json.dumps({"game": {"mods": [
        {"modId": FACTION, "name": "Escapists RHS Customize faction"},
    ]}}))
    asked = []

    def fake_asset(mid):
        asked.append(mid)
        return {"name": {NATO: "WCS_NATO", RU: "WCS_RU"}[mid]}

    monkeypatch.setattr(instance_service.workshop, "get_asset", fake_asset)

    out = instance_service.mod_failures(iid)

    assert out["failed"] is True and out["log"] == "logs/logs_2026-11-08_03-30-12/console.log"
    scopes, faction = out["mods"]
    assert scopes["modId"] == SCOPES and scopes["in_template"] is False
    assert [(n["name"], n["state"], n["in_template"]) for n in scopes["needs"]] == [
        ("WCS_NATO", "not_installed", False), ("WCS_RU", "not_installed", False)]
    assert scopes["pulled_in_by"] == [{"modId": FACTION, "name": "Escapists RHS Customize faction"}]
    # Matched through its .gproj ID, not its folder's name.
    assert faction["modId"] == FACTION and faction["log_name"] == "EscapistsWCSFORTEXCustomize"
    assert faction["name"] == "Escapists RHS Customize faction"
    assert faction["knock_on"] is True and faction["in_template"] is True
    assert faction["pulled_in_by"] == []
    assert sorted(asked) == sorted([NATO, RU])


def test_pulled_in_by_follows_dependencies_on_disk():
    deps = {"T1": ["MID"], "MID": ["F"], "T2": ["OTHER"], "F": ["T1"]}  # a cycle is harmless
    assert mod_failures.pulled_in_by(["F", "T2"], ["T1", "T2"], deps) == {"F": ["T1"]}


def test_a_project_name_is_read_from_the_gproj(tmp_path):
    folder = tmp_path / f"EscapistsRHS_Customize_faction_{FACTION}"
    folder.mkdir()
    (folder / "addon.gproj").write_text(_gproj("EscapistsWCSFORTEXCustomize", SCOPES))
    assert mod_versions.gproj_project(folder) == ("EscapistsWCSFORTEXCustomize", [SCOPES])
    assert mod_versions.gproj_project(tmp_path) == (None, [])


def test_a_healthy_last_start_reports_nothing(server_dir):
    iid, idir = server_dir
    session = idir / "profile" / "logs" / "logs_2026-11-08_04-00-00"
    session.mkdir(parents=True)
    (session / "console.log").write_text("Addon dirs:\nEntered online game state.\n")
    out = instance_service.mod_failures(iid)
    assert out["available"] is True and out["failed"] is False and out["mods"] == []


def test_no_log_yet(server_dir):
    iid, _idir = server_dir
    assert instance_service.mod_failures(iid) == {"available": False, "failed": False}


def test_the_endpoint(logged_in, monkeypatch):
    monkeypatch.setattr(instance_service, "mod_failures", lambda i: {"available": False, "failed": False})
    assert logged_in.get("/api/instances/1/mod-failures").json() == {"available": False, "failed": False}


def test_a_session_cut_short_by_the_stop_does_not_hide_the_failure(server_dir, monkeypatch):
    """Seen on a real host: the crash monitor stopped a server that failed to
    start again and again; its newest session was killed before the error."""
    import os

    iid, idir = server_dir
    logs = idir / "profile" / "logs"
    failed = logs / "logs_2026-12-12_14-03-38"
    failed.mkdir(parents=True)
    (failed / "console.log").write_bytes(COMPILE_FIXTURE.read_bytes())
    cut = logs / "logs_2026-12-12_14-03-44"
    cut.mkdir(parents=True)
    (cut / "console.log").write_text("14:03:44.102 ENGINE       : Addon dirs:\n")
    os.utime(failed / "console.log", (1000, 1000))
    os.utime(cut / "console.log", (2000, 2000))

    monkeypatch.setattr(instance_service, "container_status", lambda i, *a: "exited")
    # Stopped by the user, not given up on: the newest session is the last start.
    monkeypatch.setattr(instance_service.start_guard, "given_up", lambda i: None)
    assert instance_service.mod_failures(iid)["failed"] is False
    monkeypatch.setattr(instance_service.start_guard, "given_up", lambda i: {"failures": 4})
    out = instance_service.mod_failures(iid)
    assert out["failed"] is True and out["log"].startswith("logs/logs_2026-12-12_14-03-38")

    # While the server runs, its newest session is still going: nothing to show.
    monkeypatch.setattr(instance_service, "container_status", lambda i, *a: "running")
    assert instance_service.mod_failures(iid)["failed"] is False


UNAVAILABLE_LOG = """\
13:32:45.182 BACKEND   (E): Addon 62AEE76905899CDB (SM_ADMINTOOLS) - Addon is not supported on any platform!
13:32:45.182 BACKEND   (E): 1 addons are not downloadable! Cannot start until they are removed from server config.
13:32:45.182 BACKEND   (E): Failed to fetch addon details from workshop API! Repeat later or try different mods.
13:32:45.380 ENGINE    (E): Unable to initialize the game
"""


def test_a_mod_the_workshop_will_not_give_is_named():
    # Real host, 2026-12-12: a mod locked to a release that does not exist.
    parsed = mod_failures.parse(UNAVAILABLE_LOG)
    assert parsed["failed"] is True
    assert parsed["unavailable"] == [{"modId": "62AEE76905899CDB", "name": "SM_ADMINTOOLS",
                                      "message": "Addon is not supported on any platform!"}]


def test_the_server_view_names_a_mod_the_workshop_will_not_give(server_dir):
    iid, idir = server_dir
    session = idir / "profile" / "logs" / "logs_2026-12-12_13-32-44"
    session.mkdir(parents=True)
    (session / "console.log").write_text(UNAVAILABLE_LOG)
    (idir / "configs").mkdir(parents=True)
    (idir / "configs" / instance_service.CONFIG_FILENAME).write_text(json.dumps({"game": {"mods": [
        {"modId": "62AEE76905899CDB", "name": "SM Admin Tools", "version": "9.9.9"}]}}))
    (mod,) = instance_service.mod_failures(iid)["mods"]
    assert mod["reason"] == "unavailable" and mod["name"] == "SM Admin Tools"
    assert mod["in_template"] is True and mod["message"].startswith("Addon is not supported")
