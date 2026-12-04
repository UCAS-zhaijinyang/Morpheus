"""Card-scoped indexes using the retrieval components from wdndev/tiny-rag."""
from collections import defaultdict
from tempfile import TemporaryDirectory
from threading import Lock
import math
import re

from tinyrag.searcher.bm25_recall.rank_bm25 import BM25Okapi


def terms(text):
    return re.findall(r"[^\W_]+", text.casefold())


class WorkCardBM25(BM25Okapi):
    """Retain Morpheus's positive IDF convention for its small card-scoped corpora."""
    def _calc_idf(self, frequencies):
        self.idf = {term: math.log1p((self.corpus_size - df + 0.5) / (df + 0.5))
                    for term, df in frequencies.items()}


class TinyRagIndex:
    def __init__(self, documents, *, hybrid_models=None):
        self.rows = list(documents)
        texts = [row["title"] + "\n" + row["text"] for row in self.rows]
        self.searcher = None
        if hybrid_models is None:
            tokens = [terms(text) for text in texts]
            self.bm25 = WorkCardBM25(tokens, k1=1.2) if any(tokens) else None
        else:
            from tinyrag.searcher.searcher import Searcher
            # Distinct editions may have identical text. Keep their metadata separate.
            self.positions = defaultdict(list)
            for index, text in enumerate(texts):
                self.positions[text].append(index)
            self.lock = Lock()
            with TemporaryDirectory(prefix="morpheus-tinyrag-") as path:
                self.searcher = Searcher(*hybrid_models, device="cpu", base_dir=path)
                self.searcher.build_db(texts)

    def ranked(self, query):
        if self.searcher is None:
            scores = self.bm25.get_scores(sorted(set(terms(query)))) if self.bm25 else [0.] * len(self.rows)
            pairs = zip(map(float, scores), self.rows)
        else:
            # Request every candidate within the card so scenario rank shifts can
            # precede the final top-three selection. Upstream FAISS pads short lists.
            with self.lock:
                hits = self.searcher.search(query, top_n=len(self.rows))
            by_index = {i: float(score) for score, text in hits for i in self.positions[text]}
            pairs = [(by_index[i], row) for i, row in enumerate(self.rows)]
        ranked = sorted(pairs, key=lambda hit: -hit[0])
        # The audit schema records nonnegative scores. An additive shift keeps rank.
        floor = min(0., ranked[-1][0])
        return [(score - floor, row) for score, row in ranked]

