"""Independent domain reviews and composition of the three tested harnesses."""

import json
from pathlib import Path

from .constructor import graph_page
from .contracts import ids, items, one, string
from .evidence import shared_records
from .experience import TEXT, check_general
from .llm import keyed
from .models import COMPONENTS
from .storage import save

TEMPLATE = Path(__file__).resolve().parents[1] / "harness" / "constructor"
DOMAINS = ("bio", "graph")
TRIALS = ("base", *DOMAINS)
MAX_LENGTH = 650


def validate_harness(harness):
    if set(harness) != {"version", *COMPONENTS}:
        raise ValueError("Expected version and all seven Constructor harness components")
    if type(harness["version"]) is not int or harness["version"] < 1:
        raise ValueError("Invalid harness version")
    for key in COMPONENTS:
        text = harness[key]
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_LENGTH:
            raise ValueError(f"Invalid text for {key}")
    return harness


def load_harness(directory=TEMPLATE):
    path = Path(directory)
    if path.is_dir():
        path /= "harness.json"
    return validate_harness(json.loads(path.read_text(encoding="utf-8")))


def revise(base, proposal, target, experience):
    if proposal["base_version"] != base["version"]:
        raise ValueError("Stale proposal")
    result = dict(base)
    private = [e[field] for e in experience["entries"] for field in TEXT]
    for edit in proposal["edits"]:
        component, text = edit["component"], edit["instruction"].strip()
        if component not in COMPONENTS or result[component] != base[component]:
            raise ValueError("Unknown or repeated component")
        if text == base[component].strip():
            raise ValueError("Give a changed instruction")
        check_general(text, target, private)
        result[component] = text
    result["version"] += 1
    return validate_harness(result)


def compose(trials, decision):
    """Only instructions actually exercised in this comparison can be adopted."""
    base = trials["base"]["harness"]
    result = {"version": base["version"] + 1}
    for component in COMPONENTS:
        source = decision["composition"][component]
        result[component] = trials[source]["harness"][component]
    return validate_harness(result)


def _review(chat, graph, log, role, context, schema, validate=None):
    """Allow a reviewer to page through the global graph before deciding."""
    pages = []
    for turn in range(3):
        inspect = keyed(
            {
                "node_id": one(sorted(set(_visible_nodes(context, pages)))),
                "kind": one(("STRING", "ProteinKG25")),
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
                "reason": string(180),
            }
        )
        contract = {"anyOf": [schema, keyed({"inspect": inspect})]} if turn < 2 else schema

        def check(reply):
            if "inspect" not in reply and validate:
                validate(reply)

        answer = chat.structured(
            role + "_rsi",
            "Composition" if role == "chair" else "Proposal",
            shared_records({**context, "inspections": pages, "remaining_inspections": 2 - turn}),
            contract,
            log,
            1800,
            check,
        )
        if "inspect" not in answer:
            return answer
        request = answer["inspect"]
        page = graph_page(graph, request["node_id"], request["kind"], request["offset"])
        pages.append({"request": request, "page": page})
        log.action(role, "inspect_graph", request=request, page=page)


def _visible_nodes(context, pages):
    # A shared GO term also permits reverse traversal to its annotated proteins.
    yield context["global_graph"]["target"]
    visible = [*context["global_graph"]["pages"], *(p["page"] for p in pages)]
    for trial in context.get("trials", context).values():
        if isinstance(trial, dict):
            visible.extend(
                a["page"] for a in trial.get("trajectory", []) if a["action"] == "expand"
            )
    for page in visible:
        for edge in page["edges"]:
            yield edge["source"]
            yield edge["target"]


def propose(chat, graph, log, domain, overview, base, experience, target, folder):
    harness = base["harness"]
    schema = keyed(
        {
            "base_version": {"const": harness["version"]},
            "assessment": string(400),
            "experience_used": ids([e["id"] for e in experience["entries"]], 3),
            "edits": items(
                keyed({"component": one(COMPONENTS), "instruction": string(MAX_LENGTH)}), 3, 1
            ),
        }
    )
    context = {"global_graph": overview, "base": base, "experience": experience}
    proposal = _review(
        chat,
        graph,
        log,
        domain,
        context,
        schema,
        lambda item: revise(harness, item, target, experience),
    )
    candidate = revise(harness, proposal, target, experience)
    save(folder / domain / "proposal.json", proposal)
    log("proposal", domain=domain, proposal=proposal)
    return {"proposal": proposal, "harness": candidate}


def chair(chat, graph, log, overview, trials, experience, folder):
    schema = keyed(
        {
            "assessment": keyed({name: string(300) for name in TRIALS}),
            "experience_used": ids([e["id"] for e in experience["entries"]], 3),
            "composition": keyed({key: one(TRIALS) for key in COMPONENTS}),
            "reason": string(380),
        }
    )
    context = {"global_graph": overview, "trials": trials, "experience": experience}
    decision = _review(chat, graph, log, "chair", context, schema)
    adopted = compose(trials, decision)
    base = trials["base"]["harness"]
    changed = [key for key in COMPONENTS if adopted[key] != base[key]]
    decision["decision"] = "ADOPT" if changed else "KEEP_BASE"
    save(folder / "chair.json", decision)
    log("adopt", decision=decision, version=adopted["version"], changed=changed)
    return decision, adopted
