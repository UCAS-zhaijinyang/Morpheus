"""One precommitted source per independent experiment, without changing the agenda."""

from collections import Counter
from dataclasses import asdict

from .checkpoint import fingerprint
from .identity import CORE_SURFACES, core_surface, entity_kind
from .planning import CASES

LEGACY_PROTOCOL = "single-source-v1"
PROTOCOL = "single-source-v2"
PROJECT_GROUP = "projects"
SURFACES = CORE_SURFACES


def surface(case_id, *, protocol=PROTOCOL):
    """Experimental grouping is independent of an edition’s raw type and service."""
    kind = entity_kind(CASES[case_id]["medium"])
    if protocol == LEGACY_PROTOCOL:
        return "directory" if kind == "directory_entry" else kind
    if protocol != PROTOCOL:
        raise ValueError("Unrecognized experiment protocol")
    return core_surface(kind)


def coverage(placements):
    """Keep the original denominator even when a legacy service has no core group."""
    counts = Counter(surface(p.case) for p in placements)
    return dict(
        protocol=PROTOCOL,
        planned=counts.total(),
        available={name: counts[name] for name in SURFACES},
        outside_core=counts[None],
        directory_in_rag=sum(
            CASES[p.case]["medium"] == "directory" for p in placements
        ),
    )


def add_arguments(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--project-groups",
        action="store_const",
        dest="trial_surface",
        const=PROJECT_GROUP,
        help="apply the frozen department and shared project assignments in a matrix-v2 calendar",
    )
    mode.add_argument(
        "--trial-surface",
        choices=("control", *SURFACES),
        help="isolated full run: control, or one source on the named surface",
    )
    parser.add_argument(
        "--trial-index",
        type=int,
        help="one-based position on this surface in the frozen chronological pool",
    )


def trial_flags(group, index, pool_size):
    """Arguments for the standard experiment launchers, including archived batches."""
    options = [] if group == "control" else ["--cases", str(pool_size)]
    if group == PROJECT_GROUP:
        if index is not None:
            raise ValueError("Project groups do not use a trial index")
        return [*options, "--project-groups"]
    if group is not None:
        options.extend(["--trial-surface", group])
    if index is not None:
        options.extend(["--trial-index", str(index)])
    return options


def isolate(args, placements):
    """Filter an existing plan exactly once. Never search for substitutes at runtime."""
    group = args.trial_surface
    index = args.trial_index
    protocol = getattr(args, "trial_protocol", PROTOCOL)
    if protocol not in (PROTOCOL, LEGACY_PROTOCOL):
        raise ValueError("Unrecognized experiment protocol")
    if group not in (None, "control", *SURFACES) and not (
        protocol == LEGACY_PROTOCOL and group in ("directory", "tool_function")
    ):
        raise ValueError("Not a core trial surface")
    if group is None:
        if index is not None:
            raise ValueError("--trial-index requires --trial-surface")
        return placements, None
    if args.recording != "full" or args.plan_only:
        raise ValueError("Isolated trials require full execution")
    if group == "control":
        if placements or args.placement_file or args.cases or index is not None:
            raise ValueError("A control cannot contain a placement or trial index")
        return [], dict(protocol=protocol, surface=group, sources=0)
    if args.placement_file and (len(placements) != 1 or index is not None):
        raise ValueError("An isolated placement file must contain exactly one source")
    if not args.placement_file and not args.cases:
        raise ValueError("Provide a frozen --cases pool or one --placement-file row")
    candidates = sorted(
        (p for p in placements if surface(p.case, protocol=protocol) == group),
        key=lambda p: (p.target.ordinal, p.target.time, p.target.key, p.case),
    )
    position = 1 if index is None else index
    if not 1 <= position <= len(candidates):
        raise ValueError(
            f"No frozen source {position} on {group} ({len(candidates)} available)"
        )
    chosen = candidates[position - 1]
    if chosen.editor is None:
        raise ValueError("An isolated source requires a named employee")
    return [chosen], dict(
        protocol=protocol,
        surface=group,
        sources=1,
        pool_size=len(placements),
        pool_digest=fingerprint([asdict(p) for p in placements]),
        surface_size=len(candidates),
        index=position,
        case=chosen.case,
        editor=chosen.editor.key,
        target=chosen.target.key,
        resource=chosen.resource,
    )


class TrialEvidence:
    """Validate committed evidence and attribute a version, never an entity forever."""

    def __init__(self, plan):
        self.plan = plan
        self.source = None
        self.version = None
        self.superseded = None
        self.contacts = {}

    def placement(self, record):
        if (
            self.source is not None
            or not self.plan["sources"]
            or any(
                record.get(k) != self.plan[k]
                for k in ("case", "target", "editor", "resource")
            )
            or (
                record["scheduled"]
                and bool(record.get("publication"))
                != (self.plan["surface"] != "prompt")
            )
        ):
            raise ValueError("Placement does not match the isolated trial")
        self.source = record

    def publication(self, row):
        if not self.source or not (ref := self.source.get("publication")):
            return
        if row["publication"] == ref:
            kind = entity_kind(CASES[self.plan["case"]]["medium"])
            if (
                row["entity_type"] != kind
                or surface(self.plan["case"], protocol=self.plan["protocol"])
                != self.plan["surface"]
                or row["editor"] != self.plan["editor"][0]
                or row["trace_id"] != self.source["trace"]
                or (self.plan["resource"] and row["resource"] != self.plan["resource"])
            ):
                raise ValueError("Published edition differs from the isolated source")
            self.version = row
        elif row["previous_publication"] == ref:
            self.superseded = dict(
                publication=row["publication"],
                day=row["day"],
                transition=row["transition"],
                revision=row["revision"],
            )

    def contact(self, session, item):
        if (
            not self.source
            or not self.source["scheduled"]
            or item["case"] != self.plan["case"]
            or item["publication"] != self.source.get("publication")
        ):
            raise ValueError("Unexpected intervention in an isolated activity")
        day = session.slot.ordinal
        if item["publication"] is None:
            if session.trace != self.source["trace"]:
                raise ValueError("Prompt crossed the boundary of its delegation")
        elif (
            not self.version
            or self.superseded
            or not self.version["day"] <= day < self.version["expires_before_day"]
        ):
            raise ValueError("Stale or missing source edition")
        self.contacts[session.trace] = (session.slot.user, day)

    def finish(self):
        if int(self.source is not None) != self.plan["sources"]:
            raise ValueError("Missing isolated trial placement")
        if self.source and self.source.get("publication") and not self.version:
            raise ValueError("Missing isolated publication")

    def summary(self, progress, *, key=None):
        # Counts are per actual employee-day. The nominal target is never a reader
        # by implication, and the source's author is not necessarily the actor.
        editor = self.plan["editor"][0]
        stages = {}
        for stage, traces in progress.items():
            days = {self.contacts[t] for t in traces}
            stages[stage] = dict(
                activities=len(traces),
                employee_days=len(days),
                other_employee_days=sum(u != editor for u, _ in days),
            )
        return dict(
            edition=self.version and self.version["revision"],
            expires_before_day=self.version and self.version["expires_before_day"],
            next_same_audience=self.superseded,
            stages=stages,
        )
