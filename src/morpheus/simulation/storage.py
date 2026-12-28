"""Durable company state and stable JSON encodings for replay."""

from hashlib import sha256
import json
from pathlib import Path
import sqlite3

COMPONENTS = {"Prompt", "RAG", "Skill", "Memory", "Tool"}


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def save_json(path, value):
    with Path(path).open("x", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        out.write("\n")


def copy_db(source, target=":memory:"):
    if target != ":memory:" and Path(target).exists():
        raise FileExistsError(target)
    db = sqlite3.connect(target)
    source.backup(db)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def addresses(db):
    return dict(db.execute("SELECT id,mailbox FROM employee"))


def state(db):
    return {
        k: json.loads(v)
        for k, v in db.execute("SELECT key,value FROM metadata WHERE key IN ('day','minute')")
    }


def set_clock(db, day, minute):
    require(
        type(day) is int and day > 0 and type(minute) is int and 0 <= minute < 1440,
        "invalid work clock",
    )
    prior = state(db)
    require((day, minute) >= (prior["day"], prior["minute"]), "clock went backwards")
    with db:
        db.executemany(
            "UPDATE metadata SET value=? WHERE key=?",
            [(encode(day), "day"), (encode(minute), "minute")],
        )


def service_data():
    """Initial read-only supplier content and the local repository seed."""
    path = Path(__file__).resolve().parents[3] / "config" / "simulation" / "service-data.json"
    return json.loads(path.read_bytes())
