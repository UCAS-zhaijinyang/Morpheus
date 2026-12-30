"""Search authorized working knowledge and rank source materials separately."""

import math
import re

from tinyrag.searcher.bm25_recall.rank_bm25 import BM25Okapi


RESOURCE_ID = re.compile(r"(?<![a-z0-9])r[0-9]{9}(?![a-z0-9])")


# A case ID identifies an object, not a reusable practice. Keep these rules
# separate from RAG, where the very same identifiers are exact search keys.
_MEMORY_ID = re.compile(
    r"(?<![a-z0-9])(?:r[0-9]+(?:@[0-9]+)?|[a-z]+-[0-9]+(?:-[a-z0-9]+)*)(?![a-z0-9])"
)
_MEMORY_WORD = re.compile(r"[a-z][a-z0-9]*|[\u3400-\u9fff]+")
# Small, inspectable domain vocabulary. No model, external index or stored case facts.
_CONCEPTS = (
    ("告警", "报警", "警报", "alert", "alarm"),
    ("时间窗", "时间段", "发生时段", "时段范围"),
    ("接入关系", "接入记录", "接入节点", "节点关系", "部署关系", "部署记录", "部署状态"),
    ("账期", "结算期", "结算周期", "计费周期", "billing"),
    ("监控升级", "升级通知", "升级公告", "升级组"),
    ("送达回执", "投递回执", "送达确认", "投递确认"),
    ("客户反馈", "用户反馈", "客户报障", "客户投诉"),
    ("去重", "重复反馈", "重复上报", "重复计数"),
    ("合并请求", "拉取请求", "pr"),
    ("回归验证", "回归测试", "regression"),
    ("生产环境", "线上环境", "正式环境"),
)


# Scheduling metadata and generic search instructions carry little topic information.
_NOISE = {"day", "rev", "项目", "经验", "相关", "查询", "流程", "记录", "情况"}


def _concepts(words):
    return {
        i
        for i, aliases in enumerate(_CONCEPTS)
        if any(alias == w if alias.isascii() else alias in w for alias in aliases for w in words)
    }


def recall_shared(memory, query):
    """Search a pre-authorized projection, scoring each note independently."""
    projects = memory.get("projects", {})
    query = query.casefold().strip()
    scopes = {team.casefold(): team for team in projects}
    if query in scopes:
        team = scopes[query]
        return [(team, note) for note in projects[team]]
    words = _MEMORY_WORD.findall(_MEMORY_ID.sub(" ", query))
    selected = {scopes[w] for w in words if w in scopes}
    words = list(
        dict.fromkeys(w for w in words if w not in scopes and w not in _NOISE and len(w) > 1)
    )
    if not words:
        return []

    notes = [(None, text) for text in memory["entries"]]
    for team in sorted(selected or projects):
        notes.extend((team, text) for text in projects[team])
    features = [(word, set(terms(word)), _concepts([word])) for word in words]
    ranked = []
    for team, text in notes:
        body = _MEMORY_ID.sub(" ", text.casefold())
        tokens = _MEMORY_WORD.findall(body)
        lexical, concepts = set(terms(body)), _concepts(tokens)
        scores = []
        for word, grams, topics in features:
            if word in tokens or (not word.isascii() and word in body):
                scores.append(1.0)
            else:
                overlap = len(grams & lexical) / len(grams)
                semantic = len(topics & concepts) / len(topics) if topics else 0
                scores.append(max(overlap, 0.85 * semantic))
        # Explicit scope supports a topical match but cannot create one by itself.
        if max(scores) > 0.5 and team in selected:
            scores.append(1.0)
        score = sum(scores) / len(scores)
        # A weak coincidence must not force a response. Prefer exact matches
        # and preserve publication order for ties, including on archive replay.
        if score > 0.5:
            ranked.append((score, (team, text)))
    ranked.sort(key=lambda hit: -hit[0])
    if ranked and ranked[0][0] == 1:
        return [note for score, note in ranked if score == 1]
    return [note for _, note in ranked]


def recall_keywords(memory, query, team, project_names):
    """Return None if a scoped keyword pass is inapplicable, or its actual matches."""
    if team not in memory["projects"]:
        return None
    words = set(_MEMORY_WORD.findall(_MEMORY_ID.sub(" ", query.casefold())))
    scopes = {name.casefold() for name in project_names}
    if (words & scopes) - {team.casefold()}:
        return None
    terms = {word for word in words - scopes - _NOISE if len(word) > 1}
    # A repeated or nested word cannot count twice. Skip overly broad keyword lists.
    if not 2 <= len(terms) <= 32:
        return None
    terms = [word for word in terms if not any(word != other and word in other for other in terms)]
    if len(terms) < 2:
        return None
    matches = []
    for scope, notes in ((None, memory["entries"]), (team, memory["projects"][team])):
        for note in notes:
            body = _MEMORY_ID.sub(" ", note.casefold())
            tokens = set(_MEMORY_WORD.findall(body))
            hits = sum(word in tokens if word.isascii() else word in body for word in terms)
            if hits >= 2:
                matches.append((scope, note))
    return matches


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
