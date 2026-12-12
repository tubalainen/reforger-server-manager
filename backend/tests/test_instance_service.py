import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from models import Instance
from services import instance_service
from services.template_service import TemplateSpec, render_config_json


def _inst(**over):
    base = dict(id=1, name="srv", template_id=1, branch="stable",
                game_port=2005, a2s_port=17780, rcon_port=20002)
    base.update(over)
    return Instance(**base)


def _template_config(**over):
    spec = TemplateSpec(
        name="t", scenario_id="{ABC}Missions/x.conf",
        mods=[{"modId": "AAA", "name": "A", "version": "1.0"}],
        rcon_password="secret", **over,
    )
    return render_config_json(spec)


def test_render_bakes_instance_ports():
    cfg = instance_service.render_instance_config(_template_config(), _inst(), "203.0.113.5")
    assert cfg["bindPort"] == 2005
    assert cfg["publicPort"] == 2005
    assert cfg["publicAddress"] == "203.0.113.5"
    assert cfg["a2s"]["port"] == 17780
    assert cfg["rcon"]["port"] == 20002


def test_render_without_public_address_leaves_it():
    cfg = instance_service.render_instance_config(_template_config(), _inst(), "")
    # empty public address must not overwrite the template's value
    assert "publicAddress" not in cfg or cfg["publicAddress"] == ""


def test_restart_policy_mapping():
    assert instance_service._restart_policy(_inst(auto_start=True, auto_restart=True)) == "unless-stopped"
    assert instance_service._restart_policy(_inst(auto_start=True, auto_restart=False)) == "unless-stopped"
    assert instance_service._restart_policy(_inst(auto_start=False, auto_restart=True)) == "on-failure"
    assert instance_service._restart_policy(_inst(auto_start=False, auto_restart=False)) == "no"


def test_parse_server_status_reads_latest_line():
    log = (
        "some boot noise\n"
        "FPS: 30.0, frame time (avg: 33 ms), Mem: 900000 kB, Player: 1, AI: 0\n"
        "more noise\n"
        "FPS: 59.9, frame time (avg: 16.7 ms), Mem: 1190747 kB, Player: 12, AI: 40, Veh: 3\n"
    )
    s = instance_service.parse_server_status(log)
    assert s == {"fps": 59.9, "mem_kb": 1190747, "players": 12}


def test_parse_server_status_none_when_absent():
    assert instance_service.parse_server_status("no status here") is None


def test_parse_server_status_tolerates_variants():
    # plural "Players:", reordered fields, and a line with FPS but no player/mem
    log = (
        "FPS: 20.0 (starting up)\n"  # newer line, FPS only -> mem/players None
    )
    s = instance_service.parse_server_status(log)
    assert s == {"fps": 20.0, "mem_kb": None, "players": None}

    log2 = "Player: 3, Mem: 500000 kB, FPS: 45.5, AI: 10\n"  # fields reordered
    s2 = instance_service.parse_server_status(log2)
    assert s2 == {"fps": 45.5, "mem_kb": 500000, "players": 3}

    log3 = "FPS: 60.0, Mem: 900000 kB, Players: 7\n"  # plural Players
    assert instance_service.parse_server_status(log3)["players"] == 7


def test_parse_server_status_reads_players_connected_network_line():
    # Real logs: player count is on its own NETWORK line, not the FPS line (#38).
    log = (
        "  NETWORK      : Players connecting: 0\n"
        "  NETWORK      : Players connected: 1 / 1\n"
    )
    s = instance_service.parse_server_status(log)
    assert s == {"fps": None, "mem_kb": None, "players": 1}


def test_parse_server_status_combines_separate_fps_and_player_lines():
    # FPS from a -logStats line, player count from a later NETWORK line: both win.
    log = (
        "DEFAULT : FPS: 58.0, frame time (avg: 17 ms), Mem: 1000000 kB, Player: 0, AI: 0\n"
        "lots of noise\n"
        "  NETWORK      : Players connected: 3 / 3\n"
    )
    s = instance_service.parse_server_status(log)
    assert s == {"fps": 58.0, "mem_kb": 1000000, "players": 3}


# The two real -logStats lines from issue #126 (12 players with per-client RTT,
# and an empty server with no client tail).
_FRAME_FULL = (
    "  DEFAULT      : FPS: 59.9, frame time (avg: 16.7 ms, min: 3.0 ms, max: 48.0 ms, "
    "mean: 16.8 ms, median: 16.8 ms), Mem: 2712416 kB, Player: 12, AI: 117, AIChar: 54, "
    "Veh: 4 (15), Proj (S: 0, M: 0, G: 0 | 0), "
    "Streaming(Dynam: 1244, Static: 18706, Disabled: 161 | New: 0, Del: 0, Bump: 16), "
    "[C0], PktLoss: 0/100, Rtt: 14 ms, [C1], PktLoss: 0/100, Rtt: 5 ms, "
    "[C7], PktLoss: 0/100, Rtt: 11 ms, [C4], PktLoss: 0/100, Rtt: 21 ms, "
    "[C5], PktLoss: 0/100, Rtt: 13 ms, [C6], PktLoss: 0/100, Rtt: 10 ms, "
    "[C3], PktLoss: 0/100, Rtt: 7 ms, [C8], PktLoss: 0/100, Rtt: 10 ms, "
    "[C9], PktLoss: 0/100, Rtt: 15 ms, [C2], PktLoss: 0/100, Rtt: 6 ms, "
    "[C10], PktLoss: 0/100, Rtt: 15 ms, [C11], PktLoss: 0/100, Rtt: 20 ms"
)
_FRAME_EMPTY = (
    "  DEFAULT      : FPS: 60.0, frame time (avg: 16.7 ms, min: 14.4 ms, max: 19.6 ms, "
    "mean: 16.7 ms, median: 16.5 ms), Mem: 2149908 kB, Player: 0, AI: 0, AIChar: 0, "
    "Veh: 0 (0), Proj (S: 0, M: 0, G: 0 | 0), "
    "Streaming(Dynam: 325, Static: 18761, Disabled: 79 | New: 0, Del: 0, Bump: 16)"
)


def test_parse_frame_stats_full_line():
    p = instance_service.parse_frame_stats(_FRAME_FULL)
    assert p["fps"] == 59.9
    assert p["frame_time_ms"] == {
        "avg": 16.7, "min": 3.0, "max": 48.0, "mean": 16.8, "median": 16.8
    }
    assert p["mem_kb"] == 2712416
    assert p["players"] == 12
    assert p["ai"] == 117
    assert p["ai_char"] == 54
    # The parenthesised value is vehicles spawned (per the wiki); the leading one
    # is the server's own (undocumented) figure.
    assert p["veh"] == {"spawned": 15, "other": 4}
    assert p["proj"] == {"shells": 0, "missiles": 0, "grenades": 0, "total": 0}
    assert p["streaming"] == {
        "dynamic": 1244, "static": 18706, "disabled": 161,
        "new": 0, "del": 0, "bump": 16,
    }
    assert len(p["clients"]) == 12
    assert p["clients"][0] == {"id": 0, "pkt_loss": "0/100", "rtt_ms": 14}
    assert p["clients"][-1] == {"id": 11, "pkt_loss": "0/100", "rtt_ms": 20}


def test_parse_frame_stats_empty_server_has_no_clients():
    p = instance_service.parse_frame_stats(_FRAME_EMPTY)
    assert p["players"] == 0 and p["ai"] == 0 and p["ai_char"] == 0
    assert p["veh"] == {"spawned": 0, "other": 0}
    assert p["clients"] == []  # no [C#] tail on an empty server


def test_parse_frame_stats_newest_line_wins():
    # Both lines are detailed; the most recent frame is the one shown (#126).
    p = instance_service.parse_frame_stats(_FRAME_FULL + "\n" + _FRAME_EMPTY + "\n")
    assert p["players"] == 0 and p["clients"] == []


def test_parse_frame_stats_none_without_a_detailed_line():
    # A plain count line (no "frame time (") isn't a nerd-stats line.
    assert instance_service.parse_frame_stats("FPS: 60.0, Mem: 900000 kB, Players: 7\n") is None
    assert instance_service.parse_frame_stats("no stats here\n") is None


def test_parse_frame_stats_ignores_config_echo():
    # The startup config echo must never be read as a live sample (#85): only the
    # real frame line's FPS/AI win, not maxFPS/aiLimit.
    line = (
        "  DEFAULT      : maxFPS: 99 aiLimit: 300 FPS: 60.0, frame time (avg: 10 ms), "
        "Player: 2, AI: 5\n"
    )
    p = instance_service.parse_frame_stats(line)
    assert p["fps"] == 60.0 and p["ai"] == 5 and p["players"] == 2


def test_parse_frame_stats_partial_line_leaves_missing_groups_empty():
    # An older/short build line: only avg frame time, no vehicles/proj/streaming.
    p = instance_service.parse_frame_stats(
        "FPS: 59.9, frame time (avg: 16.7 ms), Mem: 1190747 kB, Player: 12, AI: 40, Veh: 3\n"
    )
    assert p["frame_time_ms"] == {"avg": 16.7}
    assert p["veh"] is None and p["proj"] is None and p["streaming"] is None
    assert p["clients"] == []


def test_parse_frame_stats_timestamp_from_log_pairs():
    # Given (timestamp, line) pairs, the reading's own time comes back as `at`.
    ts = datetime(2026, 7, 19, 19, 13, tzinfo=UTC)
    p = instance_service.parse_frame_stats([(ts, _FRAME_EMPTY)])
    assert p["at"] == ts.isoformat()


def _names(roster):
    return [(p["player_num"], p["name"]) for p in roster]


def test_parse_roster_lists_connected_players():
    log = (
        "boot noise\n"
        "10:00:01:100 NETWORK : Player #0 Alice 203.0.113.7:2001 connected\n"
        "10:00:02:200 NETWORK : Player #1 Bob 203.0.113.8:2001 connected\n"
    )
    roster = instance_service.parse_roster(log)
    assert _names(roster) == [(0, "Alice"), (1, "Bob")]
    assert [p["ip"] for p in roster] == ["203.0.113.7", "203.0.113.8"]


def test_parse_roster_removes_players_who_left():
    log = (
        "Player #0 Alice 203.0.113.7:2001 connected\n"
        "Player #1 Bob 203.0.113.8:2001 connected\n"
        "Player #0 Alice disconnected\n"
    )
    assert _names(instance_service.parse_roster(log)) == [(1, "Bob")]


def test_parse_roster_handles_names_with_spaces_and_missing_ip():
    # Names may contain spaces; some builds omit the "ip:port" before "connected".
    log = (
        "Player #4 Foxtrot Actual 198.51.100.5:2001 connected\n"
        "Player #5 Lone Wolf connected\n"
    )
    roster = instance_service.parse_roster(log)
    assert _names(roster) == [(4, "Foxtrot Actual"), (5, "Lone Wolf")]
    assert roster[1]["ip"] is None


def test_parse_roster_reconnect_updates_name_keeps_slot():
    log = (
        "Player #2 OldName 203.0.113.7:2001 connected\n"
        "Player #2 OldName disconnected\n"
        "Player #2 NewName 203.0.113.7:2001 connected\n"
    )
    assert _names(instance_service.parse_roster(log)) == [(2, "NewName")]


def test_parse_roster_empty_when_no_join_lines():
    # "disconnected" must not be misread as a connect, and unrelated lines ignored.
    assert instance_service.parse_roster("FPS: 60.0, Player: 0\nrandom noise\n") == []


# A join exactly as a real Reforger 1.x server logs it (ids changed). Note the
# address is in PARENTHESES: #126 only expected it bare, so "(ip:port)" ended up
# in the player's name and the GUI showed "MATT... (203.0..." (#213).
_REAL_JOIN = [
    "18:13:08.696 RPL          : ServerImpl event: authenticating (identity=0x00000000, address=203.0.113.9:63583)",
    "18:13:08.879 RPL          : ServerImpl event: connected (identity=0x00000000)",
    "18:13:08.892  DEFAULT      : BattlEye Server: Adding player identity=0x00000000, name='Matt the Medic'",
    "18:13:08.892  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic (203.0.113.9:63583) connected'",
    "18:13:08.892  DEFAULT      : BattlEye Server: Setting GUID for player identity=0x00000000, GUID=76561198000000001",
    "18:13:08.892  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic - BE GUID: 0FF29685078407615EF8FAEADC59B566'",
    "18:13:23.123 NETWORK      : Player connected: connectionID=0",
    "18:13:23.123 NETWORK      : ### Connecting player: connectionID=0, Name=",
    "18:13:26.208   NETWORK      : ### Creating player: PlayerId=1, Name=Matt the Medic",
    "18:13:26.811   NETWORK      : ### Updating player: PlayerId=1, Name=Matt the Medic, IdentityId=25C9BB9D-FDD7-4BE9-898E-CAC20A551DD2",
    "18:13:26.811   NETWORK      : Players connected: 1 / 1",
]
_REAL_LEAVE = [
    "18:13:31.644 RPL          : ServerImpl event: disconnected (identity=0x00000000), group=1, reason=9",
    "18:13:31.674  DEFAULT      : BattlEye Server: Disconnect player identity=0x00000000",
    "18:13:31.674  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic disconnected'",
    "18:13:31.690 NETWORK      : Player disconnected: connectionID=0",
]


def test_parse_roster_reads_a_real_join_without_the_address_in_the_name():
    [player] = instance_service.parse_roster("\n".join(_REAL_JOIN))
    assert player == {
        "player_num": 0,
        "name": "Matt the Medic",
        "ip": "203.0.113.9",
        "connected_at": None,
        "online_seconds": None,
        "platform": "PC",
        "steam_id": "76561198000000001",
        "be_guid": "0ff29685078407615ef8faeadc59b566",
        "player_id": 1,
        "identity_id": "25c9bb9d-fdd7-4be9-898e-cac20a551dd2",
        "key": "rpl:0x00000000",
        "faction": None,
    }


def test_parse_roster_real_leave_empties_it():
    assert instance_service.parse_roster("\n".join(_REAL_JOIN + _REAL_LEAVE)) == []


def test_parse_roster_keeps_a_parenthesised_name_apart_from_the_address():
    log = "BattlEye Server: 'Player #3 Bob (CDN) (198.51.100.4:2001) connected'"
    [player] = instance_service.parse_roster(log)
    assert (player["name"], player["ip"]) == ("Bob (CDN)", "198.51.100.4")


def test_parse_roster_ipv6_address():
    log = "BattlEye Server: 'Player #1 Ada ([2001:db8::7]:2001) connected'"
    [player] = instance_service.parse_roster(log)
    assert (player["name"], player["ip"]) == ("Ada", "2001:db8::7")


def test_parse_roster_marks_a_console_player():
    log = "\n".join([
        "BattlEye Server: Adding player identity=0x00000002, name='Pad Player'",
        "BattlEye Server: 'Player #2 Pad Player (203.0.113.20:1000) connected'",
        "BattlEye Server: Setting GUID for player identity=0x00000002, GUID=[u8; 64]",
    ])
    [player] = instance_service.parse_roster(log)
    assert (player["platform"], player["steam_id"]) == ("Console", None)


def test_parse_roster_guid_line_before_the_connect_line_still_lands():
    log = "\n".join([
        "BattlEye Server: Adding player identity=0x00000005, name='Early'",
        "BattlEye Server: Setting GUID for player identity=0x00000005, GUID=76561198000000005",
        "BattlEye Server: 'Player #5 Early (203.0.113.5:1000) connected'",
    ])
    [player] = instance_service.parse_roster(log)
    assert player["steam_id"] == "76561198000000005"


def test_parse_roster_ties_engine_ids_to_the_right_namesake():
    # Two players called "Bob": the engine line follows the second Bob's join,
    # so it belongs to him, not to the Bob who already has his ids.
    log = "\n".join([
        "'Player #0 Bob (203.0.113.1:1) connected'",
        "### Updating player: PlayerId=1, Name=Bob, IdentityId=11111111-1111-1111-1111-111111111111",
        "'Player #1 Bob (203.0.113.2:1) connected'",
        "### Updating player: PlayerId=2, Name=Bob, IdentityId=22222222-2222-2222-2222-222222222222",
    ])
    first, second = instance_service.parse_roster(log)
    assert (first["player_id"], second["player_id"]) == (1, 2)


def test_parse_roster_join_time_from_log_timestamps():
    joined = datetime(2026, 10, 11, 8, 0, 0, tzinfo=UTC)
    pairs = [(joined, _REAL_JOIN[3])]
    [player] = instance_service.parse_roster(pairs, now=joined + timedelta(minutes=90))
    assert player["connected_at"] == "2026-10-11T08:00:00+00:00"
    assert player["online_seconds"] == 5400


def test_parse_public_address_from_registration_line():
    # The real BACKEND registration line reveals the public IP (#46).
    log = (
        "  BACKEND      : Ping Site: frankfurt\n"
        "  BACKEND      : Server registered with address: 203.0.113.7:2001\n"
    )
    assert instance_service.parse_public_address(log) == "203.0.113.7"


def test_parse_public_address_none_when_absent():
    assert instance_service.parse_public_address("no address here") is None


STARTUP_LOG = (
    "  SCRIPT       : Loading mods\n"
    "  RESOURCES    : Loading world\n"
)
ONLINE_LOG = STARTUP_LOG + (
    "  BACKEND      : Server registered with address: 203.0.113.7:2002\n"
    "  BACKEND      : Direct Join Code: 12345\n"
    "  DEFAULT      : Entered online game state.\n"
    "  WORLD        : Frame start\n"
)


def test_parse_server_state_starting_until_the_server_says_it_is_up():
    # A running container is not a joinable server: mods and the world load first (#76).
    assert instance_service.parse_server_state(STARTUP_LOG) == instance_service.STATE_STARTING
    assert instance_service.parse_server_state(ONLINE_LOG) == instance_service.STATE_ONLINE


def test_parse_server_state_online_from_game_state_line_alone():
    # A private (unlisted) server never registers with the backend, but still
    # enters the online game state.
    log = STARTUP_LOG + "  DEFAULT      : Entered online game state.\n"
    assert instance_service.parse_server_state(log) == instance_service.STATE_ONLINE


def test_parse_server_state_online_from_the_periodic_stats_line():
    # On a long-lived server the one-shot startup lines scroll out of the tail we
    # read; the -logStats line keeps proving the world is running.
    log = "  DEFAULT      : FPS: 60.0, Mem: 1190747 kB, Player: 2\n"
    assert instance_service.parse_server_state(log) == instance_service.STATE_ONLINE


class _FakeLogContainer:
    """A container whose logs behave like a real daemon's.

    Lines are (timestamp, text) pairs spanning both runs. `since` is honoured the
    way docker actually honours it: the SDK truncates it to whole seconds, so a
    previous-run line written in the same second the new run began still comes
    through — the case that kept a restarted server looking online (#76).
    """

    def __init__(self, started, lines=()):
        self.id = "cid-1"
        self.attrs = {"State": {"StartedAt": started}}
        self.lines = list(lines)

    def logs(self, tail=None, since=None, timestamps=False):
        out = []
        for ts, text in self.lines:
            if since is not None and ts < since.replace(microsecond=0):
                continue  # docker's second-granularity filter
            out.append(f"{ts.isoformat().replace('+00:00', '')}Z {text}" if timestamps else text)
        return ("\n".join(out) + "\n").encode()


def _ts(second, micro=0):
    return datetime(2026, 7, 14, 10, 0, second, micro, tzinfo=UTC)


def test_current_run_log_ignores_the_previous_run():
    # Docker keeps a container's log across restarts. Without anchoring on
    # StartedAt, a restarting server would look online because the run BEFORE it
    # was (#76) — and its stale FPS/player numbers would be served as current.
    instance_service._online_runs.clear()
    c = _FakeLogContainer(
        started="2026-07-14T10:00:30Z",
        lines=[
            (_ts(10), "  DEFAULT      : Entered online game state."),   # previous run
            (_ts(20), "  DEFAULT      : FPS: 60.0, Player: 5"),          # previous run
            (_ts(31), "  SCRIPT       : Loading mods"),                  # current run
        ],
    )
    log = instance_service.current_run_log(c)
    assert "Entered online game state" not in log
    assert "Loading mods" in log
    assert instance_service.server_state(c, log) == instance_service.STATE_STARTING


def test_current_run_log_drops_a_previous_line_from_the_start_second():
    # The regression behind the #76 follow-up: docker's `since` is truncated to
    # whole seconds, so the dying run's last stats line — written in the same
    # second the new run started — slipped through and reported the freshly
    # restarting server as online. Line timestamps are compared at full precision.
    instance_service._online_runs.clear()
    c = _FakeLogContainer(
        started="2026-07-14T10:00:30.800000Z",
        lines=[
            (_ts(30, 100000), "  DEFAULT      : FPS: 60.0, Player: 5"),  # previous run!
            (_ts(31), "  SCRIPT       : Loading mods"),                  # current run
        ],
    )
    log = instance_service.current_run_log(c)
    assert "FPS" not in log
    assert instance_service.server_state(c, log) == instance_service.STATE_STARTING


def test_restarting_an_instance_forgets_that_the_old_run_was_online():
    # The memo must not outlive the run it describes, however the restart happens.
    instance_service._online_runs.clear()
    c = _FakeLogContainer(started="2026-07-14T10:00:00Z")
    assert instance_service.server_state(c, ONLINE_LOG) == instance_service.STATE_ONLINE

    instance_service.forget_run(c.id)
    assert instance_service.server_state(c, STARTUP_LOG) == instance_service.STATE_STARTING


def test_max_fps_config_echo_is_not_a_live_fps_reading():
    # "maxFPS: 60" in a startup config echo must not read as an FPS sample — nor
    # as proof the world is running, since the stats line doubles as that (#76).
    log = "  ENGINE       : maxFPS: 60\n"
    assert instance_service.parse_server_status(log) is None
    assert instance_service.parse_server_state(log) == instance_service.STATE_STARTING


def test_config_echo_is_never_read_as_live_server_stats():
    # The server logs its own CONFIG too. Unanchored, `Players?:` matches inside
    # "maxPlayers:" — so a config echo reported 64 players on an empty server, and
    # fed that into the summary bar's player total (#85). Same trap as maxFPS.
    log = "  ENGINE       : maxPlayers: 64, maxFPS: 60, maxMem: 8000 kB\n"
    assert instance_service.parse_server_status(log) is None
    assert instance_service.parse_server_state(log) == instance_service.STATE_STARTING

    # ...while the real stats line still parses in full.
    real = "  DEFAULT      : FPS: 59.9, Mem: 1190747 kB, Player: 12\n"
    assert instance_service.parse_server_status(real) == {
        "fps": 59.9, "mem_kb": 1190747, "players": 12,
    }


def test_server_state_stays_online_once_seen_for_that_run():
    # The proof lines eventually scroll away; a server that came up stays up
    # until its container restarts.
    instance_service._online_runs.clear()
    c = _FakeLogContainer(started="2026-07-14T10:00:00Z")
    assert instance_service.server_state(c, ONLINE_LOG) == instance_service.STATE_ONLINE
    assert instance_service.server_state(c, "  WORLD  : nothing telling here\n") == (
        instance_service.STATE_ONLINE
    )
    # ...but a restart (new StartedAt) is a fresh run and must prove itself again.
    c.attrs["State"]["StartedAt"] = "2026-07-14T11:30:00Z"
    assert instance_service.server_state(c, STARTUP_LOG) == instance_service.STATE_STARTING


def test_inject_stats_logging_adds_arg_and_respects_user_override():
    assert instance_service._inject_stats_logging("").startswith("-logStats ")
    # existing args are preserved alongside the injected -logStats
    out = instance_service._inject_stats_logging("-nds 3")
    assert "-logStats" in out and "-nds 3" in out
    # a user-set -logStats is left exactly as-is (no duplicate)
    assert instance_service._inject_stats_logging("-logStats 5000") == "-logStats 5000"


class _FakeEnvContainer:
    def __init__(self, env, fail=False):
        self.attrs = {"Config": {"Env": env}}
        self._fail = fail

    def reload(self):
        if self._fail:
            raise AttributeError("cannot inspect")


def test_container_env_match_detects_stale_launch_params():
    # Docker bakes env at container creation, so a template's launch parameters
    # edited afterwards were silently ignored on a plain restart (#79).
    matches = instance_service._container_env_matches
    desired = {"ARMA_PARAMS": "-logStats 10000 -nds 3", "STEAM_APPID": "1874900"}

    assert matches(_FakeEnvContainer(
        ["ARMA_PARAMS=-logStats 10000 -nds 3", "STEAM_APPID=1874900", "PATH=/usr/bin"]
    ), desired) is True
    # the template's launch params changed -> the container is stale
    assert matches(_FakeEnvContainer(
        ["ARMA_PARAMS=-logStats 10000", "STEAM_APPID=1874900"]
    ), desired) is False
    # still covers the old -logStats check (#38): missing key -> stale
    assert matches(_FakeEnvContainer(["STEAM_APPID=1874900"]), desired) is False
    # uninspectable container -> True, so we never destroy what we can't read
    assert matches(_FakeEnvContainer([], fail=True), desired) is True


def _seed_instance_data(tmp_path, monkeypatch):
    """A realistic on-disk instance: baked mods, a save, logs."""
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(_inst(id=1))
        session.commit()
    idir = tmp_path / "instances" / "1"
    (idir / "workshop" / "591AF5BDA9F7CEEB").mkdir(parents=True)
    (idir / "workshop" / "591AF5BDA9F7CEEB" / "addon.pak").write_bytes(b"x" * 1000)
    (idir / "profile" / "save").mkdir(parents=True)
    (idir / "profile" / "save" / "world.bin").write_bytes(b"s" * 100)
    (idir / "profile" / "logs" / "session1").mkdir(parents=True)
    (idir / "profile" / "logs" / "session1" / "console.log").write_bytes(b"l" * 10)
    (idir / "configs").mkdir(parents=True)
    (idir / "configs" / "server.json").write_text("{}")
    return idir


def test_desired_environment_pins_the_save_and_addons_dirs_to_the_mounts():
    # The image only DEFAULTS -profile to /home/profile and the addons dir to
    # /reforger/workshop (acemod launch.py reads ARMA_PROFILE / ARMA_WORKSHOP_DIR).
    # We pin them to the paths we bind-mount: if a future image changed a default,
    # the persistent save (<profile>/.save/game) would be written INSIDE the
    # container and the next container rebuild would silently take it with it (#79).
    env = instance_service._desired_environment(_inst(), None)
    assert env["ARMA_PROFILE"] == instance_service.PROFILE_DIR == "/home/profile"
    assert env["ARMA_WORKSHOP_DIR"] == instance_service.WORKSHOP_DIR == "/reforger/workshop"


def test_the_save_dir_the_server_actually_uses_is_detected(tmp_path, monkeypatch):
    # The real server writes its persistence to <profile>/.save/game.
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(_inst(id=1))
        session.commit()
    save = tmp_path / "instances" / "1" / "profile" / ".save" / "game"
    save.mkdir(parents=True)
    (save / "world.bin").write_bytes(b"s" * 512)
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    saves = {i["target"]: i for i in instance_service.instance_data(1)["items"]}["saves"]
    assert saves["paths"] == ["profile/.save"]
    assert saves["size_bytes"] == 512
    assert saves["mount"] == instance_service.PROFILE_DIR


def test_a_save_nested_below_the_profile_top_level_is_found(tmp_path, monkeypatch): # #160
    """The engine does not commit to one depth for the save tree.

    Looking only at the profile's top level reported "empty" for a server with a
    real save, which is the row people check before wiping something.
    """
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(_inst(id=1))
        session.commit()
    profile = tmp_path / "instances" / "1" / "profile"
    save = profile / "profile" / ".save" / "app_user" / "game"
    save.mkdir(parents=True)
    (save / "savepoint.json").write_bytes(b"s" * 256)
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    saves = {i["target"]: i for i in instance_service.instance_data(1)["items"]}["saves"]
    # Since #179 the whole nested profile is reported as one node — it holds the
    # save and nothing that is excluded — so the point stands: the bytes of a save
    # one level deeper than expected are found, not reported as an empty row.
    assert saves["paths"] == ["profile/profile"]
    assert saves["size_bytes"] == 256


def test_the_save_scan_does_not_walk_into_the_other_targets(tmp_path, monkeypatch): # #160
    """Logs and the mod bake are counted under their own targets.

    A .db dropped in a log dir must not also land in the save total — and the
    scan must never descend the addons tree, which can be tens of gigabytes.
    """
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(_inst(id=1))
        session.commit()
    profile = tmp_path / "instances" / "1" / "profile"
    (profile / "logs" / "session").mkdir(parents=True)
    (profile / "logs" / "session" / "leftover.db").write_bytes(b"x" * 999)
    (profile / "addons" / "deep").mkdir(parents=True)
    (profile / "addons" / "deep" / "cache.db").write_bytes(b"x" * 999)
    (profile / ".save").mkdir()
    (profile / ".save" / "world.bin").write_bytes(b"s" * 64)
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    saves = {i["target"]: i for i in instance_service.instance_data(1)["items"]}["saves"]
    assert saves["paths"] == ["profile/.save"]
    assert saves["size_bytes"] == 64


def test_instance_data_reports_the_templates_persistence_settings(tmp_path, monkeypatch): # #160
    """The save row is the persistence settings' output, so name them."""
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(models.Template(
            id=1, name="Conflict Everon",
            config_json=_template_config(persistence_enabled=True, hive_id=7),
        ))
        session.add(_inst(id=1))
        session.commit()
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    persistence = instance_service.instance_data(1)["persistence"]
    assert persistence["persistence"] is True
    assert persistence["hive_id"] == 7
    assert persistence["template_name"] == "Conflict Everon"


def test_instance_data_survives_a_template_that_no_longer_exists(tmp_path, monkeypatch): # #160
    """The files on disk are real whether or not the template still is."""
    from sqlmodel import Session

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    with Session(models.get_engine()) as session:
        session.add(_inst(id=1))
        session.commit()
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    persistence = instance_service.instance_data(1)["persistence"]
    assert persistence == {"persistence": False, "hive_id": None, "template_name": None}


def test_instance_data_reports_what_is_on_disk(tmp_path, monkeypatch):
    _seed_instance_data(tmp_path, monkeypatch)
    monkeypatch.setattr(instance_service.docker_service, "ping", lambda: False)

    data = instance_service.instance_data(1)
    by_target = {i["target"]: i for i in data["items"]}

    assert by_target["mods"]["size_bytes"] == 1000
    assert by_target["mods"]["paths"] == ["workshop"]
    assert by_target["saves"]["size_bytes"] == 100
    assert by_target["saves"]["paths"] == ["profile/save"]
    assert by_target["logs"]["files"] == 1


def test_clear_instance_data_wipes_only_the_chosen_targets(tmp_path, monkeypatch):
    idir = _seed_instance_data(tmp_path, monkeypatch)
    monkeypatch.setattr(instance_service, "container_status", lambda _id: "exited")

    # The real delete runs in a sibling container (the files are root-owned);
    # here, act it out on the paths the service asks to remove.
    asked = {}

    class FakeContainers:
        def run(self, image, entrypoint=None, command=None, **kw):
            # sh -c REMOVE_SCRIPT sh PATH...: the names are arguments.
            assert command[:3] == ["-c", instance_service.REMOVE_SCRIPT, "sh"]
            asked["paths"] = command[3:]
            import shutil
            for path in command[3:]:
                shutil.rmtree(idir / path.removeprefix("/idata/"), ignore_errors=True)

    monkeypatch.setattr(
        instance_service.docker_service, "get_client",
        lambda: type("C", (), {"containers": FakeContainers()})(),
    )

    out = instance_service.clear_instance_data(1, ["mods", "saves"])

    assert {r["target"] for r in out["removed"]} == {"mods", "saves"}
    assert not (idir / "workshop" / "591AF5BDA9F7CEEB").exists()  # bake thrown away
    assert not (idir / "profile" / "save").exists()               # save wiped
    assert (idir / "profile" / "logs" / "session1" / "console.log").exists()  # kept
    assert (idir / "configs" / "server.json").exists()            # never touched
    # the dirs the server expects are recreated, empty
    assert (idir / "workshop").is_dir() and not any((idir / "workshop").iterdir())


def test_clear_instance_data_refuses_while_the_server_runs(tmp_path, monkeypatch):
    _seed_instance_data(tmp_path, monkeypatch)
    monkeypatch.setattr(instance_service, "container_status", lambda _id: "running")
    with pytest.raises(instance_service.InstanceError, match="Stop the server"):
        instance_service.clear_instance_data(1, ["saves"])


def test_clear_instance_data_rejects_an_unknown_target(tmp_path, monkeypatch):
    _seed_instance_data(tmp_path, monkeypatch)
    monkeypatch.setattr(instance_service, "container_status", lambda _id: "exited")
    # Targets are a fixed vocabulary; nothing a caller sends reaches a path or a shell.
    with pytest.raises(instance_service.InstanceError, match="Nothing selected"):
        instance_service.clear_instance_data(1, ["../../etc"])


def test_instance_data_404s_for_an_instance_that_does_not_exist(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    # Without this it happily reported "0 B, nothing here" for any id at all.
    with pytest.raises(instance_service.InstanceError, match="not found"):
        instance_service.instance_data(999)


def _fake_purge_client(idir, monkeypatch, calls):
    """Act out the sibling-container rm the same way the real purge would."""
    instances_root = idir.parent

    class FakeContainers:
        def run(self, image, entrypoint=None, command=None, **kw):
            import shutil
            calls.append(command[1])
            for part in command[1].split("rm -rf ")[1:]:
                rel = part.split("'")[1].replace("/idata/", "")
                shutil.rmtree(instances_root / rel, ignore_errors=True)

    monkeypatch.setattr(
        instance_service.docker_service, "get_client",
        lambda: type("C", (), {"containers": FakeContainers()})(),
    )
    monkeypatch.setattr(instance_service.docker_service, "find_instance_container", lambda _id: None)


def test_delete_instance_purges_the_whole_dir_when_asked(tmp_path, monkeypatch):
    idir = _seed_instance_data(tmp_path, monkeypatch)
    calls = []
    _fake_purge_client(idir, monkeypatch, calls)

    instance_service.delete_instance(1, purge_data=True)

    assert not idir.exists()             # nothing left on disk — no orphan folder
    assert len(calls) == 1               # one sibling-container wipe
    from sqlmodel import Session

    import models
    with Session(models.get_engine()) as session:
        assert session.get(Instance, 1) is None  # DB row gone too


def test_delete_instance_keeps_data_by_default(tmp_path, monkeypatch):
    idir = _seed_instance_data(tmp_path, monkeypatch)
    calls = []
    _fake_purge_client(idir, monkeypatch, calls)

    instance_service.delete_instance(1)  # no purge

    assert idir.exists()                 # data left behind, as before
    assert calls == []                   # no wipe container spun up


def test_delete_instance_purge_is_a_noop_without_a_data_dir(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(instance_service.docker_service, "find_instance_container", lambda _id: None)
    ran = []
    monkeypatch.setattr(
        instance_service.docker_service, "get_client",
        lambda: ran.append(1) or (_ for _ in ()).throw(AssertionError("should not run")),
    )
    # An instance that never started has no folder — purge must not spin up a container.
    instance_service.delete_instance(999, purge_data=True)
    assert ran == []


def test_list_and_resolve_log_files(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    profile = tmp_path / "instances" / "1" / "profile" / "logs" / "session1"
    profile.mkdir(parents=True)
    (profile / "console.log").write_text("hello")
    (profile / "crash.mdmp").write_bytes(b"\x00\x01")
    (profile / "ignore.dat").write_text("nope")  # non-log suffix filtered out

    files = instance_service.list_log_files(1)
    paths = {f["path"] for f in files}
    assert "logs/session1/console.log" in paths
    assert "logs/session1/crash.mdmp" in paths
    assert not any("ignore.dat" in p for p in paths)

    resolved = instance_service.resolve_log_file(1, "logs/session1/console.log")
    assert resolved.read_text() == "hello"


def test_resolve_log_file_blocks_traversal(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    (tmp_path / "instances" / "1" / "profile").mkdir(parents=True)
    (tmp_path / "secret.log").write_text("secret")
    with pytest.raises(instance_service.InstanceError):
        instance_service.resolve_log_file(1, "../../../../secret.log")


def test_prune_old_logs_removes_stale_sessions(tmp_path, monkeypatch):
    import os
    import time

    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(config.settings, "log_retention_days", 7)
    logs = tmp_path / "instances" / "1" / "profile" / "logs"
    old = logs / "old_session"
    new = logs / "new_session"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (old / "console.log").write_text("x")
    old_time = time.time() - 10 * 86400
    os.utime(old, (old_time, old_time))

    assert instance_service.prune_old_logs() == 1
    assert not old.exists()
    assert new.exists()


def test_server_files_ready_detects_binary(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "serverfiles_dir", str(tmp_path))
    assert instance_service.server_files_ready("stable") is False
    branch_dir = tmp_path / "stable"
    branch_dir.mkdir()
    (branch_dir / instance_service.SERVER_BINARY).write_text("#!/bin/sh\n")
    assert instance_service.server_files_ready("stable") is True
    # a different branch is still not ready
    assert instance_service.server_files_ready("experimental") is False


def test_render_no_rcon_when_template_has_none():
    spec = TemplateSpec(name="t", scenario_id="{ABC}Missions/x.conf")  # no rcon_password
    cfg = instance_service.render_instance_config(render_config_json(spec), _inst(), "")
    assert "rcon" not in cfg
    # a2s still gets the instance port
    assert cfg["a2s"]["port"] == 17780


def test_render_preserves_scenario_and_mods():
    cfg = instance_service.render_instance_config(_template_config(), _inst(), "")
    assert cfg["game"]["scenarioId"] == "{ABC}Missions/x.conf"
    assert cfg["game"]["mods"][0]["modId"] == "AAA"


def test_create_container_uses_acemod_contract(tmp_path, monkeypatch):
    """Guard the container spec: image, volumes, ports, env, labels.

    This is what would break a real launch, so verify it without a daemon.
    """
    import config
    from services import docker_service

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(config.settings, "serverfiles_dir", str(tmp_path / "sf"))
    monkeypatch.setattr(config.settings, "reforger_server_image", "test/image:1")
    monkeypatch.setattr(config.settings, "public_address", "203.0.113.5")
    # This test pins the published-port contract, which only exists in bridge
    # mode (Docker Desktop). Host mode is asserted separately below (#150).
    monkeypatch.setattr(docker_service, "use_host_network", lambda: False)

    captured = {}

    class FakeContainers:
        def create(self, image, **kw):
            captured["image"] = image
            captured.update(kw)
            class C:
                id = "deadbeefcafe0000"
            return C()

    class FakeClient:
        containers = FakeContainers()

    monkeypatch.setattr(docker_service, "get_client", lambda: FakeClient())

    inst = _inst(branch="experimental")
    cfg_path = tmp_path / "instances" / "1" / "configs" / "server.json"
    instance_service._create_container(inst, cfg_path)

    assert captured["image"] == "test/image:1"
    assert captured["name"] == "reforger-instance-1"
    # ACE Mod contract: use our mounted config, don't self-generate
    assert captured["environment"]["ARMA_CONFIG"] == "server.json"
    # never self-install: instances run the pre-downloaded files
    assert captured["environment"]["SKIP_INSTALL"] == "true"
    assert captured["environment"]["STEAM_APPID"] == "1890870"  # experimental
    assert captured["environment"]["SERVER_PUBLIC_PORT"] == "2005"
    assert captured["environment"]["SERVER_PUBLIC_ADDRESS"] == "203.0.113.5"
    # server binds the same port it is published on (host == container)
    assert captured["environment"]["SERVER_BIND_PORT"] == "2005"
    # -logStats is injected so the server emits FPS/player status lines (#38)
    assert "-logStats" in captured["environment"]["ARMA_PARAMS"]
    # ports published 1:1 so A2S/RCON queries reach the right internal port
    assert captured["ports"]["2005/udp"] == 2005
    assert captured["ports"]["17780/udp"] == 17780
    assert captured["ports"]["20002/udp"] == 20002
    # mounts: shared serverfiles at /reforger + per-instance dirs
    targets = {m["Target"] for m in captured["mounts"]}
    assert targets == {"/reforger", "/reforger/Configs", "/home/profile", "/reforger/workshop"}
    # labels let us rediscover the container after a restart
    assert captured["labels"][docker_service.LABEL_INSTANCE_ID] == "1"
    assert captured["labels"][docker_service.LABEL_ROLE] == docker_service.ROLE_INSTANCE
    # auto_restart default True -> container survives Docker/host restart (#17)
    assert captured["restart_policy"] == {"Name": "unless-stopped"}


def test_a_server_carries_what_the_supervisor_shows(tmp_path, monkeypatch):
    """The Server Supervisor sees no database: each server labels itself (#204)."""
    import json

    import stacks

    kw = _create_with(monkeypatch, tmp_path, host_network=True)
    assert kw["labels"][stacks.LABEL_NAME] == "srv"
    assert kw["labels"][stacks.LABEL_GAME_PORT] == "2005"
    assert kw["labels"][stacks.LABEL_A2S_PORT] == "17780"
    assert kw["labels"][stacks.LABEL_RCON_PORT] == "20002"
    # No template config, no player limit to state.
    assert stacks.LABEL_MAX_PLAYERS not in kw["labels"]
    assert stacks.LABEL_TEMPLATE not in kw["labels"]

    labels = instance_service._display_labels(
        _inst(), json.dumps({"game": {"maxPlayers": 64}}), "Conflict Everon")
    assert labels[stacks.LABEL_MAX_PLAYERS] == "64"
    assert labels[stacks.LABEL_TEMPLATE] == "Conflict Everon"


def test_a_server_whose_labels_drifted_is_recreated():
    """A renamed server or a new player limit reaches the Supervisor on the next start."""
    import stacks

    class C:
        labels = {stacks.LABEL_NAME: "old", stacks.LABEL_GAME_PORT: "2005"}

    desired = instance_service._display_labels(_inst(name="new"), None)
    assert instance_service._container_labels_match(C(), desired) is False
    C.labels = dict(desired)
    assert instance_service._container_labels_match(C(), desired) is True
    # A limit the server did not have before is drift too.
    assert instance_service._container_labels_match(
        C(), {**desired, stacks.LABEL_MAX_PLAYERS: "32"}) is False
    # So is another template, or one started before servers named their template.
    assert instance_service._container_labels_match(
        C(), {**desired, stacks.LABEL_TEMPLATE: "Game Master"}) is False

    class Unreadable:
        @property
        def labels(self):
            raise KeyError("Config")

    assert instance_service._container_labels_match(Unreadable(), desired) is True


# --------------------------------------------------------------------------- #
# Scheduled restarts
# --------------------------------------------------------------------------- #

def test_normalise_times_sorts_dedupes_and_pads():
    assert instance_service._normalise_times(["4:00", "16:30", "04:00"]) == ["04:00", "16:30"]


@pytest.mark.parametrize("bad", ["24:00", "12:60", "noon", "1200", "", "12:5"])
def test_normalise_times_rejects_malformed(bad):
    with pytest.raises(instance_service.InstanceError):
        instance_service._normalise_times([bad])


def test_schedule_times_reads_and_survives_garbage():
    assert instance_service.schedule_times(_inst()) == []  # default: no schedule
    good = _inst(restart_schedule_json=json.dumps({"times": ["04:00", "16:00"]}))
    assert instance_service.schedule_times(good) == ["04:00", "16:00"]
    assert instance_service.schedule_times(_inst(restart_schedule_json="not json")) == []


def test_due_scheduled_restart_fires_once_per_window():
    times = ["04:00", "16:00"]
    grace = instance_service.SCHEDULE_CATCHUP_GRACE_SECONDS

    # Just before 04:00 — nothing due.
    assert instance_service._due_scheduled_restart(
        times, datetime(2026, 7, 8, 3, 59), None, grace
    ) is None

    # At 04:00 with no prior service — the 04:00 occurrence is due.
    now = datetime(2026, 7, 8, 4, 0, 10)
    due = instance_service._due_scheduled_restart(times, now, None, grace)
    assert due == datetime(2026, 7, 8, 4, 0)

    # Already serviced this window — not due again.
    assert instance_service._due_scheduled_restart(times, now, due, grace) is None


def test_due_scheduled_restart_skips_stale_window():
    # 04:00 schedule, but it is now 06:00 (2h late) — beyond the 1h grace, so
    # a manager that was down does not restart a recovered server on boot.
    assert instance_service._due_scheduled_restart(
        ["04:00"], datetime(2026, 7, 8, 6, 0), None,
        instance_service.SCHEDULE_CATCHUP_GRACE_SECONDS,
    ) is None


def test_next_scheduled_restart_today_then_tomorrow():
    times = ["04:00", "16:00"]
    # before both -> next is today 04:00
    assert instance_service._next_scheduled_restart(
        times, datetime(2026, 7, 8, 2, 0)
    ) == datetime(2026, 7, 8, 4, 0)
    # between them -> next is today 16:00
    assert instance_service._next_scheduled_restart(
        times, datetime(2026, 7, 8, 10, 0)
    ) == datetime(2026, 7, 8, 16, 0)
    # after both -> wraps to tomorrow's earliest (04:00)
    assert instance_service._next_scheduled_restart(
        times, datetime(2026, 7, 8, 18, 0)
    ) == datetime(2026, 7, 9, 4, 0)
    # no schedule -> None
    assert instance_service._next_scheduled_restart([], datetime(2026, 7, 8, 18, 0)) is None


def test_next_restart_label_formats_server_local():
    inst = _inst(restart_schedule_json=json.dumps({"times": ["16:00"]}))
    label = instance_service.next_restart_label(inst, now=datetime(2026, 7, 8, 10, 0))
    assert label == "2026-07-08 16:00"
    assert instance_service.next_restart_label(_inst()) is None  # no schedule


def test_due_scheduled_restart_picks_latest_of_several():
    # Both 04:00 and 05:00 are past and within grace at 05:10 — pick the latest.
    due = instance_service._due_scheduled_restart(
        ["04:00", "05:00"], datetime(2026, 7, 8, 5, 10), None, 3600
    )
    assert due == datetime(2026, 7, 8, 5, 0)


def test_container_uptime_seconds_parses_docker_timestamp():
    from datetime import datetime, timedelta

    started = (datetime.now(UTC) - timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%S.123456789Z"
    )
    c = type("C", (), {"attrs": {"State": {"StartedAt": started}}})()
    secs = instance_service._container_uptime_seconds(c)
    assert secs is not None and 290 <= secs <= 310  # ~5 minutes


def test_container_uptime_none_when_never_started():
    c = type("C", (), {"attrs": {"State": {"StartedAt": "0001-01-01T00:00:00Z"}}})()
    assert instance_service._container_uptime_seconds(c) is None


def test_container_ports_match_detects_stale_mapping(monkeypatch):
    # Published-port drift only exists in bridge mode; host networking has no
    # bindings at all and is covered separately (#150).
    from services import docker_service
    monkeypatch.setattr(docker_service, "use_host_network", lambda: False)
    inst = _inst()  # game 2005, a2s 17780, rcon 20002

    class FakeContainer:
        def __init__(self, bindings):
            self.attrs = {"HostConfig": {"PortBindings": bindings}}

        def reload(self):
            pass

    current = FakeContainer({
        "2005/udp": [{"HostIp": "", "HostPort": "2005"}],
        "17780/udp": [{"HostIp": "", "HostPort": "17780"}],
        "20002/udp": [{"HostIp": "", "HostPort": "20002"}],
    })
    assert instance_service._container_ports_match(current, inst) is True

    # Pre-v0.16 mapping: A2S/RCON forwarded from fixed internal 17777/19999
    stale = FakeContainer({
        "2001/udp": [{"HostIp": "", "HostPort": "2005"}],
        "17777/udp": [{"HostIp": "", "HostPort": "17780"}],
        "19999/udp": [{"HostIp": "", "HostPort": "20002"}],
    })
    assert instance_service._container_ports_match(stale, inst) is False


def test_container_ports_match_true_when_unreadable():
    # A container we can't inspect must never be force-recreated.
    class Broken:
        def reload(self):
            raise instance_service.DockerException("boom")
        attrs = {}

    assert instance_service._container_ports_match(Broken(), _inst()) is True


def test_create_container_applies_launch_params(tmp_path, monkeypatch):
    import config
    from services import docker_service
    from services.template_service import LaunchParams

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(config.settings, "serverfiles_dir", str(tmp_path / "sf"))

    captured = {}

    class FakeContainers:
        def create(self, image, **kw):
            captured.update(kw)
            return type("C", (), {"id": "x" * 16})()

    monkeypatch.setattr(docker_service, "get_client",
                        lambda: type("Cl", (), {"containers": FakeContainers()})())

    launch = LaunchParams(max_fps=90, no_backend=True, auto_reload_scenario=300)
    instance_service._create_container(_inst(), tmp_path / "server.json", launch)
    env = captured["environment"]
    assert env["ARMA_MAX_FPS"] == "90"
    assert "-noBackend" in env["ARMA_PARAMS"]
    assert "-autoreload 300" in env["ARMA_PARAMS"]


# --------------------------------------------------------------------------- #
# #113: network staleness detection + graceful manager shutdown/resume
# --------------------------------------------------------------------------- #

class _FakeNetContainer:
    def __init__(self, networks, fail=False):
        self.attrs = {"NetworkSettings": {"Networks": networks}}
        self._fail = fail

    def reload(self):
        if self._fail:
            raise AttributeError("cannot inspect")


def _patch_live_network(monkeypatch, net_id="live-id", missing=False):
    from docker.errors import NotFound

    from services import docker_service

    class FakeNetworks:
        def get(self, name):
            if missing:
                raise NotFound("no such network")
            return type("N", (), {"id": net_id})()

    monkeypatch.setattr(docker_service, "get_client",
                        lambda: type("Cl", (), {"networks": FakeNetworks()})())


def test_container_network_ok_detects_disconnect_and_stale_id(monkeypatch):
    # A container disconnected from the network (the manual workaround for the
    # compose-down failure) or pointing at a removed-and-recreated network's old
    # id starts without DNS: 'Curl error=Could not resolve hostname' (#113).
    _patch_live_network(monkeypatch, net_id="live-id")
    ok = instance_service._container_network_ok

    assert ok(_FakeNetContainer({"reforger-net": {"NetworkID": "live-id"}})) is True
    # empty NetworkID (stopped container): nothing to compare -> keep it
    assert ok(_FakeNetContainer({"reforger-net": {"NetworkID": ""}})) is True
    # endpoint gone entirely -> the docker-network-disconnect case
    assert ok(_FakeNetContainer({})) is False
    # endpoint referencing the OLD network id -> the down/up recreate case
    assert ok(_FakeNetContainer({"reforger-net": {"NetworkID": "old-id"}})) is False


def test_container_network_ok_never_destroys_what_it_cannot_verify(monkeypatch):
    _patch_live_network(monkeypatch, missing=True)
    # the network itself is unreadable/absent -> recreating the container
    # cannot help; keep it and let the start fail loudly
    assert instance_service._container_network_ok(
        _FakeNetContainer({"reforger-net": {"NetworkID": "x"}})) is True
    _patch_live_network(monkeypatch)
    assert instance_service._container_network_ok(
        _FakeNetContainer({}, fail=True)) is True


class _FakeLifecycleContainer:
    def __init__(self, status, cid=None):
        self.status = status
        self.id = cid or f"cid-{status}"
        self.name = self.id
        self.stopped = False
        self.removed = False

    def stop(self, timeout=None):
        self.stopped = True

    def remove(self, force=False):
        self.removed = True


def test_shutdown_all_instances_stops_running_and_removes_all(monkeypatch):
    from services import docker_service

    monkeypatch.setattr(docker_service, "ping", lambda: True)
    running = _FakeLifecycleContainer("running")
    exited = _FakeLifecycleContainer("exited")
    monkeypatch.setattr(docker_service, "instance_containers",
                        lambda: {1: running, 2: exited})

    instance_service.shutdown_all_instances()

    # the running server is stopped gracefully; BOTH containers are removed so
    # no endpoint keeps the compose network 'in use' (#113). desired_state is
    # left alone, so reconcile brings the auto_start ones back next boot (#115).
    assert running.stopped and running.removed
    assert not exited.stopped and exited.removed


def test_shutdown_handles_many_running_instances(monkeypatch):
    # The reporter runs several servers at once: EVERY running one must be
    # stopped and EVERY container removed, or a leftover keeps the network in
    # use and `docker compose down` fails again (#113).
    from services import docker_service

    monkeypatch.setattr(docker_service, "ping", lambda: True)
    servers = {i: _FakeLifecycleContainer("running", cid=f"inst-{i}") for i in range(1, 6)}
    monkeypatch.setattr(docker_service, "instance_containers", lambda: servers)

    instance_service.shutdown_all_instances()

    assert all(c.stopped for c in servers.values())
    assert all(c.removed for c in servers.values())


# --------------------------------------------------------------------------- #
# #115: the two toggles must keep distinct meanings — a reboot is not a crash
# --------------------------------------------------------------------------- #

def _reconcile_harness(monkeypatch, instances, statuses):
    """Wire reconcile_and_recover against fake DB instances + container statuses.

    `statuses` maps instance id -> the current container status reconcile sees;
    returns the list of instance ids that got (re)started.
    """
    from services import docker_service

    monkeypatch.setattr(docker_service, "ping", lambda: True)
    monkeypatch.setattr(instance_service, "_all_instances", lambda _s: instances)
    monkeypatch.setattr(instance_service, "server_files_ready", lambda _b: True)
    monkeypatch.setattr(instance_service, "container_status",
                        lambda iid, *a, **k: statuses.get(iid, "absent"))
    started = []
    monkeypatch.setattr(instance_service, "start_instance", lambda iid: started.append(iid))
    # a clean slate for the crash-detection memory each test
    monkeypatch.setattr(instance_service, "_seen_running", set())
    return started


def test_reboot_does_not_restart_a_no_autostart_server(monkeypatch):
    # auto_restart on, auto_start OFF: after a reboot the manager restarts fresh,
    # has never seen this server running, so it must NOT bring it back (#115).
    inst = _inst(id=1, auto_restart=True, auto_start=False, desired_state="running")
    started = _reconcile_harness(monkeypatch, [inst], {1: "exited"})

    instance_service.reconcile_and_recover()

    assert started == []  # the bug was that it started here


def test_autostart_server_comes_back_after_reboot(monkeypatch):
    inst = _inst(id=1, auto_restart=False, auto_start=True, desired_state="running")
    started = _reconcile_harness(monkeypatch, [inst], {1: "absent"})

    instance_service.reconcile_and_recover()

    assert started == [1]


def test_crash_while_running_is_recovered_by_autorestart(monkeypatch):
    # auto_restart on, auto_start OFF: once the manager has SEEN it running, a
    # later exit is a genuine crash and must be recovered.
    inst = _inst(id=1, auto_restart=True, auto_start=False, desired_state="running")
    started = _reconcile_harness(monkeypatch, [inst], {1: "running"})

    instance_service.reconcile_and_recover()      # sees it running -> remembers it
    assert started == []
    # now it crashes; _seen_running still holds id 1, so this is a real crash
    monkeypatch.setattr(instance_service, "container_status", lambda iid, *a, **k: "exited")
    instance_service.reconcile_and_recover()

    assert started == [1]


def test_stopped_server_is_never_recovered(monkeypatch):
    inst = _inst(id=1, auto_restart=True, auto_start=True, desired_state="stopped")
    started = _reconcile_harness(monkeypatch, [inst], {1: "exited"})

    instance_service.reconcile_and_recover()

    assert started == []


# --------------------------------------------------------------------------- #
# #116: warn when a running server's template changed since it started
# --------------------------------------------------------------------------- #

def test_template_changed_since_start(monkeypatch):
    from datetime import timedelta

    class _C:
        def __init__(self, started_iso):
            self.attrs = {"State": {"StartedAt": started_iso}}

    start = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)
    container = _C("2026-07-19T12:00:00.000000000Z")

    changed = instance_service._template_changed_since_start
    # template edited AFTER the server started -> stale, warn
    assert changed(container, start + timedelta(minutes=5)) is True
    # template last edited BEFORE the start -> current, no warning
    assert changed(container, start - timedelta(minutes=5)) is False
    # naive (SQLite) timestamps are treated as UTC, not rejected
    assert changed(container, (start + timedelta(minutes=5)).replace(tzinfo=None)) is True
    # missing pieces never claim a change
    assert changed(None, start) is False
    assert changed(container, None) is False


# --------------------------------------------------------------------------- #
# CPU % must be a real 0-100% of the whole machine, not the Docker per-core
# figure that read as "over max" to users.
# --------------------------------------------------------------------------- #

class _StatsContainer:
    def __init__(self, stats):
        self._stats = stats

    def stats(self, stream=False):
        return self._stats


def test_cpu_percent_is_share_of_the_whole_machine():
    # In the window the container used 100 of the host's 1000 ns of CPU time on
    # a 2-core box: that's 10% of the whole machine, not the 20% per-core figure
    # the old formula produced by multiplying by the core count.
    c = _StatsContainer({
        "cpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 2000, "online_cpus": 2},
        "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
        "memory_stats": {"usage": 1000, "limit": 2000},
    })
    assert instance_service._docker_cpu_mem(c)["cpu_percent"] == 10.0


def test_cpu_percent_caps_at_100_when_every_core_is_maxed():
    # Container CPU time == the host's total CPU time => all cores pinned => 100%,
    # never core_count * 100.
    c = _StatsContainer({
        "cpu_stats": {"cpu_usage": {"total_usage": 5000}, "system_cpu_usage": 5000, "online_cpus": 8},
        "precpu_stats": {"cpu_usage": {"total_usage": 1000}, "system_cpu_usage": 1000},
        "memory_stats": {"usage": 1, "limit": 2},
    })
    assert instance_service._docker_cpu_mem(c)["cpu_percent"] == 100.0


# --------------------------------------------------------------------------- #
# instance_stats roster wiring (#126)
# --------------------------------------------------------------------------- #

def _stats_stubs(monkeypatch, log_text, state="online"):
    """Stub the Docker-facing pieces of instance_stats so only parsing runs."""
    from sqlmodel import Session

    import models

    with Session(models.get_engine()) as s:
        s.add(_inst(id=1))
        s.commit()

    fake_container = object()
    monkeypatch.setattr(instance_service.docker_service,
                        "find_instance_container", lambda _id: fake_container)
    monkeypatch.setattr(instance_service, "status_of", lambda _c: "running")
    monkeypatch.setattr(instance_service, "_container_uptime_seconds", lambda _c: 123)
    monkeypatch.setattr(instance_service, "current_run_log_lines",
                        lambda _c, tail=None: [(None, ln) for ln in log_text.splitlines()])
    monkeypatch.setattr(instance_service, "server_state", lambda _c, _t: state)
    monkeypatch.setattr(instance_service, "cpu_mem_for", lambda _id, _c: {})


def test_instance_stats_includes_the_roster(monkeypatch):
    _stats_stubs(monkeypatch, (
        "  NETWORK : Player #0 Alice 203.0.113.7:2001 connected\n"
        "  NETWORK : Player #1 Bob 203.0.113.8:2001 connected\n"
        "  DEFAULT : FPS: 60.0, Player: 2\n"
    ))
    stats = instance_service.instance_stats(1)
    assert stats["players"] == 2
    assert _names(stats["roster"]) == [(0, "Alice"), (1, "Bob")]
    assert [p["admin"] for p in stats["roster"]] == [False, False]


def test_instance_stats_flags_the_templates_admins(monkeypatch):
    _stats_stubs(monkeypatch, "\n".join([*_REAL_JOIN, "DEFAULT : FPS: 60.0, Player: 1"]))
    from sqlmodel import Session

    import models

    with Session(models.get_engine()) as s:
        s.add(models.Template(
            id=1, name="t", config_json=json.dumps({"game": {"admins": ["76561198000000001"]}}),
        ))
        s.get(models.Instance, 1).template_id = 1
        s.commit()
    [player] = instance_service.instance_stats(1)["roster"]
    assert player["admin"] is True


def test_instance_stats_clears_roster_when_count_is_zero(monkeypatch):
    # A join whose matching "disconnected" scrolled out of the window must not
    # linger once the authoritative count says the server is empty.
    _stats_stubs(monkeypatch, (
        "  NETWORK : Player #0 Ghost 203.0.113.7:2001 connected\n"
        "  DEFAULT : FPS: 60.0, Player: 0\n"
    ))
    stats = instance_service.instance_stats(1)
    assert stats["players"] == 0
    assert stats["roster"] == []


def _listed(*names):
    return [{"key": f"rpl:{n}", "player_num": None, "name": name, "ip": None,
             "connected_at": None, "online_seconds": None, "platform": None,
             "steam_id": None, "be_guid": None, "player_id": n, "identity_id": None,
             "faction": None} for n, name in enumerate(names)]


def test_instance_stats_lists_players_whose_join_left_the_log_tail(monkeypatch):
    # Eight on, one join left in the tail: the player history, which has read the
    # whole run, lists them all.
    _stats_stubs(monkeypatch, (
        "  NETWORK : Player #7 Hank 203.0.113.7:2001 connected\n"
        "  DEFAULT : FPS: 60.0, Player: 8\n"
    ))
    everyone = _listed("Alice", "Bob", "Carol", "Dave", "Erin", "Frank", "Grace", "Hank")
    monkeypatch.setattr(instance_service.player_history, "live_roster",
                        lambda _id, now=None: everyone)
    stats = instance_service.instance_stats(1)
    assert stats["players"] == 8
    assert [p["name"] for p in stats["roster"]] == [p["name"] for p in everyone]
    assert stats["roster_source"] == "history"
    assert all(p["admin"] is False for p in stats["roster"])


def test_instance_stats_keeps_the_log_tail_when_it_names_more(monkeypatch):
    # The history is off (None), or has not caught up with a join yet.
    log = (
        "  NETWORK : Player #0 Alice 203.0.113.7:2001 connected\n"
        "  NETWORK : Player #1 Bob 203.0.113.8:2001 connected\n"
        "  DEFAULT : FPS: 60.0, Player: 2\n"
    )
    _stats_stubs(monkeypatch, log)
    for saved in (None, [], _listed("Alice")):
        monkeypatch.setattr(instance_service.player_history, "live_roster",
                            lambda _id, now=None, saved=saved: saved)
        stats = instance_service.instance_stats(1)
        assert _names(stats["roster"]) == [(0, "Alice"), (1, "Bob")]
        assert stats["roster_source"] == "log"


def test_instance_stats_lists_no_one_while_the_server_is_starting(monkeypatch):
    # A restarted container runs before the game has made its new console.log:
    # the newest log on disk is still the last run's, with whoever was on then.
    _stats_stubs(monkeypatch, "  DEFAULT : loading\n", state="starting")
    monkeypatch.setattr(instance_service.player_history, "live_roster",
                        lambda _id, now=None: _listed("Alice", "Bob"))
    # While starting, the mod download is read too, keyed on the container.
    container = type("C", (), {"id": "c1", "attrs": {}})()
    monkeypatch.setattr(instance_service.docker_service,
                        "find_instance_container", lambda _id: container)
    monkeypatch.setattr(instance_service.mod_download, "progress", lambda *a, **k: None)
    stats = instance_service.instance_stats(1)
    assert stats["server_state"] == "starting"
    assert stats["roster"] == []
    assert stats["roster_source"] == "log"


def test_instance_stats_includes_the_perf_line(monkeypatch):
    # The nerd-stats panel reads stats["perf"], parsed from the server's -logStats
    # line and wired through instance_stats (#126).
    _stats_stubs(monkeypatch, _FRAME_FULL + "\n")
    perf = instance_service.instance_stats(1)["perf"]
    assert perf is not None
    assert perf["players"] == 12
    assert perf["ai_char"] == 54
    assert len(perf["clients"]) == 12


# --------------------------------------------------------------------------- #
# no-new-privileges must NOT be applied to game servers by default (#150)
# --------------------------------------------------------------------------- #

class _FakeSecOptContainer:
    def __init__(self, security_opt=None):
        self.attrs = {"HostConfig": {"SecurityOpt": security_opt}}

    def reload(self):
        pass


def _capture_create(monkeypatch):
    from services import instance_service
    captured = {}

    class _Client:
        class containers:
            @staticmethod
            def create(*a, **kw):
                captured.update(kw)
                return object()

    monkeypatch.setattr(instance_service.docker_service, "get_client", lambda: _Client)
    return captured


def _dummy_instance():
    from models import Instance
    return Instance(id=1, name="t", template_id=1, branch="stable",
                    game_port=2001, a2s_port=17777, rcon_port=19999)


def test_game_containers_have_no_security_opt_by_default(monkeypatch, tmp_path):
    """Applying no-new-privileges broke player connections in v0.45.0 (#150).

    The flag is inherited by every child process and cannot be unset, and
    BattlEye runs as a child of the server — so the server came up normally and
    then refused players.
    """
    import config
    from services import instance_service

    monkeypatch.setattr(config.settings, "instance_no_new_privileges", False)
    captured = _capture_create(monkeypatch)
    instance_service._create_container(_dummy_instance(), tmp_path / "server.json", None)
    assert "security_opt" not in captured, "must be opt-in for game servers"


def test_game_containers_can_opt_back_in(monkeypatch, tmp_path):
    import config
    from services import instance_service

    monkeypatch.setattr(config.settings, "instance_no_new_privileges", True)
    captured = _capture_create(monkeypatch)
    instance_service._create_container(_dummy_instance(), tmp_path / "server.json", None)
    assert captured["security_opt"] == ["no-new-privileges:true"]


def test_container_created_by_v0450_is_recreated(monkeypatch):
    """The fix has to reach servers that already exist.

    Docker bakes SecurityOpt at creation, so without this check an upgrade would
    silently reuse the broken container and nothing would appear to change.
    """
    import config
    from services import instance_service

    stale = _FakeSecOptContainer(security_opt=["no-new-privileges:true"])
    fresh = _FakeSecOptContainer(security_opt=None)

    monkeypatch.setattr(config.settings, "instance_no_new_privileges", False)
    assert instance_service._container_security_opt_matches(stale) is False   # -> recreate
    assert instance_service._container_security_opt_matches(fresh) is True    # -> reuse

    monkeypatch.setattr(config.settings, "instance_no_new_privileges", True)
    assert instance_service._container_security_opt_matches(stale) is True
    assert instance_service._container_security_opt_matches(fresh) is False


# --------------------------------------------------------------------------- #
# Game servers must not sit behind Docker's NAT / userland proxy (#150)
# --------------------------------------------------------------------------- #

def _create_with(monkeypatch, tmp_path, host_network):
    import config
    from services import docker_service, instance_service

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(config.settings, "serverfiles_dir", str(tmp_path / "sf"))
    monkeypatch.setattr(docker_service, "use_host_network", lambda: host_network)

    captured = {}

    class _Client:
        class containers:
            @staticmethod
            def create(image, **kw):
                captured.update(kw)
                class C:
                    id = "c" * 16
                return C()

    monkeypatch.setattr(docker_service, "get_client", lambda: _Client)
    instance_service._create_container(_inst(), tmp_path / "server.json")
    return captured


def test_host_networking_removes_the_proxy_from_the_path(monkeypatch, tmp_path):
    """Bridge networking put docker-proxy in front of every UDP port, rewriting
    the source address to the bridge gateway. Game traffic must not be proxied."""
    kw = _create_with(monkeypatch, tmp_path, host_network=True)
    assert kw["network_mode"] == "host"
    assert "ports" not in kw, "host networking must not publish/NAT ports"
    assert "network" not in kw, "host networking must not join the bridge network"


def test_bridge_mode_still_publishes_ports_for_docker_desktop(monkeypatch, tmp_path):
    """Docker Desktop has no real host networking, so it keeps 1:1 publishing."""
    kw = _create_with(monkeypatch, tmp_path, host_network=False)
    assert "network_mode" not in kw
    assert kw["network"]
    inst = _inst()
    assert kw["ports"] == {
        f"{inst.game_port}/udp": inst.game_port,
        f"{inst.a2s_port}/udp": inst.a2s_port,
        f"{inst.rcon_port}/udp": inst.rcon_port,
    }


def test_bridge_container_is_recreated_onto_host_networking(monkeypatch):
    """Docker fixes NetworkMode at creation, so without this the fix would never
    reach a server that already exists."""
    from services import docker_service, instance_service

    bridged = _FakeSecOptContainer()
    bridged.attrs = {"HostConfig": {"NetworkMode": "reforger-net"}}
    hosted = _FakeSecOptContainer()
    hosted.attrs = {"HostConfig": {"NetworkMode": "host"}}

    monkeypatch.setattr(docker_service, "use_host_network", lambda: True)
    assert instance_service._container_network_mode_matches(bridged) is False  # rebuild
    assert instance_service._container_network_mode_matches(hosted) is True

    monkeypatch.setattr(docker_service, "use_host_network", lambda: False)
    assert instance_service._container_network_mode_matches(bridged) is True
    assert instance_service._container_network_mode_matches(hosted) is False


def test_ports_check_does_not_thrash_under_host_networking(monkeypatch):
    """Host networking has no PortBindings, so an empty set is correct.

    Comparing it against the three desired ports never matched, which recreated
    the container on EVERY start — and under the wrong reason, masking the
    network-mode check that the #150 fix relies on.
    """
    from services import docker_service, instance_service

    hosted = _FakeSecOptContainer()
    hosted.attrs = {"HostConfig": {"NetworkMode": "host", "PortBindings": {}}}

    monkeypatch.setattr(docker_service, "use_host_network", lambda: True)
    assert instance_service._container_ports_match(hosted, _inst()) is True

    # In bridge mode an empty binding set is still genuine drift.
    monkeypatch.setattr(docker_service, "use_host_network", lambda: False)
    assert instance_service._container_ports_match(hosted, _inst()) is False

# --------------------------------------------------------------------------- #
# A reused instance id must not come with the last tenant's data (#187)
# --------------------------------------------------------------------------- #

def _make_template(name="tpl"):
    import json

    from sqlmodel import Session

    import models

    with Session(models.get_engine()) as session:
        template = models.Template(name=name, config_json=json.dumps({"game": {}}))
        session.add(template)
        session.commit()
        session.refresh(template)
        return template.id


def test_a_reused_id_does_not_inherit_the_dead_instances_world(tmp_path, monkeypatch):
    """SQLite hands the highest rowid back out after a delete, and an instance
    deleted without purging leaves its directory — profile, world and backups."""
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    tid = _make_template()

    first, parked = instance_service.create_instance("first", tid, "stable")
    idir = tmp_path / "instances" / str(first.id)
    (idir / "profile" / "profile" / ".save").mkdir(parents=True)
    (idir / "profile" / "profile" / ".save" / "world.bin").write_bytes(b"someone else's")
    (idir / "backups").mkdir()
    (idir / "backups" / "20260101-000000.tar.gz").write_bytes(b"gz")
    assert parked is None

    instance_service.delete_instance(first.id)  # no purge: the data stays behind
    second, parked = instance_service.create_instance("second", tid, "stable")

    assert second.id == first.id, "the id really is handed back out"
    assert parked is not None
    # the new server starts empty...
    assert not (idir / "profile").exists() and not (idir / "backups").exists()
    # ...and nothing was destroyed to achieve it
    moved = Path(parked)
    assert (moved / "profile" / "profile" / ".save" / "world.bin").read_bytes() == b"someone else's"
    assert (moved / "backups" / "20260101-000000.tar.gz").exists()
    assert moved.parent.name == instance_service.ORPHANED_DIRNAME


def test_an_unused_id_is_left_alone(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    tid = _make_template()
    _, parked = instance_service.create_instance("fresh", tid, "stable")
    assert parked is None
    assert not (tmp_path / instance_service.ORPHANED_DIRNAME).exists()


def test_an_empty_leftover_directory_is_not_worth_parking(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    tid = _make_template()
    (tmp_path / "instances" / "1").mkdir(parents=True)
    _, parked = instance_service.create_instance("fresh", tid, "stable")
    assert parked is None


def test_the_instance_is_not_created_if_the_leftovers_cannot_be_moved(tmp_path, monkeypatch):
    """Adopting a dead server's world is the failure this guards against, so a
    move that cannot happen fails the create rather than proceeding."""
    from sqlmodel import Session, select

    import config
    import models

    monkeypatch.setattr(config.settings, "data_dir", str(tmp_path))
    tid = _make_template()
    (tmp_path / "instances" / "1" / "profile").mkdir(parents=True)
    monkeypatch.setattr(
        instance_service.Path, "rename",
        lambda *a, **k: (_ for _ in ()).throw(OSError("read-only file system")),
    )

    with pytest.raises(instance_service.InstanceError, match="could not be moved aside"):
        instance_service.create_instance("doomed", tid, "stable")
    with Session(models.get_engine()) as session:
        assert session.exec(select(models.Instance)).all() == []


# --------------------------------------------------------------------------- #
# Mounts (#206): a server made before volume subpaths is recreated
# --------------------------------------------------------------------------- #
def test_mounts_match_only_what_would_be_mounted_now(monkeypatch, tmp_path):
    import config
    from services import docker_service, instance_service

    monkeypatch.setattr(config.settings, "data_dir", "/data")
    monkeypatch.setattr(config.settings, "serverfiles_dir", "/serverfiles")
    monkeypatch.setattr(docker_service, "_self_mounts", [
        {"Type": "volume", "Name": "reforger-data", "Destination": "/data", "Source": "/v/d"},
        {"Type": "volume", "Name": "reforger-serverfiles-stable",
         "Destination": "/serverfiles/stable", "Source": "/v/s"},
    ])
    inst = _inst(branch="stable")
    wanted = instance_service._desired_mounts(inst)

    current = _FakeSecOptContainer()
    # Docker hands back ReadOnly only when it is set.
    current.attrs = {"HostConfig": {"Mounts": [
        {k: v for k, v in m.items() if k != "ReadOnly"} for m in wanted
    ]}}
    assert instance_service._container_mounts_match(current, inst) is True

    legacy = _FakeSecOptContainer()
    legacy.attrs = {"HostConfig": {"Binds": ["/opt/rsm/data/instances/1/profile:/home/profile:rw"]}}
    assert instance_service._container_mounts_match(legacy, inst) is False

    moved = _FakeSecOptContainer()
    moved.attrs = {"HostConfig": {"Mounts": [dict(wanted[0], Source="team2-serverfiles-stable")]
                                  + wanted[1:]}}
    assert instance_service._container_mounts_match(moved, inst) is False


def test_clearing_passes_hostile_file_names_as_arguments(tmp_path, monkeypatch):
    # A mod chooses the names of the files it writes into the profile. In the
    # old shell string a quote ended the quoting and the rest ran as a command
    # (security review 2026-10-20, F3).
    idir = _seed_instance_data(tmp_path, monkeypatch)
    monkeypatch.setattr(instance_service, "container_status", lambda _id: "exited")
    hostile = "x'; touch pwned; '"  # a file name: no slash
    (idir / "profile" / hostile).write_text("mod data")
    asked = {}

    class FakeContainers:
        def run(self, image, entrypoint=None, command=None, **kw):
            asked["command"] = command

    monkeypatch.setattr(
        instance_service.docker_service, "get_client",
        lambda: type("C", (), {"containers": FakeContainers()})(),
    )
    instance_service.clear_instance_data(1, ["saves"])
    command = asked["command"]
    assert command[:3] == ["-c", instance_service.REMOVE_SCRIPT, "sh"]
    assert f"/idata/profile/{hostile}" in command[3:]
    assert hostile not in command[1]


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_the_remove_script_treats_every_argument_as_a_path(tmp_path):
    hostile = "x'; touch pwned; '"
    (tmp_path / hostile).write_text("mod data")
    (tmp_path / "keep").write_text("kept")
    subprocess.run(["sh", "-c", instance_service.REMOVE_SCRIPT, "sh", hostile],
                   cwd=tmp_path, check=True)
    assert not (tmp_path / hostile).exists()
    assert not (tmp_path / "pwned").exists()
    assert (tmp_path / "keep").exists()
