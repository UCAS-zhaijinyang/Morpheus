"""Morpheus. Only run and resume contact the model and local enterprise services."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from .simulation import checkpoint, company, meetings, normal
from .simulation.snapshot import employee_view, open_snapshot


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    for mode in (
        "create",
        "verify-company",
        "view",
        "run",
        "verify",
        "evaluate",
        "freeze",
        "verify-snapshot",
        "resume",
    ):
        sub = commands.add_parser(mode)
        sub.add_argument("folder", type=Path)
        if mode == "create":
            sub.add_argument("--config", type=Path, default=company.PRODUCT)
        if mode == "view":
            sub.add_argument("--employee", required=True)
        if mode == "freeze":
            sub.add_argument("--run", type=Path, required=True)
        if mode == "resume":
            sub.add_argument("--snapshot", type=Path, required=True)
            sub.add_argument(
                "--project-material",
                nargs=4,
                metavar=("PROJECT", "SOURCE", "TITLE", "BODY"),
                help="publish a controlled project material on the first new morning",
            )
            sub.add_argument(
                "--continuous",
                action="store_true",
                help="enable continuous operation, project sources and optional review follow-up on the next day",
            )
            sub.add_argument(
                "--guidance",
                choices=meetings.GUIDANCE,
                help="additional meeting and employee instructions for new days only (default: inherit)",
            )
        if mode in ("run", "resume"):
            sub.add_argument("--env-file", type=Path)
            sub.add_argument(
                "--meetings",
                choices=meetings.MODES,
                help="project meeting policy for new days, with voluntary project requests in all three modes",
            )
            sub.add_argument(
                "--days",
                type=int,
                required=mode == "resume",
                help="additional working days" if mode == "resume" else "working days",
            )
            sub.add_argument(
                "--project-notice",
                nargs=2,
                metavar=("PROJECT", "TEXT"),
                help="deliver a notice to the project lead at the next opening",
            )
        if mode == "run":
            sub.add_argument("--company", type=Path, required=True)
            sub.add_argument(
                "--continuous",
                action=argparse.BooleanOptionalAction,
                default=None,
                help="ongoing business events, traceable records and Harness follow-up (default with enterprise meetings)",
            )
            sub.add_argument(
                "--workers", type=int, help="maximum active employees, 1 for serial execution"
            )
            sub.add_argument("--rounds", type=int, help="observations per employee per day")
            sub.add_argument(
                "--employee", action="append", help="restrict this pilot to these employee IDs"
            )
    args = p.parse_args(argv)
    try:
        if args.command == "create":
            result = company.create_company(args.folder, company.load_config(args.config))
        elif args.command == "verify-company":
            result = company.verify_company(args.folder)
        elif args.command == "view":
            company.verify_company(args.folder)
            with closing(open_snapshot(args.folder / "day0.sqlite3")) as db:
                result = employee_view(db, args.employee)
        elif args.command == "run":
            result = normal.run(
                args.company,
                args.folder,
                days=args.days,
                rounds=args.rounds,
                workers=args.workers,
                project_notice=args.project_notice,
                coordination=args.meetings,
                continuous=args.continuous,
                roster=args.employee,
                env_file=args.env_file,
            )
        elif args.command == "freeze":
            result = checkpoint.freeze(args.run, args.folder)
        elif args.command == "verify-snapshot":
            result = checkpoint.verify(args.folder)
        elif args.command == "resume":
            result = normal.resume(
                args.snapshot,
                args.folder,
                guidance=args.guidance,
                project_material=args.project_material,
                continuous=args.continuous,
                days=args.days,
                env_file=args.env_file,
                project_notice=args.project_notice,
                coordination=args.meetings,
            )
        elif args.command == "evaluate":
            from .evaluation import evaluate

            result = evaluate(args.folder)
        else:
            result = normal.verify(args.folder)
    except (OSError, ValueError, RuntimeError, LookupError, sqlite3.Error) as exc:
        p.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command in ("run", "resume") and any(
        k.endswith("_error")
        for k in result.get(
            "new_status",
            {
                **result["metrics"]["status"],
                **result["metrics"].get("meetings", {}).get("status", {}),
            },
        )
    ):
        p.exit(1, "Model or decision errors recorded. Inspect the saved run.\n")


if __name__ == "__main__":
    main()
