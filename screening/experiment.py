"""Sequential, restartable experiment using a fixed MoonProt manifest."""

import fcntl
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from .cohort import read, snapshot
from .kg25_score import Vocabulary, evaluate, write_report
from .knowledge import lookup
from .llm import Chat
from .pipeline import initial_state, investigate, load_harness
from .prompts import RSI_PROMPTS
from .proteinkg import INDEX, ProteinKG
from .replay import Replay
from .storage import Target, compact, database, save


def configure(root, manifest, chat, rounds, steps):
    settings = {
        "model": chat.mode,
        "rounds": rounds,
        "steps": steps,
        "tasks": len(manifest),
        "prompt_sha256": {
            k: sha256(v.encode()).hexdigest() for k, v in RSI_PROMPTS.items()
        },
        "template_sha256": sha256(compact(load_harness()).encode()).hexdigest(),
    }
    if chat.mode == "ollama":
        settings["ollama_model"] = chat.endpoints["ollama"][1]
        settings["ollama_context"] = chat.windows["ollama"]
    for filename, content in (("manifest.json", manifest), ("settings.json", settings)):
        if (root / filename).exists():
            if read(root / filename) != content:
                raise ValueError("Run settings changed. Choose a new output directory")
        else:
            save(root / filename, content)


def run(dataset, root, rounds, steps=3, model=None, *, proteins=None):
    if not INDEX.is_file():
        raise FileNotFoundError(
            "Build the local index first with python -m screening.proteinkg"
        )
    if (dataset is None) == (proteins is None):
        raise ValueError("Choose either a dataset or --proteins")
    if proteins is not None and proteins < 1:
        raise ValueError("--proteins must be positive")
    if rounds < 0 or steps < 1:
        raise ValueError("Use nonnegative rounds and at least one step")
    chat = Chat(model)
    prior = initial_state()
    library = root / "experience.json"
    with database() as db, ProteinKG() as kg:
        if proteins is not None:
            dataset = root / "cohort"
            if not (dataset / "manifest.json").exists():
                if (root / "manifest.json").exists():
                    raise ValueError(
                        "Missing original cohort. Use a fresh output directory"
                    )
                dataset.mkdir(mode=0o700, exist_ok=True)
                snapshot(db, dataset, proteins, kg=kg)
        manifest = read(dataset / "manifest.json")
        if proteins is not None and len(manifest) != proteins:
            raise ValueError("Protein count changed. Use a fresh output directory")
        configure(root, manifest, chat, rounds, steps)
        vocab = Vocabulary(kg.function_vocabulary())
        rows = []
        for task in manifest:
            number, mid = task["task"], task["moonprot_id"]
            name = f"task-{number:03d}"
            folder = root / name
            target = Target.model_validate(read(dataset / "targets" / f"{mid}.json"))
            if target.accession != task["accession"]:
                raise ValueError(f"Target mismatch in {name}")
            if (folder / "complete.json").exists():
                if (
                    read(folder / "experience.json") != prior
                    or read(folder / "target.json") != target.model_dump()
                ):
                    raise ValueError(f"Task chain mismatch in {name}")
                prior = read(folder / "experience_after.json")
                rows.append(evaluate(folder, task, kg, vocab))
                if len(rows) == len(manifest):
                    write_report(root, rows, len(manifest))
                continue
            engine = chat
            if folder.exists():
                archive = root / "interrupted"
                archive.mkdir(exist_ok=True)
                archived = folder.rename(
                    archive
                    / (
                        name
                        + "-"
                        + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
                    )
                )
                if (archived / "events.jsonl").exists():
                    engine = Replay(archived / "events.jsonl", chat, None)
            save(library, prior)

            def release(mid=mid, target=target, name=name):
                feedback = read(dataset / "feedback" / f"{mid}.json")
                if (
                    feedback["studies"]["moonprot_id"] != mid
                    or feedback["studies"]["protein_id"] != target.accession
                ):
                    raise ValueError(f"Feedback mismatch in {name}")
                return feedback

            print(
                datetime.now(timezone.utc).isoformat(),
                name,
                mid,
                target.accession,
                "start",
                flush=True,
            )
            result = investigate(
                target,
                lookup(db, target=target, mid=mid),
                engine,
                folder,
                library,
                rounds,
                release,
                steps=steps,
                reference=name,
            )
            prior = read(folder / "experience_after.json")
            # Neither the metric nor the held-out target annotations enter any agent context.
            rows.append(evaluate(folder, task, kg, vocab))
            write_report(root, rows, len(manifest))
            print(
                datetime.now(timezone.utc).isoformat(),
                name,
                "complete",
                len(result["functions"]),
                "functions, experience",
                prior["version"],
                flush=True,
            )
    save(library, prior)


def main():
    parser = ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "dataset", nargs="?", type=Path, help="Existing MoonProt cohort directory"
    )
    source.add_argument(
        "--proteins",
        type=int,
        metavar="K",
        help="Select K unique proteins with both graphs and positive KG25 functions",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument(
        "--steps",
        type=int,
        default=3,
        help="Graph and document selections per Constructor trial",
    )
    args = parser.parse_args()
    if args.proteins is not None and args.proteins < 1:
        parser.error("--proteins must be positive")
    args.out.mkdir(exist_ok=True, parents=True)
    with (args.out / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args.dataset, args.out, args.rounds, args.steps, proteins=args.proteins)


if __name__ == "__main__":
    main()
