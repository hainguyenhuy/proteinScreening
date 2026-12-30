"""Recover unlinked proteins only by unique exact sequence within the named species."""

import gzip
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from Bio.SeqIO.FastaIO import SimpleFastaParser

from .knowledge import digest
from .prepare import files, inputs, read
from .proteinkg import ProteinKG
from .source_data import ROOT, VERSION, bulk, downloads
from .storage import database, save


def binomial(name):
    return " ".join(name.lower().split()[:2]).strip("(),")


def recover(db, kg, workers):
    refs = {p["Entry"]: p["Organism"] for p in read(ROOT / "references.json")}
    names = {
        r["moonprot_id"]: r["species"]
        for r in db.moonprot.find({}, {"species": 1, "moonprot_id": 1})
    }
    species = defaultdict(set)
    for line in (ROOT / f"species.v{VERSION}.txt").read_text().splitlines()[1:]:
        tid, _, common, official, _ = line.split("\t")
        species[binomial(official)].add(tid)
        species[binomial(common)].add(tid)
    tasks = defaultdict(dict)
    reserved = set()
    for t in inputs(db, kg, apply_matches=False):
        if t["species"]:
            reserved.add(t["species"])
            continue
        if t["sequence"]:
            key = binomial(refs.get(t["accession"]) or names[t["mid"]])
            for tid in species[key]:
                tasks[tid][t["mid"]] = t["sequence"]

    def search(tid):
        path = files(tid)[0]
        if not path.exists() and tid in reserved:
            return []
        seqs = defaultdict(list)
        for mid, seq in tasks[tid].items():
            seqs[seq].append(mid)
        matches = []
        with gzip.open(bulk(tid, "sequences"), "rt") as f:
            for sid, seq in SimpleFastaParser(f):
                if seq in seqs:
                    for mid in seqs[seq]:
                        matches.append((mid, sid.split()[0], digest(seq)))
        return matches

    exact = defaultdict(set)
    with ThreadPoolExecutor(workers) as pool:
        for group in pool.map(search, sorted(tasks)):
            for mid, sid, sha in group:
                exact[mid].add((sid, sha))
    result = {
        str(mid): next(iter(matches))
        for mid, matches in exact.items()
        if len(matches) == 1
    }
    print(len(result), "unique matches", flush=True)
    save(ROOT / "matches.json", result)
    downloads(
        sorted({sid.split(".")[0] for sid, _ in result.values()} - reserved), workers
    )


if __name__ == "__main__":
    with database() as db, ProteinKG() as kg:
        recover(db, kg, 5)
