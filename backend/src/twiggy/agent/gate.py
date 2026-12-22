"""Deterministic confirmation gate for Genie. No LLM involved.

The model may *propose* anything, but ``place_order`` is executed only if this state machine says
the human said yes to *this* preview in *this* turn:

    NONE --preview_order--> AWAIT_CONFIRM --"yes"--> CLEARED --place_order--> NONE
                                 |                      (turn ends unused => back to AWAIT_CONFIRM)
                                 +--"yes" & high value/over budget--> AWAIT_ACK --"yes" again--> CLEARED(ack)

Any cart change, a new preview, or a non-affirmative message invalidates earlier consent, so
"yes" can never be re-used for a different cart. The MCP server independently re-checks all of
this (confirmation id, staleness, acknowledgement); the gate is defence in depth that also stops
a prompt-injected model from even trying.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

_YES = {
    "yes", "y", "yep", "yup", "yeah", "yea", "ya", "yess", "sure", "ok", "okay", "k", "confirm",
    "confirmed", "go", "ahead", "proceed", "place", "it", "order", "do", "done", "please", "pls",
    "good", "great", "fine", "perfect", "correct", "right", "absolutely", "definitely", "looks",
    "that", "thats", "that's", "works", "the", "sounds", "haan", "han", "ha", "haa", "kar", "karo", "theek", "thik", "hai", "bilkul", "ji", "now", "go-ahead", "lets", "let's",
}  # fmt: skip
_YES_ANCHORS = {
    "yes", "y", "yep", "yup", "yeah", "yea", "ya", "yess", "sure", "ok", "okay", "confirm",
    "confirmed", "proceed", "haan", "han", "ha", "haa", "bilkul", "theek", "thik", "perfect",
    "absolutely", "definitely", "go", "place", "karo", "kar", "looks", "sounds",
}  # fmt: skip
_BLOCKERS = {
    "no", "not", "dont", "don't", "nope", "nah", "wait", "hold", "but", "however", "change",
    "make", "add", "remove", "instead", "swap", "replace", "cancel", "stop", "less", "more",
    "without", "except", "actually", "also", "and", "nahi", "mat", "ruko", "badlo",
}  # fmt: skip
_PHRASES = {
    "do it", "order it", "place it", "go for it", "sounds good", "looks good", "that works",
    "that's fine", "thats fine", "that's good", "thats good", "kar do", "haan kar do",
    "theek hai", "thik hai", "chalega", "done deal", "yes do it", "yes place it",
}  # fmt: skip
_MAX_WORDS = 7


def is_affirmative(text: str) -> bool:
    """Strict on purpose: when unsure, it is NOT a yes (the model will simply ask again)."""
    if not text or "?" in text:
        return False
    cleaned = re.sub(r"[^\w\s']", " ", text.lower())
    words = cleaned.split()
    if not words or len(words) > _MAX_WORDS:
        return False
    if any(w in _BLOCKERS or any(ch.isdigit() for ch in w) for w in words):
        return False
    if " ".join(words) in _PHRASES:
        return True
    if not all(w in _YES for w in words):
        return False
    return any(w in _YES_ANCHORS for w in words)


@dataclass
class GateState:
    stage: str = "NONE"  # NONE | AWAIT_CONFIRM | AWAIT_ACK | CLEARED
    confirmation_id: str | None = None
    total: int | None = None
    requires_ack: bool = False
    ack_reasons: list[str] = field(default_factory=list)
    acked: bool = False
    replace_ok_for: str | None = None  # dish id the user agreed to switch carts for
    conflict_dish: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> GateState:
        d = d or {}
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


HIGH_VALUE_PROMPT = (
    "This order comes to **₹{total}**, which is above the safety limit ({reasons}). "
    "Reply **yes** once more if you really want me to place it, or tell me what to change."
)


def on_user_message(state: GateState, text: str, *, button_confirm: bool = False) -> str | None:
    """Advance the gate for a new user message. May return a fixed reply that ends the turn
    (used for the second confirmation of high-value orders, which must not depend on the LLM)."""
    yes = button_confirm or is_affirmative(text)

    # Agreement to drop the current cart for another restaurant.
    state.replace_ok_for = state.conflict_dish if (yes and state.conflict_dish) else None
    if not yes:
        state.conflict_dish = None

    if state.stage == "AWAIT_CONFIRM" and yes:
        if state.requires_ack:
            state.stage = "AWAIT_ACK"
            reasons = (
                " and ".join(r.replace("_", " ").lower() for r in state.ack_reasons) or "limit"
            )
            return HIGH_VALUE_PROMPT.format(total=state.total, reasons=reasons)
        state.stage = "CLEARED"
    elif state.stage == "AWAIT_ACK" and yes:
        state.stage = "CLEARED"
        state.acked = True
    elif state.stage in {"AWAIT_ACK", "CLEARED"}:
        state.stage = "AWAIT_CONFIRM"  # anything but a clear yes withdraws consent
        state.acked = False
    return None


def on_turn_end(state: GateState) -> None:
    """Consent is single-turn: an unused yes does not carry over."""
    if state.stage == "CLEARED":
        state.stage = "AWAIT_CONFIRM"
    state.acked = False
    state.replace_ok_for = None


def on_tool_result(
    state: GateState, name: str, args: dict[str, Any], ok: bool, data: dict[str, Any]
) -> None:
    if name == "preview_order" and ok:
        state.stage = "AWAIT_CONFIRM"
        state.confirmation_id = data.get("confirmation_id")
        state.total = data.get("total")
        state.requires_ack = bool(data.get("requires_acknowledgement"))
        state.ack_reasons = list(data.get("acknowledgement_reasons") or [])
        state.acked = False
    elif name == "add_to_cart":
        if ok:
            _reset_order_flow(state)
            state.conflict_dish = None
        elif (data.get("error") or {}).get("code") == "CART_RESTAURANT_CONFLICT":
            state.conflict_dish = str(args.get("dish_id", "")).upper() or None
    elif (name == "place_order" and ok) or (
        name == "place_order"
        and (data.get("error") or {}).get("code")
        in {
            "CONFIRMATION_EXPIRED",
            "CONFIRMATION_STALE",
            "CONFIRMATION_SUPERSEDED",
            "CONFIRMATION_INVALID",
        }
    ):
        _reset_order_flow(state)


def _reset_order_flow(state: GateState) -> None:
    state.stage = "NONE"
    state.confirmation_id = None
    state.total = None
    state.requires_ack = False
    state.ack_reasons = []
    state.acked = False


def check_tool_call(
    state: GateState, name: str, args: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return (possibly rewritten args, refusal-or-None) for a model-proposed tool call."""
    args = dict(args)
    if name == "place_order":
        if state.stage != "CLEARED" or not state.confirmation_id:
            return args, _refusal(
                "USER_CONFIRMATION_REQUIRED",
                "The user has not said yes to the current order preview in their latest message. "
                "Show the cart preview and ask: shall I place this order? Do not call place_order "
                "until they reply yes.",
            )
        if args.get("confirmation_id") != state.confirmation_id:
            return args, _refusal(
                "CONFIRMATION_MISMATCH",
                "That confirmation_id is not the one the user approved. Use the id from the "
                "latest preview_order result.",
            )
        # The model can never self-acknowledge: only an explicit second yes sets this flag.
        args["acknowledge_warnings"] = bool(state.requires_ack and state.acked)
    elif name == "add_to_cart":
        wants_replace = bool(args.get("replace_cart"))
        if wants_replace and state.replace_ok_for != str(args.get("dish_id", "")).upper():
            args["replace_cart"] = False
    return args, None


def _refusal(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": {}}}
