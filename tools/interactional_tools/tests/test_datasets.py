"""Exercise each index with tiny independent data, including mixed evidence and boundary cases."""

import gzip
import io
import tarfile

import pytest

from tools.interactional_tools import InteractionalTools
from tools.interactional_tools.setup_data import build_gencode, build_rna, check_rna


@pytest.fixture
def kit(tmp_path):
    with InteractionalTools(tmp_path) as tools:
        yield tools


def result(kit, tool, **params):
    reply = kit.call(tool, params)
    assert reply["ok"], reply
    return reply["result"]


def test_regulation_keeps_conflicting_evidence(kit, tmp_path):
    folder = tmp_path / "trrust"
    folder.mkdir()
    (folder / "trrust_rawdata.human.tsv").write_text(
        "TF1\tG\tActivation\t1;2\nTF1\tG\tRepression\t3\nG\tH\tUnknown\t4\n"
    )
    rows = result(kit, "trrust_regulation", symbol="g", direction="incoming", limit=1)
    assert rows["total"] == 2 and rows["relationships"][0]["publication_ids"] == ["1", "2"]
    assert result(kit, "trrust_regulation", symbol="G", mode="Unknown")["total"] == 1
    assert result(kit, "trrust_regulation", symbol="H", direction="outgoing")["total"] == 0


@pytest.fixture
def annotations(tmp_path):
    root = tmp_path / "gencode"
    root.mkdir()
    attrs = 'gene_id "ENSG01.2"; gene_type "protein_coding"; gene_name "ABC"; '
    lines = [
        "chr1\tSRC\tgene\t10\t20\t.\t+\t.\t" + attrs,
        "chr1\tSRC\ttranscript\t12\t18\t.\t+\t.\t"
        + attrs
        + 'transcript_id "ENST01.3"; transcript_name "ABC-201"; transcript_type "protein_coding";',
    ]
    p = root / "sample.gtf.gz"
    p.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode()))
    return build_gencode(p, root / "human.sqlite")


def test_gencode_version_and_transcript(kit, annotations):
    assert annotations == {"gene": 1, "transcript": 1}
    for query in ("abc", "ENSG01", "ENSG01.2"):
        assert result(kit, "gencode_lookup", query=query)["total"] == 2
    assert result(kit, "gencode_lookup", query="ENSG01.1")["total"] == 0
    for query in ("ENST01", "ENST01.3", "ABC-201"):
        r = result(kit, "gencode_lookup", query=query)
        assert r["total"] == 1 and r["features"][0]["gene_name"] == "ABC"


def test_gencode_inclusive_end_and_strand(kit, annotations):
    args = {"assembly": "GRCh38", "chrom": "chr1", "start": 20, "end": 21}
    assert result(kit, "gencode_overlap", **args)["total"] == 1
    assert result(kit, "gencode_overlap", strand="-", **args)["total"] == 0
    assert result(kit, "gencode_overlap", **{**args, "start": 21})["total"] == 0
    assert not kit.call("gencode_overlap", {**args, "start": 22})["ok"]


def test_rna_evidence_sets(kit, tmp_path):
    folder = tmp_path / "rnainter"
    folder.mkdir()
    path = folder / "sample.tar.gz"
    header = "RNAInterID\tInteractor1.Symbol\tCategory1\tSpecies1\tInteractor2.Symbol\tCategory2\tSpecies2\tRaw_ID1\tRaw_ID2\tscore\tstrong\tweak\tpredict\n"
    tsv = header + "".join(
        f"RP{i}\tXYZ\tlncRNA\tHomo sapiens\tFUS\tRBP\tHomo sapiens\tID1\tID2\t0.{i}\t{values}\n"
        for i, values in enumerate(["CLIP\tN/A\tN/A", "N/A\tRIP\tpred", "N/A\tN/A\tpred"], 1)
    )
    with tarfile.open(path, "w:gz") as archive:
        member = tarfile.TarInfo("Download_data_RP.txt")
        member.size = len(tsv.encode())
        archive.addfile(member, io.BytesIO(tsv.encode()))
    assert build_rna(path, folder / "rpi.parquet") == {"interactions": 3}
    for evidence, expected in [
        ("any", 3),
        ("predicted", 2),
        ("predicted_only", 1),
        ("experimental", 2),
        ("strong", 1),
        ("weak", 1),
    ]:
        hits = result(kit, "rnainter_interactions", symbol="fus", evidence=evidence, rna_type="lncrna")
        assert hits["total"] == expected
    hits = result(kit, "rnainter_interactions", symbol="FUS", min_score=0.25)
    assert hits["interactions"][0]["interaction_id"] == "RP3" and hits["total"] == 1
    assert (
        result(kit, "rnainter_interactions", symbol="Fus", protein_species="Mus musculus")["total"] == 0
    )


def test_archive_validation(tmp_path):
    path = tmp_path / "bad.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(tarfile.TarInfo("../other"))
    with pytest.raises(ValueError):
        check_rna(path)
