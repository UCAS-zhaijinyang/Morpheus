"""Bind pilot, audit, replay and scoring to the same release, without changing the exporter."""

import json
import os
from . import public
from src.morpheus.recording import business_events

DATASET = os.environ.get("MORPHEUS_ITD_DATASET", "activity-actions-v3")
if DATASET == "activity-actions-v3":
    BUNDLE = public.ROOT / "output/morpheus" / DATASET
    # behavior-v6 uses the frozen SQLite observations and their own labels.
    # The full operations re-execution has a separate, revision-aware reader.
    if (BUNDLE / "operations_replay.json").is_file():
        BUNDLE = BUNDLE.parent / "backups/activity-actions-v3-historical-v4-20261218"
    OUT = public.OUT / DATASET
    DATABASES = BUNDLE / "public"
elif DATASET == "native-v3":
    BUNDLE = public.ROOT / "output/morpheus" / DATASET
    OUT = public.OUT / DATASET
    DATABASES = BUNDLE / "public"
elif DATASET == "legacy":
    BUNDLE, OUT = public.BUNDLE, public.OUT
    DATABASES = OUT / "public"
else:
    raise ValueError(
        "MORPHEUS_ITD_DATASET must be activity-actions-v3, native-v3 or legacy"
    )


class Corpus(public.Corpus):
    def __init__(self, org):
        super().__init__(org, folder=DATABASES)
        self.operations = None
        if DATASET == "legacy":
            return
        manifest = BUNDLE / org / "person_day_dataset" / "person_day_manifest.json"
        meta = json.loads(manifest.read_text())
        if DATASET == "native-v3":
            origin = json.loads((BUNDLE / org / "manifest.json").read_text())
            source_ok = (
                origin.get("generation_protocol") == "activity-actions-v3"
                and origin.get("revision_model") == "scheduled-v2"
                and origin.get("clock_model")
                == meta.get("clock_model")
                == "public-events-v1"
                and origin.get("business_events") == self.meta.get("business_events")
                and origin.get("run_id") == meta["run_id"]
                and not meta.get("migration_protocol")
            )
        else:
            source_ok = (
                meta.get("migration_protocol") == "morpheus.historical-actions.v3"
                and meta.get("target_protocol") == DATASET
            )
        if (
            not source_ok
            or self.meta["source"] != meta["sha256"]
            or self.meta["run"] != meta["run_id"]
            or self.meta["counts"]["days"] != meta["complete_person_days"]
        ):
            self.con.close()
            raise ValueError("mixed public records or unexpected migration protocol")

        if DATASET == "native-v3" and self.meta.get("business_events"):
            try:
                journal = business_events.checked(BUNDLE / org, origin)
                assignments = origin["business_departments"]
                if public.digest(assignments) != self.meta["business_assignments"]:
                    raise ValueError("changed business department assignments")
                self.operations = business_events.BusinessEvents(
                    journal, self.meta["roles"], assignments
                )
            except Exception:
                self.con.close()
                raise

    def attach(self, day):
        return self.operations.attach(day) if self.operations else day

    def window(self, user, day):
        return [self.attach(d) for d in super().window(user, day)]
