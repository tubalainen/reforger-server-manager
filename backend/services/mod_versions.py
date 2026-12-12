"""Which version of each mod a server runs, and when that changes (#246).

A mod that follows the latest Workshop release used to reach config.json with no
"version" at all, so whatever the server did on start decided what players got.
A crash restart in the middle of an evening could change mods under them.

Now every start names an exact version for each of the template's mods:

- **freeze** (every ordinary start: manual, crash recovery, the server-files
  auto-restart, a scheduled restart with mod updates off): the version already
  on disk, so nothing changes;
- **update** (a scheduled restart with mod updates on, Force update, Redownload
  and bake): the Workshop's current release, so the server fetches it.

A version locked in the template always wins, and a mod not on disk yet has
nothing to freeze, so it downloads the latest as before. Because config.json
always carries exact versions, a restart Docker does by itself (its restart
policy reuses the last config.json) cannot pull a new version either.

The version on disk is read from the server's own bookkeeping: each mod folder
(`addons/<Name>_<ID>`) holds a ServerData.json whose `revision.version` is the
release it downloaded (confirmed on a real host, #246).
"""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from services.workshop_service import WorkshopError, normalize_asset_id, workshop

logger = logging.getLogger("manager.mod_versions")

MODE_FREEZE = "freeze"
MODE_UPDATE = "update"

# A folder named after a Workshop id, bare or behind the mod's name (as in #235).
_MOD_DIR_RE = re.compile(r"(?:^|_)([0-9A-F]{16})$", re.IGNORECASE)
# addon.gproj: `Dependencies { "58D0FB3206B6F859" ... }`
_GPROJ_DEPS_RE = re.compile(r"Dependencies\s*\{([^}]*)\}", re.IGNORECASE)
_HEX_ID_RE = re.compile(r"[0-9A-F]{16}", re.IGNORECASE)
# Fallbacks when ServerData.json does not parse as JSON: its "revision" block
# read as text, then the version the server put in its manifest file names
# ("data.pak_1.0.12_manifest.json", seen on a real host).
_TEXT_VERSION_RE = re.compile(r'"revision"\s*:\s*\{[^{}]*?"version"\s*:\s*"([^"]+)"', re.S)
_MANIFEST_VERSION_RE = re.compile(r"^data\.pak_(.+)_manifest\.json$")
# Mod folders already reported as unreadable, so each is logged once.
_reported_unreadable: set[str] = set()

# Workshop pages fetched at once when looking up the latest releases.
_LOOKUP_WORKERS = 8


def addon_roots(instance_dir: Path) -> list[Path]:
    """Where a server keeps its downloaded mods: the Workshop folder's addons dir
    (seen on a real host), the Workshop folder itself and the profile's addons
    dir (where other builds have put them)."""
    return [instance_dir / "workshop" / "addons", instance_dir / "workshop",
            instance_dir / "profile" / "addons"]


def mod_dirs(roots: list[Path]) -> dict[str, list[Path]]:
    """Workshop id -> the folder(s) holding that mod under the given roots."""
    found: dict[str, list[Path]] = {}
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            m = _MOD_DIR_RE.search(entry.name)
            if m and entry.is_dir():
                found.setdefault(m.group(1).upper(), []).append(entry)
    return found


def _server_data_version(folder: Path) -> str | None:
    """The version a mod folder holds, or None if nothing in it says.

    utf-8-sig: a file written with a byte-order mark is still JSON to the
    server, but json.loads refuses it, which left every version unread.
    """
    try:
        text = (folder / "ServerData.json").read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        text = ""
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = None
    revision = data.get("revision") if isinstance(data, dict) else None
    version = revision.get("version") if isinstance(revision, dict) else None
    if isinstance(version, str) and version:
        return version
    m = _TEXT_VERSION_RE.search(text)
    if m:
        return m.group(1)
    try:
        names = [p.name for p in folder.iterdir()]
    except OSError:
        return None
    for name in names:
        m = _MANIFEST_VERSION_RE.match(name)
        if m:
            return m.group(1)
    return None


def installed_versions(roots: list[Path]) -> dict[str, str]:
    """Workshop id -> the version on disk, for every mod folder that records one."""
    out: dict[str, str] = {}
    for mid, folders in mod_dirs(roots).items():
        for folder in folders:
            version = _server_data_version(folder)
            if version:
                out[mid] = version
                break
        else:
            if str(folders[0]) not in _reported_unreadable:
                _reported_unreadable.add(str(folders[0]))
                logger.warning("No version readable in mod folder %s", folders[0])
    return out


def _gproj_file(folder: Path) -> Path | None:
    """A mod folder's project file: addon.gproj, or the one .gproj named after
    the project (`TaskForceMattockWeapons_<id>/TFMattockWeapons.gproj`, seen in
    a real host's log, #270)."""
    plain = folder / "addon.gproj"
    if plain.is_file():
        return plain
    try:
        return next((p for p in sorted(folder.glob("*.gproj")) if p.is_file()), None)
    except OSError:
        return None


# `GameProject { ID "SampleMod_ModdedCar" GUID "5614E4829EAE4BB1" ...`: the
# project's name, which is what the engine calls a mod in its log, and which can
# differ from the folder's (#270: folder EscapistsRHS_Customize_faction_<id>,
# project EscapistsWCSFORTEXCustomize).
_GPROJ_NAME_RE = re.compile(r'^\s*ID\s+"([^"]+)"', re.MULTILINE)


def _gproj_text(folder: Path) -> str:
    path = _gproj_file(folder)
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def gproj_dependencies(folder: Path) -> list[str]:
    """The mod ids a mod folder's project file lists as its dependencies."""
    block = _GPROJ_DEPS_RE.search(_gproj_text(folder))
    return [i.upper() for i in _HEX_ID_RE.findall(block.group(1))] if block else []


def gproj_project(folder: Path) -> tuple[str | None, list[str]]:
    """A mod folder's project name (its gproj `ID`) and its dependency ids."""
    text = _gproj_text(folder)
    name = _GPROJ_NAME_RE.search(text)
    block = _GPROJ_DEPS_RE.search(text)
    deps = [i.upper() for i in _HEX_ID_RE.findall(block.group(1))] if block else []
    return (name.group(1) if name else None), deps


def with_installed_dependencies(ids: list[str], roots: list[Path]) -> set[str]:
    """The given mods plus everything they depend on, as far as the disk tells.

    Read from each downloaded mod's addon.gproj, so it needs no network and
    covers exactly what the server downloaded for them.
    """
    dirs = mod_dirs(roots)
    seen: set[str] = set()
    queue = [i.upper() for i in ids]
    while queue:
        mid = queue.pop()
        if mid in seen:
            continue
        seen.add(mid)
        for folder in dirs.get(mid, []):
            queue.extend(d for d in gproj_dependencies(folder) if d not in seen)
    return seen


def latest_versions(ids: list[str]) -> dict[str, str | None]:
    """Workshop id -> its current release, or None where the Workshop did not say.

    Pages are cached by the Workshop service for ten minutes, so a status view
    followed by an update does not fetch everything twice.
    """
    def one(mid: str) -> tuple[str, str | None]:
        try:
            asset = workshop.get_asset(mid)
        except WorkshopError:
            return mid, None
        version = asset.get("version") or next(iter(asset.get("versions") or []), None)
        return mid, version or None

    if not ids:
        return {}
    with ThreadPoolExecutor(max_workers=min(_LOOKUP_WORKERS, len(ids))) as pool:
        return dict(pool.map(one, ids))


def config_mods(cfg: dict) -> list[dict]:
    """The mod entries of a rendered config.json (game.mods), dicts only."""
    mods = (cfg.get("game") or {}).get("mods") if isinstance(cfg, dict) else None
    return [m for m in mods or [] if isinstance(m, dict)]


def config_mod_ids(cfg: dict, unlocked: bool = False) -> list[str]:
    """The Workshop ids in a rendered config, in order; with `unlocked`, only
    the ones the template does not lock to a version."""
    out: list[str] = []
    for m in config_mods(cfg):
        if unlocked and m.get("version"):
            continue
        mid = normalize_asset_id(str(m.get("modId") or ""))
        if mid and mid not in out:
            out.append(mid)
    return out


def pin_versions(cfg: dict, mode: str, installed: dict[str, str],
                 latest: dict[str, str | None] | None = None,
                 held: dict[str, dict] | None = None,
                 needed: set[str] | None = None) -> dict:
    """Write an exact version into every unlocked mod of a rendered config.

    Edits `cfg` in place and returns what happened, per mod id:
    {"locked": [...], "frozen": [...], "updated": [(id, old, new)], "latest": [...],
     "unpinned": [...]} where "latest" are mods not on disk yet that the update
    pinned to the Workshop release, and "unpinned" are mods left without a
    version (not on disk and no Workshop answer): those download the latest.

    `held` (#270): mods held back at a version that worked, because the release
    after it stopped the server ({id: {"version": worked, "bad": stopped it,
    "name": ...}}). An update keeps such a mod at the version that worked while
    the Workshop still offers the release that stopped it; a newer release is
    tried. A held mod the template does not list (a dependency the server found
    by itself) is added, so the server cannot pick the bad release on its own,
    but only while a listed mod still needs it: `needed`, the listed mods and
    what they depend on as the disk tells. A mod taken out of the template is
    not brought back by its hold. Only with `held` does the report carry a
    "held" list.
    """
    latest = latest or {}
    held = held or {}
    report = {"locked": [], "frozen": [], "updated": [], "latest": [], "unpinned": []}
    if held:
        report["held"] = []
    listed: set[str] = set()
    for m in config_mods(cfg):
        mid = normalize_asset_id(str(m.get("modId") or ""))
        if not mid:
            continue
        listed.add(mid)
        if m.get("version"):
            report["locked"].append(mid)
            continue
        have = installed.get(mid)
        want = latest.get(mid) if mode == MODE_UPDATE else None
        hold = held.get(mid)
        if hold and hold.get("version") and mode == MODE_UPDATE and want in (None, hold.get("bad")):
            m["version"] = hold["version"]
            report["held"].append(mid)
            continue
        if want:
            m["version"] = want
            if have and have != want:
                report["updated"].append((mid, have, want))
            elif have:
                report["frozen"].append(mid)
            else:
                report["latest"].append(mid)
        elif have:
            # Freezing, or an update the Workshop gave no answer for: keep what
            # is on disk rather than let the server pick something on its own.
            m["version"] = have
            report["frozen"].append(mid)
        else:
            report["unpinned"].append(mid)
    for mid, hold in held.items():
        if mid in listed or not hold.get("version") or mid not in (needed or set()):
            continue
        if mode == MODE_UPDATE and latest.get(mid) and latest[mid] != hold.get("bad"):
            continue  # a newer release than the one that failed: let it be tried
        game = cfg.setdefault("game", {})
        if not isinstance(game.get("mods"), list):
            game["mods"] = []
        game["mods"].append({"modId": mid, "name": hold.get("name") or mid,
                             "version": hold["version"]})
        report["held"].append(mid)
    return report


def summarise(report: dict) -> str:
    """One log line's worth of a pin_versions report."""
    parts = []
    if report["updated"]:
        changes = ", ".join(f"{mid} {old} -> {new}" for mid, old, new in report["updated"][:5])
        more = len(report["updated"]) - 5
        parts.append(f"{len(report['updated'])} updated ({changes}{f', +{more} more' if more > 0 else ''})")
    for key, label in (("held", "held back"), ("frozen", "kept"), ("locked", "locked"),
                       ("latest", "new"), ("unpinned", "left to the server")):
        if report.get(key):
            parts.append(f"{len(report[key])} {label}")
    return ", ".join(parts) or "no mods"


def status(cfg: dict, roots: list[Path], names: dict[str, str] | None = None) -> dict:
    """The template's mods with the version on disk and the Workshop's latest.

    `state` per mod: missing (not downloaded yet), unreadable (downloaded, but
    no version could be read from its folder), locked (the template fixes a
    version), current, behind, unknown (the Workshop gave no answer). A locked
    mod that is not on disk is "missing": the lock is still in `locked`.
    """
    installed = installed_versions(roots)
    on_disk = set(mod_dirs(roots))
    entries = []
    for m in config_mods(cfg):
        mid = normalize_asset_id(str(m.get("modId") or ""))
        if mid and all(e["modId"] != mid for e in entries):
            entries.append({"modId": mid, "name": m.get("name") or (names or {}).get(mid),
                            "locked": m.get("version") or None})
    latest = latest_versions([e["modId"] for e in entries])
    behind = 0
    for e in entries:
        e["installed"] = installed.get(e["modId"])
        e["latest"] = latest.get(e["modId"])
        if not e["installed"]:
            e["state"] = "unreadable" if e["modId"] in on_disk else "missing"
        elif e["locked"]:
            e["state"] = "locked"
        elif not e["latest"]:
            e["state"] = "unknown"
        elif e["installed"] != e["latest"]:
            e["state"] = "behind"
            behind += 1
        else:
            e["state"] = "current"
    return {"mods": entries, "updates_available": behind,
            # Nothing for an update to move: every mod is locked in the template.
            "all_locked": bool(entries) and all(e["locked"] for e in entries)}
