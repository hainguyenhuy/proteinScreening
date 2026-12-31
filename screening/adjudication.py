"""Pool observations across trials so the Chair can report one set of functions."""

from .constructor import assemble_graph, pair_schema
from .contracts import ids, items, one, string, validate_prediction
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
                for ref in row[field]:
                    shared = local[ref]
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
    activities = pool["activities"]
    names = [f"F{i + 1}" for i in range(len(activities))]
    references = [*pool["edges"], *pool["documents"]]
    functions = {"const": []}
    if activities:
        function = keyed(
            {
                "id": one(names),
                "activity": one(activities),
                "context": string(),
                "support": one(("indirect", "tentative")),
                "evidence": ids(references, len(references), 1),
                "against": ids(references, len(references)),
                "rationale": string(),
            }
        )
        functions = items(function, len(activities))
    return keyed({"functions": functions, "pairs": pair_schema(names), "conclusion": string()})


def validate_report(pool, prediction):
    """Check that each reported activity uses its own observations, across any trials."""
    validate_prediction(prediction)
    labels, pairs = set(), set()
    for row in prediction["functions"]:
        label = row["activity"]
        if label not in pool["activities"] or label in labels:
            raise ValueError("Use each available activity at most once")
        labels.add(label)
        entry = pool["activities"][label]
        for field in ("evidence", "against"):
            refs = set(row[field])
            if len(refs) != len(row[field]) or not refs.issubset(entry[field]):
                raise ValueError(f"For {label}, select distinct {field} IDs from {entry[field]}")
        evidence = set(row["evidence"])
        if not evidence or evidence.intersection(row["against"]):
            raise ValueError("Cite support and separate it from opposing observations")
        if row["support"] == "indirect" and not evidence.intersection(entry["indirect"]):
            raise ValueError(f"Use tentative support for {label} with the selected evidence")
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
