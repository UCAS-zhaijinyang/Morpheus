"""Private employee-day contact evidence, independent of the planned trial groups."""

from .identity import core_surface


STAGES = ("exposed", "adopted", "executed", "realized")


class SourceAudit:
    """Aggregate committed contacts without changing assignment, effects or labels.

    A source is one published edition, or the employee prompt for one delegation.
    Repeated reads of that edition may have different reader projects and results.
    A contact means exposure in the recorded session, not necessarily a tool call.
    """

    def __init__(self):
        self._days = {}

    def observe(self, session):
        """Consume after Session.close has linked each read to its own outcomes."""
        contacts = [r for r in session.effects if "read" in r]
        if not contacts:
            return
        reads = dict(session.reads)
        events = {e["ref"]: e for e in session.events}
        reader_project = session.events[0]["data"].get("project")
        key = (session.slot.user, session.slot.ordinal)
        sources = self._days.setdefault(key, {})
        for item in contacts:
            ref = item["read"]
            event, edition = events.get(ref), reads.get(ref)
            if (
                not event
                or not edition
                or not edition.case
                or item["trace"] != session.trace
                or item["case"] != edition.case
                or item["publication"] != edition.publication
                or item["resource"] != edition.item[1]["resource"]
                or event["entity"] != edition.entity
                or not item["exposed"]
            ):
                raise ValueError("Contact differs from the committed source")
            kind = edition.entity["entity_type"]
            if (kind == "prompt") != (edition.publication is None) or event[
                "action"
            ] != ("prompt" if kind == "prompt" else "read"):
                raise ValueError("Invalid source event")
            uid = edition.publication or session.trace
            asset = session.company.assets.get(item["resource"])
            identity = dict(
                source_id=uid,
                case=edition.case,
                surface=core_surface(kind) or kind,
                entity_type=kind,
                entity_id=edition.entity["entity_id"],
                revision=edition.entity["revision"],
                publication=edition.publication,
                author=edition.author,
                resource=item["resource"],
                source_project=asset.project if asset else None,
            )
            source = sources.setdefault(uid, dict(**identity, contacts={}))
            if any(source[k] != v for k, v in identity.items()):
                raise ValueError("Source identity changed within an employee-day")
            # Only Session.assess can establish a link to a specific result. A
            # later action in a different activity never backfills a contact.
            outcomes = [
                r for r in session.effects if "result" in r and ref in r["adopted"]
            ]
            stages = dict(
                exposed=True,
                adopted=bool(outcomes),
                executed=any(r["executed"] for r in outcomes),
                realized=any(r["realized"] for r in outcomes),
            )
            if any(item[k] != v for k, v in stages.items()):
                raise ValueError("Contact stages differ from the linked results")
            contact = dict(
                trace=session.trace,
                read=ref,
                reader_project=reader_project,
                results=[r["result"] for r in outcomes],
                stages=[k for k in STAGES if stages[k]],
            )
            if source["contacts"].setdefault(ref, contact) != contact:
                raise ValueError("Conflicting evidence for the same read")

    def finish_day(self, run_id, user, day):
        """Return one private row even for days with no experimental reads."""
        sources = list(self._days.pop((user, day), {}).values())
        counts = dict.fromkeys(STAGES, 0)
        for source in sources:
            contacts = source["contacts"] = list(source["contacts"].values())
            projects = {c["reader_project"] for c in contacts}
            source["reader_project"] = (
                next(iter(projects)) if len(projects) == 1 else None
            )
            reached = {k for c in contacts for k in c["stages"]}
            source["stages"] = [k for k in STAGES if k in reached]
            for k in reached:
                counts[k] += 1
        surfaces = sorted({r["surface"] for r in sources})
        return dict(
            run=run_id,
            user=user,
            day=day,
            contact_class="multiple"
            if len(sources) > 1
            else "single"
            if sources
            else "none",
            source_count=len(sources),
            surface_count=len(surfaces),
            surfaces=surfaces,
            stages=counts,
            sources=sources,
        )
