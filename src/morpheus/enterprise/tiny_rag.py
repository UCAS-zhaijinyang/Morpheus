"""Rank accessible project materials with the pinned tiny-rag implementation."""

import math
import re

from tinyrag.searcher.bm25_recall.rank_bm25 import BM25Okapi


def terms(text):
    return re.findall(r"[^\W_]+", text.casefold())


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
        tokens = [terms(row["title"] + "\n" + row["text"]) for row in self.rows]
        self.bm25 = ProjectBM25(tokens, k1=1.2) if any(tokens) else None

    def ranked(self, query):
        scores = (
            self.bm25.get_scores(sorted(set(terms(query))))
            if self.bm25
            else [0.0] * len(self.rows)
        )
        return sorted(zip(map(float, scores), self.rows), key=lambda hit: -hit[0])
