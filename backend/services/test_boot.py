"""Test boot: start a server's mods on a throwaway server, without touching it (#270).

"Would this server still start?" is the question after a game update, or before
a restart one would rather not gamble on. The test boot answers it with a
second, short-lived game server that:

- runs the same server files and the same mod folders as the real server, both
  mounted **read-only**, so it cannot change a file the real server uses;
- pins every mod to the version already on disk. A read-only mod folder cannot
  take a download, so a version that is not there yet is reported up front,
  never "tested";
- has a config of its own: hidden from the server browser, a random password,
  no RCON, on Docker's bridge network with no ports published, so it never
  clashes with a running server;
- runs at low CPU priority, one at a time across the stack, and is removed as
  soon as it is online or has failed.

Seen on a real host (dockerlab, 2026-12-12): such a server goes online in about
25 seconds with a small mod and about 2.3 GB of memory; it needs the backend
(with -noBackend the game does not start), and a fatal start ends the
container with exit code 0, so the verdict is read from console.log.

The container carries neither the instance role nor an instance id label, so
the crash monitor, the Supervisor and "stop all" never take it for the real
server. Its files live under data/testboot/<id>, outside instances/, so the
player history and log pruning never read its logs.
"""
import json
import logging
import secrets
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from docker.errors import DockerException, NotFound
from sqlmodel import Session

import config
from models import Instance, get_engine
from services import docker_service, mod_versions
from services import mod_failures as mod_failures_log
from services.workshop_service import normalize_asset_id

logger = logging.getLogger("manager.test_boot")

# Named test_boot for what it does; it holds no tests (pytest reads test_*.py).
__test__ = False

LABEL = "reforger-manager.testboot"
BASE_GAME = "58D0FB3206B6F859"
# The real server's default CPU weight is 1024; the test boot gets an eighth,
# so players on a running server keep the CPU when both want it.
CPU_SHARES = 128
# The test server's game port: far from the ranges the stacks hand out.
PORT_BASE = 47000
PORT_SPAN = 1000
TIMEOUT_SECONDS = 900
POLL_SECONDS = 3
FATAL_GRACE_SECONDS = 30
# A server whose log stops growing before it is online hangs: seen on a real
# host with a broken mod file, at full CPU and no new line for good.
STALL_SECONDS = 300
LAST_LINES = 8
RESULT_FILE = "result.json"

_lock = threading.Lock()
# The test boot running now, if any: {"instance_id", "name", "started_at", "phase"}.
_current: dict | None = None
_cancelled: set[int] = set()


class TestBootError(Exception):
    """A test boot that could not be started (shown to the user as is)."""


def _dir(instance_id: int) -> Path:
    return Path(config.settings.data_dir) / "testboot" / str(instance_id)


def _instance_dir(instance_id: int) -> Path:
    return Path(config.settings.data_dir) / "instances" / str(instance_id)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# What is tested
# --------------------------------------------------------------------------- #

def plan(cfg: dict, idir: Path) -> dict:
    """The mods a test boot runs, and the ones it cannot.

    Returns {"mods": [config entries pinned to the disk], "missing": [...]}.
    Every mod the template lists must be on disk at the version it would run
    (its lock, or what is there); every mod they depend on must be on disk. A
    dependency on disk that the template does not list is added, pinned, so the
    server takes it from the disk instead of asking the Workshop for the latest.
    """
    roots = mod_versions.addon_roots(idir)
    installed = mod_versions.installed_versions(roots)
    dirs = mod_versions.mod_dirs(roots)
    mods: list[dict] = []
    missing: list[dict] = []
    listed: list[str] = []
    for m in mod_versions.config_mods(cfg):
        mid = normalize_asset_id(str(m.get("modId") or ""))
        if not mid or mid in listed:
            continue
        listed.append(mid)
        have = installed.get(mid)
        want = m.get("version") or have
        if not have or want != have:
            missing.append({"modId": mid, "name": m.get("name") or mid,
                            "version": want, "on_disk": have})
            continue
        mods.append({**m, "modId": mid, "version": have})
    for mid in sorted(mod_versions.with_installed_dependencies(listed, roots) - set(listed)):
        if mid == BASE_GAME:
            continue
        if mid in installed:
            name = mod_versions.gproj_project(dirs[mid][0])[0] if mid in dirs else None
            mods.append({"modId": mid, "name": name or mid, "version": installed[mid]})
        else:
            missing.append({"modId": mid, "name": mid, "version": None, "on_disk": None,
                            "dependency": True})
    return {"mods": mods, "missing": missing}


def test_port() -> int:
    return secrets.randbelow(PORT_SPAN) + PORT_BASE


def boot_config(cfg: dict, mods: list[dict], name: str, port: int) -> dict:
    """The server's config.json made safe to run beside it."""
    out = json.loads(json.dumps(cfg))
    game = out.setdefault("game", {})
    secret = secrets.token_urlsafe(12)
    game["name"] = f"RSM test boot - {name}"[:100]
    game["password"] = secret
    game["passwordAdmin"] = secret
    game["visible"] = False
    game["admins"] = []
    game["mods"] = mods
    out.pop("rcon", None)
    out.pop("publicAddress", None)
    out.pop("a2s", None)
    # Never the real server's port: the test registers with Bohemia's backend
    # too, and must not do so as the real server's address. Nothing is
    # published, so this port is reachable from nowhere.
    out["bindPort"] = out["publicPort"] = port
    return out


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #

def result(instance_id: int) -> dict | None:
    try:
        data = json.loads((_dir(instance_id) / RESULT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_result(instance_id: int, data: dict) -> None:
    path = _dir(instance_id) / RESULT_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not keep the test boot result of server %s: %s", instance_id, exc)


def status(instance_id: int) -> dict:
    cur = _current
    return {
        "running": bool(cur and cur["instance_id"] == instance_id),
        "busy_with": (None if not cur or cur["instance_id"] == instance_id
                      else {"instance_id": cur["instance_id"], "name": cur["name"]}),
        "phase": cur["phase"] if cur and cur["instance_id"] == instance_id else None,
        "started_at": cur["started_at"] if cur and cur["instance_id"] == instance_id else None,
        "result": result(instance_id),
    }


# --------------------------------------------------------------------------- #
# Running one
# --------------------------------------------------------------------------- #

def _container_name(instance_id: int) -> str:
    return docker_service.container_name(f"testboot-{instance_id}")


def remove_leftovers() -> int:
    """Remove test boot containers a stopped manager left behind (at startup)."""
    removed = 0
    try:
        client = docker_service.get_client()
        for c in client.containers.list(all=True, filters={"label": LABEL}):
            if docker_service.is_mine(c):
                c.remove(force=True)
                removed += 1
    except DockerException as exc:
        logger.warning("Could not look for leftover test boots: %s", exc)
    return removed


def _remove_container(instance_id: int) -> None:
    try:
        docker_service.get_client().containers.get(_container_name(instance_id)).remove(force=True)
    except NotFound:
        pass
    except DockerException as exc:
        logger.warning("Could not remove the test boot of server %s: %s", instance_id, exc)


def forget(instance_id: int) -> None:
    """A deleted server's last test result goes with it (its root-owned profile
    is cleared before the next test anyway)."""
    (_dir(instance_id) / RESULT_FILE).unlink(missing_ok=True)


def _clear_profile(instance_id: int) -> None:
    """The last test's profile is root-owned: removed from inside a container."""
    from services import instance_service

    base = _dir(instance_id)
    victims = [p for p in (base / "profile", base / "configs") if p.exists()]
    if victims:
        instance_service._remove_in_container(instance_id, base, victims)
    for sub in ("profile", "configs"):
        (base / sub).mkdir(parents=True, exist_ok=True)


def start(instance_id: int) -> dict:
    """Begin a test boot of a server's mods; runs on a thread of its own."""
    global _current
    from services import instance_service

    if not docker_service.ping():
        raise TestBootError("Docker is not reachable")
    inst, cfg = instance_service._rendered_template_config(instance_id)
    if not instance_service.server_files_ready(inst.branch):
        raise TestBootError("The server files are not downloaded yet")
    with _lock:
        if _current is not None:
            raise TestBootError(
                f"A test boot of {_current['name']} is running; one runs at a time")
        _current = {"instance_id": instance_id, "name": inst.name,
                    "started_at": _now(), "phase": "preparing"}
    _cancelled.discard(instance_id)
    threading.Thread(target=_run, args=(inst, cfg), name=f"test-boot-{instance_id}",
                     daemon=True).start()
    return status(instance_id)


def cancel(instance_id: int) -> bool:
    if not _current or _current["instance_id"] != instance_id:
        return False
    _cancelled.add(instance_id)
    _remove_container(instance_id)
    return True


def _finish(instance_id: int, data: dict) -> None:
    global _current
    data["finished_at"] = _now()
    _save_result(instance_id, data)
    logger.info("Test boot of server %s: %s", instance_id, data.get("result"))
    with _lock:
        _current = None


def _phase(name: str) -> None:
    if _current is not None:
        _current["phase"] = name


def _run(inst: Instance, cfg: dict) -> None:
    from services import instance_service
    from services.steam_service import steam

    iid = inst.id
    idir = _instance_dir(iid)
    data = {"started_at": _current["started_at"] if _current else _now(),
            "result": "error", "mod_count": 0, "missing": [], "build": None}
    try:
        info = steam.installed_info(inst.branch) or {}
        data["build"] = info.get("build_id")
        planned = plan(cfg, idir)
        data["mod_count"] = len(planned["mods"])
        if planned["missing"]:
            data.update(result="not_ready", missing=planned["missing"])
            return _finish(iid, data)

        _clear_profile(iid)
        base = _dir(iid)
        port = test_port()
        rendered = boot_config(cfg, planned["mods"], inst.name, port)
        (base / "configs" / instance_service.CONFIG_FILENAME).write_text(
            json.dumps(rendered, indent=2), encoding="utf-8")
        with Session(get_engine()) as session:
            target = instance_service._run_target(session, session.get(Instance, iid))
            launch = instance_service._launch_of(target.content)
        env = instance_service._desired_environment(inst, launch)
        env.pop("SERVER_PUBLIC_ADDRESS", None)
        env["SERVER_BIND_PORT"] = env["SERVER_PUBLIC_PORT"] = str(port)
        sf = Path(config.settings.serverfiles_dir) / inst.branch
        mounts = [
            docker_service.mount_for(str(sf), "/reforger", read_only=True),
            docker_service.mount_for(str(base / "configs"), instance_service.CONFIGS_DIR),
            docker_service.mount_for(str(base / "profile"), instance_service.PROFILE_DIR),
            docker_service.mount_for(str(idir / "workshop"), instance_service.WORKSHOP_DIR,
                                     read_only=True),
        ]
        _remove_container(iid)
        _phase("starting")
        started = time.monotonic()
        docker_service.get_client().containers.run(
            config.settings.reforger_server_image,
            name=_container_name(iid),
            detach=True,
            environment=env,
            mounts=mounts,
            network_mode="bridge",
            cpu_shares=CPU_SHARES,
            labels=docker_service.managed_labels(**{LABEL: str(iid)}),
            log_config={"type": "json-file", "config": {"max-size": "10m", "max-file": "1"}},
            **instance_service._resource_kwargs(inst),
        )
        _phase("loading")
        verdict, log = _wait(iid, base / "profile", started)
        data["seconds"] = round(time.monotonic() - started)
        data["result"] = verdict
        if verdict in ("stalled", "stopped", "timeout") and log is not None:
            data["last_lines"] = last_lines(log.read_text(encoding="utf-8-sig", errors="replace"))
        if verdict == "failed" and log is not None:
            text = log.read_text(encoding="utf-8-sig", errors="replace")
            parsed = mod_failures_log.parse(text)
            data.update(instance_service.failure_report(text, parsed, rendered, idir))
    except TestBootError as exc:
        data["error"] = str(exc)
    except Exception as exc:  # the thread must always clear the slot
        logger.warning("Test boot of server %s failed to run: %s", iid, exc)
        data["error"] = "The test boot could not run. Check the manager log for details."
    finally:
        _remove_container(iid)
    if iid in _cancelled:
        data["result"] = "cancelled"
    _finish(iid, data)


def last_lines(text: str) -> list[str]:
    """The log's last lines, without the noise every start prints."""
    keep = [line.rstrip() for line in text.splitlines()
            if line.strip() and "RESOURCES" not in line and "(W)" not in line]
    return keep[-LAST_LINES:]


def _wait(instance_id: int, profile: Path, started: float) -> tuple[str, Path | None]:
    """passed, failed, stalled (the log stopped growing), stopped (the
    container ended without a verdict), cancelled or timeout."""
    fatal_since = None
    log = None
    size, grew = -1, time.monotonic()
    while time.monotonic() - started < TIMEOUT_SECONDS:
        time.sleep(POLL_SECONDS)
        if instance_id in _cancelled:
            return "cancelled", None
        logs = sorted(profile.glob("logs/logs_*/console.log"))
        log = logs[-1] if logs else None
        text = ""
        if log is not None:
            try:
                text = log.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                text = ""
        parsed = mod_failures_log.parse(text) if text else None
        if parsed and parsed["online"]:
            return "passed", log
        if len(text) != size:
            size, grew = len(text), time.monotonic()
        elif log is not None and time.monotonic() - grew > STALL_SECONDS:
            return "stalled", log
        try:
            c = docker_service.get_client().containers.get(_container_name(instance_id))
            running = c.status == "running"
        except NotFound:
            running = False
        if parsed and parsed["failed"]:
            fatal_since = fatal_since or time.monotonic()
            if not running or time.monotonic() - fatal_since > FATAL_GRACE_SECONDS:
                return "failed", log
        elif not running and time.monotonic() - started > 10:
            return "stopped", log
    return "timeout", log

