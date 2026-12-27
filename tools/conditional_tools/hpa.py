"""Human Protein Atlas localization and expression measurements for human proteins."""

from contextlib import closing
from typing import Literal

from .._common import Limit, Offset, tool
from .evidence import (
    EvidenceProvider,
    Observation,
    Protein,
    Related,
    Results,
    classify,
    page,
    readonly,
)


class Measurement(Observation):
    label: str
    qualifier: Literal["localized_in", "expressed_in"]
    scope: str
    reliability: str | None
    specificity: str | None
    value: float | None
    unit: str | None


class Measurements(Results):
    rows: list[Measurement]


def pairs(text):
    """Read 'name: value;name: value' lists."""
    for item in filter(None, (text or "").split(";")):
        name, _, value = item.rpartition(":")
        yield name.strip(), float(value)


def split(text):
    return [part.strip() for part in (text or "").split(",") if part.strip()]


class HpaTools(EvidenceProvider):
    @tool(accession="P04406", limit=8)
    def hpa_localization(
        self,
        accession: Protein,
        related: Related | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> Measurements:
        """Report where the Human Protein Atlas finds a human protein: subcellular compartments seen by antibody immunofluorescence in cell lines, with the atlas's reliability grade, then the tissues, cell types and cell lines where its gene's RNA is enriched. Localization is measured on the protein. RNA enrichment is indirect. Only human proteins are covered. No function annotation is returned."""
        subject, _ = self.resolve(accession, related)
        if subject["taxon"] != 9606:
            raise LookupError("The Human Protein Atlas covers human proteins only.")
        index = self.data / "hpa" / "hpa.sqlite"
        with closing(readonly(index)) as db:
            row = db.execute(
                "SELECT * FROM hpa WHERE accession=?", (subject["observed_accession"],)
            ).fetchone()
        rows = []
        if row:
            for scope, names in (
                ("main location", row["main"]),
                ("additional location", row["additional"]),
            ):
                for name in split(names):
                    rows.append(
                        dict(
                            **classify(
                                subject,
                                "Antibody immunofluorescence in the Human Protein Atlas.",
                                protein=True,
                            ),
                            label=name,
                            qualifier="localized_in",
                            scope=scope,
                            reliability=row["reliability"] or None,
                            specificity=None,
                            value=None,
                            unit=None,
                        )
                    )
            for scope, category, values, unit in (
                ("tissue RNA", row["tissue_class"], row["tissue_values"], "nTPM"),
                ("single-cell-type RNA", row["cell_class"], row["cell_values"], "nCPM"),
                ("cell-line RNA", row["line_class"], row["line_values"], "nTPM"),
            ):
                basis = "Human Protein Atlas RNA expression of the encoding gene."
                listed = list(pairs(values))
                for name, value in listed or [("broadly expressed", None)]:
                    rows.append(
                        dict(
                            **classify(subject, basis, gene=True),
                            label=name,
                            qualifier="expressed_in",
                            scope=scope,
                            reliability=None,
                            specificity=category or None,
                            value=value,
                            unit=unit if value is not None else None,
                        )
                    )
        return page(subject, "Human Protein Atlas/" + index.name, rows, offset, limit)
