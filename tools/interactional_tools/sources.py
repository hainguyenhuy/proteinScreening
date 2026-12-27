"""Pinned dataset versions and publisher URLs."""

RELEASES = {
    "human": ("50", "GRCh38", "2d273848c6068682fabea72fae4896a9"),
    "mouse": ("M39", "GRCm39", "00de1ed79904a24be84704aa9d84adce"),
}
GENCODE = "https://ftp.ebi.ac.uk/pub/databases/gencode"
TRRUST = "https://www.grnpedia.org/trrust/data"
RNA_FILE = "Download_data_RP.tar.gz"
RNA_URL = "http://www.rnainter.org/raidMedia/download/" + RNA_FILE
# Digest of the original v4 archive used here. This is a reproducibility check, computed locally.
RNA_SHA256 = "7b4d7ea335c18fa63c56ec4316e6c167894777560504c69a649aadbbefa93001"

# BioPlex 3.0 affinity purification-mass spectrometry networks, human cell lines.
BIOPLEX = "https://bioplex.hms.harvard.edu/data"
BIOPLEX_FILES = {
    "HEK293T": "BioPlex_293T_Network_10K_Dec_2019.tsv",
    "HCT116": "BioPlex_HCT116_Network_5.5K_Dec_2019.tsv",
}
BIOPLEX_COLUMNS = ["GeneA", "GeneB", "UniprotA", "UniprotB", "SymbolA", "SymbolB", "pW", "pNI", "pInt"]
