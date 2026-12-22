"""Lightweight retrieval over KnowledgeDocument. The corpus is a few dozen policy pages, so
token-overlap scoring in Python is plenty, DB-agnostic and has no embedding cost. Swap
`search()` for pgvector later without touching callers."""
import math
import re
from collections import Counter

from chatbot.models import KnowledgeDocument

_TOKEN = re.compile(r'[a-z0-9]+')
_STOP = {'the', 'a', 'an', 'is', 'are', 'to', 'of', 'and', 'or', 'for', 'in', 'on', 'my', 'i', 'do', 'can',
         'how', 'what', 'when', 'it', 'you', 'your', 'me', 'be', 'at', 'if', 'with'}


def _tokens(text):
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def search(query: str, k: int = 3):
    docs = list(KnowledgeDocument.objects.filter(is_active=True))
    q = Counter(_tokens(query))
    if not q or not docs:
        return []
    df = Counter()
    toks = {}
    for d in docs:
        toks[d.pk] = Counter(_tokens(f'{d.title} {d.title} {d.body}'))
        df.update(toks[d.pk].keys())
    n = len(docs)
    scored = []
    for d in docs:
        tf = toks[d.pk]
        length = sum(tf.values()) or 1
        score = sum((tf[t] / length) * math.log(1 + n / df[t]) for t in q if t in tf)
        if score > 0:
            scored.append((score, d))
    scored.sort(key=lambda x: -x[0])
    return [{'title': d.title, 'url': d.url, 'content': d.body[:1800]} for _, d in scored[:k]]
