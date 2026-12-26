"""Lossless ID bindings between a tool observation and the Explorer graph."""

import re
from copy import deepcopy

from .storage import compact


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
        context = None
        if layer == "conditional":
            context = "C" + eid[1:]
            result["contexts"].append({"id": context, "node_ids": [node]})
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
            }
        )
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
