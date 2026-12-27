"""Publisher endpoints and the initial species/study selection."""

UNIPROT = "https://rest.uniprot.org/uniprotkb"
GOA = "https://ftp.ebi.ac.uk/pub/databases/GO/goa"
ONTOLOGY = "https://current.geneontology.org/ontology/go-basic.obo"
QUICKGO = "https://www.ebi.ac.uk/QuickGO/services/annotation"
PAX = "https://pax-db.org/downloads/6.1"
CROSSREF = "paxdb-uniprot-crossreferences.txt"
BGEE = "https://www.bgee.org/ftp/bgee_v16_0/download/calls/expr_calls"
ATLAS = "https://ftp.ebi.ac.uk/pub/databases/microarray/data/atlas"
GO_ORGANISMS = {
    9606: "human",
    10090: "mouse",
    10116: "rat",
    7227: "fly",
    6239: "worm",
    3702: "arabidopsis",
    559292: "yeast",
}
# PaxDb groups S288C with budding yeast at species level.
PAX_TAXA = (9606, 10090, 10116, 7227, 6239, 3702, 4932, 284812)
BGEE_SPECIES = {
    9606: "Homo_sapiens",
    10090: "Mus_musculus",
    10116: "Rattus_norvegicus",
    7227: "Drosophila_melanogaster",
    6239: "Caenorhabditis_elegans",
}
DEFAULT_STUDIES = ("E-GEOD-60590", "E-GTEX-8", "E-CURD-115", "E-PROT-29", "E-PROT-39")

# Human Protein Atlas table. Only the measurement columns listed in indexes.HPA_COLUMNS are kept.
HPA = "https://www.proteinatlas.org/download/proteinatlas.tsv.zip"
