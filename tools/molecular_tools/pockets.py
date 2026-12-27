"""Ligand-binding pocket prediction from coordinates with the local P2Rank program."""

import csv
import os
import subprocess
import tempfile
from pathlib import Path

from typing_extensions import TypedDict

from .common import Limit, Offset, Provider, tool
from .structure import File

PROGRAM = "P2Rank 2.5.1"


class Pocket(TypedDict):
    rank: int
    score: float
    probability: float
    residue_count: int
    residues: list[str]
    center_angstrom: list[float]
    profile: str


def installed(data):
    root = data / "p2rank"
    prank, java = root / "p2rank" / "prank", root / "jre" / "bin" / "java"
    if not (prank.is_file() and java.is_file()):
        raise FileNotFoundError(
            "P2Rank is not installed. Run python -m tools.molecular_tools.setup_pockets"
        )
    return prank, root / "jre"


def parse_pockets(path, profile):
    """Read P2Rank's predictions file. Its columns are padded with spaces."""
    with path.open(newline="") as stream:
        reader = csv.reader(stream, skipinitialspace=True)
        header = [name.strip() for name in next(reader)]
        for values in reader:
            row = dict(zip(header, (v.strip() for v in values)))
            residues = sorted(
                (r.replace("_", ":") for r in row["residue_ids"].split()),
                key=lambda r: (r.split(":")[0], int(r.split(":")[1])),
            )
            yield Pocket(
                rank=int(row["rank"]),
                score=float(row["score"]),
                probability=float(row["probability"]),
                residue_count=len(residues),
                residues=residues,
                center_angstrom=[
                    float(row[k]) for k in ("center_x", "center_y", "center_z")
                ],
                profile=profile,
            )


class PocketTools(Provider):
    @tool(file="AF-P04406-F1-model_v6.cif", limit=3)
    def pocket_prediction(
        self, file: File, offset: Offset = 0, limit: Limit = 5
    ) -> list[Pocket]:
        """Predict ligand-binding pockets on a structure file with P2Rank, ranked by score. Each pocket lists its residues as chain:number, its probability of binding a ligand (0–1) and its center. An AlphaFold model uses the AlphaFold profile, any other file the default profile. An empty list means no pocket passed P2Rank's threshold. It does not show that the protein lacks a binding site."""
        root = (self.data / "structures").resolve()
        path = (root / file).resolve()
        if path.parent != root or not path.is_file():
            raise FileNotFoundError(f"Expected {file} under data/structures.")
        prank, jre = installed(self.data)
        profile = "alphafold" if file.startswith("AF-") else "default"
        env = {
            **os.environ,
            "JAVA_HOME": str(jre),
            "PATH": f"{jre / 'bin'}:{os.environ['PATH']}",
        }
        with tempfile.TemporaryDirectory() as out:
            run = subprocess.run(
                [
                    str(prank),
                    "predict",
                    "-c",
                    profile,
                    "-f",
                    str(path),
                    "-o",
                    out,
                    "-visualizations",
                    "0",
                    "-threads",
                    "2",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                cwd=out,
                check=False,
            )
            found = list(Path(out).glob("*_predictions.csv"))
            if run.returncode or not found:
                raise RuntimeError(
                    "P2Rank failed: " + (run.stderr or run.stdout)[-300:]
                )
            pockets = list(parse_pockets(found[0], profile))
        return pockets[offset : offset + limit]
