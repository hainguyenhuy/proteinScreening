"""Bind the prompt's keyed, versioned edits to the installed seven file collections."""

import re
from copy import deepcopy

from .tree import ALWAYS, NAMED, check_guidance, compile_tree, identify


def collections(files, version=1):
    h = {"version": version, **{k: {} for k in (*ALWAYS, *NAMED)}}
    for path, body in files.items():
        component, name = identify(path)
        if name:
            h[component][name] = body.rstrip("\n")
        else:
            h[component] = {
                f"p{i}": v for i, v in enumerate(body.strip().split("\n\n"), 1) if v
            }
    return h


def render(h):
    files = {path: "\n\n".join(h[k].values()) + "\n" for k, path in ALWAYS.items()}
    for component, template in {
        "scripts": "scripts/{}.py",
        "plugins": "plugin/{}.ts",
        "skills": "skills/{}/SKILL.md",
    }.items():
        for key, body in h[component].items():
            path = template.format(key)
            if identify(path) != (component, key):
                raise ValueError("Unknown or unsafe file key")
            files[path] = body + "\n"
    return files


def revise(h, decision, catalog):
    if decision["base_version"] != h["version"]:
        raise ValueError("Stale harness version")
    changes = decision["edits"] if "edits" in decision else decision["adopted_edits"]
    if bool(changes) != (decision["decision"] != "KEEP_BASE"):
        raise ValueError("Inconsistent edit list")
    proposed = deepcopy(h)
    seen = set()
    for edit in changes:
        c, key, op = edit["component"], edit["key"], edit["op"]
        if c not in (*ALWAYS, *NAMED) or (c, key) in seen:
            raise ValueError("Unknown collection or repeated key")
        seen.add((c, key))
        before = h[c].get(key)
        if (op == "add") != (before is None) or before != edit["before"]:
            raise ValueError(
                f"Expected exact existing content of {c}.{key} or null for a new key"
            )
        after = edit["after"]
        if op == "remove" and after is None:
            del proposed[c][key]
        elif op in ("add", "replace") and after and after.strip():
            if c in ALWAYS:
                check_guidance(after, catalog)
            if c == "skills":
                # The key is authoritative, including for generated skill headers.
                if after.startswith("---\nname: "):
                    after = re.sub(r"^---\nname: [^\n]+", f"---\nname: {key}", after)
                else:
                    after = f"---\nname: {key}\ndescription: {after.strip().splitlines()[0][:110]}\n---\n{after}"
            proposed[c][key] = after
        else:
            raise ValueError("Invalid edit")
    proposed["version"] += int(proposed != h)
    files = render(proposed)
    compile_tree(files, catalog)
    return proposed
