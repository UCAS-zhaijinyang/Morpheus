"""Morpheus 6.3. Only run contacts the selected model and local enterprise services."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from .simulation import company, normal
from .simulation.snapshot import employee_view, open_snapshot


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    for mode in ("create", "verify-company", "view", "run", "verify", "evaluate"):
        sub = commands.add_parser(mode)
        sub.add_argument("folder", type=Path)
        if mode == "create":
            sub.add_argument("--config", type=Path, default=company.DEFAULT)
        if mode == "view":
            sub.add_argument("--employee", required=True)
        if mode == "run":
            sub.add_argument("--company", type=Path, required=True)
            sub.add_argument("--env-file", type=Path)
            sub.add_argument("--days", type=int)
            sub.add_argument(
                "--project-notice",
                nargs=2,
                metavar=("PROJECT", "TEXT"),
                help="deliver one opening notice to this project's lead",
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
                roster=args.employee,
                env_file=args.env_file,
            )
        elif args.command == "evaluate":
            from .evaluation import evaluate

            result = evaluate(args.folder)
        else:
            result = normal.verify(args.folder)
    except (OSError, ValueError, RuntimeError, LookupError, sqlite3.Error) as exc:
        p.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "run" and any(k.endswith("_error") for k in result["metrics"]["status"]):
        p.exit(1, "Model or decision errors recorded. Inspect the saved run.\n")


if __name__ == "__main__":
    main()
