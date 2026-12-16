"""Business rules enforced in code (never left to the AI's judgement)."""
OFFER_TTL_HOURS = 24


def max_discount(price) -> int:
    """Largest discount in rupees the AI may grant on a course: <400 -> 50, <800 -> 100, else 0."""
    if price is None:
        return 0
    p = float(price)
    if p < 400:
        return 50
    if p < 800:
        return 100
    return 0


_HING = ("hai", "hain", "kya", "kaise", "nahi", "nhi", "mujhe", "chahiye", "karo", "karna", "batao", "bataiye",
         "kitna", "kitne", "ka ", "ki ", "ke ", "mera", "meri", "aap", "tum", "kab", "kyun", "abhi", "sir", "bhai",
         "paisa", "kharid", "wala", "wali", "samajh", "thoda", "accha", "theek", "dijiye", "milega")


def is_hinglish(text: str) -> bool:
    t = f" {(text or '').lower()} "
    if any("\u0900" <= ch <= "\u097f" for ch in t):
        return True
    return sum(1 for w in _HING if f" {w.strip()} " in t or (w.endswith(" ") and w in t)) >= 1
