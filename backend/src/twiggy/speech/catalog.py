"""Voices and languages of maya2-native (mirrors VOICES / LANG_NAMES in the TTS Space's app.py)."""

from __future__ import annotations

_MULTI = ["Ahana", "Vaidehi", "Malini", "Charvi", "Jahnavi", "Anirban", "Nakul", "Vasant",
          "Siddhant", "Satvik"]  # fmt: skip
GROUPS: list[tuple[str, str, list[str]]] = [
    ("multilingual", "English + Hindi (multilingual)", _MULTI),
    ("en_hi", "English + Hindi", ["Abhay", "Nivedita", "Shaunak", "Akshat", "Tanushree"]),
    ("en_hi_te", "English + Hindi + Telugu", ["Sreekar"]),
    ("en_ta", "English + Tamil (not trained on Hindi)", ["Kayal"]),
    ("hi_only", "Hindi only", ["Ritvik", "Ishwari", "Vrinda"]),
]
VOICES: list[str] = [v for _, _, names in GROUPS for v in names]
TTS_LANG = {"english": "en", "hinglish": "hi"}
# Fixed preview lines: cached on the server, so each voice costs GPU time once per restart.
PREVIEW_TEXT = {
    "english": "Hi, I am Genie. Tell me what you feel like eating today.",
    "hinglish": "Namaste, main Genie hoon. Bataiye, aaj aapka kya khaane ka mann hai?",
}


def canonical_voice(name: str) -> str | None:
    wanted = (name or "").strip().lower()
    return next((v for v in VOICES if v.lower() == wanted), None)
