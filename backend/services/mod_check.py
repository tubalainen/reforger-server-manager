"""Watch a start that may have changed mods, and recover when a mod breaks it (#270).

Two restarts change what a server runs without anyone at the keyboard:

- **the daily restart with mod updates on** (#246) takes the Workshop's newest
  release of each mod. When that start fails and an updated mod is to blame,
  the server is started again with that mod *held back* at the version it ran
  before (plan ROLLBACK). A held mod stays at that version while the Workshop
  still offers the release that broke it; a newer release is tried again.
- **the restart after a game update** (auto_update, #177) puts the server on a
  new Reforger build, which old mod releases often do not survive. When that
  start fails, it is tried once more with every mod at its newest release, since
  authors usually ship a fix for a new build (plan NEWER).

Either way the outcome is written down (events), and the red box on the server
page (mod_failures) names the mods when nothing helped. A mod that logs errors
on a server that still comes online is never acted on: only a start that fails.

Rolling back works because a version pinned in config.json is downloaded again
by the server, an older one too (seen on a real host, 2026-12-12).

The bookkeeping is one JSON file per server (`instances/<id>/mod_check.json`),
outside the profile so log pruning and the player history never read it.
"""
import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import config
from services import mod_failures as mod_failures_log
from services import mod_versions

logger = logging.getLogger("manager.mod_check")

FILENAME = "mod_check.json"
EVENT_LIMIT = 20

PLAN_ROLLBACK = "rollback"   # after the daily restart with mod updates
PLAN_NEWER = "newer"         # after the restart onto a new game build
PLAN_FINAL = "final"         # the start a recovery made: only report it

# How often a watched start is looked at, how long it may take (a first start
# downloads every mod, which can take a long time), and how long a server that
# logged a fatal error but still runs is given before the start counts as failed.
POLL_SECONDS = 5
WATCH_SECONDS = 3600
FATAL_GRACE_SECONDS = 90
# A start that never wrote a log (the container did not come up) is given up on.
NO_LOG_SECONDS = 600

_lock = threading.Lock()
# instance id -> the updates its last start was asked to make: {id: (old, new)}.
# A start can fail before it downloads them, and then the disk does not show them.
_asked: dict[int, dict[str, tuple[str, str]]] = {}
# instance id -> the token of the watch that may act on it; a newer watch wins.
_watches: dict[int, object] = {}


# --------------------------------------------------------------------------- #
# Bookkeeping
# --------------------------------------------------------------------------- #

def _instance_dir(instance_id: int) -> Path:
    return Path(config.settings.data_dir) / "instances" / str(instance_id)


def _path(instance_id: int) -> Path:
    return _instance_dir(instance_id) / FILENAME


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load(instance_id: int) -> dict:
    try:
        data = json.loads(_path(instance_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    holds = data.get("holds")
    events = data.get("events")
    return {"holds": holds if isinstance(holds, dict) else {},
            "events": events if isinstance(events, list) else []}


def _save(instance_id: int, data: dict) -> None:
    path = _path(instance_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("Could not write the mod check of server %s: %s", instance_id, exc)


def holds(instance_id: int) -> dict[str, dict]:
    """The mods held back on this server: {id: {version, bad, name, at}}."""
    return load(instance_id)["holds"]


def set_holds(instance_id: int, new: dict[str, dict]) -> None:
    with _lock:
        data = load(instance_id)
        data["holds"].update(new)
        _save(instance_id, data)


def clear_holds(instance_id: int, mod_ids: list[str] | None = None) -> list[str]:
    """Let held mods follow the Workshop again; all of them without `mod_ids`.
    Returns the ids released."""
    with _lock:
        data = load(instance_id)
        gone = [m for m in data["holds"] if mod_ids is None or m in mod_ids]
        if not gone:
            return []
        for m in gone:
            del data["holds"][m]
        _save(instance_id, data)
    return gone


def add_event(instance_id: int, kind: str, text: str, **extra) -> None:
    """Note what the check did, newest last; the server page shows them."""
    logger.info("Mod check, server %s: %s", instance_id, text)
    with _lock:
        data = load(instance_id)
        data["events"].append({"at": _now(), "kind": kind, "text": text, **extra})
        data["events"] = data["events"][-EVENT_LIMIT:]
        _save(instance_id, data)


def state(instance_id: int) -> dict:
    data = load(instance_id)
    return {"holds": [{"modId": k, **v} for k, v in data["holds"].items()],
            "events": list(reversed(data["events"])),
            "watching": instance_id in _watches}


# --------------------------------------------------------------------------- #
# What a start did
# --------------------------------------------------------------------------- #

def _log_dirs(instance_id: int) -> set[str]:
    logs = _instance_dir(instance_id) / "profile" / "logs"
    try:
        return {p.name for p in logs.glob("logs_*") if p.is_dir()}
    except OSError:
        return set()


def snapshot(instance_id: int) -> dict:
    """What is there before a start: its log sessions and every mod version on
    disk (dependencies the template does not list included)."""
    roots = mod_versions.addon_roots(_instance_dir(instance_id))
    return {"logs": sorted(_log_dirs(instance_id)),
            "versions": mod_versions.installed_versions(roots)}


def new_run_log(instance_id: int, before: dict) -> Path | None:
    """The console.log of the first session started after `before` was taken."""
    fresh = sorted(_log_dirs(instance_id) - set(before.get("logs") or []))
    for name in fresh:
        log = _instance_dir(instance_id) / "profile" / "logs" / name / "console.log"
        if log.is_file():
            return log
    return None


def outcome(text: str) -> str | None:
    """online, failed, or None while the start is still going."""
    parsed = mod_failures_log.parse(text)
    if parsed["online"]:
        return "online"
    if parsed["failed"]:
        return "failed"
    return None


def forget(instance_id: int) -> None:
    """A deleted server: its holds, events and test result go with it, so a new
    server that gets the same id starts clean."""
    _asked.pop(instance_id, None)
    _watches.pop(instance_id, None)
    _path(instance_id).unlink(missing_ok=True)
    from services import test_boot
    test_boot.forget(instance_id)


def _newer_available(instance_id: int) -> bool:
    """Whether some mod the server runs unlocked is behind the Workshop: if
    not, starting again "with the newest" would only fail again."""
    from services import instance_service

    try:
        _inst, rendered = instance_service._rendered_template_config(instance_id)
    except Exception:  # no template: nothing to update
        return False
    ids = mod_versions.config_mod_ids(rendered, unlocked=True)
    if not ids:
        return False
    installed = mod_versions.installed_versions(
        mod_versions.addon_roots(_instance_dir(instance_id)))
    latest = mod_versions.latest_versions(ids)
    # No Workshop answer counts as "maybe": the restart is what finds out.
    return any(latest.get(m) is None or latest.get(m) != installed.get(m) for m in ids)


def note_pins(instance_id: int, report: dict) -> None:
    """Remember the updates a start's config.json asked for (from pin_versions)."""
    _asked[instance_id] = {mid: (old, new) for mid, old, new in report.get("updated") or []}


def asked_updates(instance_id: int) -> dict[str, tuple[str, str]]:
    return dict(_asked.get(instance_id) or {})


def changed_mods(before: dict, after: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Mods whose version on disk moved: {id: (old, new)}. Only mods that were
    on disk before count: one with no old version has nothing to go back to."""
    old = before.get("versions") or {}
    return {mid: (old[mid], new) for mid, new in after.items()
            if old.get(mid) and new and old[mid] != new}


def holds_for(changed: dict[str, tuple[str, str]], blamed: set[str],
              names: dict[str, str]) -> dict[str, dict]:
    """The mods to hold back after a failed start with updated mods.

    The updated mods the failure names; when it names none of them (the log
    did not say, or it named one that was not updated), every updated mod,
    since one of them broke a start that worked before.
    """
    picked = [m for m in changed if m in blamed] or list(changed)
    return {m: {"version": changed[m][0], "bad": changed[m][1],
                "name": names.get(m) or m, "at": _now()} for m in picked}


# --------------------------------------------------------------------------- #
# The watch
# --------------------------------------------------------------------------- #

def _wait(instance_id: int, before: dict, token: object) -> tuple[str, Path | None]:
    """Follow the start begun after `before` until it is online or failed.

    Returns (result, log): result is online, failed, gone (someone stopped the
    server, or another watch took over), or unknown (no verdict in time).

    A failed start is known as soon as its log has the fatal error and the
    server is down or already starting again (Docker's restart policy brings it
    back within seconds, each time with a fresh log). The crash monitor gives up
    after three such starts and leaves the server stopped: that is a failure to
    act on, not someone stopping it (seen on a real host, 2026-12-12).
    """
    from services import instance_service, start_guard  # they import this module

    started = time.monotonic()
    fatal_since = None
    log = None
    while time.monotonic() - started < WATCH_SECONDS:
        time.sleep(POLL_SECONDS)
        if _watches.get(instance_id) is not token:
            return "gone", log
        log = log or new_run_log(instance_id, before)
        result = None
        if log is not None:
            try:
                result = outcome(log.read_text(encoding="utf-8-sig", errors="replace"))
            except OSError:
                result = None
        if result == "online":
            return "online", log
        gave_up = start_guard.given_up(instance_id) is not None
        if not gave_up and not instance_service.wants_running(instance_id):
            return "gone", log
        if result == "failed":
            fatal_since = fatal_since or time.monotonic()
            running = instance_service.container_status(instance_id) == "running"
            restarted = len(_log_dirs(instance_id) - set(before.get("logs") or [])) > 1
            if (gave_up or not running or restarted
                    or time.monotonic() - fatal_since > FATAL_GRACE_SECONDS):
                return "failed", log
        elif log is None and time.monotonic() - started > NO_LOG_SECONDS:
            return "unknown", None
    return "unknown", log


def _blamed(instance_id: int) -> tuple[set[str], dict[str, str]]:
    """The mods the failed start's log blames, and the names it knows."""
    from services import instance_service

    try:
        found = instance_service.mod_failures(instance_id)
    except Exception as exc:  # never let the analysis stop the recovery
        logger.warning("Mod check could not read the failure of server %s: %s", instance_id, exc)
        return set(), {}
    blamed: set[str] = set()
    names: dict[str, str] = {}
    for m in found.get("mods") or []:
        if m.get("modId"):
            blamed.add(m["modId"])
            names[m["modId"]] = m.get("name") or m["modId"]
        for need in m.get("needs") or []:
            if need.get("modId"):
                blamed.add(need["modId"])
    return blamed, names


def _names(instance_id: int, ids) -> dict[str, str]:
    dirs = mod_versions.mod_dirs(mod_versions.addon_roots(_instance_dir(instance_id)))
    out = {}
    for mid in ids:
        if mid in dirs:
            out[mid] = mod_versions.gproj_project(dirs[mid][0])[0] or mid
    return out


def _label(entries: dict[str, dict]) -> str:
    return ", ".join(f"{h['name']} {h['bad']} → {h['version']}" for h in entries.values())


def _release_stale_holds(instance_id: int) -> None:
    """After a start that came online: a held mod that now runs a release that is
    neither the one held nor the one that failed (a newer one was tried and
    works) is held no longer."""
    current = mod_versions.installed_versions(mod_versions.addon_roots(_instance_dir(instance_id)))
    stale = [m for m, h in holds(instance_id).items()
             if current.get(m) and current[m] not in (h.get("version"), h.get("bad"))]
    if stale:
        clear_holds(instance_id, stale)


def watch(instance_id: int, plan: str, before: dict, token: object | None = None) -> str:
    """Follow one start and recover as `plan` says. Returns the last result."""
    from services import instance_service

    token = token or object()
    _watches[instance_id] = token
    try:
        result, _log = _wait(instance_id, before, token)
        if result == "online":
            _release_stale_holds(instance_id)
            if plan == PLAN_FINAL:
                add_event(instance_id, "recovered", "The server came online after the mod check's restart.")
            return result
        if result != "failed":
            return result

        if plan == PLAN_ROLLBACK:
            after = mod_versions.installed_versions(
                mod_versions.addon_roots(_instance_dir(instance_id)))
            # What moved on disk, and what the start was asked to update but may
            # have failed before it downloaded (seen on a real host).
            changed = {**asked_updates(instance_id), **changed_mods(before, after)}
            if not changed:
                add_event(instance_id, "failed",
                          "The scheduled restart with mod updates failed, but no mod "
                          "changed version, so there is nothing to roll back.")
                return result
            blamed, names = _blamed(instance_id)
            names = {**_names(instance_id, changed), **names}
            picked = holds_for(changed, blamed, names)
            set_holds(instance_id, picked)
            all_now = set(picked) == set(changed)
            add_event(instance_id, "held",
                      f"The scheduled restart with mod updates failed. Held back: "
                      f"{_label(picked)}. Starting again with the version that worked.",
                      mods=sorted(picked))
            again = snapshot(instance_id)
            instance_service.restart_instance(instance_id, update_mods=True)
            final = watch(instance_id, PLAN_FINAL, again, token)
            if final == "failed" and not all_now:
                # The mod the log named was not the whole story: hold every
                # mod that moved, as it was before the update.
                rest = holds_for(changed, set(), names)
                set_holds(instance_id, rest)
                add_event(instance_id, "held",
                          f"Still failing. Holding back every updated mod: {_label(rest)}.",
                          mods=sorted(rest))
                again = snapshot(instance_id)
                instance_service.restart_instance(instance_id, update_mods=True)
                final = watch(instance_id, PLAN_FINAL, again, token)
            if final == "failed":
                # The updates were not the cause: do not keep innocent mods old
                # under a reason that is not true (seen on a real host).
                clear_holds(instance_id, sorted(changed))
                add_event(instance_id, "failed",
                          "Holding the updated mods back did not help, so the updates "
                          "were not the cause and the holds were let go. See the red "
                          "box for the mods the log names.")
            return final

        if plan == PLAN_NEWER:
            if not _newer_available(instance_id):
                add_event(instance_id, "failed",
                          "The restart onto the new game build failed, and every mod is "
                          "locked or already at its newest release, so there is nothing "
                          "newer to try. See the red box for the mods to remove or wait for.")
                return result
            add_event(instance_id, "newer",
                      "The restart onto the new game build failed. Trying again with "
                      "every mod at its newest Workshop release.")
            again = snapshot(instance_id)
            instance_service.restart_instance(instance_id, update_mods=True)
            final = watch(instance_id, PLAN_FINAL, again, token)
            if final == "failed":
                add_event(instance_id, "failed",
                          "The newest mod releases do not start on the new game build "
                          "either. See the red box for the mods to remove or wait for.")
            return final

        return result  # PLAN_FINAL: the caller reports
    except Exception as exc:  # a watch must never take anything down
        logger.warning("Mod check of server %s stopped: %s", instance_id, exc)
        return "error"
    finally:
        if _watches.get(instance_id) is token and plan != PLAN_FINAL:
            _watches.pop(instance_id, None)


def watch_in_background(instance_id: int, plan: str, before: dict) -> None:
    """Start `watch` on its own thread; it ends by itself."""
    token = object()
    _watches[instance_id] = token
    threading.Thread(target=watch, args=(instance_id, plan, before, token),
                     name=f"mod-check-{instance_id}", daemon=True).start()
