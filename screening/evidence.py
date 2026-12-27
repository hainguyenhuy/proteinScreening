"""Lossless ID bindings between a tool observation and the Explorer graph."""

import re
from copy import deepcopy

from .storage import compact

# Fields that locate an observation in a biological setting. A setting shared by observations in
# different layers is what lets the reader test whether an activity and its condition co-occur.
CONDITION_FIELDS = (
    "cell_type",
    "cell_line",
    "tissue",
    "organ",
    "anatomy",
    "compartment",
    "location",
    "stage",
    "disease",
)


def conditions_of(fact, layer):
    """The reported setting of one observation, as a {field: value} map usable as a context."""
    found = {}
    for key in CONDITION_FIELDS:
        value = fact.get(key)
        if isinstance(value, str) and value.strip():
            found[key] = value.strip()
    if layer == "conditional":
        # A conditional tool's primary value is itself the setting (a compartment, cell or tissue).
        value = fact.get("label") or fact.get("value") or fact.get("anatomy")
        field = fact.get("field") or fact.get("qualifier") or "setting"
        if isinstance(value, str) and value.strip() and value.strip() not in found.values():
            found.setdefault(field, value.strip())
    return found


def records(graph):
    result = {
        "query": {"id": "target", "sequence": graph.target.sequence},
        "nodes": [
            {
                "id": "target",
                "layer": "molecular",
                "kind": "chain",
                "value": graph.target.model_dump(
                    exclude={"sequence"}, exclude_none=True
                ),
            }
        ],
        "contexts": [],
        "sources": [],
        "edges": [],
    }
    seen = {"target"}
    context_ids = {}
    cond_nodes = {}
    for eid, edge in graph.edges.items():
        fact = graph.nodes[eid]["fact"]
        tool, layer, subject = edge["relation"], edge["layer"], edge["from"]
        if subject not in seen:
            seen.add(subject)
            result["nodes"].append(
                {
                    "id": subject,
                    "layer": layer,
                    "kind": "other_or_unverified",
                    "value": graph.nodes[subject]["subject"],
                }
            )
        node, source = "N" + eid[1:], "S" + eid[1:]
        if layer == "conditional":
            relation = (
                fact.get("qualifier") or fact.get("field") or "reported_condition"
            )
        elif layer == "relational":
            relation = (
                "participates_in" if tool == "reactome_events" else "associated_with"
            )
        else:
            relation = "characterized_by"
        result["nodes"].append(
            {"id": node, "layer": layer, "kind": tool, "value": fact}
        )
        # A reported setting becomes a context shared across every layer and observation, so the
        # reader can tell which observations share a cell type or compartment and which differ.
        # This is what makes the graph multi-evidence rather than a star of target rows.
        context = None
        setting = conditions_of(fact, layer)
        if setting:
            signature = tuple(sorted(setting.items()))
            if signature not in context_ids:
                members = []
                for field, value in setting.items():
                    condition = f"cond:{field}:{value}"
                    cond_nodes.setdefault(
                        condition,
                        {"id": condition, "layer": "conditional", "kind": field, "value": value},
                    )
                    members.append(condition)
                context_ids[signature] = f"C{len(context_ids) + 1}"
                result["contexts"].append(
                    {"id": context_ids[signature], "node_ids": members}
                )
            context = context_ids[signature]
        origin = sorted(
            set(re.findall(r"(?:PubMed|PMID):\s*(\d+)", compact(fact), re.IGNORECASE))
        )
        locator = {
            "tool": tool,
            "record": edge["source"],
            "pass": edge["round"],
            "row": edge["row"],
        }
        if edge.get("release"):
            locator["release"] = edge["release"]
        if edge["subject"].get("observed_accession"):
            locator["observed_accession"] = edge["subject"]["observed_accession"]
        if tool in {"swissprot_get", "uniprot_get", "uniprot_conditions"}:
            database = "UniProtKB"
        else:
            database = edge["source"]
        result["sources"].append(
            {
                "id": source,
                "locator": locator,
                "origin": ["PMID:" + p for p in origin] or [database],
            }
        )
        basis = (
            fact.get("basis")
            or fact.get("evidence")
            or fact.get("method")
            or {
                "sequence_properties": "computed from sequence",
                "uniprot_get": "curated annotation",
                "swissprot_get": "curated annotation",
                "string_partners": "association score",
                "alphafold_models": "predicted structure",
                "interpro_domains": "computed from sequence",
                "disorder_regions": "predicted from sequence",
                "pocket_prediction": "predicted from structure",
                "partner_modules": "computed from association scores",
                "hts_interactions": "affinity purification screen",
            }.get(tool, "database record")
        )
        if fact.get("negated") or fact.get("negative"):
            basis = f"negative observation: {basis}"
        elif not edge["eligible"]:
            basis = f"unverified for this chain: {basis}"
        result["edges"].append(
            {
                "id": eid,
                "subject": subject,
                "relation": relation,
                "object": node,
                "context_id": context,
                "source_id": source,
                "basis": basis,
                "layer": layer,
            }
        )
    result["nodes"].extend(cond_nodes.values())
    return result


def expand(observations, bindings):
    result = deepcopy(observations)
    for edge in result["edges"]:
        relation = bindings["edges"][edge["id"]]
        if relation != "as_recorded":
            edge["relation"] = relation
    result["limitations"] = bindings["limitations"]
    return result


def shared_records(value):
    """Use JSON pointers for repeated objects in multi-pass inputs. No truncation."""
    known = {}

    def pack(obj, path):
        if not isinstance(obj, (list, dict, str)):
            return obj
        if isinstance(obj, str) and len(obj) < 200:
            return obj
        key = compact(obj)
        if len(key) > 160:
            if key in known:
                return {"$ref": known[key]}
            known[key] = path
        if isinstance(obj, list):
            return [pack(v, f"{path}/{i}") for i, v in enumerate(obj)]
        if isinstance(obj, dict):
            return {
                k: pack(v, path + "/" + k.replace("~", "~0").replace("/", "~1"))
                for k, v in obj.items()
            }
        return obj

    return pack(value, "#")
