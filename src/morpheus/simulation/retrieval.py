"""Search authorized working knowledge and rank source materials separately."""

import math
import re

from tinyrag.searcher.bm25_recall.rank_bm25 import BM25Okapi


RESOURCE_ID = re.compile(r"(?<![a-z0-9])r[0-9]{9}(?![a-z0-9])")


def recall_shared(memory, query):
    """Match all keywords within one visible note. Never pool evidence across projects."""
    words = query.strip().casefold().split()
    if not words:
        return []
    notes = [(None, text) for text in memory["entries"]]
    for team, entries in sorted(memory.get("projects", {}).items()):
        notes.extend((team, text) for text in entries)
    return [
        (team, text)
        for team, text in notes
        if all(word == team or word in text.casefold() for word in words)
    ]


def terms(text):
    # A reference can be next to CJK text without intervening whitespace.
    text = RESOURCE_ID.sub(r" \g<0> ", text.casefold())
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text)
    return [
        term
        for word in words
        for term in (
            [word]
            if word.isascii() or len(word) < 2
            else [word[i : i + 2] for i in range(len(word) - 1)]
        )
    ]


class ProjectBM25(BM25Okapi):
    """Retain Morpheus's positive IDF convention for its small project corpora."""

    def _calc_idf(self, frequencies):
        self.idf = {
            term: math.log1p((self.corpus_size - df + 0.5) / (df + 0.5))
            for term, df in frequencies.items()
        }


class TinyRagIndex:
    def __init__(self, documents):
        self.rows = list(documents)
        tokens = []
        for row in self.rows:
            words = terms(row["title"] + "\n" + row["text"])
            resource = row.get("resource", "").casefold()
            if RESOURCE_ID.fullmatch(resource) and resource not in words:
                words.append(resource)
            tokens.append(words)
        self.bm25 = ProjectBM25(tokens, k1=1.2) if any(tokens) else None

    def ranked(self, query):
        words = set(terms(query))
        references = {word for word in words if RESOURCE_ID.fullmatch(word)}
        scores = self.bm25.get_scores(sorted(words)) if self.bm25 else [0.0] * len(self.rows)
        # A named record narrows the search. A coincidental mention in a
        # different record does not make that record the requested source.
        hits = (
            (float(score), row)
            for score, row in zip(scores, self.rows)
            if not references or row.get("resource", "").casefold() in references
        )
        return sorted(hits, key=lambda hit: -hit[0])
