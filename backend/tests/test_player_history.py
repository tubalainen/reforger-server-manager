"""The player history: console.log files on disk read into sessions."""
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlmodel import Session

import config
from models import Instance, get_engine
from services import player_history
from tests.test_player_log import JOIN_A, LEAVE_A, PLAY_A, UUID_A

KEY = "the-hosts-own-key"


@pytest.fixture
def instances_root():
    root = Path(config.settings.data_dir) / "instances"
    shutil.rmtree(root, ignore_errors=True)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _server(name="Everon", iid=None):
    with Session(get_engine()) as session:
        inst = Instance(id=iid, name=name, game_port=2001, a2s_port=17777, rcon_port=19999)
        session.add(inst)
        session.commit()
        return inst.id


def _log(root, iid, run, lines, header=True, age=None):
    path = root / str(iid) / "profile" / "logs" / f"logs_{run}" / "console.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    day, clock = run.split("_")
    text = ""
    if header:
        when = f"{day} {clock.replace('-', ':')}"
        text += ("---------------------------------------------\n"
                 f"Log /home/profile/logs/logs_{run}/console.log started at {when} ({when} UTC)\n\n")
    text += "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    if age is not None:
        past = time.time() - age
        os.utime(path, (past, past))
    return path


def test_a_finished_run_becomes_one_session(instances_root):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + PLAY_A + LEAVE_A)
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert (s["name"], s["server_name"], s["ip"], s["port"]) == (
        "Matt the Medic", "Everon", "203.0.113.9", 48137)
    assert s["connected_at"] == "2026-12-10T20:39:37.976000+00:00"
    assert (s["end_reason"], s["reason_code"], s["seconds"]) == ("left", 9, 1222)
    assert s["identity_id"] == UUID_A and s["steam_id"] == "76561198000000001"
    detail = player_history.player(UUID_A)
    assert [e["kind"] for e in detail["events"]] == ["faction", "editor"]
    # Read once: a second pass adds nothing.
    player_history.ingest()
    assert player_history.sessions()["total"] == 1


def test_a_session_spans_passes_and_midnight(instances_root):
    iid = _server()
    path = _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A)
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert s["online"] is True
    leave = [line.replace("21:00:00", "00:10:00") for line in LEAVE_A]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(leave) + "\n")
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert s["online"] is False
    assert s["disconnected_at"] == "2026-12-11T00:10:00.001000+00:00"


def test_a_new_run_closes_whoever_the_old_one_left_on(instances_root):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + ["03:00:01.000 DEFAULT      : quit"])
    _log(instances_root, iid, "2026-12-11_03-00-04", ["03:00:05.000 DEFAULT      : hi"])
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert s["end_reason"] == "server_stopped"
    assert s["disconnected_at"] == "2026-12-11T03:00:01+00:00"


def test_a_quiet_log_means_a_stopped_server(instances_root):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A, age=3600)
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert s["end_reason"] == "server_stopped"


def test_players_group_sessions_and_search(instances_root):
    a = _server("Everon")
    b = _server("Arland")
    _log(instances_root, a, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    _log(instances_root, b, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    player_history.ingest()
    [p] = player_history.players()
    assert (p["sessions"], p["ips"], sorted(p["servers"])) == (2, 1, ["Arland", "Everon"])
    assert player_history.players(q="203.0.113")[0]["player_key"] == UUID_A
    assert player_history.players(q="nobody") == []
    assert player_history.sessions(instance_id=b)["total"] == 1
    assert "Matt the Medic" in player_history.export_csv()


def test_prune_drops_old_sessions(instances_root, monkeypatch):
    iid = _server()
    _log(instances_root, iid, "2026-01-01_20-38-53", JOIN_A + LEAVE_A)
    player_history.ingest()
    assert player_history.prune() == 1
    assert player_history.sessions()["total"] == 0


def test_off_reads_nothing(instances_root, monkeypatch):
    monkeypatch.setattr(config.settings, "player_history_days", 0)
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    assert player_history.ingest() == 0


def test_api_reads_for_all_and_deletes_with_the_hoster_key(logged_in, instances_root,
                                                           monkeypatch):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    player_history.ingest()
    assert logged_in.get("/api/players/sessions").json()["total"] == 1
    assert logged_in.get("/api/players/players").json()[0]["name"] == "Matt the Medic"
    assert logged_in.get("/api/players/player", params={"key": UUID_A}).status_code == 200
    assert logged_in.get("/api/players/player", params={"key": "x"}).status_code == 404
    csv = logged_in.get("/api/players/export.csv")
    assert csv.headers["content-type"].startswith("text/csv")
    monkeypatch.setattr(config.settings, "hoster_key", KEY)
    assert logged_in.delete("/api/players/history").status_code == 403
    assert logged_in.delete("/api/players/player", params={"key": UUID_A}).status_code == 403
    r = logged_in.delete("/api/players/player", params={"key": UUID_A},
                         headers={"X-Hoster-Key": KEY})
    assert r.json() == {"removed": 1}
    assert logged_in.get("/api/players/sessions").json()["total"] == 0


def test_api_needs_a_login(client):
    assert client.get("/api/players/sessions").status_code == 401


def test_a_kick_from_the_manager_lands_on_the_session(instances_root):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A)
    player_history.ingest()
    player_history.note_action(iid, "kick", "Kicked from the manager", player_id=1)
    events = player_history.player(UUID_A)["events"]
    assert events[-1]["kind"] == "kick"


def test_a_log_cleared_while_players_are_on_closes_their_sessions(instances_root):
    # A clean start after a template switch, or deleting a server with its data,
    # removes the log: nothing will ever say the player left.
    iid = _server()
    path = _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + ["20:50:00.000 DEFAULT      : last"])
    player_history.ingest()
    assert player_history.sessions()["sessions"][0]["online"] is True
    shutil.rmtree(path.parent)
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert (s["online"], s["end_reason"]) == (False, "server_stopped")
    assert s["disconnected_at"] == "2026-12-10T20:50:00+00:00"


def test_turning_it_off_closes_who_is_on(instances_root, monkeypatch):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A)
    player_history.ingest()
    monkeypatch.setattr(config.settings, "player_history_days", 0)
    player_history.ingest()
    [s] = player_history.sessions()["sessions"]
    assert s["online"] is False


def test_csv_does_not_hand_a_spreadsheet_a_formula(instances_root):
    iid = _server()
    evil = [line.replace("Matt the Medic", "=HYPERLINK(1)") for line in JOIN_A + LEAVE_A]
    _log(instances_root, iid, "2026-12-10_20-38-53", evil)
    player_history.ingest()
    text = player_history.export_csv()
    assert "'=HYPERLINK(1)" in text
    assert ",=HYPERLINK" not in text


def test_online_now_lists_open_sessions_and_where(instances_root):
    a = _server("Everon")
    b = _server("Arland")
    _log(instances_root, a, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    _log(instances_root, b, "2026-12-10_20-38-53", JOIN_A)
    player_history.ingest()
    [now] = player_history.sessions(online=True)["sessions"]
    assert now["server_name"] == "Arland"
    assert player_history.sessions(online=False)["total"] == 1
    [p] = player_history.players()
    assert sorted(p["servers"]) == ["Arland", "Everon"]
    assert p["online_on"] == ["Arland"]


# ---- who is on now, for a server's Players tab ----------------------------

def test_live_roster_lists_who_is_on_however_long_ago_they_joined(instances_root):
    # The roster used to be read from the last few thousand lines of Docker's
    # log: a player who joined before those was counted but not listed.
    iid = _server()
    noise = [f"20:5{n % 10}:00.000 DEFAULT      : FPS: 60.0, Player: 1" for n in range(6000)]
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + PLAY_A + noise)
    player_history.ingest()
    now = datetime(2026, 12, 10, 21, 39, 37, 976000, tzinfo=UTC)
    [p] = player_history.live_roster(iid, now=now)
    assert (p["key"], p["name"], p["player_id"]) == ("rpl:0x00000000", "Matt the Medic", 1)
    assert (p["identity_id"], p["steam_id"], p["platform"]) == (UUID_A, "76561198000000001", "PC")
    assert (p["ip"], p["faction"]) == ("203.0.113.9", "#AR-Faction_USSR (USSR)")
    assert p["online_seconds"] == 3600


def test_live_roster_drops_a_player_who_left(instances_root):
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A + LEAVE_A)
    player_history.ingest()
    assert player_history.live_roster(iid) == []


def test_live_roster_outlives_a_deleted_history(instances_root):
    # Deleting the history removes the saved sessions, not the players.
    iid = _server()
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A)
    player_history.ingest()
    player_history.delete_history(iid)
    assert [p["name"] for p in player_history.live_roster(iid)] == ["Matt the Medic"]


def test_live_roster_has_nothing_to_go_by(instances_root, monkeypatch):
    iid = _server()
    assert player_history.live_roster(iid) is None  # no log yet
    _log(instances_root, iid, "2026-12-10_20-38-53", JOIN_A)
    assert player_history.live_roster(iid) is None  # not read yet
    player_history.ingest()
    # A restart: the new run's log is there, the next pass has not read it.
    _log(instances_root, iid, "2026-12-11_03-00-04", ["03:00:05.000 DEFAULT      : hi"])
    assert player_history.live_roster(iid) is None
    player_history.ingest()
    assert player_history.live_roster(iid) == []
    monkeypatch.setattr(config.settings, "player_history_days", 0)
    assert player_history.live_roster(iid) is None  # turned off
