"""Daily and multi-week entry points for the enterprise runtime."""

import json

from morpheus.enterprise.run import (
    parser as build_enterprise_parser,
    simulate as run_schedules,
)


def main(argv=None, *, horizon=False):
    cli = build_enterprise_parser(horizon)
    args = cli.parse_args(argv)
    try:
        directory, summary = run_schedules(args, horizon=horizon)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        cli.exit(1, f"Simulation failed: {exc}\n")
    print(json.dumps({"output": str(directory), **summary}, ensure_ascii=False))
    return 0
