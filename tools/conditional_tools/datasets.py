"""Query indexed cellular components, protein abundance and healthy expression calls."""

from contextlib import closing
from typing import Literal

import duckdb

from .._common import Limit, Offset, tool
from .evidence import (
    EvidenceProvider,
    Grade,
    Observation,
    Protein,
    Related,
    Results,
    Text,
    classify,
    number,
    page,
    readonly,
)
from .sources import BGEE, BGEE_SPECIES, PAX, PAX_TAXA


class Component(Observation):
    go_id: str
    label: str | None
    qualifier: str
    negated: bool
    code: str
    references: list[str]
    support: str
    assigned_by: str
    date: str
    extension: str
    form: str


class Components(Results):
    rows: list[Component]


class GOATools(EvidenceProvider):
    @tool(accession="P35637", evidence="direct")
    def goa_components(
        self,
        accession: Protein,
        related: Related | None = None,
        go_id: Text | None = None,
        evidence: Grade | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Components:
        """List GO cellular component annotations and their evidence codes, qualifiers and references. Only positive, referenced direct assays (IDA/HDA) qualify as observations. NOT rows are negated context. Counts are annotations, not distinct studies."""
        subject, _ = self.resolve(accession, related)
        ac, taxon = subject["observed_accession"], subject["taxon"]
        root = self.data / "goa"
        index = root / "components.sqlite"
        if (root / "global.sqlite").is_file():
            index = root / "global.sqlite"
        rows = []
        with closing(readonly(index)) as db:
            if not db.execute("SELECT 1 FROM coverage WHERE taxon=?", (taxon,)).fetchone():
                raise LookupError(f"No local GOA coverage for taxon {taxon}. Install --global-goa.")
            for row in db.execute(
                """SELECT qualifier, go_id, label, reference, code, support, date,
                assigned_by, extension, form FROM components LEFT JOIN terms USING(go_id)
                WHERE accession=? AND taxon=? ORDER BY go_id, code, reference, components.rowid""",
                (ac, taxon),
            ):
                if go_id and go_id.upper() != row["go_id"]:
                    continue
                annotation = dict(row)
                refs = annotation.pop("reference").split("|")
                negated = "NOT" in annotation["qualifier"].split("|")
                if negated:
                    decision = classify(subject, "Negated annotation. Do not infer presence.")
                elif annotation["code"] in {"IDA", "HDA"} and any(refs):
                    decision = classify(
                        subject, "Referenced GO direct assay on this gene product.", protein=True
                    )
                else:
                    decision = classify(subject, "Evidence code does not establish a direct assay.")
                if not evidence or decision["evidence"] == evidence:
                    rows.append(dict(**annotation, **decision, negated=negated, references=refs))
        rows.sort(key=lambda row: row["evidence"] == "context")
        return page(subject, "GOA/" + index.name, rows, offset, limit)


class Abundance(Observation):
    external: str
    mapped_accessions: list[str]
    dataset_taxon: int
    filename: str
    study_id: str
    name: str
    organ: str
    integrated: bool
    publication: str | None
    instrument: str | None
    ppm: float


class Abundances(Results):
    rows: list[Abundance]


class PaxTools(EvidenceProvider):
    @tool(accession="P35637", organ="brain", limit=5)
    def paxdb_abundance(
        self,
        accession: Protein,
        related: Related | None = None,
        organ: Text | None = None,
        integrated: bool | None = None,
        study: Text | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Abundances:
        """Return PaxDb 6.1 protein abundance in parts per million. Filter by exact organ (e.g. CELL_LINE), substring of study name or integrated status. Check mapping, taxon and publication before using a measurement."""
        subject, entry = self.resolve(accession, related)
        taxon = subject["taxon"]
        dataset_taxon = 4932 if taxon == 559292 else taxon
        if dataset_taxon not in PAX_TAXA:
            raise LookupError(f"No local PaxDb dataset for taxon {taxon}")
        ac = subject["observed_accession"]
        aliases = {ac, *entry.get("secondaryAccessions", [])}
        rows = []
        with closing(readonly(self.data / "paxdb" / "paxdb.sqlite")) as db:
            # A secondary accession may have been split between entries. Use it only
            # to interpret a mapping already anchored by the primary accession.
            keys = {
                row[0]
                for row in db.execute("SELECT external FROM mappings WHERE accession=?", (ac,))
                if row[0].startswith(f"{dataset_taxon}.")
            }
            if not keys:
                raise LookupError(f"No PaxDb accession mapping for {ac} in taxon {dataset_taxon}")
            for key in sorted(keys):
                mapped = sorted(
                    {r[0] for r in db.execute("SELECT accession FROM mappings WHERE external=?", (key,))}
                )
                for row in db.execute(
                    """SELECT * FROM measures JOIN studies USING(filename)
                                      WHERE external=? ORDER BY integrated, filename""",
                    (key,),
                ):
                    if organ and organ.upper() != row["organ"].upper():
                        continue
                    if study and study.casefold() not in row["name"].casefold():
                        continue
                    if integrated is not None and integrated != bool(row["integrated"]):
                        continue
                    if taxon != dataset_taxon:
                        decision = classify(
                            subject, "Species aggregate cannot establish a strain-specific observation."
                        )
                    elif not aliases.issuperset(mapped):
                        decision = classify(
                            subject, "PaxDb identifier maps to multiple UniProt entries."
                        )
                    elif row["integrated"]:
                        decision = classify(subject, "Integrated estimate across studies.")
                    elif row["ppm"] <= 0 or not row["publication"]:
                        decision = classify(subject, "No positive abundance with a study link.")
                    else:
                        decision = classify(
                            subject, "Single-study protein abundance mapped to one entry.", protein=True
                        )
                    rows.append(
                        {
                            **dict(row),
                            **decision,
                            "integrated": bool(row["integrated"]),
                            "dataset_taxon": dataset_taxon,
                            "mapped_accessions": mapped,
                        }
                    )
        return page(subject, f"{PAX}/datasets/{dataset_taxon}.zip", rows, offset, limit)


class Call(Observation):
    gene_id: str
    gene_name: str | None
    anatomy_id: str
    anatomy: str
    stage_id: str
    stage: str
    sex: str
    strain: str
    expression: str
    quality: str
    p_value: float | None
    score: float | None


class Calls(Results):
    rows: list[Call]


class BgeeTools(EvidenceProvider):
    @tool(accession="P35637", anatomy="UBERON:0000955", sex="any", limit=5)
    def bgee_expression(
        self,
        accession: Protein,
        related: Related | None = None,
        anatomy: Text | None = None,
        stage: Text | None = None,
        sex: Text | None = None,
        strain: Text | None = None,
        expression: Literal["present", "absent"] | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Calls:
        """Get Bgee v16 healthy gene expression calls via UniProt gene IDs. Match exact anatomy/stage name or ontology ID and exact sex/strain. Omit sex for all values, use 'any' for the aggregate. A call p-value does not compare two conditions."""
        subject, _ = self.resolve(accession, related)
        species = BGEE_SPECIES.get(subject["taxon"])
        if not species:
            raise LookupError(f"No local Bgee calls for taxon {subject['taxon']}")
        if not subject["gene_ids"]:
            raise LookupError("No stable gene ID available for Bgee")
        path = self.data / "bgee" / (species + ".parquet")
        if not path.exists():
            raise FileNotFoundError(f"Run conditional_tools.setup_data for {species}")
        conditions = ["gene_id IN (SELECT unnest(?))"]
        args = [str(path), subject["gene_ids"]]
        for field, value in (
            ("anatomy", anatomy),
            ("stage", stage),
            ("sex", sex),
            ("strain", strain),
            ("expression", expression),
        ):
            if value:
                clause = f"lower({field})=lower(?)"
                args.append(value)
                if field in {"anatomy", "stage"}:
                    clause += f" OR lower({field}_id)=lower(?)"
                    args.append(value)
                conditions.append("(" + clause + ")")
        source = " FROM read_parquet(?) WHERE " + " AND ".join(conditions)
        with duckdb.connect(config={"threads": 2}) as db:
            total = db.execute("SELECT count(*)" + source, args).fetchone()[0]
            result = db.execute(
                "SELECT *"
                + source
                + " ORDER BY gene_id, anatomy_id, stage_id, sex, strain LIMIT ? OFFSET ?",
                [*args, limit, offset],
            )
            names = [col[0] for col in result.description]
            rows = []
            for values in result.fetchall():
                data = dict(zip(names, values))
                data["score"] = number(data["score"])
                data["p_value"] = number(data["p_value"])
                rows.append(
                    dict(
                        **data, **classify(subject, "Expression call for the encoding gene.", gene=True)
                    )
                )
        return {
            "subject": subject,
            "source": f"{BGEE}/{species}_expr_simple_all_conditions.tsv.gz",
            "total": total,
            "offset": offset,
            "rows": rows,
        }
