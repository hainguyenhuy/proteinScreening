"""Build read-only indexes from the publisher files, without loading entire datasets into memory."""

import gzip
import io
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

import duckdb


def index_bgee(source: Path, output: Path):
    fields = [
        "gene_id",
        "gene_name",
        "anatomy_id",
        "anatomy",
        "stage_id",
        "stage",
        "sex",
        "strain",
        "expression",
        "quality",
        "p_value",
        "score",
    ]
    with gzip.open(source, "rt") as file:
        header = file.readline().rstrip().replace('"', "").split("\t")
    if header != [
        "Gene ID",
        "Gene name",
        "Anatomical entity ID",
        "Anatomical entity name",
        "Developmental stage ID",
        "Developmental stage name",
        "Sex",
        "Strain",
        "Expression",
        "Call quality",
        "pValue",
        "Expression score",
    ]:
        raise ValueError(f"Unexpected Bgee columns in {source.name}")
    columns = {name: "VARCHAR" for name in fields}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp, duckdb.connect() as db:
        db.execute("SET threads=3")
        db.execute("SET memory_limit='3GB'")
        db.execute("SET enable_progress_bar=false")
        staged = Path(tmp) / output.name
        # Publisher sorts the calls by gene, so small row groups allow fast lookups.
        count = db.execute(
            f"""
            COPY (SELECT * FROM read_csv($1, delim='\t', header=true, columns={columns},
                 auto_detect=false, compression='gzip', quote='"', escape='"'))
            TO $2 (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 16384)
            """,
            [str(source), str(staged)],
        ).fetchone()[0]
        if not count:
            raise ValueError("Empty Bgee calls")
        staged.replace(output)
        return count


def build_index(output, builder, *sources):
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / output.name
        with closing(sqlite3.connect(staged)) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("PRAGMA cache_size=-120000")
            builder(db, *sources)
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("SQLite index failed validation")
        staged.replace(output)


def components(path):
    with gzip.open(path, "rt") as stream:
        for line in stream:
            if line.startswith("!"):
                continue
            row = line.rstrip("\r\n").split("\t")
            if len(row) != 17:
                raise ValueError(f"Expected GAF 2.x columns in {path.name}")
            if row[0] == "UniProtKB" and row[8] == "C":
                yield (row[1], int(row[12].split("|")[0].removeprefix("taxon:")), *row[3:8], *row[13:17])


def build_goa(db, paths, ontology):
    db.executescript("""
        CREATE TABLE components(accession TEXT, taxon INTEGER, qualifier TEXT, go_id TEXT,
            reference TEXT, code TEXT, support TEXT, date TEXT, assigned_by TEXT, extension TEXT, form TEXT);
        CREATE TABLE terms(go_id TEXT PRIMARY KEY, label TEXT);
    """)
    with ontology.open() as stream:
        current = None
        for line in stream:
            if line.startswith("id: GO:"):
                current = line[4:].strip()
            elif current and line.startswith("name: "):
                db.execute("INSERT INTO terms VALUES (?,?)", (current, line[6:].strip()))
                current = None
    if not db.execute("SELECT 1 FROM terms").fetchone():
        raise ValueError("Empty GO ontology")
    for path in paths:
        before = db.total_changes
        db.executemany("INSERT INTO components VALUES (?,?,?,?,?,?,?,?,?,?,?)", components(path))
        if before == db.total_changes:
            raise ValueError(f"No UniProtKB cellular component records in {path.name}")
    db.execute("CREATE INDEX by_accession ON components(accession, taxon)")
    db.execute("CREATE TABLE coverage AS SELECT DISTINCT taxon FROM components")


def build_pax(db, paths, links):
    db.executescript("""
        CREATE TABLE mappings(accession TEXT, external TEXT);
        CREATE TABLE studies(filename TEXT PRIMARY KEY, study_id TEXT, name TEXT, organ TEXT,
                             instrument TEXT, integrated INTEGER, publication TEXT);
        CREATE TABLE measures(external TEXT, filename TEXT, ppm REAL);
    """)
    taxa = {p.stem for p in paths}

    def mappings():
        with links.open() as stream:
            for line in stream:
                accession, key = line.strip().split("\t")
                taxon, sep, identifier = key.partition("-")
                if sep and taxon in taxa:
                    yield accession, f"{taxon}.{identifier}"

    db.executemany("INSERT INTO mappings VALUES (?,?)", mappings())
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            for filename in sorted(archive.namelist()):
                if not filename.endswith(".txt"):
                    continue
                metadata = {}
                with io.TextIOWrapper(archive.open(filename)) as stream:
                    for line in stream:
                        if line.startswith("#gene_name\tstring_external_id\tabundance"):
                            break
                        key, _, value = line[1:].partition(":")
                        metadata[key] = value.strip()
                    else:
                        raise ValueError(f"Missing PaxDb data header in {filename}")
                    db.execute(
                        "INSERT INTO studies VALUES (?,?,?,?,?,?,?)",
                        (
                            filename,
                            metadata["id"],
                            metadata["name"],
                            metadata["organ"],
                            metadata.get("instrument"),
                            metadata["integrated"] != "false",
                            metadata.get("link"),
                        ),
                    )

                    def measures(path=path, filename=filename, stream=stream):
                        for line in stream:
                            if not line.strip():
                                continue
                            _, external, ppm, *_ = line.rstrip("\n").split("\t")
                            if not external.startswith(path.stem + "."):
                                raise ValueError(f"Taxon mismatch in {filename}")
                            yield external, filename, float(ppm)

                    db.executemany("INSERT INTO measures VALUES (?,?,?)", measures())
    db.executescript("""
        CREATE INDEX by_external ON measures(external);
        CREATE INDEX by_protein ON mappings(accession);
        CREATE INDEX by_identifier ON mappings(external);
    """)
    if not db.execute("SELECT 1 FROM measures JOIN mappings USING(external) LIMIT 1").fetchone():
        raise ValueError("PaxDb cross-references did not match any records")


# The table also carries Protein class, Biological process, Molecular function and Disease
# involvement. Those restate what a protein does, so they are never copied into the index.
HPA_COLUMNS = {
    "Uniprot": "accession",
    "Gene": "gene",
    "Subcellular main location": "main",
    "Subcellular additional location": "additional",
    "Reliability (IF)": "reliability",
    "RNA tissue specificity": "tissue_class",
    "RNA tissue specific nTPM": "tissue_values",
    "RNA single cell type specificity": "cell_class",
    "RNA single cell type specific nCPM": "cell_values",
    "RNA cell line specificity": "line_class",
    "RNA cell line specific nTPM": "line_values",
}


def build_hpa(db, path):
    import csv

    names = list(HPA_COLUMNS.values())
    db.execute(f"CREATE TABLE hpa({', '.join(n + ' TEXT' for n in names)})")
    with zipfile.ZipFile(path) as archive:
        (member,) = [n for n in archive.namelist() if n.endswith(".tsv")]
        with archive.open(member) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8"), delimiter="\t")
            missing = set(HPA_COLUMNS) - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"HPA table lacks columns {sorted(missing)}")
            rows = (
                tuple(row[c] if c != "Uniprot" else acc for c in HPA_COLUMNS)
                for row in reader
                for acc in row["Uniprot"].replace(" ", "").split(",")
                if acc
            )
            db.executemany(f"INSERT INTO hpa VALUES ({','.join('?' * len(names))})", rows)
    if not db.execute("SELECT count(*) FROM hpa").fetchone()[0]:
        raise ValueError("Empty HPA table")
    db.execute("CREATE INDEX hpa_accession ON hpa(accession)")
