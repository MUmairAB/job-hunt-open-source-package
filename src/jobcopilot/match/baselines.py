"""Rank jobs by keyword overlap alone, as the evaluation's keyword-only baseline.

Each text becomes a TF-IDF vector over lowercase word tokens without common
English stop words: term frequency is sublinear (1 + ln count) and inverse
document frequency is ln((1 + N) / (1 + df)) + 1 over the given documents.
Scores are cosine similarities between the profile and each job.
"""

import math
import re
from collections import Counter
from collections.abc import Mapping

STOP_WORDS = frozenset(
    """a about above after again all also am an and any are as at be because been before being
    below between both but by can could did do does doing down during each few for from further
    had has have having he her here hers herself him himself his how i if in into is it its
    itself just me more most my myself no nor not now of off on once only or other our ours
    ourselves out over own same she should so some such than that the their theirs them
    themselves then there these they this those through to too under until up very was we were
    what when where which while who whom why will with would you your yours yourself
    yourselves""".split()
)
TOKEN = re.compile(r"[a-z0-9][a-z0-9+#]*")


def terms(text: str) -> list[str]:
    """Split text into lowercase tokens, keeping names such as C++ and C#."""
    return [token for token in TOKEN.findall(text.casefold()) if token not in STOP_WORDS]


def _vector(counts: Counter[str], idf: Mapping[str, float], default: float) -> dict[str, float]:
    weights = {
        term: (1 + math.log(count)) * idf.get(term, default) for term, count in counts.items()
    }
    norm = math.sqrt(sum(value * value for value in weights.values()))
    return {term: value / norm for term, value in weights.items()} if norm else {}


def tfidf_scores(query: str, documents: Mapping[int, str]) -> dict[int, float]:
    """Score each document by TF-IDF cosine similarity with the query."""
    counts = {key: Counter(terms(text)) for key, text in documents.items()}
    total = len(counts)
    frequency: Counter[str] = Counter()
    for document in counts.values():
        frequency.update(document.keys())
    idf = {term: math.log((1 + total) / (1 + df)) + 1 for term, df in frequency.items()}
    unseen = math.log(1 + total) + 1
    query_vector = _vector(Counter(terms(query)), idf, unseen)
    scores = {}
    for key, document in counts.items():
        vector = _vector(document, idf, unseen)
        scores[key] = sum(weight * vector.get(term, 0.0) for term, weight in query_vector.items())
    return scores
