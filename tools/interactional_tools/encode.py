"""ENCODE experiment and file discovery plus validated BED peak access."""

import gzip
import hashlib
from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypedDict

from .._common import Offset, Provider, download, tool
from .networks import PageSize

PORTAL = "https://www.encodeproject.org"
ExperimentID = Annotated[str, Field(pattern=r"^ENCSR[0-9]{3}[A-Z]{3}$")]
FileID = Annotated[str, Field(pattern=r"^ENCFF[0-9]{3}[A-Z]{3}$")]


class Experiment(TypedDict):
    accession: str
    assay: str
    target: str
    biosample: str | None
    organism: str | None


class Experiments(TypedDict):
    source: str
    total: int
    experiments: list[Experiment]


class PeakFile(TypedDict):
    accession: str
    experiment: str
    assembly: str
    output_type: str
    subtype: str | None
    replicates: list[int]
    url: str


class PeakFiles(TypedDict):
    source: str
    total: int
    files: list[PeakFile]


class Peak(TypedDict):
    chrom: str
    start: int
    end: int
    strand: str
    name: str
    bed_score: float | None


class Peaks(TypedDict):
    file: PeakFile
    total: int
    peaks: list[Peak]


def peak_file(v):
    return PeakFile(
        accession=v["accession"],
        experiment=v["dataset"].strip("/").split("/")[-1],
        assembly=v["assembly"],
        output_type=v["output_type"],
        subtype=v.get("file_format_type"),
        replicates=v.get("biological_replicates", []),
        url=PORTAL + v["href"],
    )


def bed_rows(path):
    with gzip.open(path, "rt") as stream:
        for line in stream:
            if not line.strip() or line.startswith(("#", "track ", "browser ")):
                continue
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 3:
                raise ValueError("Expected at least three tab-separated BED columns")
            start, end = int(fields[1]) + 1, int(fields[2])
            if start < 1 or start > end:
                raise ValueError("Invalid BED interval")
            yield Peak(
                chrom=fields[0],
                start=start,
                end=end,
                name=fields[3] if len(fields) > 3 else ".",
                bed_score=float(fields[4]) if len(fields) > 4 and fields[4] != "." else None,
                strand=fields[5] if len(fields) > 5 else ".",
            )


class EncodeTools(Provider):
    def _search(self, fields, offset, limit, **filters):
        # The portal rejects the "from" parameter on projected searches.
        if offset + limit > 1000:
            raise ValueError("Request the first 1000 hits or narrow the ENCODE filters.")
        params = {
            **filters,
            "field": fields,
            "limit": offset + limit,
            "status": "released",
            "format": "json",
        }
        response = self.session.get(
            f"{PORTAL}/search/", params=params, headers={"Accept": "application/json"}, timeout=(10, 60)
        )
        if response.status_code == 404 and response.headers.get("Content-Type", "").startswith(
            "application/json"
        ):
            # ENCODE uses HTTP 404 for zero hits. Do not hide other HTTP failures.
            body = response.json()
            if body.get("total") == 0 and not body.get("@graph"):
                return response.url, 0, []
        response.raise_for_status()
        data = response.json()
        return response.url, data["total"], data["@graph"][offset : offset + limit]

    @tool(symbol="FUS", assay="eCLIP", biosample="K562")
    def encode_experiments(
        self,
        symbol: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")],
        assay: Literal["ChIP-seq", "eCLIP"],
        species: Literal["human", "mouse"] = "human",
        biosample: str | None = None,
        offset: Offset = 0,
        limit: PageSize = 10,
    ) -> Experiments:
        """Find released protein-targeted ENCODE ChIP-seq (DNA occupancy) or eCLIP (RNA binding) experiments by target label. Use the exact species-specific symbol and optional biosample term."""
        organism = {"human": "Homo sapiens", "mouse": "Mus musculus"}[species]
        filters = {
            "type": "Experiment",
            "assay_term_name": assay,
            "target.label": symbol,
            "replicates.library.biosample.donor.organism.scientific_name": organism,
        }
        if biosample:
            filters["biosample_ontology.term_name"] = biosample
        source, total, records = self._search(
            ["accession", "assay_title", "target.label", "biosample_ontology.term_name"],
            offset,
            limit,
            **filters,
        )
        return Experiments(
            source=source,
            total=total,
            experiments=[
                Experiment(
                    accession=x["accession"],
                    assay=x["assay_title"],
                    target=x["target"]["label"],
                    biosample=x.get("biosample_ontology", {}).get("term_name"),
                    organism=organism,
                )
                for x in records
            ],
        )

    @tool(experiment="ENCSR069EVH", assembly="GRCh38")
    def encode_peak_files(
        self,
        experiment: ExperimentID,
        assembly: str | None = None,
        offset: Offset = 0,
        limit: PageSize = 25,
    ) -> PeakFiles:
        """List released BED peak files for an experiment, including assembly, replicates and output type. Prefer replicated or IDR-filtered peaks where available. Check the assembly before comparing coordinates."""
        filters = {
            "type": "File",
            "dataset": f"/experiments/{experiment}/",
            "file_format": "bed",
            "file_format_type": ["narrowPeak", "broadPeak", "gappedPeak"],
        }
        if assembly:
            filters["assembly"] = assembly
        fields = [
            "accession",
            "file_format_type",
            "assembly",
            "biological_replicates",
            "output_type",
            "dataset",
            "href",
        ]
        source, total, records = self._search(fields, offset, limit, **filters)
        return PeakFiles(source=source, total=total, files=[peak_file(v) for v in records])

    @tool(file_id="ENCFF861KMV", limit=5)
    def encode_peaks(
        self,
        file_id: FileID,
        chrom: str | None = None,
        offset: Offset = 0,
        limit: PageSize = 20,
        refresh: bool = False,
    ) -> Peaks:
        """Read released ENCODE peaks, optionally filtered by chromosome. Convert BED to 1-based inclusive positions for gencode_overlap. BED scores are assay-specific. Cache verified BED files under data/encode."""
        response = self.session.get(
            f"{PORTAL}/files/{file_id}/",
            params={"frame": "object", "format": "json"},
            headers={"Accept": "application/json"},
            timeout=(10, 60),
        )
        response.raise_for_status()
        meta = response.json()
        if (
            meta.get("status") != "released"
            or meta.get("file_format") != "bed"
            or meta.get("file_format_type") not in ("narrowPeak", "broadPeak", "gappedPeak")
            or meta.get("accession") != file_id
            or not meta.get("href", "").startswith(f"/files/{file_id}/")
        ):
            raise ValueError("Choose a released ENCODE BED peak file returned by encode_peak_files.")
        info = peak_file(meta)
        path = self.data / "encode" / (file_id + ".bed.gz")

        def check(file):
            digest = hashlib.md5()
            with file.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != meta["md5sum"]:
                raise ValueError("ENCODE checksum mismatch. Retry with refresh=true.")

        if refresh or not path.exists():
            download(self.session, info["url"], path, check)
        else:
            check(path)
        peaks = []
        count = 0
        for row in bed_rows(path):
            if chrom is not None and row["chrom"] != chrom:
                continue
            if offset <= count < offset + limit:
                peaks.append(row)
            count += 1
        return Peaks(file=info, total=count, peaks=peaks)
