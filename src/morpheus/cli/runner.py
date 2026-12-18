"""Enterprise CLI. Explicit legacy replay preserves earlier archived experiments."""

import json
import sys

from morpheus.simulation import walk
from morpheus.enterprise.run import parser as build_enterprise_parser, simulate

# Keep the existing Python API for callers replaying the previous schema.
build_parser = walk.build_parser


def run_schedules(args, *, horizon=False):
    if hasattr(args, "industry"):
        return simulate(args, horizon=horizon)
    return walk.run_schedules(args, horizon=horizon)


def main(argv=None, *, horizon=False):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--legacy"]:
        return walk.main(argv[1:], horizon=horizon)
    cli = build_enterprise_parser(horizon)
    args = cli.parse_args(argv)
    try:
        directory, summary = run_schedules(args, horizon=horizon)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        cli.exit(1, f"Simulation failed: {exc}\n")
    print(json.dumps({"output": str(directory), **summary}, ensure_ascii=False))
    return 0
