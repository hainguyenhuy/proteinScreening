"""Complete action review under bounded context. No length-based dropping of actions."""

from . import legacy_prompts as prompts
from .harness.workspace import EXPERIENCE_FILE
from .models import ChairChecks, Compose, Decision, Notes, PageChecks, Proposal, Review
from .storage import compact


def fits(chat, role, mission, data, budget):
    return not hasattr(chat, "fits") or chat.fits(role, mission, data, budget)


def digest(chat, role, field, value, log):
    """Read all pages with the same role. Preserve original inputs in the request trace."""
    notes = []

    def read(page):
        data = {"role": role, "field": field, "page": len(notes) + 1, "content": page}
        if field == "experience" and role in ("agent", "bio", "chair"):
            data["experience_file"] = EXPERIENCE_FILE
        if not fits(chat, role, prompts.NOTES, data, 240):
            if isinstance(page, dict) and len(page) > 1:
                entries = list(page.items())
                read(dict(entries[: len(entries) // 2]))
                read(dict(entries[len(entries) // 2 :]))
            elif isinstance(page, dict) and len(page) == 1 and field == "graph":
                key, value = next(iter(page.items()))
                if isinstance(value, (dict, list)) and len(value) > 1:
                    rows = list(value.items()) if isinstance(value, dict) else value
                    for part in (rows[: len(rows) // 2], rows[len(rows) // 2 :]):
                        read({key: dict(part) if isinstance(value, dict) else part})
                else:
                    read(compact(page))
            elif isinstance(page, list) and len(page) > 1:
                read(page[: len(page) // 2])
                read(page[len(page) // 2 :])
            else:
                text = page if isinstance(page, str) else compact(page)
                if len(text) < 100:
                    raise ValueError("Insufficient context for a page")
                read(text[: len(text) // 2])
                read(text[len(text) // 2 :])
            return
        answer = chat.ask(role, prompts.NOTES, data, Notes, {}, log, 240)
        notes.append(answer.notes)
        if role in ("explorer", "executor"):
            log.action(role, "read_page", field=field, page=data["page"], notes=answer.notes)

    read(value)
    log("paged", role=role, field=field, pages=len(notes))
    return {"page_notes": notes}


def prepare(chat, role, mission, context, budget, log, fields):
    ctx = dict(context)
    for field in fields:
        if fits(chat, role, mission, ctx, budget):
            break
        if len(compact(ctx.get(field))) > 740:
            ctx[field] = digest(chat, role, field, ctx[field], log)
    return ctx


def check_coverage(checks, actions):
    if set(checks) != set(actions) or any(not v.strip() for v in checks.values()):
        raise ValueError("Incomplete per-action review")


def review(chat, role, mission, context, choices, log):
    """Either evaluate the full trajectory at once or adjudicate each page before composing."""
    chair = role == "chair"
    actions = context["actions"]
    schema = Decision if chair else Review
    budget = (610 if chair else 380) + len(actions) * (11 if chair else 22)
    if len(actions) <= 16 and fits(chat, role, mission, context, budget):
        result = chat.ask(
            role, mission, context, schema, {**choices, "actions": list(actions)}, log, budget
        )
        check_coverage(result.checks, actions)
        return result
    checks = {}
    page_mission = (
        mission
        + """
# Current phase overrides the deliverable
This is an action audit page. Return only checks for exactly the listed action IDs.
Defer edits and final assessment until the synthesis phase."""
    )
    fixed = {k: v for k, v in context.items() if k not in ("actions", "candidates", "votes")}
    fixed = prepare(
        chat, role, page_mission, fixed, 1000, log, ["history", "experience", "observations"]
    )
    keys = list(actions)
    while keys:
        count = min(12, len(keys))
        while True:
            page = {k: actions[k] for k in keys[:count]}
            data = {**fixed, "actions": page}
            if chair:
                data["votes"] = {k: context["votes"][k] for k in page}
            cost = 90 + count * (14 if chair else 25)
            if fits(chat, role, page_mission, data, cost):
                break
            if count == 1:
                raise ValueError(f"Cannot fit complete action {keys[0]} for {role}")
            count = max(1, count // 2)
        result = chat.ask(
            role,
            page_mission,
            data,
            ChairChecks if chair else PageChecks,
            {"actions": list(page)},
            log,
            cost,
        )
        check_coverage(result.checks, page)
        checks.update(result.checks)
        keys = keys[count:]
    check_coverage(checks, actions)
    summary = {k: v for k, v in context.items() if k != "actions"}
    if "experience" in fixed:
        summary["experience"] = fixed["experience"]
    summary["completed_checks"] = checks
    synthesis = (
        mission
        + """
# Current phase overrides the deliverable
You already reviewed each action. Use completed_checks. Omit checks from this output.
Now return the remaining requested fields."""
    )
    budget = 660 if chair else 410
    summary = prepare(
        chat,
        role,
        synthesis,
        summary,
        budget,
        log,
        ["history", "experience", "observations", "votes", "completed_checks"],
    )
    result = chat.ask(
        role, synthesis, summary, Compose if chair else Proposal, choices, log, budget
    )
    return schema(checks=checks, **result.model_dump())
