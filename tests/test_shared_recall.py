"""Shared experience retrieval stays scoped and distinct from exact document search."""

import pytest

from helpers import company_db
from morpheus.simulation.releases import release, visible_memory
from morpheus.simulation.retrieval import TinyRagIndex, recall_shared


def test_identifier_noise_and_paraphrase_find_reusable_advice():
    practice = "分析告警时需要同时核对时间窗与客户接入关系。"
    memory = {"entries": ["回执证明送达。"], "projects": {"ops": [practice]}}
    assert recall_shared(memory, "OPS 警报 时段范围 部署关系 TN-0981 GW-0981-X R010000017@3") == [
        ("ops", practice)
    ]
    assert recall_shared(memory, "FB-1012节点关系 AL-0881") == [("ops", practice)]
    assert recall_shared(memory, "ALARM") == [("ops", practice)]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "   ",
        "FB-1024 AL-0789",
        "ops R000000123@2",
        "TN-1000 GW-0003-R",
        "08:42 09:37",
        "设备采购",
        "ops 设备采购",
    ],
)
def test_no_fallback_on_missing_topic(query):
    memory = {"entries": ["送达回执"], "projects": {"ops": ["告警接入关系"]}}
    assert recall_shared(memory, query) == []


def test_partial_matches_are_ranked_without_pooling_words_across_notes():
    memory = {"entries": ["合并请求上做回归验证", "PR 回归验证", "回归测试", "合并请求"]}
    assert recall_shared(memory, "PR 回归测试") == [
        (None, "PR 回归验证"),
        (None, "合并请求上做回归验证"),
    ]
    memory["entries"].append("PR 回归测试")
    assert recall_shared(memory, "PR 回归测试") == [(None, "PR 回归测试")]


def test_topic_and_scope_rechecked_after_revocation():
    with company_db() as db:
        definition = release(db)["components"]["Memory"]["definition"]

        def lookup(query):
            return recall_shared(visible_memory(db, "beng-6", definition), query)

        assert lookup("release 第3期 report_period 验收")[0][0] == "release"
        assert lookup("release 合并请求")[0][0] == "release"
        assert lookup("用户反馈 重复上报") == []
        db.execute("DELETE FROM group_member WHERE uid='beng-6' AND team='release'")
        assert lookup("合并请求") == []
        assert lookup("投递确认")[0][0] is None


def test_memory_id_normalization_does_not_widen_document_search():
    note = "R010000017@1 告警处理经验"
    assert recall_shared({"entries": [note]}, "R010000017@1") == []
    index = TinyRagIndex(
        [
            dict(title="告警", text=note, resource="R010000017"),
            dict(title="告警", text=note, resource="R010000018"),
        ]
    )
    assert [r["resource"] for _, r in index.ranked("R010000017@1 告警")] == ["R010000017"]
