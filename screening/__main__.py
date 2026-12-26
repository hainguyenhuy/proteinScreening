"""Run from the project root with python -m screening."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from tools.catalog import AllTools

from .audit import audit_run
from .harness import TEMPLATE
from .identity import load_target, resolve
from .llm import Chat
from .pipeline import investigate
from .storage import compact, database, feedback_for, target_for
from .studies import ROOT, build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="Check a completed run offline")
    audit.add_argument("path", type=Path)
    studies = commands.add_parser("studies", help="Index all MoonProt publications")
    studies.add_argument("--offline", action="store_true")
    test = commands.add_parser(
        "backtest", help="Run resolved MoonProt records in the specified order"
    )
    test.add_argument("--ids", nargs="+", type=int, required=True)
    predict = commands.add_parser("predict", help="Run an unlabeled protein from FASTA or JSON")
    predict.add_argument("target", type=Path)
    for sub in (predict, test):
        sub.add_argument("--model", choices=["mixed", "granite", "qwen"], default="granite")
        sub.add_argument(
            "--out",
            type=Path,
            default=Path("runs") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        )
        sub.add_argument(
            "--harness", type=Path, default=TEMPLATE, help="Explorer template directory"
        )
        sub.add_argument("--library", type=Path, default=Path("runs/experience.json"))
        sub.add_argument("--rounds", "-k", type=int, default=2)
        sub.add_argument("--steps", type=int, default=1, help="Explorer batches per round")
    args = parser.parse_args()
    if args.command == "audit":
        print(compact(audit_run(args.path)))
        return
    if args.command == "studies":
        with database() as db:
            print(compact(build(db, online=not args.offline)))
        return
    chat = Chat(args.model)
    with AllTools() as registry:

        def run(target, path, feedback=None):
            print(f"Running {path} ({args.model})", flush=True)
            result = investigate(
                target,
                registry,
                chat,
                path,
                args.library,
                args.rounds,
                feedback,
                args.steps,
                harness_dir=args.harness,
            )
            print(f"{path}/report.json, {len(result['functions'])} functions", flush=True)

        if args.command == "predict":
            run(resolve(load_target(args.target)), args.out)
            return
        with database() as db:
            for mid in args.ids:
                target = target_for(db, mid)
                if not (ROOT / f"{mid}.json").exists():
                    raise SystemExit("Run python -m screening studies first")
                run(
                    target,
                    args.out / f"moonprot-{mid}",
                    lambda i=mid, ac=target.accession: feedback_for(db, i, ac, ROOT),
                )


if __name__ == "__main__":
    main()
