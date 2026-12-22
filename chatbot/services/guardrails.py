"""Input/output hygiene. The real safety boundary is *tools*: the model can only act through
customer-scoped tool handlers, and state changes need a UI confirmation (see tools.py)."""
import re

MAX_USER_CHARS = 2000

# 13-19 digit runs (cards, possibly spaced/dashed) and "pin/password is X" style disclosures.
_CARD = re.compile(r'\b(?:\d[ -]?){13,19}\b')
_SECRET = re.compile(r'(?i)\b(pin|password|passcode|cvv|cvc)\b\s*(is|:|=)?\s*\S+')


def mask_pii(text: str) -> str:
    """Never persist card numbers / secrets typed into chat."""
    text = _CARD.sub('[card number removed]', text)
    return _SECRET.sub(lambda m: f'{m.group(1)} [removed]', text)


def clean_user_input(text: str) -> str:
    text = (text or '').replace('\x00', '').strip()
    return text[:MAX_USER_CHARS]


_ANGRY = re.compile(r'(?i)\b(scam|fraud|stole|useless|terrible|worst|rubbish|lawyer|sue|police|refund me now|'
                    r'unacceptable|furious|angry|never again)\b')


def sentiment_score(text: str) -> int:
    """Cheap heuristic; the model also decides on escalation. -2 = very negative."""
    hits = len(_ANGRY.findall(text))
    return -2 if hits >= 2 else (-1 if hits == 1 else 0)
