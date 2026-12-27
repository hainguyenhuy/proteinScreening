"""Measure whether a tool hands the Explorer the answer.

Run each tool the Explorer can call on the benchmark proteins, through the Explorer's own argument
path, and compare the words in its output with the protein's reference functions. A tool that
returns function statements shares words with the true references far more often than with the
references of other proteins ("excess" below, in proteins). Tools that report measurements,
sequence properties or structure should show an excess near zero. The "loc" column repeats the
test against the localization field. A conditional tool is expected to match there.

    python -m tools.leakage_audit --targets 150 --cache runs/leakage_audit.json

The test is a screen, not a proof. Read the reported fields and the example before deciding.
"""

import argparse
import json
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from screening.harness.toolbox import Toolbox
from screening.models import Call
from screening.storage import Target
from tools.catalog import AllTools

ROOT = Path(__file__).resolve().parents[1]
WORD = re.compile(r"[a-z][a-z0-9-]{4,}")
# Words that appear in nearly every record and say nothing about what a protein does.
GENERIC_TEXT = """protein proteins complex binding bound human mouse yeast sample sequence region domain
    family cells cell between during through other which their these those first second
    activity function functions regulation regulates regulate involved role roles part
    component target targets site sites factor related member members associated based
    process processes level levels type types group groups form forms large small major
    minor positive negative direct indirect context record database source status value
    values total offset limit rows number method methods evidence basis reference references
    species taxon organism entry version release observed predicted score scores reported
    unknown not-applicable false true none null cytoplasm nucleus membrane"""
GENERIC = frozenset(GENERIC_TEXT.split())
# Fields that identify a record and cannot carry a function statement.
SKIP_KEYS = frozenset(
    {
        "source",
        "entry_url",
        "cif_url",
        "confidence_url",
        "pae_url",
        "file",
        "sequence",
        "release",
        "date",
        "filename",
        "model_id",
        "mapped_accessions",
    }
)
# Arguments that no earlier call supplies. They need a fixed value to run the tool at all.
EXTRA = {"encode_experiments": {"assay": "ChIP-seq"}}
# Tools that need an identifier an earlier tool returns: (earlier tool, how to read its result).
CHAIN = {
    "pdb_entry": ("pdb_structures", lambda r: {"pdb_id": r[0]["pdb_id"]}),
    "sifts_map": ("pdb_structures", lambda r: {"pdb_id": r[0]["pdb_id"]}),
    "reactome_participants": (
        "reactome_events",
        lambda r: {"event_id": r["events"][0]["stable_id"]},
    ),
}


def words(value, key="", path=()):
    """Yield (field, word) for every word in a nested result, skipping identifier fields."""
    if isinstance(value, dict):
        for k, v in value.items():
            if k not in SKIP_KEYS:
                yield from words(v, k, path + (k,))
    elif isinstance(value, list):
        for v in value:
            yield from words(v, key, path)
    elif isinstance(value, str):
        for w in WORD.findall(value.lower()):
            if w not in GENERIC and not w.startswith(("http", "uniprot")):
                yield key, w


def reference_words(feedback):
    """Words that state the function, and words that state where it happens."""

    def vocabulary(*fields):
        text = [str(f[x]) for f in feedback["functions"] for x in fields if f.get(x)]
        return {w for _, w in words(" ".join(text).lower())}

    return vocabulary("description", "functional_sites", "comments"), vocabulary(
        "localization"
    )


def load(count):
    base = ROOT / "data" / "experiment-2"
    cohort = []
    for path in sorted((base / "targets").glob("*.json"))[:count]:
        feedback = json.loads((base / "feedback" / path.name).read_text())
        cohort.append((path.stem, Target(**json.loads(path.read_text())), feedback))
    return cohort


def sentences(result):
    """Count long free-text strings. Curated descriptions are written as sentences."""
    found = []

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in SKIP_KEYS:
                    walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and len(v.split()) >= 8:
            found.append((key, v))

    walk(result)
    return found


def run_tool(registry, name, protein, cache, extra):
    key = f"{name}/{protein[0]}"
    if cache is not None and key in cache:
        return cache[key]
    box = Toolbox(registry, protein[1])
    try:
        extra = dict(extra)
        if name in CHAIN:
            earlier, read = CHAIN[name]
            first = run_tool(registry, earlier, protein, cache, EXTRA.get(earlier, {}))
            if not (first["ok"] and first["result"]):
                return {"ok": False, "result": None}
            extra.update(read(first["result"]))
        args = box.arguments(Call(tool=name, args=extra), [])
        outcome = registry.call(name, args)
    except (
        ValueError,
        LookupError,
        OSError,
    ) as exc:  # a failing tool is reported, not fatal
        outcome = {"ok": False, "error": {"message": str(exc)}}
    entry = {"ok": outcome["ok"], "result": outcome.get("result")}
    if cache is not None:
        cache[key] = entry
    return entry


def rates(rows, tokens, refs, shuffles, rng):
    """Share of proteins whose output shares a word with their own reference, and with another's."""
    true_hit = sum(bool(tokens[i] & refs[i]) for i, _ in rows)
    base = []
    for _ in range(shuffles):
        order = list(range(len(refs)))
        rng.shuffle(order)
        base.append(sum(bool(tokens[i] & refs[order[i]]) for i, _ in rows))
    n = max(len(rows), 1)
    shuffled = sum(base) / len(base)
    return true_hit / n, shuffled / n, (true_hit - shuffled) / n


def audit(names, cohort, cache, shuffles=20, seed=0):
    registry = AllTools()
    rng = random.Random(seed)
    refs = [reference_words(f) for _, _, f in cohort]
    report = {}
    jobs = [(n, p) for n in names for p in cohort]
    with ThreadPoolExecutor(8) as pool:
        outcomes = list(
            pool.map(
                lambda j: run_tool(registry, j[0], j[1], cache, EXTRA.get(j[0], {})),
                jobs,
            )
        )
    by_tool = defaultdict(list)
    for (name, _), outcome in zip(jobs, outcomes):
        by_tool[name].append(outcome)
    for name in names:
        rows = by_tool[name]
        usable = [
            (i, r["result"]) for i, r in enumerate(rows) if r["ok"] and r["result"]
        ]
        tokens = {i: {w for _, w in words(res)} for i, res in usable}
        fields = defaultdict(Counter)
        for i, res in usable:
            for key, w in words(res):
                if w in refs[i][0]:
                    fields[key][w] += 1
        hit, shuffled, excess = rates(
            usable, tokens, [r[0] for r in refs], shuffles, rng
        )
        where = rates(usable, tokens, [r[1] for r in refs], shuffles, rng)
        long_text = [(k, t) for _, res in usable for k, t in sentences(res)]
        report[name] = {
            "proteins_with_output": len(usable),
            "failed": sum(not r["ok"] for r in rows),
            "empty": sum(r["ok"] and not r["result"] for r in rows),
            "function_match": round(hit, 3),
            "function_shuffled": round(shuffled, 3),
            "function_excess": round(excess, 3),
            "localization_excess": round(where[2], 3),
            "sentence_fields": dict(Counter(k for k, _ in long_text).most_common(4)),
            "fields_that_match": {
                k: sum(c.values())
                for k, c in sorted(fields.items(), key=lambda x: -sum(x[1].values()))[
                    :4
                ]
            },
            "top_shared_words": [
                w for w, _ in sum(fields.values(), Counter()).most_common(6)
            ],
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", type=int, default=150)
    parser.add_argument(
        "--tools", nargs="*", help="Default: every tool the Explorer can call."
    )
    parser.add_argument("--cache", type=Path, help="Reuse and save tool outputs here.")
    parser.add_argument("--json", type=Path, help="Write the full report here.")
    args = parser.parse_args()
    cohort = load(args.targets)
    registry = AllTools()
    names = args.tools or list(Toolbox(registry, cohort[0][1]).schemas)
    cache = (
        json.loads(args.cache.read_text())
        if args.cache and args.cache.exists()
        else ({} if args.cache else None)
    )
    report = audit(names, cohort, cache)
    if args.cache:
        args.cache.parent.mkdir(parents=True, exist_ok=True)
        args.cache.write_text(json.dumps(cache))
    if args.json:
        args.json.write_text(json.dumps(report, indent=2))
    print(
        f"{'tool':24}{'n':>5}{'fail':>6}{'match':>7}{'shuf':>7}{'excess':>8}{'loc':>6}  sentence fields | matching fields | shared words"
    )
    for name, r in sorted(report.items(), key=lambda x: -x[1]["function_excess"]):
        extra = ", ".join(r["sentence_fields"]) or "-"
        print(
            f"{name:24}{r['proteins_with_output']:5}{r['failed']:6}{r['function_match']:7.2f}"
            f"{r['function_shuffled']:7.2f}{r['function_excess']:8.2f}{r['localization_excess']:6.2f}"
            f"  {extra} | {', '.join(r['fields_that_match']) or '-'} | {' '.join(r['top_shared_words'])}"
        )


if __name__ == "__main__":
    main()
