"""REST for group orders. Thin adapters over services/groups.py and services/group_orders.py."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from twiggy.api.deps import UserId
from twiggy.db import run_tx
from twiggy.errors import DomainError
from twiggy.schemas import (
    GroupCartOut,
    GroupInfo,
    GroupPreviewOut,
    GroupSummary,
    InviteOut,
    InvitePreview,
    MenuOut,
    MessageOut,
    OrderOut,
    SearchResult,
)
from twiggy.services import catalog, group_orders, groups

router = APIRouter(prefix="/api", tags=["groups"])


class Ok(BaseModel):
    ok: bool = True


class CreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=groups.MAX_NAME)


class UpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=groups.MAX_NAME)
    city: str | None = None
    address: str | None = Field(default=None, max_length=300)
    # Sending null removes the budget; leaving the field out keeps it.
    budget: int | None = Field(default=None, ge=1, le=1_000_000)


class ShareHereIn(BaseModel):
    share_here: bool


class ItemIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=100)
    mode: Literal["add", "set"] = "add"
    member_id: str | None = None


class PreviewIn(BaseModel):
    split_member_ids: list[str] = Field(max_length=10_000)


class PlaceIn(BaseModel):
    confirmation_id: str
    acknowledge_warnings: bool = False


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=groups.MAX_MESSAGE)


@router.get("/groups", response_model=list[GroupSummary])
async def list_groups(uid: UserId) -> list[GroupSummary]:
    return await run_tx(lambda s: groups.list_groups(s, uid))


@router.post("/groups", response_model=GroupInfo, status_code=201)
async def create_group(uid: UserId, body: CreateIn) -> GroupInfo:
    return await run_tx(lambda s: groups.create_group(s, uid, body.name))


@router.get("/groups/{gid}", response_model=GroupInfo)
async def group_info(uid: UserId, gid: str) -> GroupInfo:
    return await run_tx(lambda s: groups.info(s, uid, gid))


@router.patch("/groups/{gid}", response_model=GroupInfo)
async def update_group(uid: UserId, gid: str, body: UpdateIn) -> GroupInfo:
    changes = body.model_dump(exclude_unset=True)
    return await run_tx(lambda s: groups.update_group(s, uid, gid, changes))


@router.delete("/groups/{gid}", response_model=Ok)
async def delete_group(uid: UserId, gid: str) -> Ok:
    await run_tx(lambda s: groups.delete_group(s, uid, gid))
    return Ok()


@router.post("/groups/{gid}/leave", response_model=Ok)
async def leave_group(uid: UserId, gid: str) -> Ok:
    await run_tx(lambda s: groups.leave_group(s, uid, gid))
    return Ok()


@router.delete("/groups/{gid}/members/{member_id}", response_model=GroupInfo)
async def remove_member(uid: UserId, gid: str, member_id: str) -> GroupInfo:
    return await run_tx(lambda s: groups.remove_member(s, uid, gid, member_id))


@router.post("/groups/{gid}/members/{member_id}/admin", response_model=GroupInfo)
async def make_admin(uid: UserId, gid: str, member_id: str) -> GroupInfo:
    return await run_tx(lambda s: groups.make_admin(s, uid, gid, member_id))


@router.patch("/groups/{gid}/sharing", response_model=Ok)
async def set_sharing(uid: UserId, gid: str, body: ShareHereIn) -> Ok:
    await run_tx(lambda s: groups.set_share_here(s, uid, gid, body.share_here))
    return Ok()


# ---------------------------------------------------------------------------------- invites
@router.post("/groups/{gid}/invite", response_model=InviteOut)
async def invite(uid: UserId, gid: str, reset: bool = False) -> InviteOut:
    return await run_tx(lambda s: groups.create_invite(s, uid, gid, reset=reset))


@router.get("/invites/{token}", response_model=InvitePreview)
async def invite_preview(uid: UserId, token: str) -> InvitePreview:
    return await run_tx(lambda s: groups.preview_invite(s, uid, token))


@router.post("/invites/{token}/request", response_model=InvitePreview)
async def request_join(uid: UserId, token: str) -> InvitePreview:
    return await run_tx(lambda s: groups.request_to_join(s, uid, token))


@router.post("/groups/{gid}/requests/{member_id}/{decision}", response_model=GroupInfo)
async def decide(
    uid: UserId, gid: str, member_id: str, decision: Literal["approve", "reject"]
) -> GroupInfo:
    return await run_tx(
        lambda s: groups.decide_request(s, uid, gid, member_id, decision == "approve")
    )


# ---------------------------------------------------------------------------------- bucket
@router.get("/groups/{gid}/restaurants", response_model=SearchResult)
async def search(
    uid: UserId,
    gid: str,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=25)] = 10,
) -> SearchResult:
    f = catalog.SearchFilters(query=q, limit=limit)
    return await run_tx(lambda s: group_orders.search(s, uid, gid, f))


@router.get("/groups/{gid}/restaurants/{restaurant_id}/menu", response_model=MenuOut)
async def menu(uid: UserId, gid: str, restaurant_id: str) -> MenuOut:
    return await run_tx(lambda s: group_orders.menu(s, uid, gid, restaurant_id))


@router.get("/groups/{gid}/cart", response_model=GroupCartOut)
async def get_cart(uid: UserId, gid: str) -> GroupCartOut:
    return await run_tx(lambda s: group_orders.view_cart(s, uid, gid))


@router.post("/groups/{gid}/cart/items", response_model=GroupCartOut)
async def add_item(uid: UserId, gid: str, body: ItemIn) -> GroupCartOut:
    return await run_tx(
        lambda s: group_orders.add_item(
            s, uid, gid, body.dish_id, body.quantity, body.mode, member_id=body.member_id
        )
    )


@router.delete("/groups/{gid}/cart", response_model=GroupCartOut)
async def clear_cart(uid: UserId, gid: str) -> GroupCartOut:
    return await run_tx(lambda s: group_orders.clear_cart(s, uid, gid))


@router.post("/groups/{gid}/orders/preview", response_model=GroupPreviewOut)
async def preview(uid: UserId, gid: str, body: PreviewIn) -> GroupPreviewOut:
    return await run_tx(lambda s: group_orders.preview_order(s, uid, gid, body.split_member_ids))


@router.post("/group-orders", response_model=OrderOut, status_code=201)
async def place(uid: UserId, body: PlaceIn) -> OrderOut:
    return await run_tx(
        lambda s: group_orders.place_order(s, uid, body.confirmation_id, body.acknowledge_warnings)
    )


# ---------------------------------------------------------------------------------- chat
@router.get("/groups/{gid}/messages", response_model=list[MessageOut])
async def messages(uid: UserId, gid: str) -> list[MessageOut]:
    return await run_tx(lambda s: groups.list_messages(s, uid, gid))


@router.post("/groups/{gid}/messages", response_model=MessageOut, status_code=201)
async def send(uid: UserId, gid: str, body: MessageIn) -> MessageOut:
    return await run_tx(lambda s: groups.send_message(s, uid, gid, body.body))


@router.delete("/groups/{gid}/messages/{message_id}", response_model=Ok)
async def delete_message(uid: UserId, gid: str, message_id: int) -> Ok:
    await run_tx(lambda s: groups.delete_message(s, uid, gid, message_id))
    return Ok()


@router.post("/groups/{gid}/read", response_model=Ok)
async def read(uid: UserId, gid: str) -> Ok:
    await run_tx(lambda s: groups.mark_read(s, uid, gid))
    return Ok()


@router.get("/groups/{gid}/stream")
async def stream(uid: UserId, gid: str, request: Request) -> StreamingResponse:
    """Server-Sent Events: ``{"type": "changed", "rev": n}`` whenever anything in the group
    changes. The client refetches what it shows. Ends if the caller is no longer a member."""
    await run_tx(lambda s: groups.require_member(s, uid, gid))

    async def rev(s) -> int:
        group, _ = await groups.require_member(s, uid, gid)
        return group.rev

    async def gen():
        last = 0
        idle = 0
        while not await request.is_disconnected():
            try:
                current = await run_tx(rev)
            except DomainError:
                yield 'event: gone\ndata: {"type": "gone"}\n\n'
                return
            if current != last:
                last, idle = current, 0
                yield f'event: changed\ndata: {{"type": "changed", "rev": {current}}}\n\n'
            else:
                idle += 1
                if idle % 15 == 0:
                    yield ": keep-alive\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )  # fmt: skip
