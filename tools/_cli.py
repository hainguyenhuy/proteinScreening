"""Discover tools or invoke a single tool with a JSON object."""

import argparse
import json
import sys


def main(registry):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", nargs="?", help="Omit to list tools.")
    parser.add_argument("arguments", nargs="?", default="{}", help="JSON object or - for stdin.")
    parser.add_argument("--describe", action="store_true", help="Show schemas and example inputs.")
    args = parser.parse_args()
    with registry() as kit:
        if not args.tool or args.describe:
            specs = [spec for spec in kit.list_tools() if not args.tool or spec["name"] == args.tool]
            if args.tool and not specs:
                parser.error("Unknown tool")
            if not args.describe:
                specs = [{k: s[k] for k in ("name", "description")} for s in specs]
            print(json.dumps(specs, indent=2, ensure_ascii=False))
            return 0
        try:
            inputs = json.loads(sys.stdin.read() if args.arguments == "-" else args.arguments)
        except json.JSONDecodeError as exc:
            parser.error(str(exc))
        response = kit.call(args.tool, inputs)
        print(json.dumps(response, indent=2, ensure_ascii=False, allow_nan=False))
        return 0 if response["ok"] else 1
