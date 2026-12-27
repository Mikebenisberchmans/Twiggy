"""Deterministic confirmation gate for Genie. No LLM involved.

The model may *propose* anything, but ``place_order`` is executed only if this state machine says
the human said yes to *this* preview in *this* turn:

    NONE --preview_order--> AWAIT_CONFIRM --one "yes"--> CLEARED --place_order--> NONE
                                 ^                       |
                                 +---- turn ends unused -+

That one yes covers every warning on the preview (budget, high value, junk limit). The loop adds
the warnings and the question itself, and a yes that answers it places the order with no model.

Loosening a saved preference uses the same idea: the server reports it as pending, the loop asks
a fixed question, and only a plain "yes" to that question sends ``confirm_relaxation=true``.

Any bucket change, a new preview, or a non-affirmative message invalidates earlier consent, so
"yes" can never be re-used for a different bucket. The MCP server independently re-checks all of
this (confirmation id, staleness, acknowledgement); the gate is defence in depth that also stops
a prompt-injected model from even trying.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from twiggy.agent.language import say

_YES = {
    "yes", "y", "yep", "yup", "yeah", "yea", "ya", "yess", "sure", "ok", "okay", "k", "confirm",
    "confirmed", "go", "ahead", "proceed", "place", "it", "order", "do", "done", "please", "pls",
    "good", "great", "fine", "perfect", "correct", "right", "absolutely", "definitely", "looks",
    "that", "thats", "that's", "works", "i", "checkout", "the", "sounds", "haan", "han", "ha", "haa", "kar", "karo", "theek", "thik", "hai", "bilkul", "ji", "now", "go-ahead", "lets", "let's",
    "thanks", "thank", "you", "my", "for", "me",
    "हाँ", "हां", "हा", "जी", "कर", "दो", "करो", "ठीक", "है", "बिल्कुल",
}  # fmt: skip
_YES_ANCHORS = {
    "yes", "y", "yep", "yup", "yeah", "yea", "ya", "yess", "sure", "ok", "okay", "confirm",
    "confirmed", "proceed", "haan", "han", "ha", "haa", "bilkul", "theek", "thik", "perfect",
    "absolutely", "definitely", "go", "place", "karo", "kar", "looks", "sounds", "checkout",
    "हाँ", "हां", "हा", "बिल्कुल", "ठीक", "करो", "कर",
}  # fmt: skip
_BLOCKERS = {
    "no", "not", "dont", "don't", "nope", "nah", "wait", "hold", "but", "however", "change",
    "make", "add", "remove", "instead", "swap", "replace", "cancel", "stop", "less", "more",
    "without", "except", "actually", "also", "and", "nahi", "mat", "ruko", "badlo",
    "नहीं", "मत", "ना", "रुको", "लेकिन", "और", "बदलो",
}  # fmt: skip
_PHRASES = {
    "do it", "order it", "place it", "go for it", "sounds good", "looks good", "that works",
    "that's fine", "thats fine", "that's good", "thats good", "kar do", "haan kar do",
    "theek hai", "thik hai", "chalega", "done deal", "yes do it", "yes place it",
}  # fmt: skip
_MAX_WORDS = 9
_THUMBS_UP = ("👍", "👌", "✅")
_THUMBS_DOWN = ("👎", "❌")
# A refusal with nothing else in it. "no, remove the coke" is an edit and goes to the model.
_NO_ANCHORS = {"no", "nope", "nah", "cancel", "stop", "dont", "don't", "nahi", "mat", "नहीं", "मत"}
_NO_WORDS = _NO_ANCHORS | {
    "it",
    "the",
    "order",
    "please",
    "pls",
    "thanks",
    "place",
    "do",
    "karo",
    "करो",
    "ऑर्डर",
}


def _words(text: str) -> list[str]:
    cleaned = re.sub(r"[^\w\s'\u0900-\u0963\u0966-\u097F]", " ", text.lower().replace("’", "'"))
    cleaned = re.sub(r"[\ufe0f\U0001f3fb-\U0001f3ff]", " ", cleaned)  # emoji modifiers
    # "go ahead and place the order" is one yes, not a yes plus an extra request.
    cleaned = re.sub(r"\band (?=(place|order|checkout|confirm)\b)", "", cleaned)
    return cleaned.split()


def is_affirmative(text: str) -> bool:
    """Strict on purpose: when unsure, it is NOT a yes (the model will simply ask again)."""
    if not text or "?" in text or any(e in text for e in _THUMBS_DOWN):
        return False
    words = _words(text)
    if not words:
        return any(e in text for e in _THUMBS_UP)
    if len(words) > _MAX_WORDS:
        return False
    if any(w in _BLOCKERS or any(ch.isdigit() for ch in w) for w in words):
        return False
    if " ".join(words) in _PHRASES:
        return True
    if not all(w in _YES for w in words):
        return False
    return any(w in _YES_ANCHORS for w in words)


def is_refusal(text: str) -> bool:
    """A plain "no": nothing to edit, the user just does not want the order placed."""
    if "?" in text:
        return False
    words = _words(text)
    if not words:
        return any(e in text for e in _THUMBS_DOWN)
    return all(w in _NO_WORDS for w in words) and any(w in _NO_ANCHORS for w in words)


@dataclass
class GateState:
    stage: str = "NONE"  # NONE | AWAIT_CONFIRM | CLEARED
    confirmation_id: str | None = None
    total: int | None = None
    requires_ack: bool = False
    ack_reasons: list[str] = field(default_factory=list)
    acked: bool = False
    asked: bool = False  # our fixed "place this order?" was the last thing said
    direct: bool = False  # this turn's yes answered it, so no model is needed
    warnings: list[str] = field(default_factory=list)
    junk_warning: bool = False
    replace_ok_for: str | None = None  # dish id the user agreed to switch buckets for
    conflict_dish: str | None = None
    pending_prefs: dict[str, Any] | None = None  # asked about, not yet agreed
    pending_changes: list[str] = field(default_factory=list)  # the same, in words
    prefs_cleared: bool = False  # the user said yes in this turn
    route: str = "both"  # tool groups of the last classified message
    group: bool = False  # the preview waiting for a yes is a group order
    split: list[str] = field(default_factory=list)  # "Name ₹N", for the group question

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> GateState:
        d = d or {}
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


DECLINED_REPLY = say("declined")
PREFERENCE_PROMPT = say("pref_prompt")
PREFERENCE_DECLINED_REPLY = say("pref_declined")
GROUP_DECLINED_REPLY = say("group_declined")
PREVIEWS = {"preview_order", "preview_group_order"}
PLACES = {"place_order", "place_group_order"}


def place_tool(state: GateState) -> str:
    return "place_group_order" if state.group else "place_order"


def order_question(
    state: GateState, *, with_warnings: bool, language: str = "english", spoken: bool = False
) -> str:
    """The one approval Genie asks for. Fixed text, so warnings cannot be left out."""
    lines = [f"⚠ {w}" for w in state.warnings] if with_warnings else []
    other = say("swap", language) if with_warnings and state.junk_warning else ""
    if state.group and with_warnings:
        lines.append(say("each_pays", language) + ", ".join(state.split))
    what = say("group_order" if state.group else "order", language)
    key = "ask_order_spoken" if spoken else "ask_order"
    lines.append(say(key, language, what=what, total=state.total, other=other))
    return "\n".join(lines)


def on_user_message(
    state: GateState,
    text: str,
    *,
    button_confirm: bool = False,
    via_voice: bool = False,
    language: str = "english",
) -> str | None:
    """Advance the gate for a new user message. May return a fixed reply that ends the turn
    (a "no" to the order or settings question, which must not depend on the LLM).

    A spoken yes is never consent: speech recognition can mishear, so ordering needs the button
    and loosening a setting needs typed text."""
    heard_yes = is_affirmative(text)
    yes = button_confirm or (heard_yes and not via_voice)
    asked, state.asked, state.direct = state.asked, False, False
    if state.stage == "AWAIT_ACK":  # saved by the earlier two-step flow
        state.stage = "AWAIT_CONFIRM"

    state.prefs_cleared = False
    if state.pending_prefs is not None:
        # The order button is consent to an order, never to a settings change.
        if not button_confirm and heard_yes:
            if via_voice:
                return say("type_to_change", language)
            state.prefs_cleared = True
            state.replace_ok_for = state.conflict_dish = None
            return None
        clear_pending(state)
        if not button_confirm and is_refusal(text):
            return say("pref_declined", language)

    # Agreement to drop the current bucket for another restaurant (not an order, so voice counts).
    agreed = button_confirm or heard_yes
    state.replace_ok_for = state.conflict_dish if (agreed and state.conflict_dish) else None
    if not agreed:
        state.conflict_dish = None

    if state.stage == "AWAIT_CONFIRM":
        if (asked or state.requires_ack) and is_refusal(text):
            reply = say("group_declined" if state.group else "declined", language)
            _reset_order_flow(state)
            return reply
        if yes:
            state.stage = "CLEARED"
            state.acked = True
            state.direct = asked or button_confirm
        elif heard_yes and via_voice:
            state.asked = asked
            return say("tap_to_order", language)
    return None


def clear_pending(state: GateState) -> None:
    state.pending_prefs = None
    state.pending_changes = []
    state.prefs_cleared = False


def on_turn_end(state: GateState) -> None:
    """Consent is single-turn: an unused yes does not carry over."""
    if state.stage == "CLEARED":
        state.stage = "AWAIT_CONFIRM"
    state.acked = False
    state.replace_ok_for = None


def on_tool_result(
    state: GateState, name: str, args: dict[str, Any], ok: bool, data: dict[str, Any]
) -> None:
    if name in PREVIEWS and ok:
        state.group = name == "preview_group_order"
        state.split = [f"{s['name']} ₹{s['amount']}" for s in data.get("shares") or []]
        state.stage = "AWAIT_CONFIRM"
        state.confirmation_id = data.get("confirmation_id")
        state.total = data.get("total")
        state.requires_ack = bool(data.get("requires_acknowledgement"))
        state.ack_reasons = list(data.get("acknowledgement_reasons") or [])
        state.warnings = [w["message"] for w in data.get("warnings") or []]
        state.junk_warning = any(r.startswith("JUNK_") for r in state.ack_reasons)
        state.acked = False
    elif name == "update_preferences" and ok:
        # The preview, and any yes to it, belonged to the old settings.
        if data.get("applied") or data.get("pending"):
            _reset_order_flow(state)
        clear_pending(state)
        if data.get("pending"):
            state.pending_prefs = dict(data.get("pending_arguments") or {})
            state.pending_changes = list(data["pending"])
    elif name == "add_to_group_cart" and ok:
        _reset_order_flow(state)
    elif name == "add_to_cart":
        if ok:
            _reset_order_flow(state)
            state.conflict_dish = None
        elif (data.get("error") or {}).get("code") == "CART_RESTAURANT_CONFLICT":
            state.conflict_dish = str(args.get("dish_id", "")).upper() or None
            _reset_order_flow(state)  # a "yes" now answers the bucket question, not the order
    elif (name in PLACES and ok) or (
        name in PLACES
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
    state.asked = state.direct = False
    state.warnings = []
    state.junk_warning = False
    state.group = False
    state.split = []


def check_tool_call(
    state: GateState, name: str, args: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return (possibly rewritten args, refusal-or-None) for a model-proposed tool call."""
    args = dict(args)
    if state.pending_prefs is not None and not state.prefs_cleared:
        return args, _refusal(
            "AWAITING_PREFERENCE_CONFIRMATION",
            "A settings change is waiting for the user's answer. Make no more tool calls.",
        )
    if name == "update_preferences":
        # Like acknowledge_warnings, the model can never set this itself.
        args["confirm_relaxation"] = state.prefs_cleared and args == {
            **(state.pending_prefs or {}),
            "confirm_relaxation": True,
        }
    elif name in PLACES:
        if state.stage != "CLEARED" or not state.confirmation_id:
            return args, _refusal(
                "USER_CONFIRMATION_REQUIRED",
                "The user has not said yes to the current order preview in their latest message. "
                "Show the bucket preview and ask: shall I place this order? Do not call place_order "
                "until they reply yes.",
            )
        if args.get("confirmation_id") != state.confirmation_id or name != place_tool(state):
            return args, _refusal(
                "CONFIRMATION_MISMATCH",
                "That confirmation_id is not the one the user approved. Use the id from the "
                "latest preview_order result.",
            )
        # The model can never self-acknowledge: only the user's yes sets this flag.
        args["acknowledge_warnings"] = bool(state.requires_ack and state.acked)
    elif name in PREVIEWS and state.stage == "CLEARED":
        # A fresh preview would discard the yes and make the user confirm all over again.
        return args, _refusal(
            "ALREADY_CONFIRMED",
            f"The user already said yes. Call {place_tool(state)} with "
            f"confirmation_id={state.confirmation_id}.",
        )
    elif name == "add_to_cart":
        wants_replace = bool(args.get("replace_cart"))
        if wants_replace and state.replace_ok_for != str(args.get("dish_id", "")).upper():
            args["replace_cart"] = False
    return args, None


def _refusal(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": {}}}
