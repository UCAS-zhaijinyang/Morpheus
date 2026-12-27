"""Observe committed component editions. History never changes what an agent reads."""

from dataclasses import dataclass
from hashlib import sha256
import json


@dataclass(frozen=True)
class Version:
    publication: str
    revision: int
    expires: int
    fields: dict
    origins: dict


def _fields(data):
    # Compare observable content, not routing, retrieval topics or source metadata.
    # Structured steps are compared in order. A title change is not a change of body.
    return {
        k: sha256(
            json.dumps(data[k], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        for k in ("text", "steps", "alias", "recipient")
        if k in data
    }


class ComponentHistory:
    """Keep one timeline per audience. Equality alone does not establish intent."""

    def __init__(self):
        self.heads = {}
        self.seen = {}

    def observe(self, event, day):
        if event["action"] != "publish" or event["data"].get("status") != "ok":
            return None
        data, entity, trace = event["data"], event["entity"], event["trace"]
        if "audience_type" not in data:
            return None
        scope = (
            trace["organization_id"],
            entity["entity_type"],
            entity["entity_id"],
            data["audience_type"],
            data["audience"],
        )
        ref = event["ref"]
        prior = self.heads.get(scope)
        fields = _fields(data)
        signature = tuple(sorted(fields.items()))
        active = prior is not None and day < prior.expires
        if not active:
            self.seen[scope] = {}
        earlier = self.seen[scope].get(signature)
        retained = {
            k: prior.origins[k]
            for k, value in fields.items()
            if active and prior.fields.get(k) == value
        }
        restored = None
        if not prior:
            transition = "created"
        elif not active:
            transition = "after_expiry"
        elif fields == prior.fields:
            transition = "retained"
        elif earlier is not None:
            transition, restored = "restored", earlier
        elif retained:
            transition = "partially_changed"
        else:
            transition = "replaced"
        origins = {k: retained.get(k, ref) for k in fields}
        current = Version(
            ref, entity["revision"], day + data["valid_workdays"], fields, origins
        )
        self.heads[scope] = current
        self.seen[scope][signature] = ref
        return dict(
            organization_id=trace["organization_id"],
            trace_id=trace["trace_id"],
            publication=ref,
            editor=trace["employee_id"] if event["service"] == "employee" else None,
            entity_id=entity["entity_id"],
            entity_type=entity["entity_type"],
            revision=current.revision,
            resource=data["resource"],
            resource_revision=data["resource_revision"],
            audience_type=data["audience_type"],
            audience=data["audience"],
            day=day,
            expires_before_day=current.expires,
            transition=transition,
            previous_publication=prior.publication if prior else None,
            previous_revision=prior.revision if prior else None,
            changed_fields=sorted(fields.keys() - retained.keys()),
            removed_fields=sorted(prior.fields.keys() - fields.keys())
            if active
            else [],
            field_origins=origins,
            restored_from=restored,
        )
