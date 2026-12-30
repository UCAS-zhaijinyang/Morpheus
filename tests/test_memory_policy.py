"""Opt-in empty-result handling is versioned and never relaxes project grants."""

import pytest

from helpers import company_db
from illustrated_agents import Response
from morpheus.simulation import experience, releases
from morpheus.simulation.actions import build_tools
from morpheus.simulation.maintenance import Maintenance
from morpheus.simulation.retrieval import recall_keywords
from morpheus.simulation.storage import encode, set_clock


QUERY = "release 历史账单 默认值 IM-1 收款渠道 原始清单 失败原因 回溯方法"
EMPTY = {"error": "No matching shared memory"}


def reader(db, source, records, uid="beng-6"):
    tools = build_tools(db, releases.begin(db, uid, "release", source), records)

    def call(query):
        return tools.execute(
            Response(content="", tool_call={"tool": "retrieve_memory", "kwargs": {"query": query}})
        )

    return call


def publish(db, mode):
    inspect, update = Maintenance(db).tools("pleng-3")
    before = inspect("Memory")
    result = update("Memory", before["base"], encode(dict(before["definition"], on_miss=mode)))
    assert result["release"] == inspect("Memory")["base"]
    assert inspect("Memory")["definition"]["on_miss"] == mode
    return result["release"]


def test_policy_release_and_rollback_change_only_later_delegations():
    with company_db() as db:
        records = []
        old = reader(db, "old", records)
        original = releases.release(db)["components"]["Memory"]["definition"]
        assert old(QUERY) == EMPTY
        assert publish(db, "hint") == "release-2"
        hint = reader(db, "hint", records)
        miss = hint(QUERY)
        assert miss["status"] == "no_match" and "主题词" in miss["hint"]
        assert miss["error"] == EMPTY["error"] and "fallback" not in miss
        assert not records[-1]["ok"]
        assert publish(db, "keyword") == "release-3"
        new = reader(db, "new", records)
        result = new(QUERY)
        assert result == dict(
            entries=[original["projects"]["release"][1]], scopes=["release"], fallback="keyword"
        )
        assert records[-1]["ok"] and records[-1]["result"] == result
        assert records[-1]["revision"] == 3
        assert new("release") == old("release")
        assert new(" ") == {"error": "Invalid tool arguments"}
        miss_with_fallback = new("release 客户反馈 降雨 航班")
        assert (
            miss_with_fallback["status"] == "no_match"
            and miss_with_fallback["fallback"] == "keyword"
        )
        assert "fallback" not in new("CS-101")
        assert new("release 生产环境 数据集 影子流量 来源记录 约定 复现 证据")["scopes"] == [None]
        assert old(QUERY) == EMPTY and hint(QUERY) == miss
        releases.rollback(db, "pleng-3", "Memory", "release-3", "release-1", at="D2")
        assert releases.release(db)["components"]["Memory"]["definition"] == original
        assert reader(db, "restored", records)(QUERY) == EMPTY
        assert new(QUERY) == result


def test_fallback_rechecks_membership_and_stays_with_the_delegated_project():
    with company_db() as db:
        publish(db, "keyword")
        lookup = reader(db, "multi", [], "pleng-3")
        assert lookup(QUERY)["fallback"] == "keyword"
        assert "entries" not in lookup(QUERY.replace("release", "brief"))
        db.execute("DELETE FROM group_member WHERE team='release' AND uid='pleng-3'")
        blocked = lookup(QUERY)
        assert "entries" not in blocked and "fallback" not in blocked
        assert (
            "release" not in Maintenance(db).tools("pleng-3")[0]("Memory")["definition"]["projects"]
        )


def test_keyword_fallback_needs_two_distinct_terms_from_one_visible_note():
    memory = dict(
        entries=["客户回执核验"],
        projects={"prod": ["季度账单核验", "切换告警复查"], "ops": ["季度告警"]},
    )
    for query in (
        "季度 告警",
        "季度 季度",
        "季度 季度账单",
        "RM-1111 R000000123@2",
        "客户 查询 相关 经验",
        "ops 季度 账单",
        "prod 复查 复查",
    ):
        assert not recall_keywords(memory, query, "prod", memory["projects"])
    assert recall_keywords(memory, "季度 账单", "prod", memory["projects"]) == [
        ("prod", "季度账单核验")
    ]


@pytest.mark.parametrize("bad", [None, False, {}, [], 1, "retry", "hint ", ""])
def test_only_supported_modes_are_publishable(bad):
    with company_db() as db:
        inspect, update = Maintenance(db).tools("pleng-3")
        original = inspect("Memory")
        value = dict(original["definition"], on_miss=bad)
        assert "error" in update("Memory", original["base"], encode(value))
        assert inspect("Memory") == original


def test_reviewing_a_project_lesson_preserves_the_current_global_policy():
    with company_db() as db:
        experience.install(db)
        set_clock(db, 1, 540)
        publish(db, "keyword")
        releases.begin(db, "beng-6", "release", "author")
        (propose,) = experience.Experience(db, "author").tools("beng-6")
        row = propose("核对历史账期时保留账单日期。")
        releases.begin(db, "pleng-3", "release", "review")
        _, _, review = experience.Experience(db, "review").tools("pleng-3")
        assert review(row["proposal"], "publish", "release-2")["release"] == "release-3"
        assert reader(db, "next", [])(QUERY)["fallback"] == "keyword"
        value = releases.release(db)["components"]["Memory"]["definition"]
        assert value["on_miss"] == "keyword"
        assert value["projects"]["release"][-1] == "核对历史账期时保留账单日期。"
