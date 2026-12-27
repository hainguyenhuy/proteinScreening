"""One fresh local Qwen chat per completed experiment-4 target. No screening imports."""

import argparse
import json
import os
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

QUESTION = "finding the moonlight function of the given protein"
MODEL = "qwen3-1_7b"
BLOB = "sha256-48bffa1478e612465567147cae67bf5e1539ed3080ec5415a35789d6fd4c851d"
PARAMS = {
    "model": MODEL,
    "temperature": 0,
    "seed": 42,
    "max_tokens": 2800,
    "chat_template_kwargs": {"enable_thinking": False},
}
SOURCE = Path("runs/experiment-4")
OUT = Path("runs/experiment-4b")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def freeze(path, value):
    if path.exists():
        if read(path) != value:
            raise ValueError(f"Existing run differs at {path}. Use a fresh directory.")
        return
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    Path(f.name).replace(path)


def prepare(source):
    # Keep this cohort fixed even if the original experiment resumes.
    tasks = read(source / "manifest.json")[:17]
    if [r["task"] for r in tasks] != list(range(1, 18)) or len(
        {r["accession"] for r in tasks}
    ) != 17:
        raise ValueError("Expected the first 17 distinct experiment-4 proteins")
    requests_by_task = {}
    for row in tasks:
        name = f"task-{row['task']:03d}"
        target = read(source / name / "target.json")
        if (
            not (source / name / "complete.json").is_file()
            or set(target) != {"sequence", "accession", "gene", "species", "taxon"}
            or target["accession"] != row["accession"]
            or not target["sequence"]
        ):
            raise ValueError(f"Invalid source for {name}")
        content = QUESTION + "\n\n" + json.dumps(target, separators=(",", ":"))
        requests_by_task[name] = {
            **PARAMS,
            "messages": [{"role": "user", "content": content}],
        }
    return tasks, requests_by_task


def predict(source, out, port):
    tasks, inputs = prepare(source)
    base = f"http://127.0.0.1:{port}"
    with requests.Session() as http:
        http.trust_env = False
        response = http.get(base + "/props", timeout=10)
        response.raise_for_status()
        props = response.json()
        if props["model_alias"] != MODEL or Path(props["model_path"]).name != BLOB:
            raise ValueError("Expected the local qwen3:1.7b-q8_0 model")
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        freeze(out / "manifest.json", tasks)
        freeze(
            out / "settings.json",
            {
                "source": str(source),
                "question": QUESTION,
                "parameters": PARAMS,
                "endpoint": base,
                "weights": BLOB,
                "build": props["build_info"],
                "template_sha256": sha256(props["chat_template"].encode()).hexdigest(),
            },
        )
        hashes = {}
        for name, payload in inputs.items():
            folder = out / name
            folder.mkdir(mode=0o700, exist_ok=True)
            freeze(folder / "request.json", payload)
            path = folder / "response.json"
            if not path.exists():
                utc = datetime.now(timezone.utc).isoformat()
                start = time.monotonic()
                response = http.post(
                    base + "/v1/chat/completions",
                    json=payload,
                    timeout=(10, 900),
                    allow_redirects=False,
                )
                response.raise_for_status()
                freeze(
                    path,
                    {
                        "start_utc": utc,
                        "seconds": time.monotonic() - start,
                        "response": response.json(),
                    },
                )
            result = read(path)["response"]
            choice = result["choices"][0]
            if (
                result["model"] != MODEL
                or choice["finish_reason"] not in ("stop", "length")
                or not choice["message"]["content"].strip()
            ):
                raise ValueError(f"Check {path}")
            hashes[name] = {
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in (folder / "request.json", path)
            }
            print(
                name,
                choice["finish_reason"],
                result["usage"]["completion_tokens"],
                "tokens",
                flush=True,
            )
        freeze(out / "frozen.json", hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--port", type=int, default=18202)
    args = parser.parse_args()
    os.umask(0o077)
    predict(SOURCE, args.out, args.port)
