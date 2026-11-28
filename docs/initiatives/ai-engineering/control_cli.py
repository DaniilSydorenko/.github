"""Thin CLI over the shared control contract (#233). Prints the dispatch; runs it only with --run."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

import control_contract as cc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="control_cli")
    p.add_argument("operation", choices=sorted(cc.OPERATIONS))
    p.add_argument("--set", action="append", default=[], metavar="INPUT=VALUE")
    p.add_argument("--run", action="store_true", help="execute `gh workflow run` (needs gh auth)")
    args = p.parse_args(argv)
    try:
        inputs = dict(kv.split("=", 1) for kv in args.set)
        dispatch = cc.build_dispatch(args.operation, **inputs)
    except (ValueError, cc.ContractError) as exc:
        print(json.dumps({"outcome": "REFUSED", "reason": str(exc)}))
        return 2
    cmd = cc.gh_command(dispatch)
    print(json.dumps({"outcome": "RUN" if args.run else "PLAN", "dispatch": dispatch, "argv": cmd}, sort_keys=True))
    return subprocess.call(cmd) if args.run else 0


if __name__ == "__main__":
    sys.exit(main())
