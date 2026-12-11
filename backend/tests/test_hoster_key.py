"""The optional hoster key: HOSTER_KEY in .env locks adding and deleting servers."""
import pytest

import config

KEY = "the-hosts-own-key"
OK = {"X-Hoster-Key": KEY}
WRONG = {"X-Hoster-Key": "a-guess"}


def _template(logged_in):
    spec = {"name": "tpl", "scenario_id": "{ABC}Missions/x.conf", "mods": []}
    return logged_in.post("/api/templates", json=spec).json()["id"]


def _count(logged_in):
    return len(logged_in.get("/api/instances").json())


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(config.settings, "hoster_key", KEY)


def test_without_a_key_nothing_changes(logged_in):
    tid = _template(logged_in)
    r = logged_in.post("/api/instances", json={"name": "a", "template_id": tid})
    assert r.status_code == 201
    assert logged_in.delete(f"/api/instances/{r.json()['id']}").status_code == 204
    assert logged_in.get("/api/version").json()["hoster_key_required"] is False


def test_create_needs_the_key(logged_in, keyed):
    tid = _template(logged_in)
    body = {"name": "a", "template_id": tid}
    r = logged_in.post("/api/instances", json=body)
    assert r.status_code == 403 and "hoster key" in r.json()["detail"]
    assert logged_in.post("/api/instances", json=body, headers=WRONG).status_code == 403
    assert _count(logged_in) == 0
    assert logged_in.post("/api/instances", json=body, headers=OK).status_code == 201
    assert _count(logged_in) == 1


def test_delete_needs_the_key(logged_in, keyed):
    tid = _template(logged_in)
    iid = logged_in.post("/api/instances", json={"name": "a", "template_id": tid},
                         headers=OK).json()["id"]
    assert logged_in.delete(f"/api/instances/{iid}").status_code == 403
    assert logged_in.delete(f"/api/instances/{iid}", headers=WRONG).status_code == 403
    assert logged_in.get(f"/api/instances/{iid}").status_code == 200
    assert logged_in.delete(f"/api/instances/{iid}", headers=OK).status_code == 204
    assert logged_in.get(f"/api/instances/{iid}").status_code == 404


def test_other_server_actions_need_no_key(logged_in, keyed):
    tid = _template(logged_in)
    iid = logged_in.post("/api/instances", json={"name": "a", "template_id": tid},
                         headers=OK).json()["id"]
    assert logged_in.post(f"/api/instances/{iid}/stop").status_code == 200
    assert logged_in.put(f"/api/instances/{iid}", json={"name": "b"}).status_code == 200


def test_no_guessing_without_a_session(client, keyed):
    # The session is checked first: a stranger gets 401 and no answer on the key.
    assert client.post("/api/instances", json={"name": "a", "template_id": 1},
                       headers=OK).status_code == 401
    assert client.delete("/api/instances/1", headers=WRONG).status_code == 401


def test_enforced_with_the_login_off(client, keyed, monkeypatch):
    monkeypatch.setattr(config.settings, "auth_enabled", False)
    monkeypatch.setattr(config.settings, "allowed_hosts", ("testserver",))
    assert client.delete("/api/instances/1").status_code == 403


def test_wrong_keys_lock_out_but_not_the_login(logged_in, keyed):
    for _ in range(4):
        assert logged_in.delete("/api/instances/1", headers=WRONG).status_code == 403
    assert logged_in.delete("/api/instances/1", headers=WRONG).status_code == 429
    # Locked: even the right key is refused, so the lockout tests no guesses.
    assert logged_in.delete("/api/instances/1", headers=OK).status_code == 429
    # The login has its own count.
    r = logged_in.post("/api/auth/login",
                       json={"username": "testadmin", "password": "testpass-123"})
    assert r.status_code == 200


def test_version_says_so_only_with_a_session(client, logged_in, keyed):
    assert logged_in.get("/api/version").json()["hoster_key_required"] is True
    logged_in.post("/api/auth/logout")
    assert "hoster_key_required" not in client.get("/api/version").json()


def test_short_or_reused_key_warns():
    from tests.test_config import _settings

    _, warnings = config.startup_security_issues(_settings(hoster_key="short"))
    assert any("HOSTER_KEY is short" in w for w in warnings)
    _, warnings = config.startup_security_issues(
        _settings(hoster_key="a-strong-password"))
    assert any("same as ADMIN_PASSWORD" in w for w in warnings)
