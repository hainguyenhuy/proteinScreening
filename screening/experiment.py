"""Sequential, restartable experiment using a fixed MoonProt manifest."""

import fcntl
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from tools.catalog import AllTools

from .cohort import read
from .harness import TEMPLATE, read_tree
from .llm import Chat
from .pipeline import investigate
from .prompts import PROMPTS
from .replay import Replay
from .storage import Target, compact, save


def run(dataset, root, rounds, steps=2, model="granite"):
    manifest = read(dataset / "manifest.json")
    settings = {
        "model": model,
        "rounds": rounds,
        "tasks": len(manifest),
        "prompt_sha256": {
            k: sha256(v.encode()).hexdigest() for k, v in PROMPTS.items()
        },
        "template_sha256": sha256(compact(read_tree(TEMPLATE)).encode()).hexdigest(),
    }
    for filename, content in (("manifest.json", manifest), ("settings.json", settings)):
        if (root / filename).exists():
            if read(root / filename) != content:
                raise ValueError("Run settings changed. Choose a new output directory")
        else:
            save(root / filename, content)
    prior = {"version": 0, "entries": []}
    library = root / "experience.json"
    chat = Chat(model)
    with AllTools() as registry:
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
                continue
            engine, tools = chat, registry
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
                    engine = tools = Replay(archived / "events.jsonl", chat, registry)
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
                tools,
                engine,
                folder,
                library,
                rounds,
                release,
                steps=steps,
                reference=name,
            )
            prior = read(folder / "experience_after.json")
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
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument(
        "--steps",
        type=int,
        default=2,
        help="Explorer tool batches per round; >1 lets it react to results within a round",
    )
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    with (args.out / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args.dataset, args.out, args.rounds, args.steps)


if __name__ == "__main__":
    main()
