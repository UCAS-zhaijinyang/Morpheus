import json

import pytest

from morpheus.cli.runner import main
from morpheus.enterprise.tiny_rag import TinyRagIndex
from morpheus.planning.inputs import read_profiles, read_schedule


@pytest.mark.parametrize("horizon", [False, True])
def test_entry_points_reject_retired_executor(horizon):
    with pytest.raises(SystemExit) as error:
        main(["--legacy"], horizon=horizon)
    assert error.value.code == 2


def test_schedule_cannot_be_taken_from_a_different_day(tmp_path):
    path = tmp_path / "work.json"
    rows = [{"Activity": "Review", "Time": "12:00"}]
    path.write_text(json.dumps({"Monday": rows}))
    assert read_schedule(path, "Monday") == rows
    with pytest.raises(ValueError, match="Tuesday"):
        read_schedule(path, "Tuesday")
    path.write_text(json.dumps([{"Activity": "Review"}]))
    with pytest.raises(ValueError, match="Time"):
        read_schedule(path, "Monday")


def test_profile_id_must_match_file(tmp_path):
    path = tmp_path / "bob.jsonc"
    path.write_text('{id:"bob", // member\n}')
    assert read_profiles(tmp_path, None) == [{"id": "bob"}]
    path.write_text('{id:"alice"}')
    with pytest.raises(ValueError, match="filename"):
        read_profiles(tmp_path, None)


def test_tinyrag_preserves_equal_editions_and_empty_corpus():
    assert TinyRagIndex([]).ranked("test") == []
    rows = [{"title": "Review", "text": "Budget", "id": i} for i in (1, 2)]
    index = TinyRagIndex(rows)
    pairs = index.ranked("budget")
    assert pairs[0][0] == pairs[1][0] > 0
    assert [row for _, row in pairs] == rows
    assert all(score == 0 for score, _ in index.ranked("absent"))
