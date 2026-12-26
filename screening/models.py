"""Contracts for the two loops. Only the Explorer checkpoint can be edited."""

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Call(Record):
    tool: str
    args: dict


Component = Literal[
    "prompt", "guardrails", "memory", "tool_guidance", "skills", "scripts", "plugins"
]
COMPONENTS = get_args(Component)
LAYERS = ("molecular", "relational", "conditional")


class Edit(Record):
    component: Component | Literal["keep"]
    path: str = Field(default="", max_length=128)
    value: str = Field(max_length=600)
    operation: Literal["add", "replace", "remove"] = "add"


class Batch(Record):
    skills: list[str] = Field(default_factory=list, max_length=4)
    goal: str = Field(min_length=1, max_length=200)
    calls: list[Call] = Field(max_length=5)
    new_script: str = Field(max_length=500)


class Plan(Batch):
    molecular: Call
    relational: Call
    conditional: Call


class Connection(Record):
    source: str
    target: str
    relation: Literal["consistent_with", "in_tension_with", "candidate_context", "compare"]
    basis: str = Field(min_length=1, max_length=140)


class GraphPlan(Record):
    molecular: list[str] = Field(max_length=3)
    relational: list[str] = Field(max_length=3)
    conditional: list[str] = Field(max_length=3)
    connections: list[Connection] = Field(max_length=5)
    gaps: str = Field(max_length=200)


class Hypothesis(Record):
    function: str = Field(min_length=1, max_length=110)
    evidence: list[str] = Field(min_length=1, max_length=4)
    conditions: list[str] = Field(max_length=3)
    limitation: str = Field(min_length=1, max_length=165)


class Prediction(Record):
    hypotheses: list[Hypothesis] = Field(max_length=3)
    gaps: str = Field(max_length=180)


class Check(Record):
    function: Literal["matched", "partial", "missed", "unclear"]
    context: Literal["matched", "partial", "missed", "unclear"]
    basis: str = Field(min_length=1, max_length=165)


class Reflection(Record):
    function_checks: dict[str, Check]
    comparison: str = Field(max_length=680)
    studies_used: list[str] = Field(max_length=12)
    effect: Literal["helped", "hurt", "no observed effect", "confounded"]
    insight: str = Field(max_length=220)
    cue: str = Field(max_length=160)
    reusable: Edit
    evidence: list[str] = Field(max_length=5)


def checked_comparison(checks, functions, hypotheses):
    """A missing prediction cannot match a reference, even if it occurs elsewhere in the graph."""
    by_label = {f["source_label"]: f for f in functions}
    result = {}
    for label, check in checks.items():
        row = dict(check)
        reasons = []
        if not hypotheses and row["function"] != "missed":
            row["function"] = "missed"
            reasons.append("No activity was reported.")
        if not any(h["conditions"] for h in hypotheses):
            expected = "missed" if by_label[label].get("localization") else "unclear"
            if row["context"] != expected:
                row["context"] = expected
                reasons.append("No condition was reported.")
        if reasons:
            row["basis"] = " ".join(reasons) + " See the original model assessment in the trace."
        result[label] = row
    return result


class Notes(Record):
    notes: str = Field(min_length=1, max_length=720)


class PageChecks(Record):
    checks: dict[str, str]


class ChairChecks(Record):
    checks: dict[str, Literal["accept", "concern", "reject"]]


class Compose(Record):
    assessment: str = Field(min_length=1, max_length=320)
    composition: dict[str, list[str]]
    revisions: list[Edit] = Field(max_length=7)
    flag: list[str] = Field(default_factory=list, max_length=6)
    report: Prediction | None = None


class Proposal(Record):
    finding: str = Field(min_length=1, max_length=280)
    edits: list[Edit] = Field(max_length=7)


class Review(Proposal, PageChecks):
    """Single-call version of the paged reviewer protocol."""


class Decision(Compose, ChairChecks):
    """Chair resolutions plus the adopted composition and report."""
