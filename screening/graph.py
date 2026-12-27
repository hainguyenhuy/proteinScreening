"""The Explorer builds a cumulative graph. Reviewers read it without changing it."""

import re

from .models import LAYERS
from .storage import compact

TABLES = (
    "rows",
    "events",
    "interactions",
    "relationships",
    "records",
    "participants",
    "features",
    "files",
    "peaks",
    "experiments",
    "mappings",
    "assignments",
    "atoms",
    "matches",
)
DISPLAY = (
    "evidence",
    "negated",
    "negative",
    "complex_expansion",
    "qualifier",
    "label",
    "code",
    "category",
    "value",
    "organ",
    "tissue",
    "cell_type",
    "extension",
    "anatomy",
    "stage",
    "expression",
    "kind",
    "interpro_id",
    "name",
    "start",
    "end",
    "scope",
    "reliability",
    "specificity",
    "unit",
    "pdb_id",
    "chains",
    "resolution_angstrom",
    "coverage",
    "cell_line",
    "probability",
    "module",
    "size",
    "members",
    "strength_to_target",
    "density",
    "rank",
    "residue_count",
    "species",
    "inferred",
    "disease",
    "stable_id",
    "rna",
    "protein",
    "strong",
    "weak",
    "prediction",
    "partner_symbol",
    "score",
    "method",
    "interaction_type",
    "a",
    "b",
    "references",
    "publications",
)
NONCLAIM = {
    "faiss_create",
    "faiss_search",
    "pdb_download",
    "alphafold_download",
    "aaindex_get",
    "aaindex_search",
    "uniprot_search",
    "atlas_studies",
    "atlas_design",
    "string_resolve",
}

# A shared identifier connects observations without merging their experimental contexts.
ENTITY_FIELDS = {
    "stable_id": "reactome_event",
    "go_id": "go_component",
    "rna_id": "rna",
    "partner_id": "partner",
    "pdb_id": "structure",
    "pdb_ids": "structure",
    "gene_id": "gene",
    "anatomy_id": "anatomy",
    "cell_type": "cell_type",
    "tissue": "tissue",
    "organ": "organ",
    "partner_symbol": "partner",
    "rna": "rna",
    "interaction_id": "interaction",
    "species": "species",
    "chain": "chain",
    "study_id": "study",
    "references": "reference",
    "publications": "reference",
    "file": "file",
}


def clipped(text, width):
    return text if len(text) <= width else text[: width - 1] + "…"


def records(tool, data):
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return [{"value": data}]
    if tool in ("uniprot_get", "swissprot_get"):
        return [
            {
                k: data[k]
                for k in (
                    "accession",
                    "protein_name",
                    "organism",
                    "length",
                    "functions",
                    "domains_and_motifs",
                    "pdb_ids",
                    "release",
                )
                if k in data
            }
        ]
    if tool == "sequence_properties":
        return [
            {
                k: round(v, 3) if isinstance(v, float) else v
                for k, v in data.items()
                if k not in ("counts", "fractions")
            }
        ]
    for key in TABLES:
        if isinstance(data.get(key), list):
            return data[key]
    return [data] if data else []


def describe(fact, width):
    if "functions" in fact:
        text = " ".join(fact["functions"])
        text = re.sub(r"\{[^}]*\}|\(PubMed:[^)]+\)", "", text)
        return clipped(f"{fact['protein_name']} | PDB {fact['pdb_ids'][:2]} | {text}", width)
    keep = {k: fact[k] for k in DISPLAY if k in fact and fact[k] not in (None, "", [])}
    return clipped(compact(keep or fact), width)


class Graph:
    def __init__(self, target):
        self.target = target
        self.nodes = {
            "target": {
                "type": "protein",
                **target.model_dump(exclude={"sequence"}),
                "length": len(target.sequence),
            }
        }
        self.edges = {}
        self.links = []
        self._seen = {}
        self.layers = {layer: [] for layer in LAYERS}
        self.builds = []

    def link_entities(self, eid, fact, args):
        for key, kind in ENTITY_FIELDS.items():
            values = fact.get(key) or args.get(key)
            if not values:
                continue
            for value in values if isinstance(values, list) else [values]:
                if not isinstance(value, str):
                    continue
                value = re.sub("^pubmed:", "PMID:", value, flags=re.IGNORECASE)
                node = f"{kind}:{value}"
                self.nodes.setdefault(node, {"type": kind, "identifier": value})
                self.links.append({"from": eid, "to": node, "relation": key})

    def ingest(self, tool, layer, args, data, round_num):
        meta = data if isinstance(data, dict) else {}
        subject = meta.get("subject", {})
        matched = not args.get("related")
        if "sequence" in meta:
            matched = matched and meta["sequence"] == self.target.sequence
        for value, expected in (
            (args.get("accession"), self.target.accession),
            (args.get("symbol"), self.target.gene),
            (args.get("protein_species"), self.target.species),
            (args.get("taxon"), self.target.taxon),
            (meta.get("accession"), self.target.accession or meta.get("accession")),
            (subject.get("observed_accession"), self.target.accession),
            (subject.get("taxon"), self.target.taxon),
        ):
            if value is not None and value != expected:
                matched = False
        ids = []
        for index, fact in enumerate(records(tool, data)[:12]):
            if not isinstance(fact, dict):
                fact = {"value": fact}
            valid = matched and not any(fact.get(k) for k in ("negated", "negative"))
            if fact.get("species") and self.target.species and tool == "reactome_events":
                valid &= fact["species"] == self.target.species
            # Overlapping pages must not inflate the amount of independent evidence.
            query = {k: v for k, v in args.items() if k not in ("limit", "offset")}
            key = (tool, compact(query), compact(fact), compact(subject))
            if key in self._seen:
                ids.append(self._seen[key])
                continue
            eid = f"E{1 + len(self.edges)}"
            self._seen[key] = eid
            ids.append(eid)
            observed = subject.get("observed_accession") or args.get("accession") or "target"
            source = "target" if matched else f"other:{observed}"
            self.nodes.setdefault(source, {"type": "other_or_unverified", "subject": subject})
            # Distinct observations stay separate even when compartment labels coincide.
            self.nodes[eid] = {"type": layer, "fact": fact}
            self.layers[layer].append(eid)
            self.link_entities(eid, fact, args)
            # The subject, the measurement and its object are distinct nodes.
            if layer == "conditional":
                value = fact.get("label") or fact.get("value") or fact.get("anatomy")
                relation = fact.get("qualifier") or fact.get("field") or "observed_in"
                kind = "context"
            elif layer == "relational":
                value = fact.get("name") or fact.get("partner_symbol") or fact.get("rna")
                relation = "participates_in" if tool == "reactome_events" else "associated_with"
                kind = "event" if tool == "reactome_events" else "interactor"
            else:
                value = fact.get("protein_name") or fact.get("pdb_id") or tool
                relation = "characterized_by"
                kind = "feature"
            if isinstance(value, str) and value:
                node = f"{kind}:{value}"
                self.nodes.setdefault(node, {"type": kind, "label": value})
                self.links.append(
                    {
                        "from": source,
                        "to": node,
                        "relation": relation,
                        "evidence": eid,
                        "layer": layer,
                        "positive": bool(valid),
                    }
                )
            self.edges[eid] = {
                "from": source,
                "to": eid,
                "layer": layer,
                "relation": tool,
                "round": round_num,
                "row": index,
                "subject": subject,
                "source": meta.get("source", tool),
                "release": meta.get("release"),
                "eligible": bool(valid and tool not in NONCLAIM),
                "direct_condition": bool(
                    valid
                    and layer == "conditional"
                    and fact.get("evidence") == "direct"
                    and not subject.get("related")
                ),
            }
        return ids

    def choices(self):
        usable = [
            e for e, edge in self.edges.items() if edge["eligible"] and edge.get("review") != "flagged"
        ]
        return {
            "evidence": usable,
            "conditions": [e for e in usable if self.edges[e]["direct_condition"]],
            "flag": list(self.edges),
        }

    def line(self, eid):
        edge = self.edges[eid]
        fact = self.nodes[eid]["fact"]
        state = edge.get("review", "observed")
        if not edge["eligible"]:
            state += " context-only"
        if edge["direct_condition"]:
            state += " direct"
        return f"{edge['from']} --{edge['relation']}--> {eid} [{state}] " + describe(
            fact, 700 if "functions" in fact else 240
        )

    def view(self, limit=None):
        """Round-robin preview for planning. The graph and build input keep every ID."""
        grouped = {}
        for eid, edge in self.edges.items():
            grouped.setdefault(edge["relation"], []).append(eid)
        result = {}
        for i in range(max(map(len, grouped.values()), default=0)):
            for group in grouped.values():
                if i < len(group):
                    eid = group[-i - 1]
                    line = self.line(eid)
                    if limit is None or len(compact(result)) + len(line) + 12 <= limit:
                        result[eid] = line
        return result

    def conflict(self, ids):
        for key in ("cell_type", "species", "tissue", "stage"):
            vals = {
                str(self.nodes[e]["fact"][key]).casefold()
                for e in ids
                if self.nodes[e]["fact"].get(key)
            }
            if len(vals) > 1:
                return True
        return False

    def connect(self, connections, round_num):
        rejected = []
        for c in connections:
            a, b = c.source, c.target
            if a not in self.edges or b not in self.edges:
                raise ValueError("Unknown graph endpoint")
            if (
                self.edges[a]["layer"] == self.edges[b]["layer"]
                or (
                    c.relation in ("candidate_context", "consistent_with")
                    and (self.conflict([a, b]) or not {a, b} <= set(self.choices()["evidence"]))
                )
                or (c.relation == "candidate_context" and b not in self.choices()["conditions"])
                or any(
                    (l["from"], l["to"], l["relation"]) == (a, b, c.relation) for l in self.links
                )
            ):
                rejected.append(c.model_dump())
                continue
            self.links.append(
                {
                    "from": a,
                    "to": b,
                    "relation": c.relation,
                    "basis": c.basis,
                    "round": round_num,
                    "author": "explorer",
                    "status": "proposed",
                }
            )
        return rejected

    def build(self, round_num, plan):
        for layer, ids in self.layers.items():
            selected = getattr(plan, layer)
            if not set(selected) <= set(ids) or (ids and not selected):
                raise ValueError(f"Invalid Explorer selection for {layer}")
        rejected = self.connect(plan.connections, round_num)
        self.builds.append({"round": round_num, **plan.model_dump(), "rejected": rejected})
        return self.builds[-1]

    def grounded(self, prediction, visible, log):
        choices = self.choices()
        accepted = []
        for item in prediction.hypotheses:
            if (
                not set(item.evidence) <= set(choices["evidence"]).intersection(visible)
                or all(self.edges[e]["layer"] == "conditional" for e in item.evidence)
                or self.conflict(item.evidence)
            ):
                log(
                    "excluded_hypothesis",
                    hypothesis=item.model_dump(),
                    reason="unsupported evidence ID",
                )
                continue
            conditions = [
                c
                for c in dict.fromkeys(item.conditions)
                if c in choices["conditions"]
                and c in visible
                and not self.conflict([*item.evidence, c])
            ]
            if conditions != item.conditions:
                log("filtered_conditions", original=item.conditions, kept=conditions)
            accepted.append(item.model_copy(update={"conditions": conditions}))
        return prediction.model_copy(update={"hypotheses": accepted})

    def report(self, prediction):
        rows = []
        for claim in prediction.hypotheses:
            rows.append(
                {
                    **claim.model_dump(),
                    "status": "hypothesis",
                    "candidate_contexts": [self.nodes[c]["fact"] for c in claim.conditions],
                    "context_link": "unconfirmed" if claim.conditions else "unknown",
                }
            )
        return {"target": self.nodes["target"], "hypotheses": rows, "gaps": prediction.gaps}

    def snapshot(self):
        return {
            "layers": self.layers,
            "builds": self.builds,
            "nodes": self.nodes,
            "edges": self.edges,
            "links": self.links,
        }


def describe_layer(graph, layer):
    """Read the Explorer's selected subgraph and label interpretations separately."""
    focus = graph.builds[-1][layer]
    rows = []
    for eid in dict.fromkeys(focus):
        row = graph.line(eid)
        for link in graph.links:
            if link.get("evidence") == eid:
                row += f" | {link['relation']} {link['to']}"
            elif link["from"] == eid and "author" in link and link["status"] != "flagged":
                row += f" | {link['author']} proposes {link['relation']} {link['to']} ({link['basis']})"
        rows.append(row)
    return "\n".join(rows) or f"No {layer} observation. Leave this layer unresolved."


def describe_molecular_graph(graph):
    return describe_layer(graph, "molecular")


def describe_interactional_graph(graph):
    return describe_layer(graph, "relational")


def describe_conditional_graph(graph):
    return describe_layer(graph, "conditional")


DESCRIBERS = (describe_molecular_graph, describe_interactional_graph, describe_conditional_graph)
