"""Groups: membership, invites, chat and order-sharing announcements.

Every change to a group locks its row, so joins, kicks, bucket edits and checkout are serialised.
A group a user is not in looks exactly like one that does not exist.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.errors import Forbidden, NotFound, ValidationFailed
from twiggy.geo import canonical_city
from twiggy.models import (
    Group,
    GroupCartItem,
    GroupJoinRequest,
    GroupMember,
    GroupMessage,
    User,
)
from twiggy.schemas import (
    GroupInfo,
    GroupMemberOut,
    GroupSummary,
    InviteOut,
    InvitePreview,
    MessageOut,
)
from twiggy.services.users import get_user

INVITE_DAYS = 7
MAX_NAME = 60
MAX_MESSAGE = 1000
MESSAGE_PAGE = 100


def display_name(u: User | None) -> str:
    """Other members see this, so never the full email address. It is user text: sanitised."""
    if u is None:
        return "Former user"
    raw = u.name.strip() or u.email.split("@")[0]
    safe, flagged = guardrails.sanitize_untrusted_text(raw)
    return "Member" if flagged or not safe else safe[:40]


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise ValidationFailed(f"Group name must be 1 to {MAX_NAME} characters")
    if guardrails.sanitize_untrusted_text(name)[1]:
        raise ValidationFailed("That group name is not allowed")
    return name


def parse_id(value: str | uuid.UUID, what: str = "Group") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(value.strip())
    except ValueError as exc:
        raise NotFound(f"{what} not found", code=f"{what.upper()}_NOT_FOUND") from exc


async def members(session: AsyncSession, group: Group) -> list[tuple[GroupMember, User]]:
    """Admin first, then by joining time."""
    rows = (
        await session.execute(
            select(GroupMember, User)
            .join(User, User.id == GroupMember.user_id)
            .where(GroupMember.group_id == group.id)
            .order_by(GroupMember.joined_at, GroupMember.user_id)
        )
    ).all()
    return sorted(((m, u) for m, u in rows), key=lambda x: x[0].user_id != group.admin_id)


def member_out(u: User, group: Group, viewer: uuid.UUID) -> GroupMemberOut:
    return GroupMemberOut(
        member_id=str(u.id), name=display_name(u), is_admin=u.id == group.admin_id,
        is_you=u.id == viewer,
    )  # fmt: skip


async def require_member(
    session: AsyncSession, user_id: uuid.UUID, group_id: str | uuid.UUID, *, lock: bool = False
) -> tuple[Group, GroupMember]:
    gid = parse_id(group_id)
    stmt = select(Group).where(Group.id == gid)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    group = (await session.execute(stmt)).scalar_one_or_none()
    member = (
        await session.get(GroupMember, (gid, user_id), populate_existing=True) if group else None
    )
    if group is None or member is None:
        raise NotFound("Group not found", code="GROUP_NOT_FOUND")
    if group.admin_id is None:  # the admin's account was removed
        group.admin_id = (await members(session, group))[0][1].id
        await session.flush()
    return group, member


async def require_admin(
    session: AsyncSession, user_id: uuid.UUID, group_id: str | uuid.UUID
) -> Group:
    group, _ = await require_member(session, user_id, group_id, lock=True)
    if group.admin_id != user_id:
        raise Forbidden("Only the group admin can do that", code="NOT_GROUP_ADMIN")
    return group


async def bump(session: AsyncSession, group_id: uuid.UUID) -> None:
    """Tell open screens that something changed."""
    await session.execute(update(Group).where(Group.id == group_id).values(rev=Group.rev + 1))


async def post(
    session: AsyncSession, group_id: uuid.UUID, user_id: uuid.UUID, body: str,
    kind: str = "activity", order_id: str | None = None,
) -> GroupMessage:  # fmt: skip
    msg = GroupMessage(group_id=group_id, user_id=user_id, kind=kind, body=body, order_id=order_id)
    session.add(msg)
    await session.flush()
    await bump(session, group_id)
    return msg


# ------------------------------------------------------------------------------ groups
async def create_group(session: AsyncSession, user_id: uuid.UUID, name: str) -> GroupInfo:
    user = await get_user(session, user_id)
    group = Group(name=_clean_name(name), admin_id=user_id)
    session.add(group)
    await session.flush()
    session.add(GroupMember(group_id=group.id, user_id=user_id))
    await post(session, group.id, user_id, f"{display_name(user)} created the group")
    return await info(session, user_id, group.id)


async def list_groups(session: AsyncSession, user_id: uuid.UUID) -> list[GroupSummary]:
    await get_user(session, user_id)
    rows = (
        await session.execute(
            select(Group, GroupMember)
            .join(GroupMember, GroupMember.group_id == Group.id)
            .where(GroupMember.user_id == user_id)
            .order_by(Group.created_at, Group.id)
        )
    ).all()
    ids = [g.id for g, _ in rows]
    counts = dict(
        (await session.execute(
            select(GroupMember.group_id, func.count())
            .where(GroupMember.group_id.in_(ids))
            .group_by(GroupMember.group_id)
        )).all()
    )  # fmt: skip
    out = []
    for g, m in rows:
        unread = await session.scalar(
            select(func.count())
            .select_from(GroupMessage)
            .where(
                GroupMessage.group_id == g.id,
                GroupMessage.id > m.last_read_id,
                GroupMessage.created_at >= m.joined_at,
                GroupMessage.deleted_at.is_(None),
                GroupMessage.user_id.is_distinct_from(user_id),
            )
        )
        out.append(
            GroupSummary(
                group_id=str(g.id), name=g.name, is_admin=g.admin_id == user_id,
                member_count=counts[g.id], unread=unread or 0, share_here=m.share_here,
            )
        )  # fmt: skip
    return out


async def info(session: AsyncSession, user_id: uuid.UUID, group_id: str | uuid.UUID) -> GroupInfo:
    group, me = await require_member(session, user_id, group_id)
    await session.refresh(group)
    requests: list[GroupMemberOut] = []
    if group.admin_id == user_id:
        rows = (
            await session.execute(
                select(User)
                .join(GroupJoinRequest, GroupJoinRequest.user_id == User.id)
                .where(GroupJoinRequest.group_id == group.id)
                .order_by(GroupJoinRequest.created_at)
            )
        ).scalars()
        requests = [member_out(u, group, user_id) for u in rows]
    return GroupInfo(
        group_id=str(group.id), name=group.name, is_admin=group.admin_id == user_id,
        city=group.city, address=group.address, budget=group.budget,
        members=[member_out(u, group, user_id) for _, u in await members(session, group)],
        join_requests=requests, share_here=me.share_here, rev=group.rev,
    )  # fmt: skip


async def update_group(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, changes: dict[str, Any]
) -> GroupInfo:
    """Admin only. ``changes`` holds only the fields sent; ``budget: None`` removes the budget."""
    group = await require_admin(session, user_id, group_id)
    who = display_name(await get_user(session, user_id))
    notices: list[str] = []
    if (name := changes.get("name")) is not None and _clean_name(name) != group.name:
        group.name = _clean_name(name)
        notices.append(f"{who} renamed the group to {group.name}")
    city, address = changes.get("city"), changes.get("address")
    if city is not None or address is not None:
        new_city = canonical_city(city) if city is not None else group.city
        new_address = address.strip() if address is not None else group.address
        if not new_city:
            raise ValidationFailed("Choose one of the supported cities")
        if not new_address or len(new_address) > 300:
            raise ValidationFailed("Enter the delivery address (up to 300 characters)")
        if guardrails.sanitize_untrusted_text(new_address)[1]:
            raise ValidationFailed("That address is not allowed")
        if (new_city, new_address) != (group.city, group.address):
            group.city, group.address = new_city, new_address
            group.lat, group.lng = None, None
            notices.append(f"{who} updated the delivery address")
    if "budget" in changes and changes["budget"] != group.budget:
        group.budget = changes["budget"]
        notices.append(
            f"{who} removed the budget" if group.budget is None
            else f"{who} set the budget to ₹{group.budget} per checkout"
        )  # fmt: skip
    await session.flush()
    for n in notices:
        await post(session, group.id, user_id, n)
    return await info(session, user_id, group.id)


async def delete_group(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> None:
    group = await require_admin(session, user_id, group_id)
    await session.execute(delete(Group).where(Group.id == group.id))


async def _drop_member(session: AsyncSession, group: Group, user_id: uuid.UUID) -> None:
    await session.execute(
        delete(GroupCartItem).where(
            GroupCartItem.group_id == group.id, GroupCartItem.user_id == user_id
        )
    )
    await session.execute(
        delete(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id == user_id)
    )


async def leave_group(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> None:
    group, _ = await require_member(session, user_id, group_id, lock=True)
    who = display_name(await get_user(session, user_id))
    await _drop_member(session, group, user_id)
    remaining = await members(session, group)
    if not remaining:
        await session.execute(delete(Group).where(Group.id == group.id))
        return
    await post(session, group.id, user_id, f"{who} left the group")
    if group.admin_id == user_id:  # the longest-standing member takes over
        heir = min(remaining, key=lambda x: (x[0].joined_at, x[0].user_id))[1]
        group.admin_id = heir.id
        await post(session, group.id, heir.id, f"{display_name(heir)} is now the admin")


async def remove_member(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, member_id: str
) -> GroupInfo:
    group = await require_admin(session, user_id, group_id)
    target = parse_id(member_id, "Member")
    if target == user_id:
        raise ValidationFailed("Use 'leave group' to remove yourself")
    if await session.get(GroupMember, (group.id, target)) is None:
        raise NotFound("Member not found", code="MEMBER_NOT_FOUND")
    name = display_name(await session.get(User, target))
    await _drop_member(session, group, target)
    await post(session, group.id, user_id, f"{name} was removed from the group")
    return await info(session, user_id, group.id)


async def make_admin(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, member_id: str
) -> GroupInfo:
    group = await require_admin(session, user_id, group_id)
    target = parse_id(member_id, "Member")
    if await session.get(GroupMember, (group.id, target)) is None:
        raise NotFound("Member not found", code="MEMBER_NOT_FOUND")
    if target != user_id:
        group.admin_id = target
        name = display_name(await session.get(User, target))
        await post(session, group.id, user_id, f"{name} is now the admin")
    return await info(session, user_id, group.id)


# ------------------------------------------------------------------------------ invites
async def create_invite(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, *, reset: bool = False
) -> InviteOut:
    """The group's live link, made if there is none. ``reset`` (admin) kills the old one."""
    if reset:
        group = await require_admin(session, user_id, group_id)
    else:
        group, _ = await require_member(session, user_id, group_id, lock=True)
    now = datetime.now(UTC)
    if reset or not group.invite_token or (group.invite_expires_at or now) <= now:
        group.invite_token = secrets.token_urlsafe(24)
        group.invite_expires_at = now + timedelta(days=INVITE_DAYS)
        await session.flush()
    assert group.invite_expires_at is not None
    return InviteOut(token=group.invite_token, expires_at=group.invite_expires_at)


async def _invited(session: AsyncSession, token: str, *, lock: bool = False) -> Group:
    stmt = select(Group).where(Group.invite_token == token)
    if lock:
        stmt = stmt.with_for_update()
    group = (await session.execute(stmt)).scalar_one_or_none()
    expires = group.invite_expires_at if group else None
    if group is None or expires is None or expires <= datetime.now(UTC):
        raise NotFound("This invite link is invalid or has expired", code="INVITE_INVALID")
    return group


async def preview_invite(session: AsyncSession, user_id: uuid.UUID, token: str) -> InvitePreview:
    await get_user(session, user_id)
    group = await _invited(session, token)
    status = "open"
    if await session.get(GroupMember, (group.id, user_id)):
        status = "member"
    elif await session.get(GroupJoinRequest, (group.id, user_id)):
        status = "pending"
    count = await session.scalar(
        select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group.id)
    )
    return InvitePreview(
        group_id=str(group.id), group_name=group.name, member_count=count or 0,
        status=status,  # type: ignore[arg-type]
    )  # fmt: skip


async def request_to_join(session: AsyncSession, user_id: uuid.UUID, token: str) -> InvitePreview:
    await get_user(session, user_id)
    group = await _invited(session, token, lock=True)
    if not await session.get(GroupMember, (group.id, user_id)) and not await session.get(
        GroupJoinRequest, (group.id, user_id)
    ):
        session.add(GroupJoinRequest(group_id=group.id, user_id=user_id))
        await session.flush()
        await bump(session, group.id)
    return await preview_invite(session, user_id, token)


async def decide_request(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, member_id: str, approve: bool
) -> GroupInfo:
    group = await require_admin(session, user_id, group_id)
    target = parse_id(member_id, "Member")
    request = await session.get(GroupJoinRequest, (group.id, target))
    if request is None:
        raise NotFound("That join request is gone", code="REQUEST_NOT_FOUND")
    await session.delete(request)
    await session.flush()
    if approve:
        session.add(GroupMember(group_id=group.id, user_id=target))
        await session.flush()
        name = display_name(await session.get(User, target))
        await post(session, group.id, target, f"{name} joined the group")
    else:
        await bump(session, group.id)
    return await info(session, user_id, group.id)


# ------------------------------------------------------------------------------ chat
async def list_messages(
    session: AsyncSession, user_id: uuid.UUID, group_id: str
) -> list[MessageOut]:
    """The latest page, oldest first, from when the caller joined."""
    group, me = await require_member(session, user_id, group_id)
    rows = (
        await session.execute(
            select(GroupMessage, User)
            .outerjoin(User, User.id == GroupMessage.user_id)
            .where(GroupMessage.group_id == group.id, GroupMessage.created_at >= me.joined_at)
            .order_by(GroupMessage.id.desc())
            .limit(MESSAGE_PAGE)
        )
    ).all()
    return [_message_out(m, u, user_id, group) for m, u in reversed(rows)]


def _message_out(m: GroupMessage, u: User | None, viewer: uuid.UUID, group: Group) -> MessageOut:
    deleted = m.deleted_at is not None
    mine = m.user_id == viewer
    # Activity notices are a record of what happened: only the admin may remove one.
    can = group.admin_id == viewer or (mine and m.kind != "activity")
    return MessageOut(
        id=m.id, kind=m.kind, member_id=str(m.user_id) if m.user_id else None,  # type: ignore[arg-type]
        name=display_name(u), body="" if deleted else m.body, deleted=deleted,
        can_delete=can and not deleted, is_you=mine, created_at=m.created_at,
    )  # fmt: skip


async def send_message(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, body: str
) -> MessageOut:
    group, _ = await require_member(session, user_id, group_id, lock=True)
    body = body.strip()
    if not body or len(body) > MAX_MESSAGE:
        raise ValidationFailed(f"A message must be 1 to {MAX_MESSAGE} characters")
    msg = await post(session, group.id, user_id, body, kind="text")
    await session.refresh(msg)
    return _message_out(msg, await get_user(session, user_id), user_id, group)


async def delete_message(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, message_id: int
) -> None:
    group, me = await require_member(session, user_id, group_id, lock=True)
    msg = await session.get(GroupMessage, message_id)
    if msg is None or msg.group_id != group.id or msg.created_at < me.joined_at:
        raise NotFound("Message not found", code="MESSAGE_NOT_FOUND")
    if msg.deleted_at is None:
        if not _message_out(msg, None, user_id, group).can_delete:
            raise Forbidden("You can only delete your own messages")
        msg.deleted_at = datetime.now(UTC)
        msg.body = ""
        await session.flush()
        await bump(session, group.id)


async def mark_read(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> None:
    group, me = await require_member(session, user_id, group_id)
    latest = await session.scalar(
        select(func.max(GroupMessage.id)).where(GroupMessage.group_id == group.id)
    )
    me.last_read_id = max(me.last_read_id, latest or 0)


# ------------------------------------------------------------------------------ order sharing
async def set_share_here(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, share_here: bool
) -> None:
    """Which groups 'limited' sharing covers."""
    _, me = await require_member(session, user_id, group_id)
    me.share_here = share_here


async def _sharing_groups(session: AsyncSession, user: User) -> Sequence[uuid.UUID]:
    if user.share_mode == "off":
        return []
    stmt = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
    if user.share_mode == "limited":
        stmt = stmt.where(GroupMember.share_here.is_(True))
    # Always in the same order, so two announcements cannot deadlock on group rows.
    return (await session.execute(stmt.order_by(GroupMember.group_id))).scalars().all()


async def announce_order(
    session: AsyncSession, user: User, order_id: str, restaurant_name: str,
    items: list[dict[str, Any]],
) -> None:  # fmt: skip
    """A personal order, told to the groups the user chose. No price and no address."""
    dishes = ", ".join(f"{i['quantity']}× {i['name']}" for i in items)
    body = f"{display_name(user)} ordered on their own from {restaurant_name}: {dishes}"
    for gid in await _sharing_groups(session, user):
        await post(session, gid, user.id, body, kind="share", order_id=order_id)


async def announce_cancel(session: AsyncSession, user: User, order_id: str) -> None:
    """Only where the order was announced and the user still shares."""
    told = set(
        (await session.execute(
            select(GroupMessage.group_id).where(
                GroupMessage.order_id == order_id, GroupMessage.kind == "share"
            )
        )).scalars()
    )  # fmt: skip
    for gid in await _sharing_groups(session, user):
        if gid in told:
            body = f"{display_name(user)} cancelled that order"
            await post(session, gid, user.id, body, kind="share", order_id=order_id)
