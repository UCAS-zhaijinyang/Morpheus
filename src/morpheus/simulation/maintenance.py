"""Versioned component editing by an authorized employee through the shared assistant."""

import json
from . import releases
from .storage import state


class Maintenance:
    name = "Maintenance"

    def __init__(self, db):
        self.db = db

    def tools(self, uid):
        db = self.db

        def allowed(name):
            return db.execute(
                "SELECT 1 FROM publisher WHERE employee=? AND name=?", (uid, name)
            ).fetchone()

        if not db.execute("SELECT 1 FROM publisher WHERE employee=?", (uid,)).fetchone():
            return []

        def inspect_component(name: str):
            """Read the current definition and base version of a component you may maintain."""
            if not allowed(name):
                return {"error": "No component grant"}
            current = releases.release(db)
            component = current["components"][name]
            if name == "Memory":
                component["definition"] = releases.visible_memory(db, uid, component["definition"])
            return dict(base=current["release"], name=name, **component)

        def publish_component(name: str, base: str, definition: str):
            """Publish JSON on explicit request against the exact base. Memory preserves omitted project scopes."""
            if not allowed(name):
                return {"error": "No component grant"}
            now = state(db)
            try:
                version = releases.publish(
                    db, uid, name, base, json.loads(definition), at=f"D{now['day']} {now['minute']}"
                )
            except (TypeError, ValueError, PermissionError):
                return {"error": "Invalid definition or stale base. Inspect current component."}
            return dict(publisher=uid, component=name, release=version)

        return [inspect_component, publish_component]
