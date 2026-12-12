"""The player history: who joined which server, from where, with which ids, for how long.

Read from each run's console.log on disk (<profile>/logs/<run>/console.log), not
from Docker's log: the files are complete, so nothing is lost while the manager
itself is down (`rsm update` keeps the game servers running), and the history can
start from the logs already there. The background monitor calls ingest() every
pass; each file is read on from where the last pass stopped (PlayerLogCursor),
with the tracker's state saved alongside, so a player who joined in one pass and
leaves in a later one is one session.

The lines carry only a time of day. The date comes from the file's first line
("Log … started at 2026-12-10 20:38:53 (2026-12-10 20:38:53 UTC)"), and a run
that passes midnight (the daily restart is often at 03:00) moves on a day when
the clock goes backwards. Times are stored in UTC.

A run that ends (a stop, a restart, a crash) logs no leave for whoever was on;
their sessions are closed at the run's last line, as "server stopped", once a
newer run's log appears or the file has not grown for QUIET_SECONDS (a running
server prints its status line every 10 seconds).

Kept PLAYER_HISTORY_DAYS (default 90; 0 = off). Personal data: never sent to
the Supervisor (gate/observer.py forwards figures only) or to Ask AI.
"""
import csv
import io
import json
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, or_
from sqlmodel import Session, select

import config
from models import Instance, PlayerEvent, PlayerLogCursor, PlayerSession, get_engine
from services import player_log

logger = logging.getLogger("manager.player_history")

# Read at most this much log per pass, so a first read of weeks of logs is
# spread over several passes instead of holding up the monitor.
READ_BUDGET_BYTES = 32 * 1024 * 1024
QUIET_SECONDS = 300

_HEADER_RE = re.compile(
    r"started at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"
    r"(?: \((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC\))?"
)
_RUN_DIR_RE = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})")
_TIME_RE = re.compile(r"^\s*(\d{2}):(\d{2}):(\d{2})\.(\d{3})")
_FMT = "%Y-%m-%d %H:%M:%S"


def enabled() -> bool:
    return config.settings.player_history_days > 0


# --------------------------------------------------------------------- clock

class _Clock:
    """Turns a line's time of day into a UTC time, following the run's date."""

    def __init__(self, state: dict | None):
        state = state or {}
        self.day = state.get("day")          # the run's start date, local (ISO)
        self.offset = state.get("offset", 0)  # seconds to add for UTC
        self.days = state.get("days", 0)     # midnights passed
        self.prev = state.get("prev")        # last time of day seen, in seconds
        self.last = state.get("last")        # the last line's time (UTC, ISO)

    def to_state(self) -> dict:
        return {"day": self.day, "offset": self.offset, "days": self.days, "prev": self.prev,
                "last": self.last}

    def header(self, line: str) -> bool:
        m = _HEADER_RE.search(line)
        if not m:
            return False
        local = datetime.strptime(m.group(1), _FMT)
        utc = datetime.strptime(m.group(2), _FMT) if m.group(2) else local
        self.day = local.date().isoformat()
        self.offset = int((utc - local).total_seconds())
        self.prev = local.hour * 3600 + local.minute * 60 + local.second
        return True

    def from_dir(self, name: str) -> None:
        """Fallback when the header is missing: the run folder's name."""
        m = _RUN_DIR_RE.search(name)
        if m and self.day is None:
            self.day = m.group(1)
            self.prev = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4))

    def stamp(self, line: str) -> str | None:
        m = _TIME_RE.match(line)
        if not m or self.day is None:
            return None
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if self.prev is not None and secs < self.prev - 3600:
            self.days += 1  # past midnight
        self.prev = secs
        at = (datetime.combine(date.fromisoformat(self.day), datetime.min.time())
              + timedelta(days=self.days, seconds=secs + self.offset,
                          milliseconds=int(m.group(4))))
        self.last = at.replace(tzinfo=UTC).isoformat()
        return self.last


# -------------------------------------------------------------------- ingest

def _key(s: dict) -> str:
    if s.get("identity_id"):
        return s["identity_id"]
    if s.get("steam_id"):
        return f"steam:{s['steam_id']}"
    if s.get("be_guid"):
        return f"be:{s['be_guid']}"
    return f"name:{(s.get('name') or '').lower()}"


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _store(session: Session, cursor: PlayerLogCursor, server_name: str,
           changed: list[dict], events: list[tuple[int, dict]]) -> None:
    rows: dict[int, PlayerSession] = {}
    for s in changed:
        row = session.exec(select(PlayerSession).where(
            PlayerSession.cursor_id == cursor.id, PlayerSession.seq == s["seq"])).first()
        if row is None:
            row = PlayerSession(cursor_id=cursor.id, seq=s["seq"], instance_id=cursor.instance_id)
        row.server_name = server_name
        row.player_key = _key(s)
        row.name = s["name"] or ""
        for field in ("identity_id", "steam_id", "be_guid", "platform", "ip", "port",
                      "player_num", "player_id", "faction", "end_reason",
                      "reason_code", "group_code"):
            setattr(row, field, s[field])
        row.connected_at = _dt(s["connected_at"])
        row.disconnected_at = _dt(s["disconnected_at"])
        session.add(row)
        rows[s["seq"]] = row
    session.flush()
    for seq, e in events:
        row = rows.get(seq) or session.exec(select(PlayerSession).where(
            PlayerSession.cursor_id == cursor.id, PlayerSession.seq == seq)).first()
        if row is not None:
            session.add(PlayerEvent(session_id=row.id, at=_dt(e["at"]),
                                    kind=e["kind"], detail=e["detail"]))


def _read_file(session: Session, cursor: PlayerLogCursor, path: Path, server_name: str,
               newer_run: bool, budget: int) -> int:
    """Read on in one console.log; returns the bytes read."""
    try:
        st = path.stat()
    except OSError:
        return 0
    if cursor.offset > st.st_size:  # replaced under us: do not read it twice
        cursor.finished = True
        session.add(cursor)
        return 0
    data = b""
    if cursor.offset < st.st_size:
        with open(path, "rb") as fh:
            fh.seek(cursor.offset)
            data = fh.read(min(st.st_size - cursor.offset, budget))
        end = data.rfind(b"\n")
        data = data[:end + 1] if end >= 0 else b""
    state = json.loads(cursor.state) if cursor.state else {}
    tracker = player_log.PlayerTracker(record=True, state=state.get("tracker"))
    clock = _Clock(state.get("clock"))
    for line in data.decode("utf-8", errors="replace").splitlines():
        if clock.day is None and clock.header(line):
            continue
        if clock.day is None:
            clock.from_dir(path.parent.name)
        tracker.feed(clock.stamp(line) or clock.last, line)
    cursor.offset += len(data)
    at_end = cursor.offset >= st.st_size
    if at_end and (newer_run or time.time() - st.st_mtime > QUIET_SECONDS):
        tracker.close_all(clock.last or tracker.last_at)
        cursor.finished = newer_run
    changed, events = tracker.drain()
    if changed or events:
        _store(session, cursor, server_name, changed, events)
    cursor.state = json.dumps({"tracker": tracker.to_state(), "clock": clock.to_state()})
    session.add(cursor)
    return len(data)


def _close_cursor(session: Session, cursor: PlayerLogCursor, server_name: str) -> None:
    """The log is gone (cleared, its server deleted) or no longer read: end
    whoever it left on at its last line, and read it no more."""
    state = json.loads(cursor.state) if cursor.state else {}
    tracker = player_log.PlayerTracker(record=True, state=state.get("tracker"))
    clock = _Clock(state.get("clock"))
    tracker.close_all(clock.last or tracker.last_at)
    changed, events = tracker.drain()
    if changed or events:
        _store(session, cursor, server_name, changed, events)
    cursor.state = json.dumps({"tracker": tracker.to_state(), "clock": clock.to_state()})
    cursor.finished = True
    session.add(cursor)


def _close_orphans(session: Session, root: Path, names: dict, only_gone: bool) -> None:
    for cursor in session.exec(select(PlayerLogCursor).where(
            PlayerLogCursor.finished == False)).all():  # noqa: E712
        path = root / str(cursor.instance_id) / "profile" / cursor.path
        if only_gone and path.exists():
            continue
        _close_cursor(session, cursor, names.get(cursor.instance_id,
                                                 f"Server {cursor.instance_id}"))
    session.commit()


def ingest(budget: int = READ_BUDGET_BYTES) -> int:
    """Read on in every server's console logs. Returns the bytes read."""
    root = Path(config.settings.data_dir) / "instances"
    with Session(get_engine()) as session:
        names = {i.id: i.name for i in session.exec(select(Instance)).all()}
        # A log that went away before it was read to the end, or the history
        # turned off: nothing will ever say those players left.
        _close_orphans(session, root, names, only_gone=enabled())
    if not enabled() or not root.is_dir():
        return 0
    used = 0
    with Session(get_engine()) as session:
        cursors = {(c.instance_id, c.path): c
                   for c in session.exec(select(PlayerLogCursor)).all()}
        for idir in sorted(root.iterdir(), key=lambda p: p.name):
            if not idir.name.isdigit():
                continue
            iid = int(idir.name)
            profile = idir / "profile"
            files = sorted((profile / "logs").glob("*/console.log"), key=lambda p: p.parent.name)
            for n, path in enumerate(files):
                rel = path.relative_to(profile).as_posix()
                cursor = cursors.get((iid, rel))
                if cursor is not None and cursor.finished:
                    continue
                if cursor is None:
                    cursor = PlayerLogCursor(instance_id=iid, path=rel)
                    session.add(cursor)
                    session.flush()
                    cursors[(iid, rel)] = cursor
                try:
                    used += _read_file(session, cursor, path, names.get(iid, f"Server {iid}"),
                                       n < len(files) - 1, budget - used)
                except OSError as exc:
                    logger.debug("Could not read %s: %s", path, exc)
                session.commit()
                if used >= budget:
                    return used
    return used


def prune() -> int:
    """Drop sessions older than PLAYER_HISTORY_DAYS, and the read positions of
    log files that are gone. Returns the sessions removed."""
    if not enabled():
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=config.settings.player_history_days)
    root = Path(config.settings.data_dir) / "instances"
    with Session(get_engine()) as session:
        old = select(PlayerSession.id).where(PlayerSession.connected_at < cutoff,
                                             PlayerSession.end_reason.is_not(None))
        ids = list(session.exec(old).all())
        _delete_sessions(session, ids)
        for c in session.exec(select(PlayerLogCursor).where(PlayerLogCursor.finished)).all():
            if not (root / str(c.instance_id) / "profile" / c.path).exists():
                session.delete(c)
        session.commit()
    if ids:
        logger.info("Player history: removed %d session(s) older than %d days",
                    len(ids), config.settings.player_history_days)
    return len(ids)


def _delete_sessions(session: Session, ids: list[int]) -> None:
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        session.exec(delete(PlayerEvent).where(PlayerEvent.session_id.in_(chunk)))
        session.exec(delete(PlayerSession).where(PlayerSession.id.in_(chunk)))


def note_action(instance_id: int, kind: str, detail: str, *,
                player_id: int | None = None, identity_id: str | None = None) -> None:
    """Record a kick or ban made from the manager on the player's session."""
    if not enabled():
        return
    with Session(get_engine()) as session:
        q = select(PlayerSession).where(PlayerSession.instance_id == instance_id)
        if identity_id:
            q = q.where(PlayerSession.identity_id == identity_id.lower())
        elif player_id is not None:
            q = q.where(PlayerSession.player_id == player_id, PlayerSession.end_reason.is_(None))
        else:
            return
        row = session.exec(q.order_by(PlayerSession.connected_at.desc())).first()
        if row is not None:
            session.add(PlayerEvent(session_id=row.id, at=datetime.now(UTC), kind=kind,
                                    detail=detail[:300]))
            session.commit()


# -------------------------------------------------------------- who is on now

def live_roster(instance_id: int, now: datetime | None = None) -> list[dict] | None:
    """Who is on a server right now, as player_log.roster lists them.

    Taken from where the history has read to in the server's current run, so a
    player stays listed however long ago they joined: Docker's log tail, which
    the roster was read from before, loses a join after a few thousand lines
    (about an hour on a busy server). At most one ingest pass behind.

    The tracker's saved state is read, not the PlayerSession rows: deleting the
    history removes those rows while the players are still on.

    None when there is nothing to go by: the history is off, or the current
    run's log has not been read yet. Ask only for a server that is online: one
    that is still starting may not have made its new log yet, and the newest
    log on disk is then the last run's.
    """
    if not enabled():
        return None
    profile = Path(config.settings.data_dir) / "instances" / str(instance_id) / "profile"
    try:
        runs = sorted(p.parent.name for p in (profile / "logs").glob("*/console.log"))
    except OSError:
        return None
    if not runs:
        return None
    # Only the newest run: an older one's cursor still holds whoever was on when
    # it ended, until the next pass closes it.
    rel = f"logs/{runs[-1]}/console.log"
    with Session(get_engine()) as session:
        cursor = session.exec(select(PlayerLogCursor).where(
            PlayerLogCursor.instance_id == instance_id, PlayerLogCursor.path == rel)).first()
        state = cursor.state if cursor is not None else ""
    if not state:
        return None
    try:
        open_sessions = (json.loads(state).get("tracker") or {}).get("sessions") or {}
    except ValueError:
        return None
    return player_log.roster_of(open_sessions.values(), now=now)


# ------------------------------------------------------------------- reading

def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    value = _utc(value)
    return value.isoformat() if value else None


def _seconds(row: PlayerSession, now: datetime) -> int | None:
    start = _utc(row.connected_at)
    if start is None:
        return None
    end = _utc(row.disconnected_at) or (now if row.end_reason is None else None)
    return max(0, int((end - start).total_seconds())) if end else None


def _session_view(row: PlayerSession, now: datetime) -> dict:
    return {
        "id": row.id, "instance_id": row.instance_id, "server_name": row.server_name,
        "player_key": row.player_key, "name": row.name, "identity_id": row.identity_id,
        "steam_id": row.steam_id, "be_guid": row.be_guid, "platform": row.platform,
        "ip": row.ip, "port": row.port, "player_num": row.player_num,
        "player_id": row.player_id, "faction": row.faction,
        "connected_at": _iso(row.connected_at), "disconnected_at": _iso(row.disconnected_at),
        "online": row.end_reason is None, "end_reason": row.end_reason,
        "reason_code": row.reason_code, "group_code": row.group_code,
        "seconds": _seconds(row, now),
    }


def _filtered(instance_id: int | None = None, q: str = "", player_key: str | None = None,
              since: datetime | None = None, until: datetime | None = None,
              online: bool | None = None):
    query = select(PlayerSession)
    if online is True:
        query = query.where(PlayerSession.end_reason.is_(None))
    elif online is False:
        query = query.where(PlayerSession.end_reason.is_not(None))
    if instance_id is not None:
        query = query.where(PlayerSession.instance_id == instance_id)
    if player_key:
        query = query.where(PlayerSession.player_key == player_key)
    if since is not None:
        query = query.where(PlayerSession.connected_at >= since)
    if until is not None:
        query = query.where(PlayerSession.connected_at < until)
    q = (q or "").strip()
    if q:
        query = query.where(or_(*(
            col.contains(q, autoescape=True) for col in (
                PlayerSession.name, PlayerSession.ip, PlayerSession.identity_id,
                PlayerSession.steam_id, PlayerSession.be_guid, PlayerSession.server_name,
            )
        )))
    return query


def sessions(*, limit: int = 100, offset: int = 0, **filters) -> dict:
    """Sessions, newest first, with the total that matched."""
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        query = _filtered(**filters)
        total = session.exec(select(func.count()).select_from(query.subquery())).one()
        rows = session.exec(query.order_by(PlayerSession.connected_at.desc(),
                                           PlayerSession.id.desc())
                            .offset(offset).limit(limit)).all()
        return {"total": total, "sessions": [_session_view(r, now) for r in rows]}


def players(**filters) -> list[dict]:
    """One row per player, most recently seen first."""
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        rows = session.exec(_filtered(**filters)).all()
    out: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: _utc(r.connected_at) or datetime.min.replace(tzinfo=UTC)):
        p = out.setdefault(r.player_key, {
            "player_key": r.player_key, "name": r.name, "names": [], "identity_id": None,
            "steam_id": None, "platform": None, "sessions": 0, "seconds": 0,
            "first_seen": _iso(r.connected_at), "last_seen": None, "online": False,
            "servers": [], "online_on": [], "ips": 0, "_ips": set(),
        })
        p["name"] = r.name or p["name"]  # the latest name
        if r.name and r.name not in p["names"]:
            p["names"].append(r.name)
        for field in ("identity_id", "steam_id", "platform"):
            p[field] = getattr(r, field) or p[field]
        p["sessions"] += 1
        p["seconds"] += _seconds(r, now) or 0
        p["last_seen"] = _iso(r.disconnected_at) or _iso(r.connected_at)
        if r.end_reason is None:
            p["online"] = True
            if r.server_name not in p["online_on"]:
                p["online_on"].append(r.server_name)
        if r.server_name not in p["servers"]:
            p["servers"].append(r.server_name)
        if r.ip:
            p["_ips"].add(r.ip)
    result = []
    for p in out.values():
        p["ips"] = len(p.pop("_ips"))
        if p["online"]:
            p["last_seen"] = now.isoformat()
        result.append(p)
    result.sort(key=lambda p: p["last_seen"] or "", reverse=True)
    return result


def player(player_key: str) -> dict | None:
    """Everything kept about one player: names, addresses, servers, sessions, events."""
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        rows = session.exec(select(PlayerSession).where(PlayerSession.player_key == player_key)
                            .order_by(PlayerSession.connected_at.desc())).all()
        if not rows:
            return None
        events = session.exec(select(PlayerEvent).where(
            PlayerEvent.session_id.in_([r.id for r in rows])).order_by(PlayerEvent.at)).all()

    def tally(attr):
        seen: dict = {}
        for r in rows:
            value = getattr(r, attr)
            if not value:
                continue
            t = seen.setdefault(value, {"value": value, "sessions": 0,
                                        "first": _iso(r.connected_at), "last": _iso(r.connected_at)})
            t["sessions"] += 1
            t["first"] = _iso(r.connected_at)  # rows run newest first
        return list(seen.values())

    servers: dict = {}
    for r in rows:
        s = servers.setdefault(r.instance_id, {"instance_id": r.instance_id,
                                               "server_name": r.server_name,
                                               "sessions": 0, "seconds": 0})
        s["sessions"] += 1
        s["seconds"] += _seconds(r, now) or 0
    latest = rows[0]
    return {
        "player_key": player_key,
        "name": latest.name,
        "identity_id": next((r.identity_id for r in rows if r.identity_id), None),
        "steam_id": next((r.steam_id for r in rows if r.steam_id), None),
        "be_guid": next((r.be_guid for r in rows if r.be_guid), None),
        "platform": next((r.platform for r in rows if r.platform), None),
        "online": any(r.end_reason is None for r in rows),
        "seconds": sum(_seconds(r, now) or 0 for r in rows),
        "names": tally("name"),
        "ips": tally("ip"),
        "factions": tally("faction"),
        "servers": list(servers.values()),
        "sessions": [_session_view(r, now) for r in rows],
        "events": [{"session_id": e.session_id, "at": _iso(e.at), "kind": e.kind,
                    "detail": e.detail} for e in events],
    }


CSV_COLUMNS = ("server_name", "name", "connected_at", "disconnected_at", "seconds",
               "end_reason", "reason_code", "ip", "port", "platform", "steam_id",
               "identity_id", "be_guid", "player_id", "faction")


def _cell(value) -> str:
    """A CSV cell that a spreadsheet will not run: player names are free text,
    and one starting with = + - @ would be read as a formula."""
    if value is None:
        return ""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_csv(**filters) -> str:
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        rows = session.exec(_filtered(**filters).order_by(PlayerSession.connected_at)).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        view = _session_view(r, now)
        writer.writerow([_cell(view[c]) for c in CSV_COLUMNS])
    return buf.getvalue()


def delete_history(instance_id: int | None = None) -> int:
    """Delete the history: all of it, or one server's. Returns sessions removed.
    The logs still on disk are not read again."""
    with Session(get_engine()) as session:
        query = select(PlayerSession.id)
        if instance_id is not None:
            query = query.where(PlayerSession.instance_id == instance_id)
        ids = list(session.exec(query).all())
        _delete_sessions(session, ids)
        session.commit()
    logger.info("Player history: deleted %d session(s)%s", len(ids),
                "" if instance_id is None else f" of server {instance_id}")
    return len(ids)


def forget_player(player_key: str) -> int:
    """Delete everything kept about one player. Returns sessions removed."""
    with Session(get_engine()) as session:
        ids = list(session.exec(select(PlayerSession.id)
                                .where(PlayerSession.player_key == player_key)).all())
        _delete_sessions(session, ids)
        session.commit()
    logger.info("Player history: forgot a player (%d session(s))", len(ids))
    return len(ids)


def status() -> dict:
    with Session(get_engine()) as session:
        count = session.exec(select(func.count()).select_from(PlayerSession)).one()
    return {"enabled": enabled(), "days": config.settings.player_history_days,
            "sessions": count}
