"""Build and publish exact two-hop induced graphs, deduplicating shared adjacency and documents."""

import argparse
import gzip
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from time import sleep

import duckdb
import numpy as np
from Bio.SeqIO.FastaIO import SimpleFastaParser
from pymongo import ReplaceOne
from scipy.sparse import csr_matrix

from .knowledge import ASPECT, FORMAT, digest
from .proteinkg import ProteinKG
from .source_data import BASE, ROOT, VERSION, downloads, fetch
from .storage import database, save

LINK = np.dtype([("node", "<u4"), ("score", "<u2")])


def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


REFERENCE_IDS = Path(__file__).with_name("reference_ids.json")
TERM_LOCK = Lock()


def select_identity(row, page, local, refs, kg, supplement=None):
    """Resolved database sequences win. Never join a stale accession to a different FASTA."""
    meta = row["mapping"]
    requested = row["protein_id"] or (meta.get("requested_accessions") or [None])[0]
    header = page.get("accession")
    ac = requested or header
    primary = local.get(row["protein_id"], {})
    seq = primary.get("sequence") or page.get("sequence")
    origin = "proteins" if primary.get("sequence") else "MoonProt" if seq else None
    evidence = None
    if not primary and header and header != requested and seq:
        original = refs.get(requested, {}).get("Sequence")
        if refs.get(header, {}).get("Sequence") == seq and original != seq:
            ac = header
            evidence = "fasta_exact"
        elif original != seq and not original:
            # Neither ID can be validated. Retain only the supplied residues.
            ac = None
            evidence = "conflicting_identifiers"
    ref = refs.get(ac, {})
    if not seq:
        seq = ref.get("Sequence")
        if seq:
            origin = "UniProt"
        elif ac and (seq := kg.sequence(ac)):
            origin = "ProteinKG25"
    if not seq and supplement:
        ac, expected_taxon, evidence = supplement
        ref = refs[ac]
        if not ref.get("Sequence") or int(ref["Organism (ID)"]) != expected_taxon:
            raise ValueError(f"Check supplemental reference {ac}")
        seq = ref["Sequence"]
        origin = "UniProt_reference"
    taxon = (
        meta.get("source_taxonomy_id") or ref.get("Organism (ID)") or page.get("taxon")
    )
    return ac, seq, origin, taxon, evidence


def inputs(db, kg, apply_matches=True):
    extra = read(ROOT / "matches.json", {}) if apply_matches else {}
    refs = {r["Entry"]: r for r in read(ROOT / "references.json")}
    refs.update({r["Entry"]: r for r in read(ROOT / "extra.json", [])})
    references = read(REFERENCE_IDS)
    refs.update({r["Entry"]: r for r in read(ROOT / "supplement.json", [])})
    local = {
        r["_id"]: r
        for r in db.proteins.find({}, {"sequence": 1, "organism.taxonomy_id": 1})
    }
    species = fetch(ROOT / f"species.v{VERSION}.txt", BASE + f"species.v{VERSION}.txt")
    taxa = {}
    for line in species.read_text().splitlines()[1:]:
        parts = line.split("\t")
        taxa[parts[0]] = parts[3].lower().split(" (")[0]
    for row in db.moonprot.find(
        {}, {"moonprot_id": 1, "mapping": 1, "protein_id": 1, "species": 1}
    ):
        mid = row["moonprot_id"]
        meta = row["mapping"]
        page = read(ROOT / "moon" / f"{mid}.json", {})
        ac, seq, origin, taxon, evidence = select_identity(
            row, page, local, refs, kg, references.get(str(mid))
        )
        ref = refs.get(ac, {})
        if seq and not re.fullmatch("[A-Z]+", seq):
            raise ValueError(f"Bad sequence for {mid}")
        ids = [sid for sid in ref.get("STRING", "").split(";") if sid]
        taxids = {s.split(".")[0] for s in ids}
        if not taxids and str(taxon) in taxa:
            taxids.add(str(taxon))
        if not taxids and seq:
            name = (ref.get("Organism") or row["species"]).lower()
            matches = [
                tid
                for tid, species in taxa.items()
                if name.startswith(species + " (") or name == species
            ]
            if len(matches) == 1:
                taxids.update(matches)
        if not taxids and str(mid) in extra and seq:
            sid, sha = extra[str(mid)]
            if digest(seq) == sha:
                ids = [sid]
                taxids.add(sid.split(".")[0])
        pdb = set(filter(None, ref.get("PDB", "").split(";")))
        if page.get("pdb"):
            pdb.add(page["pdb"])
        yield {
            "mid": mid,
            "sequence": seq,
            "accession": ac,
            "taxon": int(taxon) if taxon else None,
            "pdb": sorted(pdb),
            "af": ref.get("AlphaFoldDB", "").split(";")[0],
            "ids": ids,
            "species": next(iter(taxids)) if len(taxids) == 1 else None,
            "mapping": meta["status"],
            "origin": origin,
            "identity_evidence": evidence,
        }


def files(tid):
    return [
        ROOT / f"{tid}.protein.{k}.v{VERSION}.{ext}.gz"
        for k, ext in [("sequences", "fa"), ("aliases", "txt"), ("links", "txt")]
    ]


def load_species(fasta, aliases):
    with gzip.open(fasta, "rt") as stream:
        seqs = {key.split()[0]: seq for key, seq in SimpleFastaParser(stream)}
    acs = defaultdict(set)
    pdbs = defaultdict(set)
    with gzip.open(aliases, "rb") as stream:
        for line in stream:
            if b"UniProt_AC" not in line and b"_PDB" not in line:
                continue
            sid, alias, source = line.rstrip().decode().split("\t")
            if source == "UniProt_AC":
                acs[sid].add(alias)
            elif source.endswith("_PDB") and re.fullmatch("[0-9][a-zA-Z0-9]{3}", alias):
                pdbs[sid].add(alias)
    return seqs, acs, pdbs


def resolve(t, seqs, acs):
    exact = {s for s, seq in seqs.items() if seq == t["sequence"]}
    direct = set(t["ids"]) & seqs.keys()
    alias = {s for s, ids in acs.items() if t["accession"] in ids and s in seqs}
    for candidates, method in [
        (exact & direct, "xref_exact"),
        (exact & alias, "alias_exact"),
        (exact, "sequence"),
        (direct, "xref"),
        (alias, "alias"),
    ]:
        if len(candidates) == 1:
            return next(iter(candidates)), method
    return None, "ambiguous_or_absent"


def network(path, nodes):
    # Both directions are present in STRING protein.links. Keep its raw integer score.
    with duckdb.connect(config={"threads": 3}) as conn:
        labels = np.asarray(nodes)
        conn.register("source_ids", labels)
        conn.execute(
            "create table ids as select column0 as s,(row_number() over ()-1)::integer as i from source_ids"
        )
        cols = conn.execute(
            """select a.i as src,b.i as dst,combined_score::smallint as score
            from read_csv(?, delim=' ', header=true, columns={'protein1':'VARCHAR',
            'protein2':'VARCHAR','combined_score':'INTEGER'}) l
            left join ids a on l.protein1=a.s left join ids b on l.protein2=b.s""",
            [str(path)],
        ).fetchnumpy()
    if any(np.ma.is_masked(x) for x in cols.values()):
        raise ValueError(f"Unresolved STRING endpoint in {path}")
    n = len(nodes)
    table = csr_matrix((cols["score"], (cols["src"], cols["dst"])), shape=(n, n))
    if (
        table.nnz != len(cols["src"])
        or (table != table.T).nnz
        or np.any(table.data > 1000)
        or np.any(table.data < 0)
    ):
        raise ValueError("Invalid STRING network")
    return table


def neighbors(table, i):
    return table.indices[table.indptr[i] : table.indptr[i + 1]]


def neighborhood(table, i):
    first = neighbors(table, i)
    mask = np.zeros(table.shape[0], dtype=bool)
    mask[i] = True
    mask[first] = True
    for j in first:
        mask[neighbors(table, j)] = True
    return np.flatnonzero(mask), len(first)


def packed(table, i):
    section = slice(table.indptr[i], table.indptr[i + 1])
    scores = table.data[section]
    idx = np.argsort(-scores, kind="stable")
    arr = np.empty(len(idx), dtype=LINK)
    arr["node"] = table.indices[section][idx]
    arr["score"] = scores[idx]
    return arr.tobytes()


def annotations(kg, acs, terms):
    result = set()
    for ac in sorted(acs):
        for go, aspect, label in kg.terms(ac):
            terms[go] = (aspect, label)
            result.add(go)
    return sorted(result)


def document(key, seq, taxon, pdb, go, terms, af=None):
    cc = [g for g in go if terms[g][0] == "CC"]
    # Whitelisted identifiers and measurements only. Never persist FASTA headers or descriptions.
    return {
        "_id": key,
        "format": FORMAT,
        "type": "protein",
        "sequence": seq,
        "length": len(seq),
        "taxon": taxon,
        "structure": {"pdb_ids": sorted(pdb), "alphafold_id": af or None},
        "spatial_context": cc,
        "cellular_context": {"taxon": taxon, "component_count": len(cc)},
    }


def write(collection, rows):
    if isinstance(collection, MemoryCollection):
        for row in rows:
            collection[row["_id"]] = row
        return
    batch = []
    for row in rows:
        batch.append(
            ReplaceOne({"_id": row["_id"], "format": FORMAT}, row, upsert=True)
        )
        if len(batch) == 500:
            collection.bulk_write(batch, ordered=False)
            batch = []
    if batch:
        collection.bulk_write(batch, ordered=False)


def publish_terms(db, terms):
    write(
        db.knowledge_graph,
        (
            {"_id": go, "format": FORMAT, "kind": "term", "aspect": a, "label": l}
            for go, (a, l) in terms.items()
        ),
    )
    write(
        db.protein_documents,
        (
            {"_id": go, "format": FORMAT, "type": ASPECT[a]}
            for go, (a, _) in terms.items()
        ),
    )


def publish(
    db,
    kg,
    t,
    terms,
    network_id=None,
    target=None,
    method=None,
    proteins=None,
    first=0,
    links=0,
    go_by_protein=None,
    aliases=(),
    pdbs=(),
):
    key = "moonprot:" + str(t["mid"])
    target = target or key
    seq = t["sequence"]
    row = {
        "_id": key,
        "format": FORMAT,
        "kind": "graph",
        "moonprot_id": t["mid"],
        "accession": t["accession"],
        "taxon": t["taxon"],
        "sequence_source": t["origin"],
        "source_mapping": t["mapping"],
        "string_version": VERSION,
        "network": network_id,
        "match": method,
        "identity_evidence": t.get("identity_evidence"),
    }
    if not seq:
        write(
            db.knowledge_graph,
            [dict(row, status="unresolved", reason="missing_sequence")],
        )
        return
    proteins = proteins or [target]
    acs = {t["accession"]} if t["accession"] else set(aliases)
    if not acs:
        ids = kg.accessions(seq)
        if len(ids) == 1:
            acs = set(ids)
    root = [g for g in annotations(kg, acs, terms) if terms[g][0] != "MF"]
    go_nodes = set(root)
    count = len(root)
    for sid in proteins:
        if sid != target:
            gids = go_by_protein[sid]
            go_nodes.update(gids)
            count += len(gids)
    doc = document(
        key, seq, t["taxon"], set(t["pdb"]) | set(pdbs), root, terms, t["af"]
    )
    write(db.protein_documents, [doc])
    row.update(
        status="mapped" if network_id else "isolated",
        sequence_hash=digest(seq),
        target_document=key,
        target=target,
        proteins=proteins,
        target_go=root,
        go_nodes=sorted(go_nodes),
        counts={
            "proteins": len(proteins),
            "first_hop": first,
            "go_nodes": len(go_nodes),
            "string_edges": int(links),
            "protein_go_edges": count,
        },
    )
    return row


def species(db, kg, tid, targets):
    fasta, aliases, links = files(tid)
    seqs, acs, pdbs = load_species(fasta, aliases)
    resolved = [(t, *resolve(t, seqs, acs)) for t in targets]
    nodes = sorted(seqs)
    index = {s: i for i, s in enumerate(nodes)}
    net = "STRING:" + VERSION + ":" + tid
    terms = {}
    graphs = []
    union = set()
    if any(sid for _, sid, _ in resolved):
        table = network(links, nodes)
        for t, sid, method in resolved:
            if sid:
                ids, first = neighborhood(table, index[sid])
                union.update(ids)
                graphs.append((t, sid, method, ids, first))
    reverse = defaultdict(list)
    go = {}
    for i in sorted(union):
        sid = nodes[i]
        go[sid] = annotations(kg, acs[sid], terms)
        for g in go[sid]:
            reverse[g].append(sid)
    results = []
    for t, sid, method in resolved:
        if not sid:
            results.append(publish(db, kg, t, terms, method=method))
    for t, sid, method, ids, first in graphs:
        proteins = [nodes[j] for j in ids]
        # Count edges inside the induced graph, including links between distance-two nodes.
        size = table[ids][:, ids].nnz // 2
        row = publish(
            db,
            kg,
            t,
            terms,
            net,
            sid,
            method,
            proteins,
            first,
            size,
            go,
            acs[sid],
            pdbs[sid],
        )
        row["string_sequence_exact"] = t["sequence"] == seqs[sid]
        results.append(row)
        for g in row["target_go"]:
            reverse.setdefault(g, [])
    # Taxa share GO IDs. Serialize their creation so two workers cannot both upsert
    # the same absent term. Adjacency and protein documents stay independent.
    with TERM_LOCK:
        publish_terms(db, terms)
    if union:
        write(
            db.protein_documents,
            (
                document(sid, seqs[sid], int(tid), pdbs[sid], gids, terms)
                for sid, gids in go.items()
            ),
        )
        write(
            db.knowledge_graph,
            (
                {
                    "_id": "adj:" + nodes[i],
                    "format": FORMAT,
                    "kind": "adjacency",
                    "links": packed(table, i),
                    "go": go[nodes[i]],
                }
                for i in sorted(union)
            ),
        )
        write(
            db.knowledge_graph,
            (
                {
                    "_id": net + ":" + g,
                    "format": FORMAT,
                    "kind": "reverse",
                    "proteins": ids,
                }
                for g, ids in reverse.items()
            ),
        )
        write(
            db.knowledge_graph,
            [{"_id": net, "format": FORMAT, "kind": "network", "nodes": nodes}],
        )
    write(db.knowledge_graph, results)
    print(
        tid,
        len(graphs),
        "mapped",
        len(resolved) - len(graphs),
        "isolated",
        len(union),
        "proteins",
        flush=True,
    )


class MemoryCollection(dict):
    """Same read interface for prediction on an uncatalogued sequence."""

    def find_one(self, query):
        return self.get(query["_id"])


def from_sequence(target):
    from types import SimpleNamespace

    from .knowledge import GlobalGraph

    candidates = []
    paths = sorted(ROOT.glob(f"*.protein.sequences.v{VERSION}.fa.gz"))
    for path in paths:
        tid = path.name.split(".")[0]
        if target.taxon and int(tid) != target.taxon:
            continue
        if not all(f.exists() for f in files(tid)):
            continue
        with gzip.open(path, "rt") as f:
            for name, seq in SimpleFastaParser(f):
                if seq == target.sequence:
                    candidates.append((tid, name.split()[0]))
    if target.accession:
        candidates = [
            (tid, sid)
            for tid, sid in candidates
            if target.accession in load_species(*files(tid)[:2])[1][sid]
        ]
    if len(candidates) != 1:
        raise ValueError(
            "Need one exact match among cached STRING proteomes. Check sequence, taxon and accession."
        )
    tid, sid = candidates[0]
    db = SimpleNamespace(
        knowledge_graph=MemoryCollection(), protein_documents=MemoryCollection()
    )
    case = {
        "mid": "query",
        "sequence": target.sequence,
        "taxon": int(tid),
        "accession": target.accession,
        "ids": [sid],
        "mapping": "query",
        "origin": "input",
        "pdb": [],
        "af": None,
    }
    with ProteinKG() as kg:
        species(db, kg, tid, [case])
    return GlobalGraph(db, db.knowledge_graph["moonprot:query"])


def current(t, old):
    if not old:
        return False
    if (
        old.get("sequence_hash") != (digest(t["sequence"]) if t["sequence"] else None)
        or old["accession"] != t["accession"]
        or old["taxon"] != t["taxon"]
        or old["sequence_source"] != t["origin"]
        or old["string_version"] != VERSION
        or old.get("identity_evidence") != t.get("identity_evidence")
    ):
        return False
    if not t["sequence"]:
        return old["status"] == "unresolved"
    if not t["species"]:
        return old["match"] == "no_string_taxon"
    if old["status"] == "mapped":
        return old["network"] == f"STRING:{VERSION}:{t['species']}" and (
            old["match"] not in ("xref", "xref_exact") or old["target"] in t["ids"]
        )
    return old["match"] == "ambiguous_or_absent"


def build(db, kg, download=False, refresh=False, workers=3, wait=0):
    db.knowledge_graph.create_index(
        [("moonprot_id", 1)],
        partialFilterExpression={"kind": "graph"},
        unique=True,
        name="by_moonprot",
    )
    db.knowledge_graph.create_index(
        [("sequence_hash", 1)],
        partialFilterExpression={"kind": "graph"},
        name="by_sequence",
    )
    groups = defaultdict(list)
    for t in inputs(db, kg):
        groups[t["species"] if t["sequence"] else None].append(t)
    save(
        ROOT / "groups.json",
        {str(tid): [t["mid"] for t in rows] for tid, rows in groups.items()},
    )
    if download:
        downloads([tid for tid in groups if tid])
    existing = (
        {}
        if refresh
        else {
            r["moonprot_id"]: r
            for r in db.knowledge_graph.find(
                {"format": FORMAT, "kind": "graph"},
                {"proteins": 0, "go_nodes": 0, "target_go": 0},
            )
        }
    )
    for tid, targets in list(groups.items()):
        changed = [t for t in targets if not current(t, existing.get(t["mid"]))]
        if not changed:
            del groups[tid]
        elif tid is None:
            groups[tid] = changed
    if None in groups:
        terms = {}
        rows = [
            publish(db, kg, t, terms, method="no_string_taxon")
            for t in groups.pop(None)
        ]
        publish_terms(db, terms)
        write(db.knowledge_graph, filter(None, rows))

    def run(tid):
        with ProteinKG() as index:
            species(db, index, tid, groups[tid])

    with ThreadPoolExecutor(workers) as pool:
        pending = sorted(groups, key=lambda tid: -len(groups[tid]))
        jobs = {}
        while pending:
            for tid in pending[:]:
                if all(p.exists() for p in files(tid)):
                    jobs[tid] = pool.submit(run, tid)
                    pending.remove(tid)
            if wait <= 0:
                break
            if pending:
                sleep(5)
                wait -= 5
        errors = []
        for tid, future in jobs.items():
            error = future.exception()
            if error:
                errors.append(tid)
                print(f"Failed taxon {tid} ({type(error).__name__})", flush=True)
        if pending:
            print("Waiting for source files:", pending)
    done = db.knowledge_graph.count_documents({"format": FORMAT, "kind": "graph"})
    print(done, "of", db.moonprot.count_documents({}), "records published", flush=True)
    if errors or pending:
        raise RuntimeError(
            f"Incomplete build. Retry failed groups {errors} and pending downloads {pending}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument(
        "--wait",
        type=int,
        default=0,
        help="Watch for completed downloads for this many seconds",
    )
    args = parser.parse_args()
    with database() as db, ProteinKG() as kg:
        build(db, kg, args.download, args.refresh, args.workers, args.wait)
