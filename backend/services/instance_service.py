"""Server instance lifecycle: one Docker container per Arma Reforger server.

Instances are sibling containers created from REFORGER_SERVER_IMAGE (ACE Mod's
image by default). Each instance gets unique host UDP ports, a per-instance
config.json rendered from its template with those ports baked in, and its own
profile / workshop / configs directories under DATA_DIR. Containers are labeled
so they are rediscovered after a manager restart.

Server-file reuse: the shared ./serverfiles/<branch> folder (populated by the
Downloads page) is mounted at /reforger, so instances of the same branch share
one install instead of each re-downloading. The image still validates on start
(SKIP_INSTALL=false) so a server also works if the folder was never pre-warmed.
"""
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from docker.errors import DockerException, ImageNotFound, NotFound
from docker.types import LogConfig
from sqlmodel import Session, select

import config
import stacks
from models import Instance, Template, get_engine
from services import (
    docker_service,
    fleet_history,
    load_order,
    mod_check,
    mod_download,
    mod_versions,
    pak_index,
    player_history,
    ports,
    stages,
    start_guard,
    template_service,
)
from services import (
    mod_failures as mod_failures_log,
)

# Reading a container's log, uptime and load lives in container_reading, shared
# with the Supervisor's observer gate (#204). Re-exported like server_log below.
from services.container_reading import (  # noqa: F401
    STATS_LOG_TAIL,
    _container_uptime_seconds,
    _docker_cpu_mem,
    _online_runs,
    _split_log_timestamp,
    _started_at,
    current_run_log,
    current_run_log_lines,
    forget_run,
    server_state,
)

# Pure log parsing lives in server_log (#88). Re-exported so callers and tests keep
# using instance_service.parse_* unchanged.
from services.server_log import (  # noqa: F401
    _FPS_RE,
    _MEM_RE,
    _ONLINE_RE,
    _PLAYERS_CONN_RE,
    _PLAYERS_STAT_RE,
    _REGISTERED_ADDR_RE,
    STATE_ONLINE,
    STATE_STARTING,
    parse_frame_stats,
    parse_public_address,
    parse_roster,
    parse_server_state,
    parse_server_status,
)
from services.template_service import LaunchParams
from services.workshop_service import WorkshopError, workshop

logger = logging.getLogger("manager.instance")

# docker's one-shot stats endpoint only answers after it has collected TWO CPU
# samples, so _docker_cpu_mem blocks for a second or two. It used to be called
# straight from instance_stats, i.e. on every 5-second poll of an open detail page,
# tying up a worker for that whole time (#87). It is now sampled in the background
# and the request serves the last reading — a couple of seconds stale at worst, for
# a number that is a moving average anyway.
_CPU_SAMPLE_TTL = 12.0
_cpu_cache: dict[int, tuple[float, dict]] = {}
_cpu_sampling: set[int] = set()
_cpu_lock = threading.Lock()


def cpu_mem_for(instance_id: int, container) -> dict:
    """The last CPU/memory sample for an instance; refreshes it in the background.

    Never blocks the caller. The first ever call returns {} (the GUI shows "—"),
    and the sample lands a second or two later.
    """
    now = time.monotonic()
    sampled_at, sample = _cpu_cache.get(instance_id, (0.0, {}))
    if now - sampled_at < _CPU_SAMPLE_TTL:
        return sample

    with _cpu_lock:
        if instance_id in _cpu_sampling:
            return sample  # a refresh is already in flight
        _cpu_sampling.add(instance_id)

    def refresh():
        try:
            fresh = _docker_cpu_mem(container)
            if fresh:
                _cpu_cache[instance_id] = (time.monotonic(), fresh)
        finally:
            with _cpu_lock:
                _cpu_sampling.discard(instance_id)

    threading.Thread(target=refresh, daemon=True).start()
    return sample


def forget_cpu_sample(instance_id: int) -> None:
    """Drop an instance's cached CPU/memory sample (it is being deleted)."""
    _cpu_cache.pop(instance_id, None)


# Ports are published 1:1 — the host port equals the container bind port equals
# the advertised public port, which is what Reforger's networking (and the A2S
# server-browser query) requires. The server binds these exact ports inside the
# container (config.json + SERVER_BIND_PORT), and Docker publishes them unchanged.
CONFIG_FILENAME = "server.json"

# The server only prints its periodic FPS/player status line when launched with
# -logStats <interval-ms> (issue #38). The manager injects it automatically so
# the GUI status bar has data; a shorter interval keeps a fresh line inside the
# tail we read, at the cost of slightly noisier logs.
STATS_LOG_INTERVAL_MS = 10000
STATS_LOG_ARG = "-logStats"
# The roster (#126) is folded from join/leave lines that, unlike the periodic
# stats line, appear once and never repeat — so a player who joined early scrolls
# out of a 400-line tail on a busy server. Read a wider window when building the
# roster so more of a session's joins stay visible. This is still bounded: a
# modded server with eight players wrote 4000 lines in about an hour, and listed
# one of them. So the player history's list is used when there is one (see
# instance_stats), and this tail is what is left with the history turned off.
# The numeric count from the stats line remains authoritative for how many are
# online.
ROSTER_LOG_TAIL = 4000

# A server's container log is kept to this size. Docker's default is no limit
# at all, and the status line alone adds one every ten seconds, for as long as
# the container lives.
SERVER_LOG_MAX_SIZE = "50m"
SERVER_LOG_MAX_FILES = "3"

# An online server prints its status line every STATS_LOG_INTERVAL_MS. One that
# has printed none for this long has stopped running its game loop (a freeze, a
# deadlock), although its container is still "running".
UNRESPONSIVE_AFTER_SECONDS = 300
# ...and with "restart when it stops responding" on, it is restarted after this.
UNRESPONSIVE_RESTART_SECONDS = 600
_LOG_STATS_ARG_RE = re.compile(r"-logStats\s+(\d+)")

# Container limits a server can be given (Settings > Limits).
MEM_LIMIT_MIN_MB = 2048
MEM_LIMIT_MAX_MB = 1024 * 1024
_CPUSET_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")

# The dedicated-server binary the image launches from /reforger (WORKDIR).
# Its presence is our proof that a branch's server files are installed.
SERVER_BINARY = "ArmaReforgerServer"

# Where the server keeps its own state INSIDE the container. Both are bind-mounted
# to data/instances/<id>/{profile,workshop} on the host, so a save survives a
# container rebuild, an image update, and a `docker rm` (issue #79).
#
# The image takes these from ARMA_PROFILE / ARMA_WORKSHOP_DIR (acemod's launch.py
# passes them as -profile and -addonsDir/-addonDownloadDir) and merely DEFAULTS
# them to these paths. We set them explicitly rather than inherit the defaults:
# if the image ever changed one, the server would write the persistent save into
# the container's own filesystem — where the next container rebuild would take it
# with it, silently. The mount and the env now say the same thing on purpose.
#
# The persistent save lands under <profile>/.save/game.
PROFILE_DIR = "/home/profile"
WORKSHOP_DIR = "/reforger/workshop"
CONFIGS_DIR = "/reforger/Configs"


class InstanceError(Exception):
    """User-facing instance operation failure."""


def server_files_ready(branch: str) -> bool:
    """True when the branch's server files have been downloaded.

    We require the actual server binary (not just Steam's manifest) so a
    partial or interrupted download does not count as ready.
    """
    binary = Path(config.settings.serverfiles_dir) / branch / SERVER_BINARY
    return binary.is_file()


# --------------------------------------------------------------------------- #
# Config rendering
# --------------------------------------------------------------------------- #

def render_instance_config(template_config: str, inst: Instance, public_address: str) -> dict:
    """Template config.json + this instance's ports/address baked in.

    Ports are used identically inside and outside the container (host port ==
    bind port == public port), which is what Reforger's networking expects.
    """
    cfg = json.loads(template_config)
    cfg["bindPort"] = inst.game_port
    cfg["publicPort"] = inst.game_port
    if public_address:
        cfg["publicAddress"] = public_address
    a2s = cfg.get("a2s") or {}
    a2s["port"] = inst.a2s_port
    a2s.setdefault("address", "0.0.0.0")
    cfg["a2s"] = a2s
    if cfg.get("rcon"):
        cfg["rcon"]["port"] = inst.rcon_port
    return cfg


# --------------------------------------------------------------------------- #
# Filesystem helpers
# --------------------------------------------------------------------------- #

def _instance_dir(inst: Instance) -> Path:
    return Path(config.settings.data_dir) / "instances" / str(inst.id)


def _write_config(inst: Instance, template_config: str,
                  mods_mode: str = mod_versions.MODE_FREEZE) -> Path:
    """Write the per-instance config.json; return its in-container path.

    Every unlocked mod gets an exact version (#246): the one on disk, or with
    `mods_mode` "update" the Workshop's current release.
    """
    configs_dir = _instance_dir(inst) / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    (_instance_dir(inst) / "profile").mkdir(parents=True, exist_ok=True)
    (_instance_dir(inst) / "workshop").mkdir(parents=True, exist_ok=True)
    rendered = render_instance_config(template_config, inst, config.settings.public_address)
    _pin_mod_versions(inst, rendered, mods_mode)
    (configs_dir / CONFIG_FILENAME).write_text(json.dumps(rendered, indent=2), encoding="utf-8")
    return configs_dir / CONFIG_FILENAME


def _pin_mod_versions(inst: Instance, rendered: dict, mods_mode: str) -> None:
    roots = mod_versions.addon_roots(_instance_dir(inst))
    installed = mod_versions.installed_versions(roots)
    latest = None
    if mods_mode == mod_versions.MODE_UPDATE:
        latest = mod_versions.latest_versions(mod_versions.config_mod_ids(rendered, unlocked=True))
    # Mods the mod check held back after a release of theirs broke a start (#270)
    held = mod_check.holds(inst.id)
    if held and latest is not None:
        missing = [m for m in held if m not in latest]
        if missing:
            latest.update(mod_versions.latest_versions(missing))
    needed = None
    if held:
        needed = mod_versions.with_installed_dependencies(
            mod_versions.config_mod_ids(rendered), roots)
    report = mod_versions.pin_versions(rendered, mods_mode, installed, latest, held, needed)
    if mods_mode == mod_versions.MODE_UPDATE:
        # Only an update start's: a freeze start in between (the crash monitor's)
        # must not wipe what the failed update asked for.
        mod_check.note_pins(inst.id, report)
    logger.info("Mods for %s (%s): %s", inst.name, mods_mode, mod_versions.summarise(report))


# --------------------------------------------------------------------------- #
# DB helpers
# --------------------------------------------------------------------------- #

def _all_instances(session: Session) -> list[Instance]:
    return list(session.exec(select(Instance)).all())


def ports_outside_ranges() -> list[dict]:
    """Servers holding a port outside this manager's ranges (set before v0.66.0).

    They keep working, but on a machine with several installs such a port may
    belong to another team's range (#204).
    """
    s = config.settings
    kinds = (("game", "game_port", s.game_port_range), ("A2S", "a2s_port", s.a2s_port_range),
             ("RCON", "rcon_port", s.rcon_port_range))
    found = []
    with Session(get_engine()) as session:
        for inst in _all_instances(session):
            for kind, attr, (lo, hi) in kinds:
                port = getattr(inst, attr)
                if not lo <= port <= hi:
                    found.append({"id": inst.id, "name": inst.name, "kind": kind,
                                  "port": port, "range": f"{lo}-{hi}"})
    return found


def used_ports(session: Session, exclude_id: int | None = None) -> tuple[set, set, set]:
    game, a2s, rcon = set(), set(), set()
    for inst in _all_instances(session):
        if inst.id == exclude_id:
            continue
        game.add(inst.game_port)
        a2s.add(inst.a2s_port)
        rcon.add(inst.rcon_port)
    return game, a2s, rcon


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #

# Where a leftover instance directory is parked when its id comes back around.
# Deliberately outside `instances/`, so nothing that walks the live instances
# (the log-retention sweep, for one) keeps working on a dead server's files.
ORPHANED_DIRNAME = "orphaned-instances"


def _set_aside_stale_dir(instance_id: int) -> str | None:
    """Move a leftover data directory out of a new instance's way (#187).

    Instance ids are SQLite rowids, and SQLite hands the highest one straight
    back out after a delete. Deleting an instance *without* "also delete stored
    data" leaves data/instances/<id>/ on disk, so the next instance created can
    be given that id — and with it the dead server's profile, the world in it and
    its whole backup shelf, silently, under a new name.

    Nothing is deleted here: the directory is renamed aside, keeping its contents
    for whoever wants them. A rename only needs write permission on the parent,
    which the manager owns, so root-owned files inside are not an obstacle.
    """
    root = Path(config.settings.data_dir)
    idir = root / "instances" / str(instance_id)
    try:
        if not idir.is_dir() or not any(idir.iterdir()):
            return None
    except OSError:
        pass  # unreadable: assume it holds something rather than adopt it blind

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    parked = root / ORPHANED_DIRNAME / f"{instance_id}-{stamp}"
    n = 1
    while parked.exists():
        n += 1
        parked = root / ORPHANED_DIRNAME / f"{instance_id}-{stamp}-{n}"
    parked.parent.mkdir(parents=True, exist_ok=True)
    idir.rename(parked)
    logger.warning(
        "Instance id %s was reused; its leftover data was moved to %s", instance_id, parked
    )
    return str(parked)


def create_instance(
    name: str,
    template_id: int,
    branch: str,
    game_port: int | None = None,
    a2s_port: int | None = None,
    rcon_port: int | None = None,
    template_version: int | None = None,
) -> tuple[Instance, str | None]:
    """Create an instance. Ports are auto-leased unless explicitly given.

    Explicit ports are validated against the other instances so two servers
    never collide on a host port; auto-leased ports come from the .env ranges.

    Returns the instance and, when the id it was given had data left behind by a
    deleted instance, where that data was moved to (#187).
    """
    if branch not in config.BRANCHES:
        raise InstanceError(f"Unknown branch '{branch}'")
    with Session(get_engine()) as session:
        if session.exec(select(Instance).where(Instance.name == name)).first():
            raise InstanceError(f"A server named '{name}' already exists")
        template = session.get(Template, template_id)
        if not template:
            raise InstanceError("Template not found")
        _require_pinnable(session, template, template_version)
        g_used, a_used, r_used = used_ports(session)

        game = _resolve_port("game", game_port, g_used, config.settings.game_port_range)
        a2s = _resolve_port("A2S", a2s_port, a_used, config.settings.a2s_port_range)
        rcon = _resolve_port("RCON", rcon_port, r_used, config.settings.rcon_port_range)

        inst = Instance(
            name=name, template_id=template_id, template_version=template_version,
            branch=branch, game_port=game, a2s_port=a2s, rcon_port=rcon,
        )
        session.add(inst)
        session.commit()
        session.refresh(inst)

    try:
        parked = _set_aside_stale_dir(inst.id)
    except OSError as exc:
        # Refuse rather than adopt: an instance silently holding a deleted
        # server's world is the whole failure this guards against. The row goes
        # again so the next attempt is not handed a different id for nothing.
        with Session(get_engine()) as session:
            stale = session.get(Instance, inst.id)
            if stale:
                session.delete(stale)
                session.commit()
        raise InstanceError(
            f"This id has data left over from a deleted server at "
            f"data/instances/{inst.id}, and it could not be moved aside ({exc}). "
            "Move or delete that folder, then create the server again."
        ) from exc

    logger.info("Created instance %s (ports g=%s a2s=%s rcon=%s)", name, game, a2s, rcon)
    return inst, parked


def _resolve_port(
    kind: str, requested: int | None, used: set[int], rng: tuple[int, int],
    current: int | None = None,
) -> int:
    """Validate an explicit port, or auto-lease the first free one in range.

    An explicit port must lie inside this manager's range (#204): the ranges are
    what keeps several installs on one machine apart, so a port outside them may
    well be another team's. A server's `current` port is let through as it is —
    one set before v0.66.0 keeps working (the Ports & firewall page flags it).
    """
    if requested is not None:
        if not (1 <= requested <= 65535):
            raise InstanceError(f"{kind} port {requested} is out of range")
        if requested in used:
            raise InstanceError(f"{kind} port {requested} is already used by another server")
        lo, hi = rng
        if requested != current and not lo <= requested <= hi:
            raise InstanceError(
                f"{kind} port {requested} is outside this manager's {kind} range {lo}-{hi}. "
                f"Pick a port in that range; the range itself is set by whoever manages "
                f"this machine."
            )
        return requested
    try:
        return ports.first_free(*rng, used)
    except ports.PortExhaustedError as exc:
        raise InstanceError(str(exc)) from exc


def update_ports(
    instance_id: int,
    game_port: int | None,
    a2s_port: int | None,
    rcon_port: int | None,
) -> None:
    """Change a stopped instance's host ports (issue #8).

    The container bakes ports in at creation, so any existing container is
    removed here and recreated with the new ports on the next start.
    """
    if container_status(instance_id) == "running":
        raise InstanceError("Stop the server before changing its ports")
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        g_used, a_used, r_used = used_ports(session, exclude_id=instance_id)
        inst.game_port = _resolve_port(
            "game", game_port if game_port is not None else inst.game_port,
            g_used, config.settings.game_port_range, current=inst.game_port,
        )
        inst.a2s_port = _resolve_port(
            "A2S", a2s_port if a2s_port is not None else inst.a2s_port,
            a_used, config.settings.a2s_port_range, current=inst.a2s_port,
        )
        inst.rcon_port = _resolve_port(
            "RCON", rcon_port if rcon_port is not None else inst.rcon_port,
            r_used, config.settings.rcon_port_range, current=inst.rcon_port,
        )
        session.add(inst)
        session.commit()
    container = docker_service.find_instance_container(instance_id)
    if container:
        try:
            container.remove(force=True)  # recreated with new ports on next start
        except DockerException as exc:
            logger.warning("Could not remove container for %s: %s", instance_id, exc)


def _require_pinnable(session: Session, template: Template, version: int | None) -> None:
    try:
        stages.require_pinnable(session, template, version)
    except stages.StageError as exc:
        raise InstanceError(str(exc)) from exc


def set_instance_template(
    instance_id: int, template_id: int, template_version: int | None = None
) -> None:
    """Repoint a stopped instance at a different template (issue #31), or at
    another released version of its Prod template (#223; None = latest).

    The container bakes its rendered config at creation, so any existing
    container is removed here and recreated from the new template on next start
    (same mechanism as a port change). Blocked while the server is running.
    """
    if container_status(instance_id) == "running":
        raise InstanceError("Stop the server before changing its template")
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        template = session.get(Template, template_id)
        if not template:
            raise InstanceError("Template not found")
        _require_pinnable(session, template, template_version)
        inst.template_id = template_id
        inst.template_version = template_version
        session.add(inst)
        session.commit()
    container = docker_service.find_instance_container(instance_id)
    if container:
        try:
            container.remove(force=True)  # recreated from the new template on next start
        except DockerException as exc:
            logger.warning("Could not remove container for %s: %s", instance_id, exc)


def instances_using_template(template_id: int) -> list[dict]:
    """Instances bound to a template, as [{id, name, status}] (issue #31).

    What deleting the template would leave without one, for the confirmation
    that names them (#223).
    """
    with Session(get_engine()) as session:
        insts = [i for i in _all_instances(session) if i.template_id == template_id]
    docker_up = docker_service.ping()
    return [
        {
            "id": i.id,
            "name": i.name,
            "status": container_status(i.id) if docker_up else "unknown",
        }
        for i in insts
    ]


def detach_template(template_id: int) -> list[dict]:
    """Leave every server on a template that is being deleted without one (#223).

    They keep their data and settings, and cannot start until a template is
    chosen in their Settings. Each is unlinked and marked stopped FIRST, so
    nothing (crash recovery, a schedule, an auto-update restart) brings it back
    up from the template while it is shut down; then any that is up is stopped.
    Returns [{id, name, was_running}].
    """
    with Session(get_engine()) as session:
        insts = [i for i in _all_instances(session) if i.template_id == template_id]
        for inst in insts:
            inst.template_id = None
            inst.template_version = None
            inst.desired_state = "stopped"
            session.add(inst)
        session.commit()
        servers = [(i.id, i.name) for i in insts]
    docker_up = docker_service.ping()
    out = []
    for instance_id, name in servers:
        was_running = docker_up and container_status(instance_id) == "running"
        if was_running:
            logger.info("Stopping %s: its template is being deleted", name)
        # Every one, not only those running: one in Docker's restart loop is
        # 'restarting', and its restart policy would bring it back. Stopping a
        # stopped container does nothing.
        if docker_up:
            stop_instance(instance_id)
        else:
            forget_seen_running(instance_id)
        out.append({"id": instance_id, "name": name, "was_running": was_running})
    return out


def edit_instance(
    instance_id: int, name: str | None = None, branch: str | None = None
) -> None:
    """Edit an instance's name and/or branch after creation (issue #27).

    Renaming is allowed anytime (the container is keyed by id, not name).
    Changing branch swaps the mounted server files + Steam app id, so it is
    only allowed while stopped and rebuilds the container on next start.
    """
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        branch_changing = branch is not None and branch != inst.branch
        if branch_changing:
            if branch not in config.BRANCHES:
                raise InstanceError(f"Unknown branch '{branch}'")
            if container_status(instance_id) == "running":
                raise InstanceError("Stop the server before changing its game version")
        if name is not None and name != inst.name:
            clash = session.exec(
                select(Instance).where(Instance.name == name, Instance.id != instance_id)
            ).first()
            if clash:
                raise InstanceError(f"A server named '{name}' already exists")
            inst.name = name
        if branch_changing:
            inst.branch = branch
        session.add(inst)
        session.commit()
    if branch_changing:
        # Recreate the container for the new branch's files/app id on next start.
        container = docker_service.find_instance_container(instance_id)
        if container:
            try:
                container.remove(force=True)
            except DockerException as exc:
                logger.warning("Could not remove container for %s: %s", instance_id, exc)


def _run_target(session: Session, inst: Instance) -> stages.RunTarget:
    """What this server runs: its template at latest, or the Prod version it is
    pinned to (#223)."""
    target = stages.run_target(session, inst)
    if target is None:
        raise InstanceError(
            "This server has no template: its template was deleted. "
            "Choose one in its Settings first."
        )
    return target


def _launch_of(content) -> LaunchParams:
    try:
        return LaunchParams.model_validate_json(content.launch_params_json or "{}")
    except ValueError:
        return LaunchParams()


def _desired_port_bindings(inst: Instance) -> dict:
    """The 1:1 UDP publish map (host == container) for this instance's ports."""
    return {
        f"{inst.game_port}/udp": inst.game_port,
        f"{inst.a2s_port}/udp": inst.a2s_port,
        f"{inst.rcon_port}/udp": inst.rcon_port,
    }


def _container_ports_match(container, inst: Instance) -> bool:
    """True if the container already publishes this instance's exact ports.

    Docker fixes port bindings at container creation, so an instance whose
    container predates a port-model change (e.g. the A2S 1:1 fix in v0.16.0)
    keeps the old, broken mapping until the container is recreated. start_instance
    uses this to self-heal instead of silently reusing a stale container.
    On any read failure we return True — never destroy a container we can't inspect.
    """
    # Host networking publishes nothing: the server binds the host's ports
    # directly, so there are no bindings to compare and an empty PortBindings is
    # CORRECT, not drift. Without this the comparison against the three desired
    # ports never matches and every start needlessly recreates the container —
    # and does so under the wrong reason, hiding the network-mode check (#150).
    if docker_service.use_host_network():
        return True
    try:
        container.reload()
        bindings = (container.attrs.get("HostConfig") or {}).get("PortBindings") or {}
    except (DockerException, NotFound, AttributeError):
        return True
    actual: dict[str, int] = {}
    for cport, binds in bindings.items():
        if binds:
            try:
                actual[cport] = int(binds[0].get("HostPort"))
            except (TypeError, ValueError):
                pass
    return actual == _desired_port_bindings(inst)


def _desired_environment(inst: Instance, launch: "LaunchParams | None") -> dict:
    """The environment an instance's container should be created with."""
    environment = {
        "STEAM_APPID": config.BRANCHES[inst.branch]["app_id"],
        # Never self-install: instances run the files fetched on the Downloads
        # tab and mounted at /reforger. Downloading is gated in start_instance.
        "SKIP_INSTALL": "true",
        "ARMA_CONFIG": CONFIG_FILENAME,
        # Pin the profile and addons dirs to the paths we bind-mount, so the
        # persistent save (<profile>/.save/game) and the baked mods always land
        # on the host and never inside the container (#79).
        "ARMA_PROFILE": PROFILE_DIR,
        "ARMA_WORKSHOP_DIR": WORKSHOP_DIR,
        "SERVER_BIND_PORT": str(inst.game_port),
        "SERVER_PUBLIC_PORT": str(inst.game_port),
    }
    if config.settings.public_address:
        environment["SERVER_PUBLIC_ADDRESS"] = config.settings.public_address
    arma_params, max_fps = launch.render() if launch is not None else ("", None)
    environment["ARMA_PARAMS"] = _inject_stats_logging(arma_params)
    if max_fps is not None:
        environment["ARMA_MAX_FPS"] = str(max_fps)
    return environment


def _container_env_matches(container, desired: dict) -> bool:
    """True if the container already carries the environment we would give it now.

    Docker bakes environment variables at container CREATION, so a template's
    engine launch parameters (ARMA_PARAMS / ARMA_MAX_FPS) edited after the fact
    were silently ignored on a plain stop→start — the container simply kept the
    old ones (#79). start_instance recreates on a mismatch, which also subsumes
    the old -logStats check (#38), since -logStats is part of what we want.

    Only the keys we set are compared; the image's own variables are ignored.
    On any read failure we return True — never destroy a container we cannot
    inspect.
    """
    try:
        container.reload()
        env_list = (container.attrs.get("Config") or {}).get("Env") or []
    except (DockerException, NotFound, AttributeError):
        return True
    actual = {}
    for entry in env_list:
        key, _, value = str(entry).partition("=")
        actual[key] = value
    return all(actual.get(key) == value for key, value in desired.items())


def _container_network_mode_matches(container) -> bool:
    """True if the container's network mode is the one we would use now (#150).

    Docker fixes NetworkMode at creation, so a server built under bridge
    networking keeps its docker-proxy'd ports for ever — the fix would never
    reach an existing instance without this. On any read failure return True:
    never destroy a container we cannot inspect.
    """
    want_host = docker_service.use_host_network()
    try:
        container.reload()
        mode = str((container.attrs.get("HostConfig") or {}).get("NetworkMode", ""))
    except (DockerException, NotFound, AttributeError):
        return True
    return (mode == "host") == want_host


def _container_security_opt_matches(container) -> bool:
    """True if the container's no-new-privileges state matches what we want now.

    Docker fixes SecurityOpt at container CREATION, so a server created by
    v0.45.0 keeps `no-new-privileges` baked in even after the setting is turned
    off — which is exactly the state that stops players connecting (#150).
    Without this check, upgrading would appear to change nothing: start_instance
    would happily reuse the broken container. On any read failure return True —
    never destroy a container we cannot inspect.
    """
    want = bool(config.settings.instance_no_new_privileges)
    try:
        container.reload()
        opts = (container.attrs.get("HostConfig") or {}).get("SecurityOpt") or []
    except (DockerException, NotFound, AttributeError):
        return True
    has = any("no-new-privileges" in str(o) for o in opts)
    return has == want


def _container_network_ok(container) -> bool:
    """True if the container is attached to the configured Docker network AND
    that attachment points at the network that exists right now.

    A container can silently lose its network: `docker network disconnect`
    (the manual workaround people used for the compose-down failure, #113),
    or the network being removed and recreated (compose down/up) while the
    stopped container still references the old network id. Such a container
    starts fine but has no working DNS — the server logs 'Curl error=Could
    not resolve hostname' and never reaches the Reforger backend (#113).
    start_instance recreates it instead, which re-attaches it cleanly.

    On any read failure return True — never destroy a container we cannot
    inspect. An unreadable/absent network also returns True: recreating the
    container cannot conjure the network, so let the start fail loudly.
    """
    net_name = config.settings.docker_network
    try:
        container.reload()
        endpoints = (container.attrs.get("NetworkSettings") or {}).get("Networks") or {}
        endpoint = endpoints.get(net_name)
        if not endpoint:
            return False  # disconnected (or never attached) — recreate
        current = docker_service.get_client().networks.get(net_name)
        endpoint_id = endpoint.get("NetworkID")
        # Stopped containers may report an empty NetworkID; nothing to compare then.
        return not endpoint_id or endpoint_id == current.id
    except (DockerException, NotFound, AttributeError):
        return True


def start_instance(instance_id: int, update_mods: bool = False) -> None:
    """Start a server. Its mods stay at the versions on disk unless `update_mods`,
    which pins them to the Workshop's current releases instead (#246)."""
    mods_mode = mod_versions.MODE_UPDATE if update_mods else mod_versions.MODE_FREEZE
    if not docker_service.ping():
        raise InstanceError("Docker daemon is not reachable")
    # A start someone asked for: failed starts are counted from nothing again.
    # (The monitor's own recovery keeps its count, see _recover.)
    start_guard.clear(instance_id)
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        target = _run_target(session, inst)  # first: without a template nothing else matters
        if not server_files_ready(inst.branch):
            raise InstanceError(
                f"The {inst.branch} server files are not downloaded yet — "
                "download them on the Downloads tab first"
            )
        template_config = target.content.config_json
        # "Name v3" for a Prod template, so the Supervisor shows the version (#223)
        template_name = target.label
        launch = _launch_of(target.content)

        # Reuse an existing container if present, else create one. But recreate
        # it when its baked-in settings are stale, since Docker fixes them at
        # creation: published ports (e.g. predating the A2S 1:1 fix) or a missing
        # -logStats arg (instances created before the FPS/players fix, #38).
        container = docker_service.find_instance_container(inst.id)
        if container is not None:
            reason = None
            if not _container_ports_match(container, inst):
                reason = "published ports changed"
            elif not _container_env_matches(container, _desired_environment(inst, launch)):
                reason = "launch parameters or server environment changed"
            elif not _container_network_ok(container):
                reason = "network attachment is missing or stale"
            elif not _container_security_opt_matches(container):
                reason = "container security options changed (#150)"
            elif not _container_network_mode_matches(container):
                reason = "network mode changed (host vs bridge, #150)"
            elif not _container_mounts_match(container, inst):
                reason = "mounts changed (volume subpaths, v0.65.0, #206)"
            elif not _container_resources_match(container, inst):
                reason = "memory or CPU limit changed"
            elif not docker_service.is_current_stack(container):
                # Adopted from before stacks existed: give it this stack's label
                # and name, so the Docker gate lets this manager keep managing it.
                reason = "created before stacks (v0.65.0, #204)"
            elif not _container_labels_match(
                    container, _display_labels(inst, template_config, template_name)):
                reason = ("name, template, player limit or ports changed "
                          "(as the Server Supervisor shows them)")
            if reason:
                logger.info("Recreating container for %s: %s", inst.name, reason)
                try:
                    container.remove(force=True)
                except DockerException as exc:
                    logger.warning("Could not remove stale container for %s: %s", inst.name, exc)
                container = None
        if container is None:
            self_config_path = _write_config(inst, template_config, mods_mode)
            try:
                container = _create_container(inst, self_config_path, launch,
                                              template_config, template_name)
            except ImageNotFound as exc:
                raise InstanceError(
                    f"Server image '{config.settings.reforger_server_image}' not found — "
                    "pull it on the Downloads tab (or set REFORGER_SERVER_IMAGE)"
                ) from exc
            except DockerException as exc:
                logger.warning("Container creation failed for %s: %s", inst.name, exc)
                raise InstanceError(
                    "Could not create the server container. Check the manager log for details."
                ) from exc
        else:
            # Re-render config in case the template changed since last start.
            _write_config(inst, template_config, mods_mode)

        try:
            container.start()
        except DockerException as exc:
            logger.warning("Container start failed for %s: %s", inst.name, exc)
            raise InstanceError(
                "Could not start the server container. Check the manager log for details."
            ) from exc
        # A fresh run must prove it is online from its own log (#76).
        forget_run(container.id)
        inst.desired_state = "running"
        inst.last_started_template_id = inst.template_id
        session.add(inst)
        session.commit()
        logger.info("Started instance %s (container %s)", inst.name, container.id[:12])


def _desired_mounts(inst: Instance) -> list[dict]:
    """The folders a server container mounts: its branch's server files, and its
    own configs, profile and Workshop folders (each created by _write_config)."""
    idir = _instance_dir(inst)
    return [
        docker_service.mount_for(f"{config.settings.serverfiles_dir}/{inst.branch}", "/reforger"),
        docker_service.mount_for(str(idir / "configs"), CONFIGS_DIR),
        docker_service.mount_for(str(idir / "profile"), PROFILE_DIR),
        docker_service.mount_for(str(idir / "workshop"), WORKSHOP_DIR),
    ]


def _mount_key(mount: dict) -> tuple:
    return (
        mount.get("Type"), str(mount.get("Source") or "").rstrip("/"), mount.get("Target"),
        bool(mount.get("ReadOnly")), (mount.get("VolumeOptions") or {}).get("Subpath") or "",
    )


def _container_mounts_match(container, inst: Instance) -> bool:
    """True if the container mounts exactly what this manager would mount now.

    Mounts are fixed at creation. A server created before v0.65.0 mounts host
    folders by path, which the Docker gate will no longer start (#206); one
    whose volume names changed with the stack would mount someone else's. On any
    read failure return True — never destroy a container we cannot inspect.
    """
    try:
        container.reload()
        host = container.attrs.get("HostConfig") or {}
    except (DockerException, NotFound, AttributeError):
        return True
    if host.get("Binds"):
        return False
    have = sorted(_mount_key(m) for m in host.get("Mounts") or [])
    return have == sorted(_mount_key(m) for m in _desired_mounts(inst))


def _display_labels(inst: Instance, template_config: str | None,
                    template_name: str | None = None) -> dict:
    """What the Server Supervisor shows for this server, as container labels (#204).

    The Supervisor sees every stack on the machine but none of their databases,
    so a server carries its own name, template, player limit and ports. The
    template and player limit are the ones it was started with, which are also
    the ones the running server has.
    """
    labels = {
        stacks.LABEL_NAME: inst.name,
        stacks.LABEL_GAME_PORT: str(inst.game_port),
        stacks.LABEL_A2S_PORT: str(inst.a2s_port),
        stacks.LABEL_RCON_PORT: str(inst.rcon_port),
    }
    if template_name:
        labels[stacks.LABEL_TEMPLATE] = template_name
    limit = _max_players(template_config) if template_config is not None else None
    if limit is not None:
        labels[stacks.LABEL_MAX_PLAYERS] = str(limit)
    return labels


_DISPLAY_LABELS = (stacks.LABEL_NAME, stacks.LABEL_TEMPLATE, stacks.LABEL_MAX_PLAYERS,
                   stacks.LABEL_GAME_PORT, stacks.LABEL_A2S_PORT, stacks.LABEL_RCON_PORT)


def _container_labels_match(container, desired: dict) -> bool:
    """True if the container carries the display labels it would be given now.

    Labels are fixed at creation, so a renamed server or a changed player limit
    would otherwise show its old values in the Supervisor for good. On any read
    failure return True — never destroy a container we cannot inspect.
    """
    try:
        labels = container.labels or {}
    except (KeyError, AttributeError):
        return True
    return all(labels.get(key) == desired.get(key) for key in _DISPLAY_LABELS)


def _create_container(inst: Instance, config_path: Path, launch: "LaunchParams | None" = None,
                      template_config: str | None = None, template_name: str | None = None):
    """Create (not start) the sibling server container for an instance."""
    Path(f"{config.settings.serverfiles_dir}/{inst.branch}").mkdir(parents=True, exist_ok=True)
    mounts = _desired_mounts(inst)
    # Publish each UDP port unchanged (host == container). The game port used to
    # be remapped to a fixed internal 2001, but A2S/RCON had no matching override,
    # so the server bound the host port number inside the container while Docker
    # forwarded a *different* internal port — breaking A2S/server-browser queries.
    environment = _desired_environment(inst, launch)

    # HOST networking is the default for game servers (#150). Bridge networking
    # publishes each UDP port through Docker's NAT with a userland `docker-proxy`
    # in front of it, which rewrites the source address to the bridge gateway —
    # the Arma server then sees every player arriving from 172.x.0.1, and joins
    # and BattlEye break. With host networking the server binds its own ports
    # directly, there is no proxy in the path at all, and real client addresses
    # reach the game. Instance ports are already leased unique per server, so
    # sharing the host's network namespace cannot collide.
    if docker_service.use_host_network():
        net_kwargs = {"network_mode": "host"}
    else:
        # Docker Desktop only: its VM has no true host networking. Ports are
        # published 1:1 (host == container), which is what A2S requires.
        net_kwargs = {
            "ports": _desired_port_bindings(inst),
            "network": config.settings.docker_network,
        }

    return docker_service.get_client().containers.create(
        config.settings.reforger_server_image,
        name=docker_service.container_name(f"instance-{inst.id}"),
        detach=True,
        environment=environment,
        mounts=mounts,
        labels=docker_service.managed_labels(**{
            docker_service.LABEL_ROLE: docker_service.ROLE_INSTANCE,
            docker_service.LABEL_BRANCH: inst.branch,
            docker_service.LABEL_INSTANCE_ID: str(inst.id),
            **_display_labels(inst, template_config, template_name),
        }),
        **net_kwargs,
        **_resource_kwargs(inst),
        log_config=LogConfig(
            type=LogConfig.types.JSON,
            config={"max-size": SERVER_LOG_MAX_SIZE, "max-file": SERVER_LOG_MAX_FILES},
        ),
        restart_policy={"Name": _restart_policy(inst)},
        # Opt-in only. See config.instance_no_new_privileges: applying this to a
        # game server broke player connections in v0.45.0 (#150), because the
        # flag is inherited by BattlEye and cannot be dropped again.
        **(
            {"security_opt": docker_service.SECURITY_OPT}
            if config.settings.instance_no_new_privileges
            else {}
        ),
    )


def _resource_kwargs(inst: Instance) -> dict:
    """The container limits this server asks for, as create() takes them."""
    out: dict = {}
    if inst.mem_limit_mb:
        limit = int(inst.mem_limit_mb) * 1024 * 1024
        # The same number for memory+swap: no swap on top, so the limit means
        # what it says.
        out["mem_limit"] = limit
        out["memswap_limit"] = limit
    if inst.cpuset:
        out["cpuset_cpus"] = inst.cpuset
    return out


def _container_resources_match(container, inst: Instance) -> bool:
    """True if the container has the memory and CPU limits it would get now.

    Fixed at creation, like the rest. On any read failure return True: never
    destroy a container we cannot inspect.
    """
    try:
        container.reload()
        host = container.attrs.get("HostConfig") or {}
    except (DockerException, NotFound, AttributeError):
        return True
    want_mem = int(inst.mem_limit_mb or 0) * 1024 * 1024
    return (int(host.get("Memory") or 0) == want_mem
            and str(host.get("CpusetCpus") or "") == (inst.cpuset or ""))


def set_resources(instance_id: int, mem_limit_mb: int | None, cpuset: str) -> None:
    """Set (or clear) a server's memory limit and the CPUs it may run on.

    Takes effect when the server next starts: its container is rebuilt then.
    """
    cpuset = (cpuset or "").replace(" ", "")
    if cpuset and not _CPUSET_RE.match(cpuset):
        raise InstanceError(
            "CPUs are given as numbers and ranges, for example 0-3 or 0,2,4"
        )
    if mem_limit_mb is not None and not MEM_LIMIT_MIN_MB <= mem_limit_mb <= MEM_LIMIT_MAX_MB:
        raise InstanceError(
            f"A memory limit must be at least {MEM_LIMIT_MIN_MB} MB: with less, the "
            "server is killed while it loads"
        )
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        inst.mem_limit_mb = mem_limit_mb
        inst.cpuset = cpuset
        session.add(inst)
        session.commit()
    logger.info("Limits for instance %s: memory %s, CPUs %s", instance_id,
                f"{mem_limit_mb} MB" if mem_limit_mb else "none", cpuset or "any")


def _inject_stats_logging(arma_params: str) -> str:
    """Ensure -logStats is present so the server emits FPS/player lines (#38).

    Left untouched if the template already set it via extra_args, so a user's
    explicit interval wins.
    """
    if STATS_LOG_ARG in arma_params:
        return arma_params
    return f"{STATS_LOG_ARG} {STATS_LOG_INTERVAL_MS} {arma_params}".strip()


def _restart_policy(inst: Instance) -> str:
    """Map the two toggles to a Docker restart policy (issue #26).

    - auto_start  -> 'unless-stopped': Docker restarts it on daemon/host
      restart (and, inherently, on crash).
    - auto_restart only -> 'on-failure': restarts on a crash but not on a
      clean daemon restart.
    - neither -> 'no'.
    """
    if inst.auto_start:
        return "unless-stopped"
    if inst.auto_restart:
        return "on-failure"
    return "no"


def stop_instance(instance_id: int) -> None:
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        inst.desired_state = "stopped"
        session.add(inst)
        session.commit()
    forget_seen_running(instance_id)  # a user stop is not a crash to recover from (#115)
    start_guard.forget_run(instance_id)  # ...nor a failed start
    container = docker_service.find_instance_container(instance_id)
    if container:
        forget_run(container.id)  # whatever it was, it is not online any more (#76)
        try:
            container.stop(timeout=config.settings.instance_stop_timeout)
        except DockerException as exc:
            logger.warning("Stop of instance %s failed: %s", instance_id, exc)
        else:
            _warn_if_killed(container, instance_id)


def _warn_if_killed(container, instance_id: int) -> None:
    """Say so when a stop ran out of time and Docker killed the server: its
    last save may not have been written."""
    try:
        container.reload()
        state = container.attrs.get("State") or {}
    except (DockerException, NotFound, AttributeError):
        return
    if state.get("ExitCode") == 137 and not state.get("OOMKilled"):
        logger.warning(
            "Instance %s did not shut down within %s seconds and was killed. If that "
            "keeps happening, raise INSTANCE_STOP_TIMEOUT in .env.",
            instance_id, config.settings.instance_stop_timeout,
        )


def delete_instance(instance_id: int, purge_data: bool = False) -> None:
    """Remove an instance's container and DB row.

    Deleting an instance normally leaves its on-disk data (baked mods, saves, logs,
    configs) behind — the folder is orphaned, and once the DB row is gone there is
    no in-app way to reach it again. Pass ``purge_data=True`` to also wipe that
    directory, so the delete leaves nothing behind (#131 follow-up).
    """
    container = docker_service.find_instance_container(instance_id)
    if container:
        forget_run(container.id)  # don't leak the "this run was online" memo (#88)
        try:
            container.remove(force=True)
        except DockerException as exc:
            logger.warning("Removing container for instance %s failed: %s", instance_id, exc)
    if purge_data:
        # After the container: nothing then holds the bind-mounted files open.
        _purge_instance_dir(instance_id)
    forget_cpu_sample(instance_id)
    forget_seen_running(instance_id)
    start_guard.clear(instance_id)
    mod_check.forget(instance_id)
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if inst:
            session.delete(inst)
            session.commit()
    logger.info(
        "Deleted instance %s%s", instance_id, " and wiped its stored data" if purge_data else ""
    )


def _purge_instance_dir(instance_id: int) -> None:
    """Delete an instance's whole on-disk directory (mods, saves, logs, configs).

    Runs in a sibling container for the same reason clear_instance_data does: the
    server writes those files as root, so the manager process may not be able to
    remove them itself. A no-op when the instance has nothing on disk yet.
    """
    instances_root = Path(config.settings.data_dir) / "instances"
    if not (instances_root / str(instance_id)).exists():
        return
    # instance_id is an int straight from the DB — it never reaches the shell as
    # free text, so there is nothing here for a caller to inject.
    script = f"rm -rf '/idata/{instance_id}'"
    try:
        docker_service.get_client().containers.run(
            config.settings.steamcmd_image,
            entrypoint="/bin/sh",
            command=["-c", script],
            remove=True,
            mounts=[docker_service.mount_for(str(instances_root), "/idata")],
            labels=docker_service.managed_labels(),
            security_opt=docker_service.SECURITY_OPT,
        )
    except DockerException as exc:
        logger.warning("Purging data for instance %s failed: %s", instance_id, exc)
        raise InstanceError(
            "Could not remove this server's data. Check the manager log for details."
        ) from exc


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #

def status_of(container) -> str:
    """running | exited | created | absent (no container) | unknown."""
    if container is None:
        return "absent"
    try:
        return container.status
    except (DockerException, NotFound, AttributeError):
        return "unknown"


def container_status(instance_id: int, containers: dict | None = None) -> str:
    """Status of one instance's container.

    Pass `containers` (from docker_service.instance_containers()) when reporting on
    several instances at once: the container is then read out of that one snapshot
    instead of costing its own daemon lookup (#87). The containers in a snapshot are
    already inspected, so no reload() is needed either way.
    """
    if containers is not None:
        return status_of(containers.get(instance_id))
    return status_of(docker_service.find_instance_container(instance_id))


def _template_changed_since_start(container, template_updated_at) -> bool:
    """True if the template was edited after this running container started (#116).

    The container keeps the config.json it was created with, so a template
    edited since then is not live until the server is restarted. updated_at
    comes back naive (UTC) from SQLite; StartedAt is tz-aware — coerce before
    comparing. On any missing piece, don't claim a change.
    """
    if container is None or template_updated_at is None:
        return False
    started = _started_at(container)
    if started is None:
        return False
    updated = template_updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return updated > started


def instance_view(
    inst: Instance,
    template_name: str | None,
    containers: dict | None = None,
    docker_up: bool | None = None,
    template_updated_at=None,
    target: "stages.RunTarget | None" = None,
    template_names: dict[int, str] | None = None,
) -> dict:
    # docker_up/containers are passed in by list_views, which resolves them ONCE for
    # the whole page. This used to ping the daemon per instance, inside a list
    # comprehension (#87).
    if docker_up is None:
        docker_up = docker_service.ping()
    status = container_status(inst.id, containers) if docker_up else "unknown"
    container = containers.get(inst.id) if containers else None
    template_changed = (
        status == "running"
        and _template_changed_since_start(container, template_updated_at)
    )
    return {
        "id": inst.id,
        "name": inst.name,
        "branch": inst.branch,
        "template_id": inst.template_id,
        "template_name": template_name,
        **_stage_view(inst, target),
        # True when the template has been edited since this running server
        # started, so its live config is stale until restarted (#116).
        "template_changed": template_changed,
        "game_port": inst.game_port,
        "a2s_port": inst.a2s_port,
        "rcon_port": inst.rcon_port,
        "desired_state": inst.desired_state,
        "auto_restart": inst.auto_restart,
        "auto_start": inst.auto_start,
        "restart_times": schedule_times(inst),
        **_schedule_view(inst),
        "next_restart": next_restart_label(inst),
        "mod_auto_update": inst.mod_auto_update,
        "restart_unresponsive": inst.restart_unresponsive,
        "mem_limit_mb": inst.mem_limit_mb,
        "cpuset": inst.cpuset or "",
        **_template_switch_view(inst, template_names),
        "status": status,
        "server_files_ready": server_files_ready(inst.branch),
        # {attempts, at} while it is left stopped after starts that never came
        # online (start_guard); None otherwise.
        "start_gave_up": start_guard.given_up(inst.id),
    }


def running_instance_names_for_branch(branch: str) -> list[str]:
    """Names of instances on this branch whose container is currently running."""
    names = []
    with Session(get_engine()) as session:
        instances = [i for i in _all_instances(session) if i.branch == branch]
    for inst in instances:
        if container_status(inst.id) == "running":
            names.append(inst.name)
    return names


def _run_config_mods(idir: Path) -> tuple[dict[str, str], dict[str, str]]:
    """The versions and names the config.json this run started with gives its mods.

    That file, not the template, says what the server was told to fetch: it is
    where a start writes the pinned versions (#246).
    """
    try:
        cfg = json.loads((idir / "configs" / CONFIG_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    pinned, names = {}, {}
    for m in mod_versions.config_mods(cfg):
        mid = str(m.get("modId") or "").upper()
        if m.get("version"):
            pinned[mid] = m["version"]
        if m.get("name"):
            names[mid] = m["name"]
    return pinned, names


def instance_stats(instance_id: int) -> dict:
    """Live runtime info for the instance status bar.

    status/uptime come from the Docker container; players/FPS/server-memory come
    from the server's own periodic status line in the log; CPU and container
    memory come from docker stats. connect is the advertised address (when set).
    """
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        game_port = inst.game_port
        target = stages.run_target(session, inst)
        admins = _admin_ids(target.content.config_json) if target else set()
        run_config = target.content.config_json if target else None
        battleye = _battleye_on(run_config)

    public = config.settings.public_address
    # ONE lookup for the container, reused for status, uptime, logs and cpu/mem.
    # This used to look it up for the status, look it up AGAIN, and then reload()
    # it — three daemon round-trips for one container (#87).
    container = docker_service.find_instance_container(instance_id)
    stats: dict = {
        "public_address": public or None,
        "public_address_detected": False,
        "game_port": game_port,
        "connect": f"{public}:{game_port}" if public else None,
        "status": status_of(container),
        # Whether the game server inside a running container is still loading
        # (mods, world) or actually joinable (#76). None when not running.
        "server_state": None,
        # While it is starting: how far the mod download has got (#235).
        "mod_download": None,
        "uptime_seconds": None,
        # Seconds since an online server last printed its status line, once that
        # is long enough to mean it has stopped responding; None otherwise.
        "unresponsive_seconds": None,
        "players": None,
        # The roster is read from the join/leave log lines; with BattlEye off
        # there is no Steam id or BattlEye GUID, and older builds named no one:
        # count is still right, but there are no names to list.
        "battleye": battleye,
        "roster": [],
        # Where the roster came from: "history" (the player history, complete)
        # or "log" (the log tail, which misses players who joined long ago).
        "roster_source": "log",
        "server_fps": None,
        "server_mem_kb": None,
        # The full -logStats line, parsed for the "nerd stats" panel (#126).
        "perf": None,
        "cpu_percent": None,
        "mem_bytes": None,
        "mem_limit_bytes": None,
    }

    if container is None or stats["status"] != "running":
        return stats

    # The container came from a non-sparse list(), i.e. it is already inspected.
    stats["uptime_seconds"] = _container_uptime_seconds(container)

    try:
        # One wider read serves both the status line (most-recent wins, so a
        # bigger window is harmless) and the roster, which needs the whole
        # session's join lines rather than just the last few (#126).
        log_lines = current_run_log_lines(container, tail=ROSTER_LOG_TAIL)
        log_text = "\n".join(text for _, text in log_lines)
        stats["server_state"] = server_state(container, log_text)
        if stats["server_state"] == STATE_ONLINE:
            stats["unresponsive_seconds"] = unresponsive_seconds(container, log_lines)
        if stats["server_state"] == STATE_STARTING:
            # The same folders as the Maintenance "Downloaded & baked mods" row,
            # less the mods of an earlier template. Only walked while starting,
            # so an online server pays nothing.
            idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
            pinned, names = _run_config_mods(idir)
            stats["mod_download"] = mod_download.progress(
                # one key per run: a restart reuses the container (#246)
                f"{container.id}/{_started_at(container)}",
                _target_paths(instance_id, DATA_MODS), run_config,
                roots=mod_versions.addon_roots(idir), pinned=pinned, names=names,
            )
        now = datetime.now(UTC)
        stats["roster"] = parse_roster(log_lines, now=now)
        # The log tail loses a join after ROSTER_LOG_TAIL lines, about an hour
        # on a busy server. The player history reads the whole run from disk
        # and knows everyone still on, so its list is used when it has one. The
        # tail's is kept when it names more players: the history is off, has
        # not read this run yet, or ended its sessions on a log that went quiet.
        # Only once the server is online: a restarted container runs before the
        # game has made the new run's console.log, and until then the newest
        # log on disk is the last run's, with everyone who was on at its end.
        saved = None
        if stats["server_state"] == STATE_ONLINE:
            saved = player_history.live_roster(instance_id, now=now)
        if saved is not None and len(saved) >= len(stats["roster"]):
            stats["roster"] = saved
            stats["roster_source"] = "history"
        for player in stats["roster"]:
            player["admin"] = bool(
                admins & {player["steam_id"], player["identity_id"]} - {None}
            )
        server = parse_server_status(log_text)
        if server:
            stats["players"] = server["players"]
            stats["server_fps"] = server["fps"]
            stats["server_mem_kb"] = server["mem_kb"]
        # The detailed per-frame figures for the nerd-stats panel (#126).
        stats["perf"] = parse_frame_stats(log_lines)
        # If the authoritative count says the server is empty, trust it over any
        # stale join line whose matching "disconnected" aged out of the window.
        if stats["players"] == 0:
            stats["roster"] = []
        # Fall back to the IP the server registered with when PUBLIC_ADDRESS
        # isn't set, so the Connect field works without manual config (#46).
        if not public:
            detected = parse_public_address(log_text)
            if detected:
                stats["public_address"] = detected
                stats["public_address_detected"] = True
                stats["connect"] = f"{detected}:{game_port}"
    except DockerException as exc:
        logger.debug("Could not read logs for stats (instance %s): %s", instance_id, exc)

    stats.update(cpu_mem_for(instance_id, container))
    return stats


# --------------------------------------------------------------------------- #
# Log files (crash reports, console logs) under the per-instance profile dir
# --------------------------------------------------------------------------- #

_LOG_SUFFIXES = {".log", ".rpt", ".txt", ".mdmp", ".dmp"}
_MAX_LOG_FILES = 300


def _profile_dir(instance_id: int) -> Path:
    return Path(config.settings.data_dir) / "instances" / str(instance_id) / "profile"


def engine_load_order(instance_id: int) -> dict:
    """The order the engine mounted this server's mods in at its last start, and
    how that compares with the config.json it was given (#257)."""
    with Session(get_engine()) as session:
        if not session.get(Instance, instance_id):
            raise InstanceError("Server not found")
    log = load_order.latest_console_log(_profile_dir(instance_id))
    if log is None:
        return {"available": False,
                "reason": "No console log yet: the order shows once the server has started."}
    try:
        mounted = load_order.parse(load_order.read_head(log))
    except OSError:
        return {"available": False, "reason": "Could not read the server's console log."}
    if not mounted:
        return {"available": False,
                "reason": "The last start has not mounted its mods yet (or its log does not say)."}
    idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
    try:
        cfg = json.loads((idir / "configs" / CONFIG_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    listed = mod_versions.config_mod_ids(cfg)
    names = {str(m.get("modId") or "").upper(): m.get("name") for m in mod_versions.config_mods(cfg)}
    result = load_order.compare(mounted, listed)
    for row in result["mounted"]:
        row["listed_name"] = names.get(row["modId"]) if row["modId"] else None
    return {"available": True, "log": log.relative_to(_profile_dir(instance_id)).as_posix(),
            "logged_at": log.stat().st_mtime, **result}


# Workshop pages fetched to name a missing dependency nothing on disk names.
_FAILURE_NAME_LOOKUPS = 12


def _workshop_names(ids: list[str]) -> dict[str, str]:
    def one(mid: str) -> tuple[str, str | None]:
        try:
            return mid, workshop.get_asset(mid).get("name")
        except WorkshopError:
            return mid, None

    ids = ids[:_FAILURE_NAME_LOOKUPS]
    if not ids:
        return {}
    with ThreadPoolExecutor(max_workers=min(6, len(ids))) as pool:
        return {mid: name for mid, name in pool.map(one, ids) if name}


def mod_failures(instance_id: int) -> dict:
    """The mods that stopped this server's last start, from its console.log (#270).

    Only a start that FAILED counts: a mod that logs errors on a server that
    still comes online is left alone, since that server is playable.
    """
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        template_id = inst.template_id
    log = load_order.latest_console_log(_profile_dir(instance_id))
    if log is None:
        return {"available": False, "failed": False}
    try:
        text = load_order.read_head(log)
    except OSError:
        return {"available": False, "failed": False}
    parsed = mod_failures_log.parse(text)
    if not parsed["failed"] and not parsed["online"]:
        log, text, parsed = _last_conclusive_log(instance_id, log, text, parsed)
    out = {"available": True, "failed": parsed["failed"], "online": parsed["online"],
           "log": log.relative_to(_profile_dir(instance_id)).as_posix(),
           "logged_at": log.stat().st_mtime, "template_id": template_id,
           "mods": [], "script_errors": [], "fatal": [], "compile_errors": []}
    if not parsed["failed"]:
        return out
    idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
    try:
        cfg = json.loads((idir / "configs" / CONFIG_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    out.update(failure_report(text, parsed, cfg, idir))
    return out


# How many sessions back the failure box looks past ones that say nothing.
CONCLUSIVE_LOOKBACK = 5


def _last_conclusive_log(instance_id: int, log: Path, text: str, parsed: dict):
    """A stopped server's newest session can be one cut short: the crash
    monitor stopped a server that failed to start again and again, and the
    session it stopped had not got as far as the error (seen on a real host,
    2026-12-12). Then the newest session before it that says how it ended is
    the one to read. Only then: a session the user cut short by stopping the
    server must not bring back an older failure.
    """
    if container_status(instance_id) == "running" or not start_guard.given_up(instance_id):
        return log, text, parsed
    try:
        logs = sorted((_profile_dir(instance_id) / "logs").glob("logs_*/console.log"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return log, text, parsed
    for older in logs[1:CONCLUSIVE_LOOKBACK + 1]:
        try:
            older_text = load_order.read_head(older)
        except OSError:
            continue
        older_parsed = mod_failures_log.parse(older_text)
        if older_parsed["failed"] or older_parsed["online"]:
            return older, older_text, older_parsed
    return log, text, parsed


def failure_report(text: str, parsed: dict, cfg: dict, idir: Path) -> dict:
    """The mods a failed start's log blames, with their names and dependencies.

    `cfg` is the config.json that start used and `idir` the server folder whose
    mods it ran (a test boot runs a server's own mods with a config of its own).
    """
    listed_ids = set(mod_versions.config_mod_ids(cfg))
    names: dict[str, str] = mod_failures_log.folder_names(text)
    listed: dict[str, str] = {}
    for m in mod_versions.config_mods(cfg):
        mid = str(m.get("modId") or "").upper()
        if mid and m.get("name"):
            names[mid] = m["name"]
            listed.setdefault(mod_failures_log.name_key(m["name"]), mid)
    # Every mod folder's project file, read once: the name the engine logs the
    # mod under, and its dependencies (to list all a mod misses, and to find
    # the template mods that pull a failing one in).
    dirs = mod_versions.mod_dirs(mod_versions.addon_roots(idir))
    deps: dict[str, list[str]] = {}
    projects: dict[str, str] = {}
    for mid, folders in dirs.items():
        project, found_deps = mod_versions.gproj_project(folders[0])
        deps[mid] = found_deps
        if project:
            projects.setdefault(mod_failures_log.name_key(project), mid)
    available = set(dirs) | mod_failures_log.available_ids(text)
    mods = mod_failures_log.failing_mods(parsed, available, listed, deps, names, projects)
    # A script that did not compile: the log gives its path only, so the mod
    # folders say whose it is. Asked of the mods this start mounted (all of
    # them, should the log list none).
    errors = parsed["compile_errors"]
    if errors:
        mounted = {mid: dirs[mid] for mid in mod_failures_log.folder_names(text) if mid in dirs}
        owners = pak_index.owners(mounted or dirs, [e["file"] for e in errors])
        for mid, folders in dirs.items():
            if mid not in names:
                names[mid] = mod_versions.gproj_project(folders[0])[0] or mid
        for e in errors:
            e["owners"] = [{"modId": mid, "name": names.get(mid)}
                           for mid in owners.get(e["file"], [])]
        known = {m["modId"] for m in mods}
        mods += [m for m in mod_failures_log.script_failing_mods(errors, owners, names)
                 if m["modId"] not in known]
    known = {m["modId"] for m in mods}
    mods += [{"name": names.get(u["modId"]) or u["name"], "log_name": u["name"],
              "modId": u["modId"], "needs": [], "knock_on": False,
              "reason": "unavailable", "message": u["message"]}
             for u in parsed.get("unavailable") or [] if u["modId"] not in known]
    template = mod_versions.config_mod_ids(cfg)
    pullers = mod_failures_log.pulled_in_by(
        [m["modId"] for m in mods if m["modId"]], template, deps)
    unnamed = [r["modId"] for m in mods for r in m["needs"] if not r["name"]]
    found = _workshop_names(list(dict.fromkeys(unnamed)))
    for m in mods:
        m["in_template"] = m["modId"] in listed_ids
        m["pulled_in_by"] = [{"modId": p, "name": names.get(p)}
                             for p in pullers.get(m["modId"], [])]
        for r in m["needs"]:
            r["name"] = r["name"] or found.get(r["modId"])
            r["in_template"] = r["modId"] in listed_ids
    return {"mods": mods, "script_errors": parsed["script_errors"], "fatal": parsed["fatal"],
            "compile_errors": errors}


def list_log_files(instance_id: int) -> list[dict]:
    """List log/crash files under an instance's profile dir, newest first."""
    root = _profile_dir(instance_id)
    if not root.is_dir():
        return []
    files = []
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in _LOG_SUFFIXES:
            st = p.stat()
            files.append({
                "path": p.relative_to(root).as_posix(),
                "size": st.st_size,
                "modified": st.st_mtime,
            })
    files.sort(key=lambda f: f["modified"], reverse=True)
    return files[:_MAX_LOG_FILES]


def resolve_log_file(instance_id: int, relpath: str) -> Path:
    """Resolve a log file path, guarding against directory traversal."""
    root = _profile_dir(instance_id).resolve()
    target = (root / relpath).resolve()
    if root not in target.parents and target != root:
        raise InstanceError("Invalid log path")
    if not target.is_file() or target.suffix.lower() not in _LOG_SUFFIXES:
        raise InstanceError("Log file not found")
    return target


# --------------------------------------------------------------------------- #
# Stored data: what an instance accumulates on disk, and wiping it (issue #79)
# --------------------------------------------------------------------------- #
#
# Three kinds of state build up under data/instances/<id>/:
#
#   workshop/   the addons dir. The server DOWNLOADS and BAKES the template's
#               mods into it on startup and reuses that bake forever after. This
#               is why editing a template's mods and merely restarting can leave
#               the server running the old content — the fix is to throw the bake
#               away so the next start rebuilds it from the config.
#   profile/    the server's own profile: persistent save games (the world your
#               players built), plus logs and crash dumps.
#   configs/    the rendered config.json — never wiped here; it is rewritten from
#               the template on every start anyway.
#
# The server container runs as root, so the files it writes are root-owned and
# the manager (uid 1000) cannot delete them itself. A short-lived sibling
# container does the removal, exactly as steam_service.remove_files does.

# What counts as this server's game state, defined by subtraction (#179).
#
# It used to be a list of blessed names — save/, .save/, *.db — and that list was
# wrong on any server running scenario mods. A Freedom Fighters profile keeps the
# world in .save/ but the economy, the loot and the mod databases in siblings
# next to it (FFShopPricing/, FFShopOverhaul/, FFLootTransfer/, CRX_EAI/,
# DarcMods/, .db/, its own ServerConfig.json). All of that is state the scenario
# built up and a template swap invalidates, and none of it was being counted,
# cleared or offered for backup.
#
# So the rule is inverted: everything under profile/ is game state EXCEPT what
# provably is not — the logs (their own target), the mod bake (likewise), and the
# server's own identity token.
_STATE_SKIP_DIRS = {"logs", "crash", "crashes", "addons", "configs"}

# ownerToken.bin is the server's identity with the Reforger backend, not world
# state: it is reissued on its own if lost, and copying it into a second server
# would give two servers one identity. Never backed up, never cleared.
_STATE_SKIP_FILES = {"ownertoken.bin"}

# The profile is a handful of directories, but `addons` under it can hold a
# 20 GB mod bake. The scan prunes that by name; this is the backstop for a
# layout nobody has seen yet, so a pathological tree cannot stall the request.
_STATE_SCAN_MAX_DEPTH = 6

DATA_MODS = "mods"
DATA_SAVES = "saves"
DATA_LOGS = "logs"
DATA_TARGETS = (DATA_MODS, DATA_SAVES, DATA_LOGS)


def _dir_usage(paths) -> tuple[int, int]:
    """(bytes, file count) over the given files/dirs; unreadable parts count 0."""
    total = files = 0
    for path in paths:
        try:
            if path.is_file():
                total += path.stat().st_size
                files += 1
                continue
            for child in path.rglob("*"):
                try:
                    if child.is_file():
                        total += child.stat().st_size
                        files += 1
                except OSError:
                    continue
        except OSError:
            continue
    return total, files


def _state_paths(profile: Path) -> list[Path]:
    """The top-level nodes of an instance's game state, pruned (#160, #179).

    Walks the profile and returns the biggest nodes that contain state and
    nothing else, so a clean subtree is reported (and archived, and removed) as
    one path rather than as its hundreds of children. A directory that holds
    something excluded — logs, the mod bake, the owner token — is descended into
    instead, so the excluded child is left behind.

    Reporting `.save` rather than each save point inside it is what the user
    wants to see; before this walked at all, a save one level deeper than
    expected showed up in the GUI as "empty" on a server with a perfectly good
    world, which is worse than useless on the row people check before wiping.
    """
    if not profile.is_dir():
        return []

    def collect(directory: Path, depth: int) -> tuple[list[Path], bool]:
        """(kept nodes, whether the whole directory could be taken as one)."""
        kept: list[Path] = []
        whole = True
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return [], False
        for entry in entries:
            name = entry.name.lower()
            try:
                is_dir = entry.is_dir()
            except OSError:
                whole = False
                continue
            if is_dir:
                if name in _STATE_SKIP_DIRS:
                    whole = False
                    continue
                if depth >= _STATE_SCAN_MAX_DEPTH:
                    kept.append(entry)  # too deep to verify; take it as it is
                    continue
                children, child_whole = collect(entry, depth + 1)
                if child_whole:
                    kept.append(entry)
                else:
                    kept.extend(children)
                    whole = False
            elif name in _STATE_SKIP_FILES or Path(name).suffix in _LOG_SUFFIXES:
                whole = False
            else:
                kept.append(entry)
        return kept, whole

    return collect(profile, 0)[0]


def _log_paths(profile: Path) -> list[Path]:
    """Log/crash artifacts inside an instance's profile dir."""
    if not profile.is_dir():
        return []
    found = []
    try:
        for entry in profile.iterdir():
            if entry.is_dir() and entry.name.lower() in ("logs", "crash", "crashes"):
                found.append(entry)
            elif entry.is_file() and entry.suffix.lower() in _LOG_SUFFIXES:
                found.append(entry)
    except OSError:
        return []
    return found


def _target_paths(instance_id: int, target: str) -> list[Path]:
    idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
    profile = idir / "profile"
    if target == DATA_MODS:
        # The addons dir, plus the copy some builds keep inside the profile.
        return [p for p in (idir / "workshop", profile / "addons") if p.exists()]
    if target == DATA_SAVES:
        return _state_paths(profile)
    if target == DATA_LOGS:
        return _log_paths(profile)
    raise InstanceError(f"Unknown data target '{target}'")


# What a clean-up container runs: remove every path it is given as an argument.
# The paths never become part of the script itself.
REMOVE_SCRIPT = 'rm -rf -- "$@"; true'

_TARGET_MOUNT = {
    DATA_MODS: WORKSHOP_DIR,
    DATA_SAVES: PROFILE_DIR,
    DATA_LOGS: PROFILE_DIR,
}


def instance_data(instance_id: int) -> dict:
    """What this instance has on disk, per target, so the GUI can offer to wipe it."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        # The save row is the persistence settings' output, so the GUI can say
        # which template wrote it and whether that template configures
        # persistence at all (#160). A template deleted out from under the
        # instance is not an error here — the files on disk are still real.
        target = stages.run_target(session, inst)
        persistence = (
            template_service.persistence_summary(target.content.config_json)
            if target else {"persistence": False, "hive_id": None}
        )
        persistence["template_name"] = target.label if target else None
    running = container_status(instance_id) == "running" if docker_service.ping() else False
    idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
    items = []
    for target in DATA_TARGETS:
        paths = _target_paths(instance_id, target)
        size, files = _dir_usage(paths)
        items.append({
            "target": target,
            "size_bytes": size,
            "files": files,
            # Where they sit relative to the instance dir, not just the leaf
            # name: a save can be nested, and "profile/.save" tells the user
            # where to look on the host while ".save" alone does not.
            "paths": sorted(p.relative_to(idir).as_posix() for p in paths),
            # Where the server writes it inside its container.
            "mount": _TARGET_MOUNT[target],
        })
    return {
        "running": running,
        "items": items,
        "persistence": persistence,
        # Where all of it really lives, on the host — none of it is in the image,
        # so it survives container rebuilds and image updates (#79).
        "host_path": docker_service.host_path_for(str(idir)),
    }


def clear_instance_data(instance_id: int, targets: list[str]) -> dict:
    """Delete the selected stored data for a stopped instance.

    Returns what was removed. The instance must be stopped: wiping the addons or
    the save out from under a live server would be a fine way to corrupt both.
    """
    chosen = [t for t in targets if t in DATA_TARGETS]
    if not chosen:
        raise InstanceError("Nothing selected to clear")
    with Session(get_engine()) as session:
        if not session.get(Instance, instance_id):
            raise InstanceError("Server not found")
    if container_status(instance_id) == "running":
        raise InstanceError("Stop the server before clearing its data")

    idir = Path(config.settings.data_dir) / "instances" / str(instance_id)
    if not idir.is_dir():
        raise InstanceError("This server has no data directory yet")

    removed = []
    victims: list[Path] = []
    for target in chosen:
        paths = _target_paths(instance_id, target)
        size, files = _dir_usage(paths)
        victims.extend(paths)
        removed.append({"target": target, "size_bytes": size, "files": files})

    _remove_in_container(instance_id, idir, victims)

    logger.info("Cleared %s for instance %s", ", ".join(chosen), instance_id)
    return {"removed": removed}


def _remove_in_container(instance_id: int, idir: Path, victims: list[Path]) -> None:
    """Delete paths under an instance dir with a short-lived root container.

    The server runs as root, so what it wrote may be root-owned. The names are
    what is on disk, and the game server — or a mod in it — chose them, so they
    are passed as arguments and never become part of a command line: a name
    holding a quote was a command of its own (security review 2026-10-20, F3).
    """
    if victims:
        rel = [p.relative_to(idir).as_posix() for p in victims]
        try:
            docker_service.get_client().containers.run(
                config.settings.steamcmd_image,
                entrypoint="/bin/sh",
                command=["-c", REMOVE_SCRIPT, "sh", *(f"/idata/{r}" for r in rel)],
                remove=True,
                mounts=[docker_service.mount_for(str(idir), "/idata")],
                labels=docker_service.managed_labels(),
                security_opt=docker_service.SECURITY_OPT,
            )
        except DockerException as exc:
            logger.warning("Clearing data for instance %s failed: %s", instance_id, exc)
            raise InstanceError(
                "Could not clear the stored data. Check the manager log for details."
            ) from exc

    # The server expects these to exist; it will refill them on the next start.
    (idir / "workshop").mkdir(parents=True, exist_ok=True)
    (idir / "profile").mkdir(parents=True, exist_ok=True)


def prune_old_logs() -> int:
    """Delete per-session log dirs older than LOG_RETENTION_DAYS. Returns count.

    Reforger writes each session under <profile>/logs/<session>/; only those
    are pruned, never the rest of the profile.
    """
    import shutil
    import time as _time

    cutoff = _time.time() - config.settings.log_retention_days * 86400
    removed = 0
    instances_root = Path(config.settings.data_dir) / "instances"
    if not instances_root.is_dir():
        return 0
    for logs_dir in instances_root.glob("*/profile/logs"):
        if not logs_dir.is_dir():
            continue
        for session_dir in logs_dir.iterdir():
            try:
                if session_dir.is_dir() and session_dir.stat().st_mtime < cutoff:
                    shutil.rmtree(session_dir, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    if removed:
        logger.info("Pruned %d expired log session dir(s)", removed)
    return removed


def _max_players(config_json: str) -> int | None:
    """The player limit a template's rendered config sets, or None if unreadable."""
    try:
        value = (json.loads(config_json or "{}").get("game") or {}).get("maxPlayers")
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, int) else None


def _battleye_on(config_json: str | None) -> bool:
    """Whether a template's config runs BattlEye (the engine's default: on)."""
    try:
        props = ((json.loads(config_json or "{}").get("game") or {})
                 .get("gameProperties") or {})
    except (ValueError, AttributeError):
        return True
    return props.get("battlEye", True) is not False


def _stats_interval_seconds(container) -> float:
    """How often this container's server prints its status line (-logStats)."""
    try:
        env = (container.attrs.get("Config") or {}).get("Env") or []
    except AttributeError:
        env = []
    for entry in env:
        key, _, value = str(entry).partition("=")
        if key == "ARMA_PARAMS":
            m = _LOG_STATS_ARG_RE.search(value)
            if m:
                return max(1.0, int(m.group(1)) / 1000)
    return STATS_LOG_INTERVAL_MS / 1000


def unresponsive_seconds(container, log_lines, now: datetime | None = None) -> int | None:
    """Seconds since an online server's last status line, when that is too long.

    `log_lines` are (timestamp, text) pairs of the current run. None while the
    server is fine, and also when the lines read hold no status line at all (a
    very chatty log can push them out of the tail): no evidence is not a freeze.
    """
    last = None
    for ts, text in log_lines:
        if ts is not None and _FPS_RE.search(text):
            last = ts
    if last is None:
        return None
    age = ((now or datetime.now(UTC)) - last).total_seconds()
    threshold = max(UNRESPONSIVE_AFTER_SECONDS, 3 * _stats_interval_seconds(container))
    return int(age) if age >= threshold else None


def restart_unresponsive_servers() -> None:
    """Restart servers that stopped responding, where that is switched on.

    Called from the background monitor about once a minute. Non-fatal.
    """
    if not docker_service.ping():
        return
    with Session(get_engine()) as session:
        instances = [i for i in _all_instances(session)
                     if i.restart_unresponsive and i.desired_state == "running"
                     and i.template_id is not None]
    for inst in instances:
        try:
            container = docker_service.find_instance_container(inst.id)
            if container is None or status_of(container) != "running":
                continue
            lines = current_run_log_lines(container)
            text = "\n".join(t for _, t in lines)
            if server_state(container, text) != STATE_ONLINE:
                continue
            frozen = unresponsive_seconds(container, lines)
        except DockerException as exc:
            logger.debug("Could not check whether %s responds: %s", inst.name, exc)
            continue
        if frozen is None or frozen < UNRESPONSIVE_RESTART_SECONDS:
            continue
        logger.warning(
            "Instance %s has printed no status line for %d seconds; restarting it",
            inst.name, frozen,
        )
        try:
            restart_instance(inst.id)
        except InstanceError as exc:
            logger.warning("Restart of unresponsive %s failed: %s", inst.name, exc)


def _admin_ids(config_json: str) -> set[str]:
    """The ids a template's game.admins lists (Steam64 or identity id), lower-cased."""
    try:
        admins = (json.loads(config_json or "{}").get("game") or {}).get("admins")
    except (ValueError, AttributeError):
        return set()
    if not isinstance(admins, list):
        return set()
    return {str(a).strip().lower() for a in admins if isinstance(a, str | int)}


def instances_summary() -> dict:
    """Aggregate + per-server snapshot for the Servers overview (#12, #189).

    Everything the overview's table needs comes from here, so the page polls this
    one endpoint rather than /stats once per server. It still costs one ping and
    one container listing however many servers there are (#87): the same listed
    container serves status, uptime, the log read and the CPU sampler.
    """
    public = config.settings.public_address
    docker_up = docker_service.ping()
    containers = docker_service.instance_containers() if docker_up else {}
    with Session(get_engine()) as session:
        instances = _all_instances(session)
        targets = stages.run_targets(session, instances)
        names = dict(session.exec(select(Template.id, Template.name)).all())

    files_ready: dict[str, bool] = {}  # one filesystem check per branch, not per server
    servers = []
    running = 0
    players_total = 0
    cpu_total = None
    mem_total = None
    for inst in instances:
        target = targets.get(inst.id)
        template = target.template if target else None
        content = target.content if target else None
        if inst.branch not in files_ready:
            files_ready[inst.branch] = server_files_ready(inst.branch)
        status = container_status(inst.id, containers) if docker_up else "unknown"
        entry = {
            "id": inst.id,
            "name": inst.name,
            "branch": inst.branch,
            "status": status,
            "server_state": None,
            "players": None,
            "connect": None,
            "template_id": inst.template_id,
            "template_name": template.name if template else None,
            **_stage_view(inst, target),
            "scenario_name": content.scenario_name if content else "",
            "max_players": _max_players(content.config_json) if content else None,
            # What a player has to download to join (#283): the Workshop sizes of
            # the mods it runs, dependencies included.
            "mods_download": mod_download.players_download(content.config_json) if content else None,
            "template_changed": False,
            **_template_switch_view(inst, names),
            "server_files_ready": files_ready[inst.branch],
            "start_gave_up": start_guard.given_up(inst.id),
            "next_restart": next_restart_label(inst),
            "uptime_seconds": None,
            "unresponsive_seconds": None,
            "server_fps": None,
            "cpu_percent": None,
            "mem_bytes": None,
        }
        address = public  # env-configured PUBLIC_ADDRESS wins
        container = containers.get(inst.id) if status == "running" else None
        if status == "running":
            running += 1
        if container:
            entry["uptime_seconds"] = _container_uptime_seconds(container)
            entry["template_changed"] = _template_changed_since_start(
                container, target.changed_at if target else None
            )
            try:
                log_lines = current_run_log_lines(container)
                log_text = "\n".join(text for _, text in log_lines)
                entry["server_state"] = server_state(container, log_text)
                if entry["server_state"] == STATE_ONLINE:
                    entry["unresponsive_seconds"] = unresponsive_seconds(container, log_lines)
                parsed = parse_server_status(log_text)
                if parsed:
                    entry["server_fps"] = parsed["fps"]
                    if parsed["players"] is not None:
                        entry["players"] = parsed["players"]
                        players_total += parsed["players"]
                if not address:  # fall back to the registered public IP (#46)
                    address = parse_public_address(log_text)
            except DockerException:
                pass
            sample = cpu_mem_for(inst.id, container)
            if sample:
                entry["cpu_percent"] = sample.get("cpu_percent")
                entry["mem_bytes"] = sample.get("mem_bytes")
                cpu_total = (cpu_total or 0) + (entry["cpu_percent"] or 0)
                mem_total = (mem_total or 0) + (entry["mem_bytes"] or 0)
        entry["connect"] = f"{address}:{inst.game_port}" if address else None
        servers.append(entry)

    return {
        "total": len(instances),
        "running": running,
        "players_total": players_total,
        # Across every running server; None until the sampler has read any of
        # them. CPU is each server's share of the whole machine, so the sum is too.
        "cpu_percent": round(cpu_total, 1) if cpu_total is not None else None,
        "mem_bytes": mem_total,
        "servers": servers,
        "history": fleet_history.points(),
    }


def record_summary_sample() -> None:
    """One point for the overview's sparklines; called by the background monitor."""
    fleet_history.record(instances_summary())


def list_views() -> list[dict]:
    # One ping and one container listing for the whole page, not one of each per
    # instance (#87).
    docker_up = docker_service.ping()
    containers = docker_service.instance_containers() if docker_up else {}
    with Session(get_engine()) as session:
        instances = _all_instances(session)
        targets = stages.run_targets(session, instances)
        names = dict(session.exec(select(Template.id, Template.name)).all())
        views = []
        for i in instances:
            t = targets.get(i.id)
            views.append(instance_view(
                i, t.template.name if t else None, containers, docker_up,
                t.changed_at if t else None, target=t, template_names=names,
            ))
        return views


def _template_context(instance_id: int) -> dict:
    """The scenario and mod names of the template a server runs (#254)."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        target = stages.run_target(session, inst)
        config_json = target.content.config_json if target else "{}"
        scenario = target.content.scenario_name if target else ""
    try:
        cfg = json.loads(config_json or "{}")
    except ValueError:
        cfg = {}
    names = [m.get("name") or m.get("modId") for m in mod_versions.config_mods(cfg)]
    return {"scenario": scenario, "mods": [n for n in names if n]}


def log_context(instance_id: int, tail: int = 5000) -> dict:
    """The server's recent log lines and its template's scenario and mod names,
    for explaining an error line (#254). Every run the container kept counts:
    the Console shows the previous run's tail too."""
    ctx = _template_context(instance_id)
    container = docker_service.find_instance_container(instance_id)
    if container is None:
        raise InstanceError("This server has no container, so there is no log to read.")
    try:
        raw = container.logs(tail=tail).decode("utf-8", errors="replace")
    except DockerException as exc:
        raise InstanceError("Could not read the server's log.") from exc
    return {**ctx, "lines": raw.splitlines()}


# Crash dumps are binary: there is nothing in them an AI could read.
_TEXT_LOG_SUFFIXES = {".log", ".rpt", ".txt"}


def log_file_context(instance_id: int, relpath: str, max_bytes: int) -> dict:
    """The end of one of a server's log files (as the Console's file list shows
    them, through the same path guard as their download), plus its template's
    scenario and mod names, for explaining what went wrong in it (#254)."""
    target = resolve_log_file(instance_id, relpath)
    if target.suffix.lower() not in _TEXT_LOG_SUFFIXES:
        raise InstanceError("That is a crash dump, not a text log: there is nothing in it to read.")
    try:
        with target.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - max_bytes))
            raw = f.read().decode("utf-8-sig", errors="replace")
    except OSError as exc:
        raise InstanceError("Could not read that log file.") from exc
    lines = raw.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # the first line was cut in half
    return {**_template_context(instance_id), "lines": lines}


def _template_switch_view(inst: Instance, template_names: dict[int, str] | None) -> dict:
    """Switched to another template since it last started? Then the mods, saves
    and logs on disk came from the old one, and Start in the GUI offers to clear
    them first. Switching back to that template asks nothing."""
    return {
        "template_switched": (
            inst.last_started_template_id is not None and inst.template_id is not None
            and inst.last_started_template_id != inst.template_id
        ),
        "previous_template_name": (template_names or {}).get(inst.last_started_template_id),
    }


def _stage_view(inst: Instance, target: "stages.RunTarget | None") -> dict:
    """The template's stage and the version this server runs, for the badge and
    the version picker (#223). A pinned server never sees "template changed":
    the version it runs is frozen."""
    return {
        "template_stage": target.template.stage if target else None,
        "template_prod_version": target.running_version if target else None,
        "template_version": inst.template_version,
        "template_latest_version": target.template.prod_version if target else None,
    }


def set_restart_settings(
    instance_id: int, auto_restart: bool | None, auto_start: bool | None,
    restart_unresponsive: bool | None = None,
) -> None:
    """Update the crash-restart, start-on-boot and restart-when-frozen toggles
    (issue #26)."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        if auto_restart is not None:
            inst.auto_restart = auto_restart
        if auto_start is not None:
            inst.auto_start = auto_start
        if restart_unresponsive is not None:
            inst.restart_unresponsive = restart_unresponsive
        policy = _restart_policy(inst)
        session.add(inst)
        session.commit()
    # Apply the new policy to a live container immediately.
    container = docker_service.find_instance_container(instance_id)
    if container:
        try:
            container.update(restart_policy={"Name": policy})
        except DockerException as exc:
            logger.warning("Could not update restart policy for %s: %s", instance_id, exc)


# --------------------------------------------------------------------------- #
# Scheduled restarts
# --------------------------------------------------------------------------- #

# Skip a scheduled restart whose window is more than this far in the past, so a
# long manager outage doesn't restart a server the moment it comes back up.
SCHEDULE_CATCHUP_GRACE_SECONDS = 3600

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _normalise_times(raw: list[str]) -> list[str]:
    """Validate/normalise "HH:MM" daily restart times; sorted, de-duplicated.

    Raises InstanceError on any malformed entry so the user gets a clear 409.
    """
    seen: set[tuple[int, int]] = set()
    for entry in raw:
        m = _TIME_RE.match((entry or "").strip())
        if not m:
            raise InstanceError(f"Invalid time '{entry}' — use 24-hour HH:MM")
        seen.add((int(m.group(1)), int(m.group(2))))
    return [f"{h:02d}:{mm:02d}" for h, mm in sorted(seen)]


# The longest a scheduled restart waits for the server to empty. Under the
# catch-up grace, so a restart that waited is still due when the wait ends.
SCHEDULE_WAIT_EMPTY_MAX_MINUTES = 45


def _normalise_days(raw) -> list[int]:
    """Weekdays a schedule runs on, Monday = 0; [] means every day."""
    if not isinstance(raw, list):
        raise InstanceError("Days are a list of numbers, Monday = 0")
    days: set[int] = set()
    for entry in raw:
        if isinstance(entry, bool) or not isinstance(entry, int) or not 0 <= entry <= 6:
            raise InstanceError(f"Invalid day '{entry}': use 0 (Monday) to 6 (Sunday)")
        days.add(entry)
    return [] if len(days) == 7 else sorted(days)


def _normalise_wait(raw) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) \
            or not 0 <= raw <= SCHEDULE_WAIT_EMPTY_MAX_MINUTES:
        raise InstanceError(
            f"The wait for an empty server is 0 to {SCHEDULE_WAIT_EMPTY_MAX_MINUTES} minutes"
        )
    return raw


def _no_schedule() -> dict:
    return {"times": [], "days": [], "wait_empty_minutes": 0, "backup": False}


def schedule_options(inst: Instance) -> dict:
    """The instance's restart schedule: {times, days, wait_empty_minutes, backup}.

    `days` [] = every day. `wait_empty_minutes` > 0: a due restart waits that
    long for the last player to leave. `backup`: the saved game is backed up
    between the stop and the start. Nothing valid stored reads as no schedule.
    """
    raw = inst.restart_schedule_json or ""
    if not raw:
        return _no_schedule()
    try:
        data = json.loads(raw)
        return {
            "times": _normalise_times(data.get("times", [])),
            "days": _normalise_days(data.get("days") or []),
            "wait_empty_minutes": _normalise_wait(data.get("wait_empty_minutes") or 0),
            "backup": bool(data.get("backup")),
        }
    except (ValueError, InstanceError, AttributeError, TypeError):
        return _no_schedule()


def schedule_times(inst: Instance) -> list[str]:
    """The instance's configured daily restart times, or [] if none/invalid."""
    return schedule_options(inst)["times"]


def _schedule_view(inst: Instance) -> dict:
    opts = schedule_options(inst)
    return {
        "restart_days": opts["days"],
        "restart_wait_empty_minutes": opts["wait_empty_minutes"],
        "restart_backup": opts["backup"],
    }


def set_restart_schedule(
    instance_id: int, times: list[str], days: list[int] | None = None,
    wait_empty_minutes: int | None = None, backup: bool | None = None,
) -> None:
    """Set (or clear) an instance's daily restart schedule.

    `days`, `wait_empty_minutes` and `backup` left as None keep what is stored.
    Storing the schedule also stamps last_scheduled_restart to 'now' so an
    occurrence already past earlier today does not fire immediately.
    """
    normalised = _normalise_times(times)
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        current = schedule_options(inst)
        schedule = {
            "times": normalised,
            "days": current["days"] if days is None else _normalise_days(days),
            "wait_empty_minutes": (current["wait_empty_minutes"] if wait_empty_minutes is None
                                   else _normalise_wait(wait_empty_minutes)),
            "backup": current["backup"] if backup is None else bool(backup),
        }
        if normalised:
            inst.restart_schedule_json = json.dumps(schedule)
            inst.last_scheduled_restart = datetime.now()
        else:
            inst.restart_schedule_json = ""
            inst.last_scheduled_restart = None
        session.add(inst)
        session.commit()
    logger.info("Set restart schedule for instance %s: %s", instance_id,
                schedule if normalised else "none")


# --------------------------------------------------------------------------- #
# Mod versions (#246)
# --------------------------------------------------------------------------- #

def set_mod_auto_update(instance_id: int, enabled: bool) -> None:
    """Whether this server's scheduled restart updates its mods."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        inst.mod_auto_update = bool(enabled)
        session.add(inst)
        session.commit()
    logger.info("Mod updates on the scheduled restart for instance %s: %s",
                instance_id, "on" if enabled else "off")


def _rendered_template_config(instance_id: int) -> tuple[Instance, dict]:
    """The instance and its template's config.json as the server would get it."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        if not inst:
            raise InstanceError("Server not found")
        target = _run_target(session, inst)
        cfg = render_instance_config(
            target.content.config_json, inst, config.settings.public_address
        )
        session.expunge(inst)
    return inst, cfg


def _template_mod_folders(inst: Instance, cfg: dict) -> list[Path]:
    """The folders of the template's mods and what they depend on (#246).

    Mods left behind by an earlier template are not among them: they are not
    this server's business any more, and wiping them would cost a long download
    for nothing if that template comes back.
    """
    roots = mod_versions.addon_roots(_instance_dir(inst))
    wanted = mod_versions.with_installed_dependencies(mod_versions.config_mod_ids(cfg), roots)
    return [f for mid, fs in mod_versions.mod_dirs(roots).items() if mid in wanted for f in fs]


def mod_status(instance_id: int) -> dict:
    """The template's mods: the version on disk against the Workshop's latest."""
    inst, cfg = _rendered_template_config(instance_id)
    report = mod_versions.status(cfg, mod_versions.addon_roots(_instance_dir(inst)))
    folders = _template_mod_folders(inst, cfg)
    size, _files = _dir_usage(folders)
    everything = _target_paths(instance_id, DATA_MODS)
    all_size, _files = _dir_usage(everything)
    return {**report, "auto_update": inst.mod_auto_update,
            "scheduled": bool(schedule_times(inst)),
            # what each choice of Redownload and bake would delete
            "redownload": {"folders": len(folders), "size_bytes": size},
            "redownload_all": {"folders": _mod_folder_count(inst), "size_bytes": all_size}}


def _mod_folder_count(inst: Instance) -> int:
    dirs = mod_versions.mod_dirs(mod_versions.addon_roots(_instance_dir(inst)))
    return sum(len(fs) for fs in dirs.values())


REDOWNLOAD_TEMPLATE = "template"
REDOWNLOAD_ALL = "all"


def force_update_mods(instance_id: int) -> None:
    """Restart now with the template's mods at their newest release.

    A stopped server is started: only a running server downloads mods. Asked
    for by hand, so mods the mod check held back follow the Workshop again.
    """
    mod_check.clear_holds(instance_id)
    if container_status(instance_id) == "running":
        restart_instance(instance_id, update_mods=True)
    else:
        start_instance(instance_id, update_mods=True)


def redownload_mods(instance_id: int, scope: str = REDOWNLOAD_TEMPLATE) -> dict:
    """Stop, delete mods, start fresh so they download and bake again.

    `scope` "template": the template's mods and what they depend on. "all":
    every downloaded mod, the leftovers of earlier templates too, which
    Maintenance can only clear on a stopped server.
    """
    if scope not in (REDOWNLOAD_TEMPLATE, REDOWNLOAD_ALL):
        raise InstanceError(f"Unknown redownload scope '{scope}'")
    if not docker_service.ping():
        raise InstanceError("Docker daemon is not reachable")
    inst, cfg = _rendered_template_config(instance_id)
    idir = _instance_dir(inst)
    if scope == REDOWNLOAD_ALL:
        victims = _target_paths(instance_id, DATA_MODS)
        count = _mod_folder_count(inst)
    else:
        victims = _template_mod_folders(inst, cfg)
        count = len(victims)
    size, files = _dir_usage(victims)
    if container_status(instance_id) == "running":
        stop_instance(instance_id)
    _remove_in_container(instance_id, idir, victims)
    logger.info("Deleted %d mod folder(s) of instance %s (%s) for a fresh download",
                count, inst.name, "every mod" if scope == REDOWNLOAD_ALL else "its template's")
    mod_check.clear_holds(instance_id)  # asked for by hand: the newest of everything
    start_instance(instance_id, update_mods=True)
    return {"removed_mods": count, "size_bytes": size, "files": files, "scope": scope}


def _due_scheduled_restart(
    times: list[str], now: datetime, last: datetime | None, grace_seconds: int,
    days: list[int] | None = None,
) -> datetime | None:
    """Return the most recent restart occurrence that is due now, else None.

    An occurrence (today at HH:MM, local time) is due when it is at or before
    `now`, has not already been serviced (`last` is before it), and `now` is
    still within `grace_seconds` of it. Pure and side-effect free for testing.
    """
    due: datetime | None = None
    if days and now.weekday() not in days:
        return None  # every occurrence looked at is today's
    for hhmm in times:
        hh, mm = int(hhmm[:2]), int(hhmm[3:])
        occ = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if occ > now:
            continue
        if (now - occ).total_seconds() > grace_seconds:
            continue
        if last is not None and last >= occ:
            continue
        if due is None or occ > due:
            due = occ
    return due


def _next_scheduled_restart(
    times: list[str], now: datetime, days: list[int] | None = None
) -> datetime | None:
    """The next upcoming restart occurrence (today if still ahead, else the
    earliest time on the next day the schedule runs). None when there are no
    times. Pure for testing."""
    if not times:
        return None
    candidates = []
    for ahead in range(8):  # a week ahead covers any choice of weekdays
        day = now + timedelta(days=ahead)
        if days and day.weekday() not in days:
            continue
        for hhmm in times:
            hh, mm = int(hhmm[:2]), int(hhmm[3:])
            occ = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if occ > now:
                candidates.append(occ)
    return min(candidates) if candidates else None


def next_restart_label(inst: Instance, now: datetime | None = None) -> str | None:
    """Server-local 'YYYY-MM-DD HH:MM' of this instance's next restart, or None.

    Rendered server-side (not as a bare timestamp) so the UI shows it in the
    server's local time — the same frame the schedule is defined in.
    """
    opts = schedule_options(inst)
    nxt = _next_scheduled_restart(opts["times"], now or datetime.now(), opts["days"])
    return nxt.strftime("%Y-%m-%d %H:%M") if nxt else None


def exists(instance_id: int) -> bool:
    with Session(get_engine()) as session:
        return session.get(Instance, instance_id) is not None


def wants_running(instance_id: int) -> bool:
    """True while the server exists and is meant to be running."""
    with Session(get_engine()) as session:
        inst = session.get(Instance, instance_id)
        return bool(inst and inst.desired_state == "running")


def restart_instance(instance_id: int, update_mods: bool = False) -> None:
    """Stop then start an instance (used by the API and the scheduler)."""
    stop_instance(instance_id)
    start_instance(instance_id, update_mods)


def restart_instances_for_branch(branch: str) -> list[str]:
    """Restart every instance of a branch that should be running (#177).

    Called after the automatic updater downloaded new server files: the files on
    disk are shared, but a server that is already up keeps running the build it
    started with, so a restart is what actually puts it on the new version.
    Failures are logged per instance — one server that refuses to come back must
    not leave the rest on the old build. Returns the names restarted.
    """
    if not docker_service.ping():
        return []
    with Session(get_engine()) as session:
        instances = [i for i in _all_instances(session) if i.branch == branch]
    restarted = []
    for inst in instances:
        if inst.desired_state != "running":
            continue
        # Watched: a start that fails on the new build is tried once more with
        # the mods at their newest release (#270).
        before = mod_check.snapshot(inst.id)
        try:
            restart_instance(inst.id)
        except InstanceError as exc:
            logger.warning(
                "Restart of %s after the %s server-files update failed: %s",
                inst.name, branch, exc,
            )
            continue
        mod_check.watch_in_background(inst.id, mod_check.PLAN_NEWER, before)
        restarted.append(inst.name)
    return restarted


# Servers whose due restart is waiting for the last player to leave, so that is
# logged once and not every 15 seconds.
_waiting_for_empty: set[int] = set()


def _players_online(instance_id: int) -> int | None:
    """How many players the server's own log says are on; None when unknown."""
    try:
        container = docker_service.find_instance_container(instance_id)
        if container is None or status_of(container) != "running":
            return None
        parsed = parse_server_status(current_run_log(container))
    except DockerException:
        return None
    return parsed["players"] if parsed else None


def _backup_at_rest(inst: Instance) -> None:
    """Back up a stopped server's saved game: nothing is writing to it, so the
    copy is a consistent one. Never stops the restart it is part of."""
    from services import instance_backup  # it imports this module

    try:
        meta = instance_backup.create_backup(
            inst.id, label="Before the scheduled restart",
            source=instance_backup.SOURCE_SCHEDULED,
        )
        logger.info("Backed up %s before its scheduled restart (%s files)",
                    inst.name, meta.get("files"))
    except InstanceError as exc:
        logger.info("No backup of %s before its scheduled restart: %s", inst.name, exc)
    except Exception as exc:  # a failed backup must not leave the server down
        logger.warning("Backup of %s before its scheduled restart failed: %s", inst.name, exc)


def _scheduled_restart(inst: Instance, opts: dict) -> None:
    # With mod updates on, the start is watched: when it fails and an updated
    # mod is to blame, it is started again with that mod held back (#270).
    before = mod_check.snapshot(inst.id) if inst.mod_auto_update else None
    try:
        if opts["backup"]:
            stop_instance(inst.id)
            _backup_at_rest(inst)
            start_instance(inst.id, inst.mod_auto_update)
        else:
            # The one ordinary start that may move mods to a newer release (#246)
            restart_instance(inst.id, update_mods=inst.mod_auto_update)
    except InstanceError as exc:
        logger.warning("Scheduled restart of %s failed: %s", inst.name, exc)
        return
    if before is not None:
        mod_check.watch_in_background(inst.id, mod_check.PLAN_ROLLBACK, before)


def apply_scheduled_restarts() -> None:
    """Restart instances whose daily schedule has come due. Non-fatal.

    Called from the background monitor. Only instances that should be running
    (desired_state == 'running') are restarted; the occurrence is marked
    serviced before the restart so a slow stop/start isn't retried next tick.

    A stopped server's occurrence is marked serviced too, and skipped. Left
    unmarked it stayed due for the grace hour, so starting the server at 04:30
    got it restarted (and, with mod updates on, updated) 15 seconds later for
    the 04:00 it had missed.

    With a wait for an empty server set, a due restart is held back while
    players are on, for at most that many minutes; then it happens anyway.

    Servers due on the same pass restart side by side: one after another, ten
    servers at 04:00 kept the monitor (and so crash recovery) busy for minutes.
    """
    if not docker_service.ping():
        return
    now = datetime.now()
    with Session(get_engine()) as session:
        instances = _all_instances(session)
    jobs: list[tuple[Instance, dict]] = []
    for inst in instances:
        opts = schedule_options(inst)
        if not opts["times"]:
            continue
        due = _due_scheduled_restart(
            opts["times"], now, inst.last_scheduled_restart,
            SCHEDULE_CATCHUP_GRACE_SECONDS, opts["days"],
        )
        if due is None:
            _waiting_for_empty.discard(inst.id)
            continue
        running = inst.desired_state == "running"
        wait_seconds = opts["wait_empty_minutes"] * 60
        if running and wait_seconds and (now - due).total_seconds() < wait_seconds:
            players = _players_online(inst.id)
            if players:
                if inst.id not in _waiting_for_empty:
                    _waiting_for_empty.add(inst.id)
                    logger.info(
                        "Scheduled restart of instance %s (%02d:%02d) waits for %d "
                        "player(s) to leave, at most %d minutes",
                        inst.name, due.hour, due.minute, players, opts["wait_empty_minutes"],
                    )
                continue
        _waiting_for_empty.discard(inst.id)
        with Session(get_engine()) as session:
            fresh = session.get(Instance, inst.id)
            if not fresh:
                continue
            fresh.last_scheduled_restart = now
            session.add(fresh)
            session.commit()
        if not running:
            logger.info("Scheduled restart of instance %s (%02d:%02d) skipped: it is stopped",
                        inst.name, due.hour, due.minute)
            continue
        logger.info(
            "Scheduled restart of instance %s (%02d:%02d)%s%s", inst.name, due.hour, due.minute,
            ", updating its mods" if inst.mod_auto_update else "",
            ", backing up its saved game" if opts["backup"] else "",
        )
        jobs.append((inst, opts))
    if len(jobs) == 1:
        _scheduled_restart(*jobs[0])
    elif jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            list(pool.map(lambda job: _scheduled_restart(*job), jobs))


# --------------------------------------------------------------------------- #
# Crash monitor / reconciliation
# --------------------------------------------------------------------------- #

def shutdown_all_instances() -> None:
    """Gracefully stop and remove every managed server container (#113).

    Called when the manager itself shuts down (docker compose down/stop).
    The server containers are siblings outside the compose project, so any
    that were left attached to the compose network made `docker compose down`
    fail with 'network reforger-net: resource is still in use'. Containers
    are disposable by design — every piece of state lives in bind mounts —
    so removing them frees the network cleanly. Their desired_state stays
    'running' in the DB, so reconcile_and_recover brings the auto_start ones
    back on the next boot (and leaves auto_start=off ones down — #115).
    """
    if not docker_service.ping():
        return
    containers = docker_service.instance_containers()
    if not containers:
        return
    running = [c for c in containers.values() if getattr(c, "status", "") == "running"]
    logger.info(
        "Manager shutdown: stopping %d running server(s), removing %d container(s)",
        len(running), len(containers),
    )

    def _stop(container) -> None:
        forget_run(container.id)
        try:
            # Held under the compose stop_grace_period (2m), whatever the setting.
            container.stop(timeout=min(config.settings.instance_stop_timeout, 90))
        except DockerException as exc:
            logger.warning("Stop of %s failed: %s", container.name, exc)

    # Stop every running server AT ONCE, not one after another: serial stops
    # (up to 30s each) would blow through the compose stop_grace_period on a
    # multi-server host and get the manager SIGKILLed with servers still on the
    # network (#113). Concurrency is capped below docker-py's connection pool
    # (25) so the stop calls don't queue on a full pool; 16 covers any realistic
    # host in a single ~30s window, and even more servers just take one extra
    # window — still well inside the 2m grace period.
    if running:
        with ThreadPoolExecutor(max_workers=min(16, len(running))) as pool:
            list(pool.map(_stop, running))
    for container in containers.values():
        try:
            container.remove(force=True)
        except DockerException as exc:
            logger.warning("Removing %s failed: %s", container.name, exc)


# Instance ids this manager process has actually observed running. It is the
# difference between a crash and a reboot: an exited server we have seen up is a
# crash (honour auto_restart); one that has merely been down since the manager
# booted is not (only auto_start may start it). Resets on manager restart — which
# is exactly a reboot, so nothing is in it on the first pass after one (#115).
_seen_running: set[int] = set()


def forget_seen_running(instance_id: int) -> None:
    _seen_running.discard(instance_id)


def _monitor_containers() -> dict:
    """Every server container, in one listing, for the failed-start count."""
    try:
        return docker_service.instance_containers()
    except (DockerException, OSError):
        return {}


def _run_is_online(container) -> bool:
    try:
        return server_state(container, current_run_log(container)) == STATE_ONLINE
    except (DockerException, OSError):
        return False


def _gave_up_starting(inst: Instance, container, status: str) -> bool:
    """Count this server's failed starts; stop it for good after too many.

    True when it was stopped here, so the caller must not start it again.
    """
    if container is None:
        return False
    try:
        attrs = container.attrs or {}
    except AttributeError:
        return False
    started = str((attrs.get("State") or {}).get("StartedAt") or "")
    if not started or started.startswith("0001-01-01"):
        return False  # created, never started: no run to judge
    failed = start_guard.observe(
        inst.id, started, int(attrs.get("RestartCount") or 0), status == "running",
        lambda: _run_is_online(container),
    )
    if failed < start_guard.MAX_FAILED_STARTS:
        return False
    logger.warning(
        "Instance %s went down %d times in a row without coming online; leaving it "
        "stopped. Its console log says what stopped it.", inst.name, failed,
    )
    try:
        stop_instance(inst.id)  # also ends Docker's own restart loop
    except InstanceError as exc:
        logger.warning("Could not stop %s: %s", inst.name, exc)
    start_guard.give_up(inst.id, failed)
    return True


def _recover(instance_id: int) -> None:
    """Start a server the monitor found down, keeping its failed-start count:
    start_instance clears it, as it must for a start someone asked for."""
    kept = start_guard.snapshot(instance_id)
    try:
        start_instance(instance_id)
    finally:
        start_guard.restore(instance_id, kept)


def reconcile_and_recover() -> None:
    """Restart instances that should be running but whose container is down.

    Backs up Docker's own restart policy, keeping the two toggles' distinct
    meanings (#115):

      * auto_start ("start on host/Docker restart") — recover whenever the
        server is down, including the manager's first pass after a reboot.
        Mirrors Docker's 'unless-stopped'.
      * auto_restart ("restart on crash") — recover ONLY a server we have seen
        running under this manager that has since gone down, i.e. a genuine
        crash. Mirrors 'on-failure', which Docker does NOT re-run after a clean
        daemon restart.

    Without the seen-running gate an auto_restart / no-auto_start server was
    dragged back up after every reboot — the #115 bug. Called periodically and
    on startup. Non-fatal: logs and moves on.

    A server that keeps going down without ever coming online is not brought
    back for ever: after start_guard.MAX_FAILED_STARTS in a row it is stopped
    and left stopped (see start_guard).
    """
    if not docker_service.ping():
        return
    with Session(get_engine()) as session:
        instances = _all_instances(session)
    containers = _monitor_containers() if any(
        i.desired_state == "running" and i.template_id is not None for i in instances
    ) else {}
    for inst in instances:
        if inst.desired_state != "running" or inst.template_id is None:
            continue  # nothing to run without a template (#223)
        status = container_status(inst.id)
        if _gave_up_starting(inst, containers.get(inst.id), status):
            continue
        if status == "running":
            _seen_running.add(inst.id)  # remember it for crash detection
            continue
        if status not in ("exited", "absent", "created"):
            continue  # 'unknown' — a daemon hiccup; don't act on a blind read
        crashed = inst.auto_restart and inst.id in _seen_running
        if not (inst.auto_start or crashed):
            continue
        if not server_files_ready(inst.branch):
            continue  # can't run without server files; don't spam restart attempts
        logger.info("Recovering instance %s (was %s)", inst.name, status)
        try:
            _recover(inst.id)
            _seen_running.add(inst.id)
        except InstanceError as exc:
            logger.warning("Recovery of %s failed: %s", inst.name, exc)
