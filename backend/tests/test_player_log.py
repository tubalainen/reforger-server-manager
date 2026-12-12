"""The player tracker: joins, play and leaves from a Reforger server's log.

The lines below have the shape a real Reforger 1.x server printed in 2026-12;
names, addresses and ids are made up.
"""
from datetime import UTC, datetime

from services import player_log
from services.player_log import PlayerTracker

UUID_A = "7f9b0a4c-1d2e-4f6a-8b3c-000000000001"
UUID_B = "7f9b0a4c-1d2e-4f6a-8b3c-000000000002"

JOIN_A = [
    "20:39:37.448 RPL          : Server L2 authenticating connection (identity=0x00000000, endpoint=203.0.113.9:48137, slots=1/12)",
    f"20:39:37.679 BACKEND      : Authenticated player: rplIdentity=0x00000000 identityId={UUID_A} name=Matt the Medic",
    "20:39:37.683 RPL          : Server L2 connection authentication passed (identity=0x00000000)",
    "20:39:37.976  RPL          : Server event Connected (identity=0x00000000)",
    "20:39:37.976  DEFAULT      : BattlEye Server: Adding player identity=0x00000000, name='Matt the Medic'",
    "20:39:37.976  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic (203.0.113.9:48137) connected'",
    "20:39:37.976  DEFAULT      : BattlEye Server: Setting GUID for player identity=0x00000000, GUID=76561198000000001",
    "20:39:37.976  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic - BE GUID: 0FF29685078407615EF8FAEADC59B566'",
    "20:39:47.506 NETWORK      : Player connected: connectionID=0",
    "20:39:47.506 NETWORK      : ### Connecting player: connectionID=0, Name=",
    "20:39:49.407   NETWORK      : ### Creating player: PlayerId=1, Name=Matt the Medic",
    f"20:39:49.500   NETWORK      : ### Updating player: PlayerId=1, Name=Matt the Medic, rplIdentity=0x00000000, IdentityId={UUID_A}",
]
PLAY_A = [
    f"20:41:00.000 SCRIPT       : INFO: Faction: player Matt the Medic (playerID = 1 | UUID = {UUID_A}) has joined faction #AR-Faction_USSR (USSR)",
    f"20:42:00.000 SCRIPT       : INFO: Editor EDIT: Player Matt the Medic (playerID = 1 | UUID = {UUID_A}) spawned E_AIWaypoint_Patrol.et prefab at <1.0,2.0,3.0>",
]
LEAVE_A = [
    "21:00:00.000 RPL          : Server LN recv Disconnect (identity=0x00000000, group=1, reason=9)",
    "21:00:00.001 RPL          : Server event Disconnected (identity=0x00000000, group=1, reason=9)",
    "21:00:00.002  DEFAULT      : BattlEye Server: Disconnect player identity=0x00000000",
    "21:00:00.002  DEFAULT      : BattlEye Server: 'Player #0 Matt the Medic disconnected'",
    "21:00:00.010 NETWORK      : Player disconnected: connectionID=0",
]


def _feed(tracker, lines):
    for line in lines:
        tracker.feed(f"2026-12-10T{line[:12].strip()}+00:00", line)


def test_current_build_join_gives_every_id():
    # The rplIdentity field in "Updating player" used to end up in the name, so
    # the player id (what #kick takes) and identity id never arrived.
    [p] = player_log.roster((None, line) for line in JOIN_A)
    assert p["name"] == "Matt the Medic"
    assert (p["ip"], p["player_num"], p["player_id"]) == ("203.0.113.9", 0, 1)
    assert p["identity_id"] == UUID_A
    assert (p["steam_id"], p["platform"]) == ("76561198000000001", "PC")
    assert p["be_guid"] == "0ff29685078407615ef8faeadc59b566"


def test_a_session_from_join_to_leave_with_reason_and_port():
    t = PlayerTracker(record=True)
    _feed(t, JOIN_A + PLAY_A + LEAVE_A)
    assert t.sessions == {}
    [s], events = t.drain()
    assert s["port"] == 48137
    assert s["connected_at"] == "2026-12-10T20:39:37.976+00:00"
    assert s["disconnected_at"] == "2026-12-10T21:00:00.001+00:00"
    assert (s["end_reason"], s["reason_code"], s["group_code"]) == ("left", 9, 1)
    assert s["faction"] == "#AR-Faction_USSR (USSR)"
    assert [(seq, e["kind"]) for seq, e in events] == [(s["seq"], "faction"), (s["seq"], "editor")]
    assert events[1][1]["detail"].startswith("EDIT: spawned E_AIWaypoint_Patrol.et")


def test_without_battleye_the_engine_lines_are_enough():
    # BattlEye off: no "Player #N" lines, no Steam id, but name, address and ids.
    lines = [line for line in JOIN_A if "BattlEye" not in line]
    [p] = player_log.roster((None, line) for line in lines)
    assert (p["name"], p["ip"], p["player_id"], p["identity_id"]) == (
        "Matt the Medic", "203.0.113.9", 1, UUID_A)
    assert p["player_num"] is None and p["steam_id"] is None


def test_the_rpl_identity_is_reused_by_the_next_player():
    second = [line.replace("Matt the Medic", "Bob").replace(UUID_A, UUID_B)
              .replace("76561198000000001", "76561198000000002")
              .replace("203.0.113.9", "198.51.100.4") for line in JOIN_A]
    t = PlayerTracker(record=True)
    _feed(t, JOIN_A + LEAVE_A + second)
    [p] = t.sessions.values()
    assert (p["name"], p["identity_id"], p["steam_id"]) == ("Bob", UUID_B, "76561198000000002")
    changed, _ = t.drain()
    assert len(changed) == 2


def test_state_round_trip_carries_an_open_session():
    t = PlayerTracker(record=True)
    _feed(t, JOIN_A)
    t.drain()
    later = PlayerTracker(record=True, state=t.to_state())
    _feed(later, LEAVE_A)
    [s], _ = later.drain()
    assert s["name"] == "Matt the Medic" and s["end_reason"] == "left"


def test_close_all_ends_what_the_run_left_open():
    t = PlayerTracker(record=True)
    _feed(t, JOIN_A)
    t.close_all("2026-12-11T03:00:00+00:00")
    [s], _ = t.drain()
    assert (s["end_reason"], s["disconnected_at"]) == ("server_stopped", "2026-12-11T03:00:00+00:00")


def test_the_old_build_lines_are_read_too():
    old = [
        "18:13:08.696 RPL          : ServerImpl event: authenticating (identity=0x00000000, address=203.0.113.9:63583)",
        "18:13:08.879 RPL          : ServerImpl event: connected (identity=0x00000000)",
        "18:13:31.644 RPL          : ServerImpl event: disconnected (identity=0x00000000), group=1, reason=4",
    ]
    t = PlayerTracker(record=True)
    _feed(t, old)
    [s], _ = t.drain()
    assert (s["ip"], s["end_reason"], s["reason_code"]) == ("203.0.113.9", "left", 4)


def test_roster_times():
    joined = datetime(2026, 12, 10, 20, 39, 37, tzinfo=UTC)
    pairs = [(joined, line) for line in JOIN_A]
    [p] = player_log.roster(pairs, now=datetime(2026, 12, 10, 21, 39, 37, tzinfo=UTC))
    assert p["online_seconds"] == 3600


def test_ip_and_port():
    assert player_log.ip_and_port("[2001:db8::7]:2001") == ("2001:db8::7", 2001)
    assert player_log.ip_and_port("203.0.113.9") == ("203.0.113.9", None)
    assert player_log.ip_and_port(None) == (None, None)
