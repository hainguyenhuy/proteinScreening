"""Read-only traversal of a protein's global graph and local hypothesis construction."""

from jsonschema import Draft202012Validator

from .contracts import ids, items, one, string, validate_prediction
from .llm import keyed
from .models import COMPONENTS

PAGE_SIZE = 10
SEQUENCE_PAGE = 600
KINDS = ("STRING", "ProteinKG25")
DOCUMENT_FIELDS = (
    "id",
    "type",
    "taxon",
    "length",
    "sequence",
    "structure",
    "spatial_context",
    "cellular_context",
)


def graph_page(graph, node_id, kind, offset=0):
    """Page a single adjacency list. Keep the STRING score and the GO edge orientation."""
    if kind not in KINDS or offset < 0:
        raise ValueError("Invalid graph page")
    rows = graph.neighbors(node_id, offset=offset, limit=PAGE_SIZE + 1, kind=kind)
    for edge in rows:
        if edge["type"] != kind or node_id not in (edge["source"], edge["target"]):
            raise ValueError("Unexpected graph adjacency")
        if kind == "STRING" and not 0 <= edge["score"] <= 1000:
            raise ValueError("Invalid STRING confidence")
        if (
            kind == "ProteinKG25"
            and edge["source"] == graph.target
            and edge["aspect"] == "GO-Function"
        ):
            raise ValueError("Target molecular function in global graph")
    return {
        "node_id": node_id,
        "kind": kind,
        "offset": offset,
        "next_offset": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
        "edges": rows[:PAGE_SIZE],
    }


def graph_overview(graph):
    return {
        "target": graph.target,
        "summary": graph.summary(),
        "pages": [graph_page(graph, graph.target, kind) for kind in KINDS],
    }


def _read(graph, node_id, offset):
    row = graph.document(node_id)
    if row["id"] != node_id:
        raise ValueError("Document belongs to another node")
    document = {k: row[k] for k in DOCUMENT_FIELDS if k in row}
    if "sequence" in document:
        sequence = document["sequence"]
        document["sequence"] = sequence[offset : offset + SEQUENCE_PAGE]
        if offset + SEQUENCE_PAGE < len(sequence):
            document["next_offset"] = offset + SEQUENCE_PAGE
    return document


def _connected(target, edges):
    nodes = {target}
    while True:
        before = len(nodes)
        for edge in edges:
            ends = {edge["source"], edge["target"]}
            if ends & nodes:
                nodes.update(ends)
        if len(nodes) == before:
            return nodes


def _selection(nodes, edges, first, expand):
    offset = {"type": "integer", "minimum": 0, "maximum": 1000000}
    node = {"node_id": one(nodes), "offset": offset}
    page = keyed({**node, "kind": one(KINDS)})
    return keyed(
        {
            "goal": string(),
            "edges": ids(edges, 6, int(first)),
            "nodes": items(keyed(node), 3, int(first)),
            "expand": items(page, 2) if expand else {"const": []},
        }
    )


def _check_selection(target, plan, visible, selected, documents):
    if len(set(plan["edges"])) != len(plan["edges"]):
        raise ValueError("Select each edge once")
    edges = {**selected, **{i: visible[i] for i in plan["edges"]}}
    reachable = _connected(target, edges.values())
    if any(e["source"] not in reachable for e in edges.values()):
        raise ValueError("Include the intervening edges to the target")
    seen = {(d["node_id"], d["offset"]) for d in documents}
    for request in plan["nodes"]:
        node, offset = request["node_id"], request["offset"]
        if node not in reachable:
            raise ValueError("Connect document nodes to the target using selected edges")
        key = (node, offset)
        if key in seen:
            raise ValueError(
                f"Repeated document page {node} at offset {offset}. Omit this request. "
                "Use nodes=[] if no new documents are needed."
            )
        seen.add(key)
        if offset and not any(
            d["node_id"] == node and d["document"].get("next_offset") == offset for d in documents
        ):
            raise ValueError("Read offset 0 first, then use the returned next_offset")
    return edges


def _claim(fields, *, opposing=False):
    """Citations are optional annotations, independent of the graph's record IDs."""
    schema = keyed(fields)
    optional = ("evidence", "against") if opposing else ("evidence",)
    for key in optional:
        schema["properties"][key] = {"type": "array", "items": {"type": "string"}}
    return schema


def prediction_fields(functions=None):
    """Only the Constructor needs a predefined set of IDs for graph endpoints."""
    identifier = (
        one(functions) if functions is not None else {"type": "string", "pattern": "^F[1-9][0-9]*$"}
    )
    function = _claim(
        {
            "id": identifier,
            "activity": string(),
            "context": string(),
            "support": one(["indirect", "tentative"]),
            "rationale": string(),
        },
        opposing=True,
    )
    pair = keyed(
        {
            "function_ids": items(identifier, 2, 2),
            "status": one(["supported", "candidate", "unresolved", "excluded"]),
            "reason": string(),
        }
    )
    fields = {
        "functions": {"type": "array", "items": function},
        "pairs": {"type": "array", "items": pair},
        "conclusion": string(),
    }
    if functions is not None:
        count = len(functions)
        fields["functions"]["maxItems"] = count
        fields["pairs"]["maxItems"] = count * (count - 1) // 2
    return fields


def with_citation_defaults(result):
    """Keep the saved array fields stable when a model omits its references."""
    functions = [dict(row) for row in result["functions"]]
    for row in functions:
        row.setdefault("evidence", [])
        row.setdefault("against", [])
    return {**result, "functions": functions}


def _composition(nodes):
    functions = [f"F{i}" for i in range(1, 7)]
    extra = [f"N{i}" for i in range(1, 5)]
    endpoints = one([*nodes, *extra, *functions])
    return keyed(
        {
            "new_nodes": items(
                _claim({"id": one(extra), "label": string()}),
                4,
            ),
            "new_edges": items(
                _claim(
                    {
                        "source": endpoints,
                        "target": endpoints,
                        "relation": string(),
                        "rationale": string(),
                    }
                ),
                6,
            ),
            **prediction_fields(functions),
        }
    )


def assemble_graph(target, originals, selected, documents, result):
    """Keep the original records separate from model-generated hypotheses."""
    validate_prediction(result)
    nodes = [
        {
            **node,
            "origin": "global",
            "documents": [d["id"] for d in documents if d["node_id"] == node["id"]],
        }
        for node in originals
    ]
    edges = [{**e, "origin": "global"} for e in selected.values()]
    for node in result["new_nodes"]:
        nodes.append({**node, "type": "hypothesis", "origin": "constructed"})
    for function in result["functions"]:
        nodes.append(
            {
                "id": function["id"],
                "type": "predicted_function",
                "label": function["activity"],
                "origin": "constructed",
            }
        )
        edges.append(
            {
                "id": "P" + function["id"][1:],
                "source": target,
                "target": function["id"],
                "type": "predicted_function",
                "origin": "constructed",
                "context": function["context"],
                "evidence": function.get("evidence", []),
                "against": function.get("against", []),
                "support": function["support"],
                "rationale": function["rationale"],
            }
        )
    for index, edge in enumerate(result["new_edges"], 1):
        if edge["source"] == edge["target"]:
            raise ValueError("Use distinct endpoints")
        edges.append(
            {
                **edge,
                "id": f"I{index}",
                "type": "hypothesis",
                "origin": "constructed",
            }
        )
    names = {n["id"] for n in nodes}
    if len(names) != len(nodes) or names != _connected(target, edges):
        raise ValueError("Each node must have a unique ID and a path to the target")
    for edge in edges:
        if edge["source"] not in names or edge["target"] not in names:
            raise ValueError("Edge refers to an undefined node")
    return {"target": target, "nodes": nodes, "edges": edges}


def construct(chat, graph, harness, log, steps=3):
    """Each candidate starts with a fresh view. This interface has no experience reader."""
    if steps < 1:
        raise ValueError("At least one selection is required")
    if set(harness) - {"version", *COMPONENTS} or any(
        type(value) is not (int if key == "version" else str) for key, value in harness.items()
    ):
        raise ValueError("Only declarative Constructor harness fields are allowed")
    trajectory, documents = [], []
    edge_ids, selected = {}, {}

    def record(action, **details):
        log.action("constructor", action, **details)
        trajectory.append({"action": action, **details})

    def number(page):
        # The same undirected association seen from either endpoint has one provenance ID.
        rows = []
        for edge in page["edges"]:
            key = (edge["type"], *sorted((edge["source"], edge["target"])))
            eid = edge_ids.setdefault(key, f"E{len(edge_ids) + 1}")
            rows.append({**edge, "id": eid})
        return {**page, "edges": rows}

    overview = graph_overview(graph)
    pages = [number(page) for page in overview.pop("pages")]
    record("observe", graph={**overview, "pages": pages})
    target = graph.target
    context = {"harness": harness, **overview, "documents": documents}

    for step in range(steps):
        remaining = steps - step - 1
        visible = {e["id"]: e for p in pages for e in p["edges"]}
        visible.update(selected)
        nodes = sorted({target} | {e[k] for e in visible.values() for k in ("source", "target")})
        plan = chat.structured(
            "constructor",
            "Select",
            {
                **context,
                "pages": pages,
                "selected": list(selected.values()),
                "remaining": remaining,
            },
            _selection(nodes, visible, step == 0, remaining),
            log,
            None,
            lambda p, view=visible, kept=selected: _check_selection(
                target, p, view, kept, documents
            ),
        )
        selected = _check_selection(target, plan, visible, selected, documents)
        record("select", **plan)
        for request in plan["nodes"]:
            doc = {
                "id": f"D{len(documents) + 1}",
                **request,
                "document": _read(graph, **request),
            }
            record("read_document", **doc)
            documents.append(doc)
        if not plan["expand"]:
            break
        pages = []
        for request in plan["expand"]:
            page = number(graph_page(graph, **request))
            record("expand", page=page)
            pages.append(page)

    originals = [graph.node(i) for i in sorted(_connected(target, selected.values()))]
    result = chat.structured(
        "constructor",
        "Construct",
        {**context, "nodes": originals, "selected": list(selected.values())},
        _composition([n["id"] for n in originals]),
        log,
        None,
        lambda p: assemble_graph(target, originals, selected, documents, p),
    )
    local = assemble_graph(target, originals, selected, documents, result)
    prediction = with_citation_defaults(
        {k: result[k] for k in ("functions", "pairs", "conclusion")}
    )
    record(
        "construct",
        originals=originals,
        new_nodes=result["new_nodes"],
        new_edges=result["new_edges"],
    )
    record("deliver", prediction=prediction)
    return {"trajectory": trajectory, "local_graph": local, "prediction": prediction}


def validate_run(result):
    """Audit consistency with the saved observations, without a model or network."""
    events = iter(result["trajectory"])

    def take(action):
        event = next(events, None)
        if not event or event["action"] != action:
            raise ValueError(f"Expected {action} in Constructor trajectory")
        return {k: v for k, v in event.items() if k != "action"}

    def check(schema, value):
        error = next(Draft202012Validator(schema).iter_errors(value), None)
        if error:
            raise ValueError(error.message)

    overview = take("observe")["graph"]
    target, pages = overview["target"], overview["pages"]
    selected, documents = {}, []
    while True:
        visible = {e["id"]: e for page in pages for e in page["edges"]}
        visible.update(selected)
        nodes = sorted({target} | {e[k] for e in visible.values() for k in ("source", "target")})
        plan = take("select")
        check(_selection(nodes, visible, not documents, True), plan)
        selected = _check_selection(target, plan, visible, selected, documents)
        for request in plan["nodes"]:
            doc = take("read_document")
            if (
                doc["id"] != f"D{len(documents) + 1}"
                or doc["document"]["id"] != request["node_id"]
                or any(doc[k] != v for k, v in request.items())
            ):
                raise ValueError("Document retrieval does not match selection")
            documents.append(doc)
        if not plan["expand"]:
            break
        pages = []
        for request in plan["expand"]:
            page = take("expand")["page"]
            if any(page[k] != v for k, v in request.items()):
                raise ValueError("Retrieved page does not match selection")
            pages.append(page)
    construction = take("construct")
    originals = construction.pop("originals")
    nodes = [n["id"] for n in originals]
    if nodes != sorted(_connected(target, selected.values())):
        raise ValueError("Local nodes do not match the observed selection")
    prediction = take("deliver")["prediction"]
    if prediction != result["prediction"] or next(events, None) is not None:
        raise ValueError("Inconsistent Constructor delivery")
    response = {**construction, **prediction}
    check(_composition(nodes), response)
    if result["local_graph"] != assemble_graph(target, originals, selected, documents, response):
        raise ValueError("Local graph differs from trajectory")
