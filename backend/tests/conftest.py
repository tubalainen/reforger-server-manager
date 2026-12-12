import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Must be set before config/main are imported by test modules
os.environ["ADMIN_USERNAME"] = "testadmin"
os.environ["ADMIN_PASSWORD"] = "testpass-123"
os.environ["SESSION_SECRET"] = "unit-test-secret"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="rsm-test-")
os.environ["SERVERFILES_DIR"] = tempfile.mkdtemp(prefix="rsm-test-sf-")
os.environ["STATIC_DIR"] = ""

import config  # noqa: E402

config.settings = config.Settings.from_env()


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient

    import auth
    import main
    from services import docker_service

    # Keep tests off the real Docker daemon
    monkeypatch.setattr(docker_service, "ping", lambda: False)
    monkeypatch.setattr(docker_service, "remove_exited", lambda role: None)
    monkeypatch.setattr(docker_service, "find_containers", lambda *a, **k: [])

    auth._attempts.clear()
    import hoster_key
    hoster_key.reset()
    with TestClient(main.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _not_in_a_container(monkeypatch):
    """Tests run outside a container: every folder is mounted by its own path.

    The manager learns how its folders are mounted by inspecting its own
    container, once, and remembers it. Pinning the answer keeps one test's fake
    Docker client from deciding it for the rest.
    """
    from services import docker_service

    monkeypatch.setattr(docker_service, "_self_mounts", [])
    monkeypatch.setattr(docker_service, "_volume_dirs", {})


@pytest.fixture(autouse=True)
def _clean_db():
    """Each test starts with empty tables (the SQLite file is shared)."""
    from sqlmodel import Session, delete

    import models
    from services import edit_locks

    # Locks live in a module-level dict with a 90s TTL, and template ids start
    # over at 1 once the tables are emptied — so a lock left behind by one test
    # silently 423s another test's edit or delete. Start every test unlocked.
    edit_locks.clear_all()
    models.init_db()
    with Session(models.get_engine()) as session:
        session.exec(delete(models.TemplateChange))
        session.exec(delete(models.TemplateVersion))
        session.exec(delete(models.Template))
        session.exec(delete(models.Instance))
        session.exec(delete(models.ModRegistryEntry))
        session.exec(delete(models.ModTemplateChange))
        session.exec(delete(models.ModTemplateVersion))
        session.exec(delete(models.ModTemplate))
        session.exec(delete(models.AppSetting))
        session.exec(delete(models.TemplateCategory))
        session.exec(delete(models.PlayerEvent))
        session.exec(delete(models.PlayerSession))
        session.exec(delete(models.PlayerLogCursor))
        session.commit()
    yield


@pytest.fixture()
def logged_in(client):
    client.post(
        "/api/auth/login", json={"username": "testadmin", "password": "testpass-123"}
    )
    return client


@pytest.fixture(autouse=True)
def _no_mod_check_watch(monkeypatch):
    """The mod check (#270) follows a start on a thread of its own for up to an
    hour. Tests that restart servers must not leave one running into the next
    test; the mod check's own tests call `watch` directly. Its bookkeeping file
    lives in the shared data dir, where server ids start over at 1, so it is
    cleared too."""
    from services import mod_check

    monkeypatch.setattr(mod_check, "watch_in_background", lambda *a, **k: None)
    mod_check._watches.clear()
    mod_check._asked.clear()
    for f in (Path(config.settings.data_dir) / "instances").glob(f"*/{mod_check.FILENAME}"):
        f.unlink(missing_ok=True)
