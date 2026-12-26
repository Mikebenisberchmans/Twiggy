"""Turn a chat reply into speakable text, in chunks the TTS Space accepts. Chat text is unchanged."""

from __future__ import annotations

import re

MAX_CHARS = 1200  # the Space refuses longer text
MIN_WORDS = 3  # shorter prompts drift in voice identity

_EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f\u200d]")
_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")


def sanitize(text: str) -> str:
    t = re.sub(r"```.*?(```|$)", " ", text or "", flags=re.S)
    t = re.sub(r"`[^`\n]*`", " ", t)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)  # links keep their label
    t = re.sub(r"(https?://|www\.)\S*[^\s.,!?)]", " ", t)
    lines = []
    for line in t.splitlines():
        line = re.sub(r"^\s*(#{1,6}\s+|>\s*|[-*+•]\s+|\d+[.)]\s+)", "", line)
        if re.fullmatch(r"[\s|:\-*_=]*", line):  # table rules and dividers
            continue
        line = line.replace("**", "").replace("__", "").replace("|", ", ")
        line = re.sub(r"(?<!\w)[*_~]|[*_~](?!\w)", "", line)
        line = _EMOJI.sub(" ", line)
        line = re.sub(r"\s+", " ", line).strip(" ,")
        if line:
            lines.append(line if line[-1] in ".!?।,:;" else f"{line}.")
    return re.sub(r"\s+([.,!?])", r"\1", " ".join(lines))


def _pieces(text: str, limit: int) -> list[str]:
    out: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > limit:
            cut = sentence.rfind(", ", 0, limit) + 1 or sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            out.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            out.append(sentence)
    return out


def speech_chunks(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Whole sentences packed up to ``limit``. A bare fragment such as "OK." is not spoken."""
    clean = sanitize(text)
    if len(clean.split()) < MIN_WORDS:
        return []
    groups: list[list[str]] = []
    for piece in _pieces(clean, limit):
        if groups and len(" ".join([*groups[-1], piece])) <= limit:
            groups[-1].append(piece)
        else:
            groups.append([piece])
    # Do not end on a fragment: borrow the sentence before it.
    if len(groups) > 1 and len(" ".join(groups[-1]).split()) < MIN_WORDS and len(groups[-2]) > 1:
        moved = groups[-2][-1]
        if len(" ".join([moved, *groups[-1]])) <= limit:
            groups[-2].pop()
            groups[-1].insert(0, moved)
    return [" ".join(g) for g in groups]
