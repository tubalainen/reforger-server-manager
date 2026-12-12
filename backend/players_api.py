"""The player history (services/player_history): who joined which server, from
where, for how long. Everyone signed in may read it; deleting it takes the hoster
key when one is set (HOSTER_KEY), the same as adding and deleting servers."""
import asyncio
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

import auth
import hoster_key
from services import player_history

router = APIRouter(prefix="/api/players", tags=["players"])


def _filters(instance_id: int | None, q: str, player_key: str | None,
             since: datetime | None, until: datetime | None,
             online: bool | None = None) -> dict:
    return {"instance_id": instance_id, "q": q, "player_key": player_key,
            "since": since, "until": until, "online": online}


@router.get("/status")
async def status(_user: str = Depends(auth.require_session)):
    return await asyncio.to_thread(player_history.status)


@router.get("/sessions")
async def sessions(
    instance_id: int | None = None,
    q: str = Query("", max_length=100),
    player_key: str | None = Query(None, max_length=200),
    since: datetime | None = None,
    until: datetime | None = None,
    online: bool | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: str = Depends(auth.require_session),
):
    """`online=true`: only who is on now (sessions not yet ended)."""
    return await asyncio.to_thread(
        lambda: player_history.sessions(
            limit=limit, offset=offset,
            **_filters(instance_id, q, player_key, since, until, online)))


@router.get("/players")
async def players(
    instance_id: int | None = None,
    q: str = Query("", max_length=100),
    since: datetime | None = None,
    until: datetime | None = None,
    _user: str = Depends(auth.require_session),
):
    return await asyncio.to_thread(
        lambda: player_history.players(**_filters(instance_id, q, None, since, until)))


@router.get("/player")
async def player(key: str = Query(..., min_length=1, max_length=200),
                 _user: str = Depends(auth.require_session)):
    found = await asyncio.to_thread(player_history.player, key)
    if found is None:
        raise HTTPException(status_code=404, detail="No history for that player")
    return found


@router.get("/export.csv")
async def export_csv(
    instance_id: int | None = None,
    q: str = Query("", max_length=100),
    player_key: str | None = Query(None, max_length=200),
    since: datetime | None = None,
    until: datetime | None = None,
    _user: str = Depends(auth.require_session),
):
    text = await asyncio.to_thread(
        lambda: player_history.export_csv(**_filters(instance_id, q, player_key, since, until)))
    return Response(
        content=text, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="player-history.csv"'},
    )


@router.delete("/history", dependencies=[Depends(hoster_key.require)])
async def delete_history(instance_id: int | None = None,
                         _user: str = Depends(auth.require_session)):
    removed = await asyncio.to_thread(player_history.delete_history, instance_id)
    return {"removed": removed}


@router.delete("/player", dependencies=[Depends(hoster_key.require)])
async def forget_player(key: str = Query(..., min_length=1, max_length=200),
                        _user: str = Depends(auth.require_session)):
    removed = await asyncio.to_thread(player_history.forget_player, key)
    return {"removed": removed}
