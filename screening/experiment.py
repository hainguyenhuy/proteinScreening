"""Sequential, restartable experiment using a fixed MoonProt manifest."""

import fcntl
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from .cohort import read
from .knowledge import lookup
from .llm import Chat
from .pipeline import initial_state, investigate, load_harness
from .prompts import RSI_PROMPTS
from .replay import Replay
from .storage import Target, compact, database, save


def run(dataset, root, rounds, steps=3, model=None):
    manifest = read(dataset / "manifest.json")
    chat = Chat(model)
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
    prior = initial_state()
    library = root / "experience.json"
    with database() as db:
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
            engine = chat
            if folder.exists():
                archive = root / "interrupted"
                archive.mkdir(exist_ok=True)
                archived = folder.rename(
                    archive
                    / (name + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f"))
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
        default=3,
        help="Graph and document selections per Constructor trial",
    )
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    with (args.out / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args.dataset, args.out, args.rounds, args.steps)


if __name__ == "__main__":
    main()
