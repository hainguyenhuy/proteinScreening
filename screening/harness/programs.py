"""Interpret the permitted tool calls and declarative plugin hooks. Never import model code."""

import ast
import json
import math
import re

from ..models import LAYERS, Call
from ..storage import compact


def script_steps(body, catalog):
    """Interpret a bounded call language. Never execute model-supplied Python."""
    try:
        tree = ast.parse(body.strip(), mode="eval").body
    except (SyntaxError, ValueError) as exc:
        raise ValueError("Invalid tool script") from exc

    def walk(node):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            yield from walk(node.left)
            yield from walk(node.right)
            return
        args = {}
        if isinstance(node, ast.Call) and not node.args:
            for kw in node.keywords:
                if (
                    not kw.arg
                    or kw.arg in args
                    or not isinstance(kw.value, ast.Constant)
                    or not isinstance(kw.value.value, (str, int, float, bool))
                ):
                    raise ValueError("Use literal keyword parameters only")
                args[kw.arg] = kw.value.value
                if isinstance(args[kw.arg], float) and not math.isfinite(args[kw.arg]):
                    raise ValueError("Nonfinite argument")
            node = node.func
        if not isinstance(node, ast.Name) or node.id not in catalog:
            raise ValueError("Unknown script operation")
        name = node.id
        schema = catalog[name]
        if (
            set(args) - schema["properties"].keys()
            or set(args) & (AUTO | {"overwrite", "refresh"})
            or set(schema.get("required", ())) - AUTO - args.keys()
        ):
            raise ValueError(f"Unsupported arguments to {name}")
        for key, value in args.items():
            field = schema["properties"][key]
            if isinstance(value, str) and value.startswith("$"):
                if not re.fullmatch(r"\$prev\.[a-z][a-z_0-9]*(?:\.[0-9]+)?", value):
                    raise ValueError("Invalid previous observation reference")
                continue
            if "enum" in field and value not in field["enum"]:
                raise ValueError(f"Unsupported value for {name}.{key}")
        yield {"tool": name, "args": args}

    steps = list(walk(tree))
    if any(str(v).startswith("$") for v in steps[0]["args"].values()):
        raise ValueError("First step has no previous observation")
    if not 1 <= len(steps) <= 6 or len(set(map(compact, steps))) != len(steps):
        raise ValueError("A script needs one to six distinct operations")
    return steps


def resolve_step(step, previous, graph):
    """Bind scalar arguments from the first observation returned by the previous step."""
    call = Call.model_validate(step)
    for key, value in call.args.items():
        if not isinstance(value, str) or not value.startswith("$prev."):
            continue
        if not previous:
            raise ValueError(f"No previous result for {value}")
        _, field, *index = value.split(".")
        fact = graph.nodes[previous[0]]["fact"]
        bound = fact.get(field)
        if index:
            i = int(index[0])
            bound = bound[i] if isinstance(bound, list) and i < len(bound) else None
        if not isinstance(bound, (str, int, float, bool)):
            raise TypeError(f"No scalar result for {value}")
        call.args[key] = bound
    return call


def plugin_rule(value, catalog):
    if value in {"deduplicate", "direct_only", "small_pages"}:
        return None
    match = re.fullmatch(r"([a-z_0-9]+):(limit|evidence|offset)=([a-z0-9_]+)", value)
    if not match:
        raise ValueError("Invalid pre-call plugin")
    scope, key, val = match.groups()
    if scope not in (*LAYERS, *catalog):
        raise ValueError("Unknown plugin scope")
    if scope in catalog and key not in catalog[scope]["properties"]:
        raise ValueError("Plugin field missing from tool")
    if key in {"limit", "offset"} and val.isdigit() and 0 < int(val) <= 12:
        return scope, key, int(val)
    if key == "evidence" and val == "direct":
        return scope, key, val
    raise ValueError("Unsupported plugin value")


AUTO = {"sequence", "accession", "identifier", "symbol", "taxon", "protein_species"}


def parse_script(source, catalog):
    """A script consists solely of sequential tools.<registered_name>(keyword=value) calls."""
    try:
        statements = ast.parse(source).body
    except (SyntaxError, ValueError) as exc:
        raise ValueError("Invalid script syntax") from exc
    if len(statements) != 1 or not isinstance(statements[0], ast.FunctionDef):
        raise ValueError("One run(tools) definition required")
    func = statements[0]
    if (
        func.name != "run"
        or func.decorator_list
        or func.returns
        or ast.unparse(func.args) != "tools"
    ):
        raise ValueError("Expected def run(tools)")
    calls = []
    for stmt in func.body:
        if not (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Attribute)
            and isinstance(stmt.value.func.value, ast.Name)
            and stmt.value.func.value.id == "tools"
        ):
            raise ValueError("Expected a catalog call on tools")
        calls.append(ast.unparse(stmt.value).removeprefix("tools."))
    return script_steps("+".join(calls), catalog)


def render_script(expression, catalog):
    lines = ["def run(tools):"]
    for step in script_steps(expression, catalog):
        args = ", ".join(f"{k}={v!r}" for k, v in step["args"].items())
        lines.append(f"    tools.{step['tool']}({args})")
    return "\n".join(lines) + "\n"


def parse_plugin(source, catalog):
    match = re.fullmatch(r"export default (\{.*\}) as const;", source.strip(), re.DOTALL)
    if not match:
        raise ValueError("Expected an exported beforeTool rule")
    hook = json.loads(match[1])
    if set(hook) != {"beforeTool"} or not isinstance(hook["beforeTool"], str):
        raise ValueError("Expected a single beforeTool rule")
    rule = hook["beforeTool"]
    plugin_rule(rule, catalog)
    return rule
