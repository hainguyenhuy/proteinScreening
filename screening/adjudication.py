"""Pool observations across trials so the Chair can report one set of functions."""

from .constructor import assemble_graph, prediction_fields
from .contracts import validate_prediction
from .llm import keyed


def pool_observations(trials):
    """Give repeated global edges and document pages one ID across the available runs."""
    target = trials["base"]["local_graph"]["target"]
    nodes, edges, documents, activities, mapping = {}, {}, {}, {}, {}
    edge_ids, page_ids, labels = {}, {}, {}
    for branch, trial in trials.items():
        graph = trial["local_graph"]
        if graph["target"] != target:
            raise ValueError("Cannot combine trials for different targets")
        local = mapping[branch] = {}
        for node in graph["nodes"]:
            if node["origin"] == "global":
                nodes[node["id"]] = node
        for edge in graph["edges"]:
            if edge["origin"] != "global":
                continue
            ends = (edge["source"], edge["target"])
            if edge["type"] == "STRING":
                ends = sorted(ends)
            key = (edge["type"], *ends)
            eid = edge_ids.setdefault(key, f"E{len(edges) + 1}")
            edges.setdefault(eid, {**edge, "id": eid})
            local[edge["id"]] = eid
        for action in trial["trajectory"]:
            if action["action"] != "read_document":
                continue
            key = (action["node_id"], action["offset"])
            did = page_ids.setdefault(key, f"D{len(documents) + 1}")
            documents.setdefault(did, {**action, "id": did})
            local[action["id"]] = did
        for row in trial["prediction"]["functions"]:
            key = " ".join(row["activity"].casefold().split())
            label = labels.setdefault(key, row["activity"])
            entry = activities.setdefault(label, {"evidence": [], "against": [], "indirect": []})
            for field in ("evidence", "against"):
                for ref in row.get(field, []):
                    # Translate known references for the Chair's context only.
                    shared = local.get(ref, ref)
                    if shared not in entry[field]:
                        entry[field].append(shared)
                    if (
                        field == "evidence"
                        and row["support"] == "indirect"
                        and shared not in entry["indirect"]
                    ):
                        entry["indirect"].append(shared)
    return {
        "target": target,
        "nodes": list(nodes.values()),
        "edges": edges,
        "documents": documents,
        "activities": activities,
        "evidence_map": mapping,
    }


def prediction_schema(pool):
    """The pool provides context. The Chair can propose activities even if it is empty."""
    return keyed(prediction_fields())


def validate_report(pool, prediction):
    """Check the structure of the Chair's output independently of its evidence."""
    validate_prediction(prediction)
    labels, pairs = set(), set()
    for row in prediction["functions"]:
        label = row["activity"]
        if label in labels:
            raise ValueError("Report each activity at most once")
        labels.add(label)
    for pair in prediction["pairs"]:
        key = frozenset(pair["function_ids"])
        if key in pairs:
            raise ValueError("Report each function pair at most once")
        pairs.add(key)


def reviewed_graph(pool, prediction):
    """Keep observations and accepted functions. Hypotheses remain in the trial graphs."""
    return assemble_graph(
        pool["target"],
        pool["nodes"],
        pool["edges"],
        list(pool["documents"].values()),
        {**prediction, "new_nodes": [], "new_edges": []},
    )
