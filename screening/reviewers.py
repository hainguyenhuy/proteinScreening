"""Independent domain reviews, harness synthesis and final Chair adjudication."""

import json
import re
from pathlib import Path

from .adjudication import prediction_schema, validate_report
from .constructor import graph_page
from .contracts import ids, items, one, string
from .evidence import shared_records
from .experience import TEXT, check_general
from .llm import keyed
from .models import COMPONENTS
from .storage import save

TEMPLATE = Path(__file__).resolve().parents[1] / "harness" / "constructor"
DOMAINS = ("bio", "graph")


def validate_harness(harness):
    if set(harness) != {"version", *COMPONENTS}:
        raise ValueError("Expected version and all seven Constructor harness components")
    if type(harness["version"]) is not int or harness["version"] < 1:
        raise ValueError("Invalid harness version")
    for key in COMPONENTS:
        text = harness[key]
        if not isinstance(text, str) or not text.strip():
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
    if not proposal["edits"]:
        return validate_harness(result)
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


def _review(chat, graph, log, role, context, schema, validate=None):
    """Allow a reviewer to page through the global graph before deciding."""
    pages = []
    limit = 0 if context.get("final_only") else 2
    for turn in range(limit + 1):
        inspect = keyed(
            {
                "node_id": one(sorted(set(_visible_nodes(context, pages)))),
                "kind": one(("STRING", "ProteinKG25")),
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
                "reason": string(),
            }
        )
        contract = {"anyOf": [schema, keyed({"inspect": inspect})]} if turn < limit else schema

        def check(reply):
            if "inspect" not in reply and validate:
                validate(reply)

        answer = chat.structured(
            role + "_rsi",
            "ChairDecision" if role == "chair" else "Proposal",
            shared_records(
                {**context, "inspections": pages, "remaining_inspections": limit - turn}
            ),
            contract,
            log,
            None,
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


def proposal_schema(harness, experience):
    return keyed(
        {
            "base_version": {"const": harness["version"]},
            "assessment": string(),
            "experience_used": ids([e["id"] for e in experience["entries"]], 3),
            "edits": items(keyed({"component": one(COMPONENTS), "instruction": string()}), 3),
        }
    )


def propose(chat, graph, log, domain, overview, base, experience, target, folder):
    harness = base["harness"]
    context = {"global_graph": overview, "base": base, "experience": experience}
    proposal = _review(
        chat,
        graph,
        log,
        domain,
        context,
        proposal_schema(harness, experience),
        lambda item: revise(harness, item, target, experience),
    )
    candidate = revise(harness, proposal, target, experience)
    save(folder / domain / "proposal.json", proposal)
    log("proposal", domain=domain, proposal=proposal)
    return {"proposal": proposal, "harness": candidate}


def chair_schema(base, pool, *, final_only=False):
    if final_only:
        return keyed({"prediction": prediction_schema(pool)})
    harness = keyed(
        {"version": {"const": base["version"] + 1}, **{k: string() for k in COMPONENTS}}
    )
    return keyed({"next_harness": harness, "prediction": prediction_schema(pool)})


def validate_decision(base, pool, decision, target, experience, *, final_only=False):
    """Keep the reusable harness separate from case-specific claims and private lessons."""
    harness = validate_harness(decision["next_harness"])
    if final_only:
        if harness != base:
            raise ValueError("An observation without proposed edits must retain its harness")
    elif harness["version"] != base["version"] + 1:
        raise ValueError("Use the next harness version")
    private = [e[field] for e in experience["entries"] for field in TEXT]
    for key in COMPONENTS:
        text = harness[key]
        if text != base[key]:
            if text.strip().casefold() in ("base", "bio", "graph"):
                raise ValueError(f"Write the complete instruction for {key}")
            check_general(text, target, private)
    validate_report(pool, decision["prediction"])
    if re.search(r"\b(?:base|bio|graph):[FEDN]\d+\b", json.dumps(decision), re.IGNORECASE):
        raise ValueError("Cite shared evidence IDs and omit trial attribution")


def chair(chat, graph, log, overview, trials, pool, experience, target, folder, proposals):
    base = trials["base"]["harness"]
    final_only = not any(proposal["edits"] for proposal in proposals.values())
    context = {
        "global_graph": overview,
        "trials": trials,
        "proposals": proposals,
        "final_only": final_only,
        "activities": pool["activities"],
        "evidence_map": pool["evidence_map"],
        "experience": experience,
    }
    if not final_only:
        context["next_version"] = base["version"] + 1

    def resolve(reply):
        # Keep the saved decision format stable without asking the Chair to rewrite the harness.
        decision = {"next_harness": base, **reply} if final_only else reply
        validate_decision(base, pool, decision, target, experience, final_only=final_only)
        return decision

    reply = _review(
        chat,
        graph,
        log,
        "chair",
        context,
        chair_schema(base, pool, final_only=final_only),
        resolve,
    )
    decision = resolve(reply)
    save(folder / "chair.json", decision)
    save(folder / "evidence_map.json", pool["evidence_map"])
    log("chair_decision", decision=decision)
    return decision
