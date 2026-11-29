"""Command line: `python -m flagfuzz run --test-cmd "pytest --junitxml={junit}"` or `serve`."""

from __future__ import annotations

import argparse
import json
import sys

from .client import FlagsmithError
from .engine import Config, Fuzzer, pair_key, prepare


def print_matrix(result: dict) -> None:
    names = [f["name"] for f in result["flags"]]
    width = max(len(n) for n in names) + 2
    print("\nNew failures per pair (diagonal = flag flipped on its own):\n")
    print(" " * (width + 3) + "".join(f"{i + 1:>4}" for i in range(len(names))))
    for i, row in enumerate(names):
        cells = []
        for j, col in enumerate(names):
            if j < i:
                cells.append("   .")
            elif i == j:
                cells.append(f"{len(result['singles'][row]['new_failed']):>4}")
            else:
                cells.append(f"{len(result['pairs'][pair_key(row, col)]['interaction']):>4}")
        print(f"{i + 1:>2} {row:<{width}}" + "".join(cells))
    print()


def cmd_run(args: argparse.Namespace) -> int:
    config = Config.from_env()
    if args.test_cmd:
        config.test_cmd = args.test_cmd
    if args.project:
        config.project = args.project
    if args.flags:
        config.only_flags = [n.strip() for n in args.flags.split(",") if n.strip()]
    try:
        workspace = prepare(config)
    except FlagsmithError as exc:
        print(f"flagfuzz: {exc}", file=sys.stderr)
        return 2
    print(
        f"Project '{workspace.project['name']}': {len(workspace.flags)} flags, "
        f"baseline '{workspace.baseline_env['name']}', fuzzing in '{workspace.fuzz_env['name']}'."
    )

    def on_step(step: dict) -> None:
        mark = "ok  " if not step["failed"] else "FAIL"
        print(f"  [{mark}] {step['label']:<40} {len(step['failed'])} failed  ({step['duration']}s)")

    result = Fuzzer(config).run(workspace, on_step=on_step)
    if result["status"] == "error":
        print(f"flagfuzz: {result['error']}", file=sys.stderr)
        return 2
    print_matrix(result)
    if not result["findings"]:
        print("No flag combination breaks the tests.")
    for finding in result["findings"]:
        print(f"- {finding['summary']}")
        for test in finding["tests"]:
            print(f"    {test}")
    if args.output:
        with open(args.output, "w") as fh:
            json.dump(result, fh, indent=2)
        print(f"\nFull report written to {args.output}")
    return 1 if any(f["type"] != "baseline" for f in result["findings"]) else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="flagfuzz", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="fuzz flag combinations and print the result")
    run.add_argument("--test-cmd", help="test command; {junit} is replaced with a JUnit XML path")
    run.add_argument("--project", help="Flagsmith project name or id")
    run.add_argument("--flags", help="comma-separated flag names to include (default: all)")
    run.add_argument("--output", help="write the full JSON report to this file")
    sub.add_parser("serve", help="start the dashboard")
    args = parser.parse_args()
    if args.command == "serve":
        from .server import main as serve

        serve()
        return 0
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
