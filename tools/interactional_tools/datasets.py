"""Local, read-only access to TRRUST, GENCODE and RNAInter."""

import sqlite3
from contextlib import closing
from typing import Annotated, Literal

import duckdb
from pydantic import Field
from typing_extensions import TypedDict

from .._common import Limit, Offset, Provider, tool
from .sources import RELEASES

Species = Literal["human", "mouse"]
Symbol = Annotated[
    str, Field(min_length=1, max_length=100, description="Gene symbol, case insensitive.")
]
FeatureType = Literal["gene", "transcript", "both"]
Position = Annotated[int, Field(ge=1, description="1-based inclusive genomic coordinate.")]


class Regulation(TypedDict):
    transcription_factor: str
    target_gene: str
    mode: str
    publication_ids: list[str]


class Network(TypedDict):
    species: str
    total: int
    relationships: list[Regulation]


class TrrustTools(Provider):
    @tool(symbol="FUS", direction="both")
    def trrust_regulation(
        self,
        symbol: Symbol,
        species: Species = "human",
        direction: Literal["outgoing", "incoming", "both"] = "both",
        mode: Literal["Activation", "Repression", "Unknown"] | None = None,
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> Network:
        """Retrieve TRRUST v2 transcriptional regulation. Outgoing treats the gene as TF, incoming as target. Keep different modes and publication IDs as deposited. Unknown means direction of effect is unspecified."""
        path = self.data / "trrust" / f"trrust_rawdata.{species}.tsv"
        gene = symbol.upper()
        matches = []
        with path.open() as stream:
            for line in stream:
                tf, target, effect, ids = line.rstrip("\n").split("\t")
                if mode and effect != mode:
                    continue
                if (direction != "incoming" and tf.upper() == gene) or (
                    direction != "outgoing" and target.upper() == gene
                ):
                    matches.append(
                        Regulation(
                            transcription_factor=tf,
                            target_gene=target,
                            mode=effect,
                            publication_ids=ids.split(";"),
                        )
                    )
        return Network(
            species=species, total=len(matches), relationships=matches[offset : offset + limit]
        )


class Annotation(TypedDict):
    chrom: str
    start: int
    end: int
    strand: str
    feature: str
    gene_id: str
    gene_name: str
    gene_type: str
    transcript_id: str | None
    transcript_name: str | None
    transcript_type: str | None


class Annotations(TypedDict):
    species: str
    assembly: str
    release: str
    total: int
    features: list[Annotation]


class GencodeTools(Provider):
    def _select(self, species, condition, args, feature, offset, limit):
        path = self.data / "gencode" / f"{species}.sqlite"
        if not path.is_file():
            raise FileNotFoundError("Run python -m tools.interactional_tools.setup_data --only gencode")
        if feature != "both":
            condition = f"({condition}) AND feature=?"
            args.append(feature)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            count = db.execute("SELECT count(*) FROM features WHERE " + condition, args).fetchone()[0]
            rows = db.execute(
                "SELECT chrom,start,end,strand,feature,gene_id,gene_name,gene_type,"
                "transcript_id,transcript_name,transcript_type FROM features WHERE "
                + condition
                + " ORDER BY chrom,start,feature,end,gene_id,transcript_id LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        release, assembly, _ = RELEASES[species]
        return Annotations(
            species=species,
            assembly=assembly,
            release=release,
            total=count,
            features=[dict(x) for x in rows],
        )

    @tool(query="FUS", species="human", feature="gene")
    def gencode_lookup(
        self,
        query: Annotated[str, Field(min_length=1, max_length=100)],
        species: Species = "human",
        feature: FeatureType = "both",
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> Annotations:
        """Look up a gene symbol, transcript name or versioned/unversioned Ensembl gene or transcript ID. Returns GENCODE spans in 1-based inclusive coordinates. A gene query includes its transcripts unless filtered."""
        text = query.upper()
        base = text.split(".")[0]
        return self._select(
            species,
            "gene_name=? OR transcript_name=? OR (gene_base=? AND (?=gene_base OR ?=gene_id)) OR (transcript_base=? AND (?=transcript_base OR ?=transcript_id))",
            [text, text, base, text, text, base, text, text],
            feature,
            offset,
            limit,
        )

    @tool(assembly="GRCh38", chrom="chr16", start=31180131, end=31180140)
    def gencode_overlap(
        self,
        assembly: Literal["GRCh38", "GRCm39"],
        chrom: Annotated[str, Field(pattern=r"^chr[A-Za-z0-9_.-]+$")],
        start: Position,
        end: Position,
        feature: FeatureType = "gene",
        strand: Literal["+", "-"] | None = None,
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> Annotations:
        """Find overlapping GENCODE gene or transcript spans on reference chromosomes. Pass encode_peaks coordinates unchanged. Spans include introns. Overlap alone cannot assign a regulatory target."""
        if end < start:
            raise ValueError("end must be greater than or equal to start")
        species = "human" if assembly == "GRCh38" else "mouse"
        condition = "chrom=? AND start<=? AND end>=?"
        args = [chrom, end, start]
        if strand:
            condition += " AND strand=?"
            args.append(strand)
        return self._select(species, condition, args, feature, offset, limit)


class RnaInteraction(TypedDict):
    interaction_id: str
    rna: str | None
    rna_type: str | None
    rna_species: str | None
    protein: str
    protein_type: str | None
    protein_species: str | None
    rna_id: str | None
    protein_id: str | None
    score: float | None
    strong: str | None
    weak: str | None
    prediction: str | None


class RnaMatches(TypedDict):
    total: int
    interactions: list[RnaInteraction]


class RnaInterTools(Provider):
    @tool(symbol="FUS", protein_species="Homo sapiens", evidence="experimental")
    def rnainter_interactions(
        self,
        symbol: Symbol,
        protein_species: Annotated[
            str, Field(min_length=1, description="Scientific name of the protein's species.")
        ] = "Homo sapiens",
        rna_species: str | None = None,
        rna_type: str | None = None,
        evidence: Literal[
            "any", "experimental", "predicted", "predicted_only", "strong", "weak"
        ] = "any",
        min_score: Annotated[float, Field(ge=0, le=1)] | None = None,
        offset: Offset = 0,
        limit: Limit = 25,
    ) -> RnaMatches:
        """Search RNAInter v4 RNA–protein rows, highest scores first. Experimental means strong or weak evidence. Predicted may overlap experimental. Predicted_only excludes both experimental fields. Scores are database rankings."""
        path = self.data / "rnainter" / "rpi.parquet"
        if not path.is_file():
            raise FileNotFoundError(
                "Run python -m tools.interactional_tools.setup_data --only rnainter"
            )
        filters = ["symbol_key=?", "protein_species=?"]
        args = [str(path), symbol.upper(), protein_species]
        if rna_species:
            filters.append("rna_species=?")
            args.append(rna_species)
        if rna_type:
            filters.append("lower(rna_type)=lower(?)")
            args.append(rna_type)
        if min_score is not None:
            filters.append("score>=?")
            args.append(min_score)
        filters.append(
            {
                "any": "TRUE",
                "experimental": "(strong IS NOT NULL OR weak IS NOT NULL)",
                "predicted": "prediction IS NOT NULL",
                "strong": "strong IS NOT NULL",
                "weak": "weak IS NOT NULL",
                "predicted_only": "prediction IS NOT NULL AND strong IS NULL AND weak IS NULL",
            }[evidence]
        )
        source = " FROM read_parquet(?) WHERE " + " AND ".join(filters)
        with duckdb.connect(config={"threads": 2}) as db:
            total = db.execute("SELECT count(*)" + source, args).fetchone()[0]
            rows = db.execute(
                "SELECT * EXCLUDE(symbol_key)"
                + source
                + " ORDER BY score DESC NULLS LAST,interaction_id LIMIT ? OFFSET ?",
                [*args, limit, offset],
            )
            names = [col[0] for col in rows.description]
            return RnaMatches(
                total=total, interactions=[dict(zip(names, row)) for row in rows.fetchall()]
            )
