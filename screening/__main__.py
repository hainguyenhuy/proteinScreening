"""Run Constructor RSI against a prepared, read-only protein graph."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from .identity import load_target
from .knowledge import lookup
from .llm import Chat
from .pipeline import TEMPLATE, audit_rsi, investigate
from .storage import compact, database, feedback_for, target_for
from .studies import ROOT, build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser(
        "audit", help="Check a completed Constructor run offline"
    )
    audit.add_argument("path", type=Path)
    studies = commands.add_parser("studies", help="Index MoonProt publications")
    studies.add_argument("--offline", action="store_true")
    test = commands.add_parser(
        "backtest", help="Run labeled observations in the requested order"
    )
    test.add_argument("--ids", nargs="+", type=int, required=True)
    predict = commands.add_parser(
        "predict", help="Look up an unlabeled FASTA or JSON sequence"
    )
    predict.add_argument("target", type=Path)
    for sub in (predict, test):
        sub.add_argument(
            "--model", choices=["ollama", "mixed", "granite", "qwen"], help="Defaults to OLLAMA_MODEL in .env, otherwise Granite"
        )
        sub.add_argument(
            "--out",
            type=Path,
            default=Path("runs") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        )
        sub.add_argument("--harness", type=Path, default=TEMPLATE)
        sub.add_argument(
            "--library", type=Path, default=Path("runs/constructor_experience.json")
        )
        sub.add_argument("--rounds", "-k", type=int, default=2)
        sub.add_argument(
            "--steps", type=int, default=3, help="Selection batches per Constructor run"
        )
    args = parser.parse_args()
    if args.command == "audit":
        print(compact(audit_rsi(args.path)))
        return
    with database() as db:
        if args.command == "studies":
            print(compact(build(db, online=not args.offline)))
            return
        chat = Chat(args.model)

        def run(target, graph, path, feedback=None):
            result = investigate(
                target,
                graph,
                chat,
                path,
                args.library,
                args.rounds,
                feedback,
                args.steps,
                harness_dir=args.harness,
            )
            print(
                f"{path}/report.json, {len(result['functions'])} functions", flush=True
            )

        if args.command == "predict":
            graph = lookup(db, target=load_target(args.target))
            run(graph.as_target(), graph, args.out)
            return
        for mid in args.ids:
            target = target_for(db, mid)
            graph = lookup(db, target=target, mid=mid)
            if (
                graph.row["source_mapping"] != "resolved"
                or not (ROOT / f"{mid}.json").exists()
            ):
                raise SystemExit(
                    f"MoonProt {mid} needs a resolved reference and indexed studies"
                )
            run(
                target,
                graph,
                args.out / f"moonprot-{mid}",
                lambda i=mid, ac=target.accession: feedback_for(db, i, ac, ROOT),
            )


if __name__ == "__main__":
    main()
