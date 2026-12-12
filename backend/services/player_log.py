"""Players joining, playing and leaving, read from an Arma Reforger server's log.

One tracker serves both:
  * the live roster on the Players tab (server_log.parse_roster folds a Docker log
    tail through it, #126, #213);
  * the saved player history (player_history feeds it each run's console.log).

A join, as a Reforger 1.x server logs it (seen on a real server, 2026-12):
  RPL     : Server L2 authenticating connection (identity=0x00000000, endpoint=203.0.113.9:48137, slots=1/12)
  BACKEND : Authenticated player: rplIdentity=0x00000000 identityId=<uuid> name=Matt
  RPL     : Server event Connected (identity=0x00000000)
  DEFAULT : BattlEye Server: Adding player identity=0x00000000, name='Matt'
  DEFAULT : BattlEye Server: 'Player #0 Matt (203.0.113.9:48137) connected'
  DEFAULT : BattlEye Server: Setting GUID for player identity=0x00000000, GUID=7656119...
  DEFAULT : BattlEye Server: 'Player #0 Matt - BE GUID: 0ff2...'
  NETWORK : ### Updating player: PlayerId=1, Name=Matt, rplIdentity=0x00000000, IdentityId=<uuid>
while playing (vanilla game-mode and Game Master scripts):
  SCRIPT  : INFO: Faction: player Matt (playerID = 1 | UUID = <uuid>) has joined faction #AR-Faction_USSR (USSR)
  SCRIPT  : INFO: Editor EDIT: Player Matt (playerID = 1 | UUID = <uuid>) spawned X.et prefab at <x,y,z>
and a leave:
  RPL     : Server event Disconnected (identity=0x00000000, group=1, reason=9)
  DEFAULT : BattlEye Server: 'Player #0 Matt disconnected'

Older builds wrote "ServerImpl event: authenticating (identity=…, address=…)",
"ServerImpl event: connected (identity=…)" and "ServerImpl event: disconnected
(identity=…), group=1, reason=9", and their "Updating player" line had no
rplIdentity; those are read too.

The RPL identity (0x…) is the thread through a connection: the engine, Bohemia's
backend and BattlEye all name it. It is reused by the next player once this one
has left, so a session is keyed on it only while open. BattlEye's own lines (the
only source of the Steam id and BE GUID) are tied to it by that identity, then by
name; a log with only BattlEye's lines (the roster's older tests, a tail that
starts mid-session) opens sessions keyed on BattlEye's "#N" instead. Every field
is best-effort: the wording is build-dependent.
"""
import re
from datetime import datetime

_ADDR = (
    r"\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?"   # IPv4, optional port
    r"|\[[0-9A-Fa-f:]+\](?::\d+)?"        # [IPv6]:port
    r"|[0-9A-Fa-f]*:[0-9A-Fa-f:]+"        # bare IPv6
)
_HEX = r"0x[0-9A-Fa-f]+"
_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"

_RPL_AUTH_RE = re.compile(
    rf"(?:authenticating connection|ServerImpl event: authenticating) \(identity=({_HEX}), "
    rf"(?:endpoint|address)=({_ADDR})"
)
_RPL_CONNECTED_RE = re.compile(
    rf"(?:Server event Connected|ServerImpl event: connected) \(identity=({_HEX})\)"
)
_RPL_DISCONNECTED_RE = re.compile(
    rf"(?:Server event Disconnected|ServerImpl event: disconnected) \(identity=({_HEX})\)?,"
    r"\s*group=(\d+),\s*reason=(\d+)"
)
_BACKEND_AUTH_RE = re.compile(
    rf"Authenticated player: rplIdentity=({_HEX}) identityId=({_UUID}) name=(.*?)\s*$"
)
# The name may contain spaces, so it is captured non-greedily and bounded by what
# follows: the address in parentheses (#213), then "connected". \bconnected\b does
# not match inside "disconnected".
_BE_CONNECT_RE = re.compile(
    r"Player #(\d+)\s+(.+?)"
    rf"(?:\s+\(({_ADDR})\)|\s+({_ADDR}))?"
    r"\s+connected\b"
)
_BE_DISCONNECT_RE = re.compile(r"Player #(\d+)\s+(.+?)\s+disconnected\b")
_BE_ADDING_RE = re.compile(rf"Adding player identity=({_HEX}), name='(.*)'")
_BE_STEAM_GUID_RE = re.compile(rf"Setting GUID for player identity=({_HEX}), GUID=(.+?)\s*$")
_BE_GUID_RE = re.compile(r"Player #(\d+)\s+.*\s-\s+BE GUID:\s*([0-9A-Fa-f]{32})")
# Current builds put rplIdentity between the name and the identity id. Matched
# lazily on its own, the name swallowed it ("Matt, rplIdentity=0x0"), so no player
# was ever given its ids on those builds.
_ENGINE_PLAYER_RE = re.compile(
    r"### Updating player: PlayerId=(\d+), Name=(.*?)"
    rf"(?:, rplIdentity=({_HEX}))?, IdentityId=({_UUID})"
)
_FACTION_RE = re.compile(
    rf"Faction: player (.*?) \(playerID = (\d+) \| UUID = ({_UUID})\) has joined faction (.*?)\s*$"
)
_EDITOR_RE = re.compile(
    rf"Editor (\w+): Player (.*?) \(playerID = (\d+) \| UUID = ({_UUID})\) (.*?)\s*$"
)
_STEAM64_RE = re.compile(r"7656119\d{10}")
# What BattlEye prints in place of a Steam id for a console player (as observed
# by ReforgerJS, which reads the same lines). Not documented by Bohemia.
_CONSOLE_GUID = "[u8; 64]"

# How a session ended
END_LEFT = "left"                    # the server logged the disconnect
END_SERVER_STOPPED = "server_stopped"  # the run ended (stop, restart, crash) first
END_REPLACED = "replaced"            # the same slot joined again with no leave line

_DETAIL_MAX = 300

SESSION_FIELDS = (
    "seq", "key", "rpl", "player_num", "name", "ip", "port", "identity_id", "player_id",
    "steam_id", "be_guid", "platform", "faction", "connected_at", "disconnected_at",
    "end_reason", "reason_code", "group_code",
)


def ip_and_port(addr: str | None) -> tuple[str | None, int | None]:
    """The IP and port of a logged address."""
    if not addr:
        return None, None
    if addr.startswith("["):
        host, _, rest = addr[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        return host, int(port) if port.isdigit() else None
    if addr.count(":") == 1:
        host, port = addr.split(":", 1)
        return host, int(port) if port.isdigit() else None
    return addr, None


def _relevant(line: str) -> bool:
    # Every line read here names a player or an RPL identity; the cheap test
    # skips the rest of a busy log (most of it) before any regex runs.
    return "layer" in line or "identity=" in line


class PlayerTracker:
    """Folds log lines into player sessions. Feed it lines in order.

    `sessions` holds the open ones, in the order they joined. With `record` on,
    every change is also queued for drain(): the session's latest state and the
    events (faction, Game Master) seen in it, for the history to store.
    """

    def __init__(self, record: bool = False, state: dict | None = None):
        self.record = record
        self.seq = 0
        self.sessions: dict[str, dict] = {}
        self.pending: dict[str, dict] = {}    # RPL identity -> what came before "Connected"
        self.be_names: dict[str, str] = {}    # BattlEye identity -> name, not yet tied
        self.be_guids: dict[str, str] = {}    # BattlEye identity -> GUID that came early
        self.be_slots: dict[str, str] = {}    # BattlEye identity -> session key
        self.last_at: str | None = None
        self._changed: dict[int, dict] = {}
        self._events: list[tuple[int, dict]] = []
        if state:
            self.seq = state.get("seq", 0)
            self.sessions = state.get("sessions", {})
            self.pending = state.get("pending", {})
            self.be_names = state.get("be_names", {})
            self.be_guids = state.get("be_guids", {})
            self.be_slots = state.get("be_slots", {})
            self.last_at = state.get("last_at")

    def to_state(self) -> dict:
        """Everything needed to carry on later (JSON-able)."""
        return {
            "seq": self.seq, "sessions": self.sessions, "pending": self.pending,
            "be_names": self.be_names, "be_guids": self.be_guids,
            "be_slots": self.be_slots, "last_at": self.last_at,
        }

    def drain(self) -> tuple[list[dict], list[tuple[int, dict]]]:
        """The sessions changed and the events seen since the last drain."""
        changed, events = list(self._changed.values()), self._events
        self._changed, self._events = {}, []
        return changed, events

    # ---------------------------------------------------------------- helpers

    def _touch(self, s: dict) -> None:
        if self.record:
            self._changed[s["seq"]] = dict(s)

    def _event(self, s: dict, at: str | None, kind: str, detail: str) -> None:
        if self.record:
            self._events.append((s["seq"], {"at": at, "kind": kind, "detail": detail[:_DETAIL_MAX]}))

    def _open(self, key: str, at: str | None, **fields) -> dict:
        if key in self.sessions:
            self._close(key, at, END_REPLACED)
        self.seq += 1
        s = dict.fromkeys(SESSION_FIELDS)
        s.update(seq=self.seq, key=key, connected_at=at, **fields)
        self.sessions[key] = s
        self._touch(s)
        return s

    def _close(self, key: str, at: str | None, reason: str,
               reason_code: int | None = None, group_code: int | None = None) -> None:
        s = self.sessions.pop(key, None)
        if s is None:
            return
        s.update(disconnected_at=at, end_reason=reason,
                 reason_code=reason_code, group_code=group_code)
        self._touch(s)
        for ident in [i for i, k in self.be_slots.items() if k == key]:
            del self.be_slots[ident]

    def close_all(self, at: str | None, reason: str = END_SERVER_STOPPED) -> None:
        """End every open session: the run is over and no leave line will come."""
        for key in list(self.sessions):
            self._close(key, at, reason)
        self.pending.clear()
        self.be_names.clear()
        self.be_guids.clear()

    def _by_num(self, num: int) -> dict | None:
        for s in self.sessions.values():
            if s["player_num"] == num:
                return s
        return None

    def _by_player(self, identity_id: str | None, player_id: int | None) -> dict | None:
        found = None
        for s in self.sessions.values():
            if identity_id and s["identity_id"] == identity_id:
                return s
            if player_id is not None and s["player_id"] == player_id:
                found = s
        return found

    def _set(self, s: dict, **fields) -> None:
        changed = False
        for k, v in fields.items():
            if v is not None and s.get(k) != v:
                s[k] = v
                changed = True
        if changed:
            self._touch(s)

    def _apply_guid(self, s: dict, guid: str) -> None:
        if _STEAM64_RE.fullmatch(guid):
            self._set(s, steam_id=guid, platform="PC")
        elif guid == _CONSOLE_GUID:
            self._set(s, platform="Console")

    # ------------------------------------------------------------------ lines

    def feed(self, at: str | None, line: str) -> None:
        """One log line; `at` is its time (ISO 8601) or None when unknown."""
        if not _relevant(line):
            return
        if at:
            self.last_at = at
        m = _RPL_AUTH_RE.search(line)
        if m:
            ip, port = ip_and_port(m.group(2))
            self.pending[m.group(1)] = {"ip": ip, "port": port}
            return
        m = _BACKEND_AUTH_RE.search(line)
        if m:
            rpl, identity, name = m.group(1), m.group(2).lower(), m.group(3)
            s = self.sessions.get(f"rpl:{rpl}")
            if s:
                self._set(s, identity_id=identity, name=s["name"] or name)
            else:
                self.pending.setdefault(rpl, {}).update(identity_id=identity, name=name)
            return
        m = _RPL_CONNECTED_RE.search(line)
        if m:
            rpl = m.group(1)
            early = self.pending.pop(rpl, {})
            self._open(f"rpl:{rpl}", at, rpl=rpl, **early)
            return
        m = _RPL_DISCONNECTED_RE.search(line)
        if m:
            rpl = m.group(1)
            self.pending.pop(rpl, None)
            self._close(f"rpl:{rpl}", at, END_LEFT, int(m.group(3)), int(m.group(2)))
            return
        m = _BE_CONNECT_RE.search(line)
        if m:
            self._be_connect(at, int(m.group(1)), m.group(2).strip(), m.group(3) or m.group(4))
            return
        m = _BE_DISCONNECT_RE.search(line)
        if m:
            s = self._by_num(int(m.group(1)))
            if s:
                self._close(s["key"], at, END_LEFT)
            return
        m = _BE_ADDING_RE.search(line)
        if m:
            ident, name = m.group(1), m.group(2)
            s = self.sessions.get(f"rpl:{ident}")
            if s:
                self.be_slots[ident] = s["key"]
                self._set(s, name=s["name"] or name)
            else:
                self.be_names[ident] = name
            return
        m = _BE_STEAM_GUID_RE.search(line)
        if m:
            ident, guid = m.group(1), m.group(2)
            s = self.sessions.get(self.be_slots.get(ident, ""))
            if s:
                self._apply_guid(s, guid)
            else:
                self.be_guids[ident] = guid  # arrived before the "connected" line
            return
        m = _BE_GUID_RE.search(line)
        if m:
            s = self._by_num(int(m.group(1)))
            if s:
                self._set(s, be_guid=m.group(2).lower())
            return
        m = _ENGINE_PLAYER_RE.search(line)
        if m:
            self._engine_player(int(m.group(1)), m.group(2).strip(), m.group(3),
                                m.group(4).lower())
            return
        m = _FACTION_RE.search(line)
        if m:
            s = self._by_player(m.group(3).lower(), int(m.group(2)))
            if s:
                self._set(s, faction=m.group(4))
                self._event(s, at, "faction", m.group(4))
            return
        m = _EDITOR_RE.search(line)
        if m:
            s = self._by_player(m.group(4).lower(), int(m.group(3)))
            if s:
                self._event(s, at, "editor", f"{m.group(1)}: {m.group(5)}")
            return

    def _be_connect(self, at: str | None, num: int, name: str, addr: str | None) -> None:
        ip, port = ip_and_port(addr)
        target = None
        # BattlEye's identity, from its "Adding player" line, names the connection.
        for key in self.be_slots.values():
            s = self.sessions.get(key)
            if s and s["player_num"] is None and s["name"] == name:
                target = s
                break
        if target is None:
            for ident, ident_name in self.be_names.items():
                s = self.sessions.get(f"rpl:{ident}")
                if ident_name == name and s and s["player_num"] is None:
                    target = s
                    break
        if target is None:
            same = [s for s in self.sessions.values()
                    if s["player_num"] is None and s["rpl"] and s["name"] in (None, name)]
            target = same[-1] if same else None
        stale = self._by_num(num)
        if stale is not None and stale is not target:
            self._close(stale["key"], at, END_REPLACED)
        if target is None:
            target = self._open(f"#{num}", at, player_num=num, name=name, ip=ip, port=port)
        else:
            self._set(target, player_num=num, name=target["name"] or name)
            if target["ip"] is None:
                self._set(target, ip=ip, port=port)
        for ident, ident_name in list(self.be_names.items()):
            if ident_name == name:
                self.be_slots[ident] = target["key"]
                del self.be_names[ident]
                if ident in self.be_guids:
                    self._apply_guid(target, self.be_guids.pop(ident))

    def _engine_player(self, player_id: int, name: str, rpl: str | None, identity: str) -> None:
        s = self.sessions.get(f"rpl:{rpl}") if rpl else None
        if s is None:
            # Tied back by name: the latest joiner of that name not yet given an
            # engine id (the line follows that player's own join), else the latest.
            same = [p for p in self.sessions.values() if p["name"] == name]
            fresh = [p for p in same if p["player_id"] is None]
            s = (fresh or same)[-1] if same else None
        if s:
            self._set(s, player_id=player_id, identity_id=identity, name=s["name"] or name)


def roster(pairs, now: datetime | None = None) -> list[dict]:
    """The players connected at the end of `pairs` ((timestamp | None, line)).

    One dict per player, in the order they joined:
      key, name                            always
      player_num, ip, connected_at,        None when the log didn't say
      online_seconds, platform, steam_id,
      be_guid, player_id, identity_id, faction
    """
    tracker = PlayerTracker()
    for ts, line in pairs:
        tracker.feed(ts.isoformat() if ts else None, line)
    return roster_of(tracker.sessions.values(), now=now)


def roster_of(sessions, now: datetime | None = None) -> list[dict]:
    """A tracker's open sessions as roster() lists them, in the order given."""
    out = []
    for s in sessions:
        connected = datetime.fromisoformat(s["connected_at"]) if s["connected_at"] else None
        out.append({
            "key": s["key"],
            "player_num": s["player_num"],
            "name": s["name"] or "",
            "ip": s["ip"],
            "connected_at": s["connected_at"],
            "online_seconds": (
                max(0, int((now - connected).total_seconds())) if connected and now else None
            ),
            "platform": s["platform"],
            "steam_id": s["steam_id"],
            "be_guid": s["be_guid"],
            "player_id": s["player_id"],
            "identity_id": s["identity_id"],
            "faction": s["faction"],
        })
    return out
