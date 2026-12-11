"""The hoster key: a second password, from .env only, for adding and deleting servers.

Optional. With HOSTER_KEY empty (the default) nothing changes. With it set, the
GUI asks for it before a new server is made or a server is deleted, and the API
refuses both without it (header ``X-Hoster-Key``).

It is meant for the one who runs the host, apart from the admins who use the
GUI (#204: a team admin has only the GUI, never the .env file). So the key can
be neither seen nor changed in the GUI, and it applies with the built-in login
off as well.

Wrong keys are throttled per client in their own bucket: guesses never lock the
same client out of logging in, and a correct key is refused too while a client
is locked out, so the lockout cannot be used to test guesses.
"""
import hmac
import logging
import time
from collections import deque

from fastapi import Depends, HTTPException, Request

import auth
import config

logger = logging.getLogger("manager.hoster_key")

HEADER = "X-Hoster-Key"

# Wrong keys one client may send within the window before it is locked out.
_WINDOW_SECONDS = 600
_MAX_FAILURES = 5
_LOCKOUT_SECONDS = 900
_MAX_TRACKED_CLIENTS = 10_000

# client -> times of its recent wrong keys; client -> locked until
_failures: dict[str, deque] = {}
_locked_until: dict[str, float] = {}


def required() -> bool:
    """Is a hoster key set in .env?"""
    return bool(config.settings.hoster_key)


def _matches(given: str) -> bool:
    # Bytes: compare_digest on str refuses anything that is not ASCII.
    return hmac.compare_digest(
        given.encode("utf-8"), config.settings.hoster_key.encode("utf-8")
    )


def _lockout(seconds: float) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail=f"Too many wrong hoster keys. Try again in {max(1, int(seconds))} seconds.",
    )


def _note_failure(ip: str, now: float) -> None:
    if ip not in _failures and len(_failures) >= _MAX_TRACKED_CLIENTS:
        # Drop the client whose last wrong key is the oldest.
        oldest = min(_failures, key=lambda k: _failures[k][-1] if _failures[k] else 0)
        _failures.pop(oldest, None)
    window = _failures.setdefault(ip, deque())
    while window and now - window[0] > _WINDOW_SECONDS:
        window.popleft()
    window.append(now)
    if len(window) >= _MAX_FAILURES:
        window.clear()
        _locked_until[ip] = now + _LOCKOUT_SECONDS
        logger.warning(
            "Hoster key locked for %s after %d wrong keys (for %ds)",
            ip, _MAX_FAILURES, _LOCKOUT_SECONDS,
        )


def require(request: Request, _user: str = Depends(auth.require_session)) -> None:
    """FastAPI dependency: let the request through only with the right key.

    The session is checked first, so nobody can guess at the key without
    logging in. 403, never 401, for a missing or wrong key: the session is
    fine, and the GUI must not take a wrong key for a logout.
    """
    if not required():
        return
    ip = auth.client_ip(request)
    now = time.monotonic()
    until = _locked_until.get(ip, 0.0)
    if until > now:
        raise _lockout(until - now)
    _locked_until.pop(ip, None)

    given = request.headers.get(HEADER, "")
    if given and _matches(given):
        _failures.pop(ip, None)
        return
    if given:
        _note_failure(ip, now)
        logger.warning("Wrong hoster key from %s for %s %s",
                       ip, request.method, request.url.path)
        if _locked_until.get(ip, 0.0) > now:
            raise _lockout(_LOCKOUT_SECONDS)
        raise HTTPException(status_code=403, detail="The hoster key is wrong.")
    raise HTTPException(
        status_code=403,
        detail="This needs the hoster key (HOSTER_KEY in the host's .env file).",
    )


def reset() -> None:
    """Forget every client's wrong keys (tests)."""
    _failures.clear()
    _locked_until.clear()
