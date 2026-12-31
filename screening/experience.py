"""Post-freeze feedback to a cumulative, reviewer-only lesson ledger."""

import re
from hashlib import sha256

from .contracts import items, one, string
from .evidence import shared_records
from .llm import keyed
from .storage import save

DOMAINS = ("biology", "graph")
TEXT = ("trigger", "lesson", "check", "exception")
# Keep the full audit on disk. Reserve room for recent, untested lessons even
# when one domain already has a long history of frequently supported checks.
PER_DOMAIN = 12


def reviewer_view(state):
    """A bounded brief from the full ledger, shared by all three reviewers."""
    selected = []
    for domain in DOMAINS:
        active = [
            entry
            for entry in state["entries"]
            if entry["domain"] == domain and entry["status"] == "active"
        ]
        recent = sorted(active, key=lambda e: e["last_seen"], reverse=True)
        reliable = sorted(recent, key=lambda e: e["support"] - 2 * e["challenges"], reverse=True)
        keep = {e["id"]: e for e in [*recent[: PER_DOMAIN // 3], *reliable]}
        for entry in list(keep.values())[:PER_DOMAIN]:
            selected.append({key: value for key, value in entry.items() if key != "evidence_refs"})
    return {
        "version": state["version"],
        "observations": len(state["observations"]),
        "total_entries": len(state["entries"]),
        "entries": selected,
    }


def change_schema(view, runs):
    common = {"run": one(runs), "justification": string()}
    add = keyed(
        {
            "action": {"const": "add"},
            **common,
            "domain": one(DOMAINS),
            **{key: string() for key in TEXT},
        }
    )
    variants = [add]
    if view["entries"]:
        variants.append(
            keyed(
                {
                    "action": one(("support", "challenge", "retire")),
                    **common,
                    "id": one(e["id"] for e in view["entries"]),
                }
            )
        )
    return keyed({"changes": items({"anyOf": variants}, 3)})


def _words(text):
    return tuple(re.findall(r"\w+", text.casefold()))


def _phrases(text, n):
    words = _words(text)
    return {words[i : i + n] for i in range(len(words) - n + 1)}


LOCAL = re.compile(
    r"\b(?:GO:\d+|PMID\W*\d+|L\d{3,}|R\d+A\d+|[EDFN]\d+|"
    r"\d+\.[a-z0-9_]+|[OPQ]\d[A-Z0-9]{3}\d|[A-NR-Z]\d[A-Z][A-Z0-9]{2}\d"
    r"(?:[A-Z][A-Z0-9]{2}\d)?|(?-i:[ACDEFGHIKLMNPQRSTVWY]{15,}))\b",
    re.IGNORECASE,
)


def check_general(text, target, protected=()):
    """Reject identifiers and verbatim excerpts in text crossing task boundaries."""
    if not text.strip() or LOCAL.search(text):
        raise ValueError("Use nonempty, general guidance without case identifiers")
    for value in (target.gene, target.accession, target.sequence):
        if value and re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.IGNORECASE):
            raise ValueError("Remove the target identifier or sequence")
    body = _phrases(text, 5)
    for source in protected:
        words = _words(source or "")
        if not words:
            continue
        if (len(words) >= 5 and _phrases(source, 5) & body) or (
            len(words) < 5 and words in _phrases(text, len(words))
        ):
            raise ValueError("Do not copy private feedback or lesson text")


def _protected(feedback):
    yield from (f.get("description") for f in feedback.get("functions", []))
    studies = feedback.get("studies") or {}
    for paper in studies.get("papers", []):
        yield paper.get("title")
        yield paper.get("abstractText")
    for citation in studies.get("citations", []):
        yield citation.get("text") if isinstance(citation, dict) else str(citation)


def publish(state, changes, target, feedback, reference, log):
    """Build a new snapshot. Repeated observations of a sequence count once per rule."""
    observation = len(state["observations"]) + 1
    digest = sha256(target.sequence.encode("ascii")).hexdigest()
    observed = [*state["observations"], {"reference": reference, "sequence_sha256": digest}]
    entries = {e["id"]: e for e in state["entries"]}
    seen = set()
    accepted = 0
    for change in changes:
        action = change["action"]
        if action == "add":
            entry = {key: change[key].strip() for key in TEXT}
            try:
                if not all(entry.values()):
                    raise ValueError("Blank lesson field")
                check_general(" ".join(entry.values()), target, _protected(feedback))
            except ValueError as exc:
                log("lesson_withheld", reason=str(exc))
                continue
            # Identical recommendations cannot acquire multiple votes per observation.
            match = next(
                (e for e in entries.values() if _words(e["lesson"]) == _words(entry["lesson"])),
                None,
            )
            if match:
                log("lesson_withheld", reason="Duplicate lesson", identifier=match["id"])
                continue
            key = f"L{len(entries) + 1:04d}"
            entry.update(id=key, domain=change["domain"], status="active", evidence_refs=[])
        else:
            key = change["id"]
            entry = entries[key]
            if key in seen or entry["status"] != "active":
                log("lesson_withheld", reason="Repeated or retired lesson", identifier=key)
                continue
        seen.add(key)
        refs = [
            *entry["evidence_refs"],
            {"observation": observation, "run": change["run"], "action": action},
        ]
        # A correction supersedes the earlier vote for the same sequence.
        votes = {observed[r["observation"] - 1]["sequence_sha256"]: r["action"] for r in refs}
        support = sum(value in ("add", "support") for value in votes.values())
        challenges = len(votes) - support
        confidence = "tentative"
        if support >= 2 and support > 2 * challenges:
            confidence = "moderate"
        if support >= 4 and not challenges:
            confidence = "strong"
        entries[key] = {
            **entry,
            "evidence_refs": refs,
            "last_seen": observation,
            "support": support,
            "challenges": challenges,
            "confidence": confidence,
            "status": "retired" if action == "retire" else "active",
        }
        accepted += 1
        log("lesson_accepted", identifier=key, action=action, run=change["run"])
    return {
        **state,
        "entries": list(entries.values()),
        "observations": observed,
        "version": state["version"] + int(accepted > 0),
    }


def reflect(chat, log, directory, state, history, target, feedback, reference):
    runs = {}
    for index, base in enumerate(history, 1):
        runs[f"{index}/base"] = {
            field: base[field] for field in ("trajectory", "prediction", "local_graph", "harness")
        }
        for domain, candidate in base.get("candidates", {}).items():
            runs[f"{index}/{domain}"] = candidate
    view = reviewer_view(state)
    studies = feedback.get("studies") or {}
    context = {
        "runs": runs,
        "proposals": [r["proposals"] for r in history if "proposals" in r],
        "final_prediction": history[-1].get("chair_decision", history[-1])["prediction"],
        "decisions": [r["chair_decision"] for r in history if "chair_decision" in r],
        "evidence_maps": [r["evidence_map"] for r in history if "evidence_map" in r],
        "ground_truth": feedback.get("functions", []),
        "studies": {
            "papers": [
                {key: p.get(key) for key in ("pmid", "doi", "title", "abstractText")}
                for p in studies.get("papers", [])
            ],
            "citations": studies.get("citations", []),
        },
        "experience": view,
    }
    response = chat.structured(
        "reflector_rsi",
        "Reflection",
        shared_records(context),
        change_schema(view, runs),
        log,
        None,
    )
    save(directory / "reflection.json", response)
    return publish(state, response["changes"], target, feedback, reference, log)
