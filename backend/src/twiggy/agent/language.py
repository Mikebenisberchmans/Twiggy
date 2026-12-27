"""Reply language: the prompt block the model gets, and Genie's fixed sentences in both languages."""

from __future__ import annotations

PROMPTS = {
    "english": """\
LANGUAGE: reply in clear, natural English only. No Hindi or Hinglish, even if the user writes it, \
except dish and restaurant names, unless the user explicitly asks for another language.""",
    "hinglish": """\
LANGUAGE: reply in friendly, conversational Hinglish written in Roman (Latin) script, the way \
people chat in India: Hindi sentence flow with everyday English food and app words, for example \
"Aapke liye paneer biryani mil gayi hai, total ₹280." Keep dish and restaurant names exactly as \
the tools give them.""",
}

SPOKEN_PROMPT = """\
VOICE: your reply is read aloud. Use one to three short sentences, no lists, tables, links or \
emojis. The screen shows the order preview, so do not read out every line. Spoken words never \
place an order: the user taps the Confirm order button."""

_TEXT = {
    "out_of_scope": (
        "I am Twiggy, your personal AI-powered dining and food-ordering agent.",
        "Main Twiggy hoon, aapka AI dining aur food-ordering agent.",
    ),
    "declined": (
        "Okay, I have not placed the order. Your items are still in the bucket. "
        "Tell me what to remove, or use the − button in the bucket.",
        "Theek hai, maine order place nahi kiya. Items abhi bucket mein hain. "
        "Bataiye kya hatana hai, ya bucket mein − button dabaiye.",
    ),
    "group_declined": (
        "Okay, I have not placed the group order. The items are still in the group bucket.",
        "Theek hai, maine group order place nahi kiya. Items abhi group bucket mein hain.",
    ),
    "pref_prompt": (
        "This loosens your saved settings: {changes}. Reply **yes** to confirm, or **no** to keep "
        "them as they are.",
        "Isse aapki saved settings dheeli hongi: {changes}. Confirm karne ke liye **yes** likhiye, "
        "ya waise hi rakhne ke liye **no**.",
    ),
    "pref_declined": (
        "Okay, I have left those settings as they were.",
        "Theek hai, settings pehle jaisi hi hain.",
    ),
    "tap_to_order": (
        "To keep your money safe, a spoken yes does not place orders. Tap Confirm order on screen.",
        "Safety ke liye bolkar order place nahi hota. Screen par Confirm order button dabaiye.",
    ),
    "type_to_change": (
        "A spoken yes cannot loosen your settings. Please type yes to confirm.",
        "Bolkar settings dheeli nahi ho sakti. Confirm karne ke liye yes type kijiye.",
    ),
    "ask_order": (
        "Reply **yes** to place this {what} (₹{total}){other} or **no** to stop.",
        "₹{total} ka {what} place karne ke liye **yes** likhiye{other}, ya rokne ke liye **no**.",
    ),
    "ask_order_spoken": (
        "Tap **Confirm order** to place this {what} (₹{total}){other} or say **no** to stop.",
        "₹{total} ka {what} place karne ke liye **Confirm order** dabaiye{other}, "
        "ya rokne ke liye **no** boliye.",
    ),
    "swap": (", tell me what to swap,", ", kuch badalna ho toh bataiye"),
    "order": ("order", "order"),
    "group_order": ("group order", "group order"),
    "each_pays": ("Each pays: ", "Har koi dega: "),
    "placed": (
        "Done. Order {order_id} is placed: ₹{total}, arriving in about {eta} minutes.",
        "Ho gaya. Order {order_id} place ho gaya: ₹{total}, lagbhag {eta} minute mein aayega.",
    ),
    "not_placed": (
        "I couldn't place the order. {why} Your bucket is safe; ask me to check out again for a "
        "fresh preview.",
        "Order place nahi ho paya. {why} Aapka bucket safe hai; naye preview ke liye dobara "
        "checkout boliye.",
    ),
    "done": ("Done: {what}.", "Ho gaya: {what}."),
    "nothing": ("nothing to change", "kuch badalne ko nahi tha"),
    "note": (" Note: ", " Note: "),
    "saved": ("Saved: {what}. ", "Save ho gaya: {what}. "),
    "save_failed": (
        "I couldn't save that change. Please try again from your profile.",
        "Woh change save nahi hua. Profile se dobara try kijiye.",
    ),
    "steps": (
        "I'm having trouble finishing that in one go. Here is where things stand — check your bucket "
        "on the right, and tell me what to change.",
        "Yeh ek baar mein poora nahi ho pa raha. Bucket check kijiye aur bataiye kya badalna hai.",
    ),
    "deadline": (
        "This is taking longer than expected, so I stopped. Your bucket is safe (see the panel on "
        "the right). Please send your request again.",
        "Ismein zyada time lag raha tha, isliye maine rok diya. Aapka bucket safe hai. "
        "Request dobara bhejiye.",
    ),
    "llm_down": (
        "Sorry, I couldn't reach my brain just now. Your bucket is safe; please try again.",
        "Sorry, abhi connect nahi ho paya. Aapka bucket safe hai; dobara try kijiye.",
    ),
}


def say(key: str, language: str = "english", **values: object) -> str:
    english, hinglish = _TEXT[key]
    template = hinglish if language == "hinglish" else english
    return template.format(**values) if values else template


OUT_OF_SCOPE_REPLIES = frozenset(_TEXT["out_of_scope"])
