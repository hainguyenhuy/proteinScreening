"""Load and edit the seven file types in an Explorer checkpoint."""

import difflib
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from ..models import Edit
from ..storage import compact
from .programs import parse_plugin, parse_script, render_script

TEMPLATE = Path(__file__).resolve().parents[2] / "harness" / "explorer"
ALWAYS = {
    "prompt": "systemprompt.md",
    "guardrails": "guardrails.md",
    "memory": "LongTermMEMORY.md",
    "tool_guidance": "tool_descriptions/tool_guidance.md",
}
NAMED = {
    "skills": r"skills/([a-z][a-z0-9_-]{0,63})/SKILL\.md",
    "scripts": r"scripts/([a-z][a-z_0-9]{1,39})\.py",
    "plugins": r"plugin/([a-z][a-z0-9_-]{0,63})\.ts",
}
Tree = dict[str, str]


def identify(path):
    for key, filename in ALWAYS.items():
        if path == filename:
            return key, None
    for key, pattern in NAMED.items():
        match = re.fullmatch(pattern, path)
        if match:
            return key, match[1]
    raise ValueError(f"Path outside Explorer editable files: {path}")


def read_tree(root: Path) -> Tree:
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Invalid harness directory {root}")
    files = {}
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise ValueError("Harness symlinks are not supported")
        if item.is_dir() or (item.parent.name == "__pycache__" and item.suffix == ".pyc"):
            continue
        path = item.relative_to(root).as_posix()
        identify(path)
        if not item.is_file():
            raise ValueError(f"Expected a regular file: {path}")
        files[path] = item.read_text(encoding="utf-8")
    missing = set(ALWAYS.values()) - files.keys()
    if missing:
        raise ValueError(f"Missing required Explorer files: {sorted(missing)}")
    return files


def write_tree(root: Path, files: Tree):
    """Publish a new directory once, without changing any earlier version."""
    root.parent.mkdir(parents=True, exist_ok=True)
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    with TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "harness"
        for path, body in files.items():
            identify(path)
            file = stage / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(body, encoding="utf-8")
        if read_tree(stage) != files:
            raise ValueError("Checkpoint failed file round trip")
        stage.rename(root)


def diff(before: Tree, after: Tree):
    lines = []
    for path in sorted(before.keys() | after.keys()):
        for line in difflib.unified_diff(
            before.get(path, "").splitlines(keepends=True),
            after.get(path, "").splitlines(keepends=True),
            fromfile="a/" + path if path in before else "/dev/null",
            tofile="b/" + path if path in after else "/dev/null",
        ):
            lines.append(line)
            if not line.endswith("\n"):
                lines.append("\n\\ No newline at end of file\n")
    return "".join(lines)


def parse_skill(name, text):
    header = re.fullmatch(
        r"---\nname: ([^\n]+)\ndescription: ([^\n]+)\n---\n(.+)", text.strip(), re.DOTALL
    )
    if not header or header[1] != name or not header[2].strip() or not header[3].strip():
        raise ValueError(f"Expected matching name, description and instructions for skill {name}")
    return {"description": header[2], "body": header[3].strip()}


def compile_tree(files: Tree, catalog):
    """Derive runtime data from source files. The JSON snapshot is only an inspection aid."""
    if missing := set(ALWAYS.values()) - files.keys():
        raise ValueError(f"Missing required Explorer files: {sorted(missing)}")
    harness = {
        key: [s for s in files[path].strip().split("\n\n") if s] for key, path in ALWAYS.items()
    }
    if not harness["prompt"]:
        raise ValueError("Explorer needs a role prompt")
    harness.update(skills={}, scripts={}, plugins=[])
    for path, text in sorted(files.items()):
        key, name = identify(path)
        if key == "skills":
            harness[key][name] = parse_skill(name, text)
        elif key == "scripts":
            if name in catalog:
                raise ValueError("Script shadows a registered tool")
            harness[key][name] = parse_script(text, catalog)
        elif key == "plugins":
            rule = parse_plugin(text, catalog)
            if rule in harness[key]:
                raise ValueError("Duplicate plugin rule")
            harness[key].append(rule)
    return harness


def targeted(edit: Edit) -> Edit:
    """Resolve old component-only library entries and Explorer script suggestions."""
    key, value = edit.component, edit.value.strip()
    if key == "keep":
        if edit.path:
            raise ValueError("Keep cannot target a file")
        return edit
    path = edit.path or ALWAYS.get(key)
    if not path:
        if key == "scripts":
            path = f"scripts/{value.split('=', 1)[0].strip()}.py"
        else:
            name = re.sub("[^a-z0-9]+", "-", value.lower()).strip("-")[:50].rstrip("-")
            path = f"skills/{name}/SKILL.md" if key == "skills" else f"plugin/{name}.ts"
    if identify(path)[0] != key:
        raise ValueError(f"File {path} does not belong to {key}")
    return edit.model_copy(update={"path": path})


def check_guidance(value, catalog):
    for name, schema in catalog.items():
        if name not in value:
            continue
        for arg in schema.get("required", ()):
            directive = r"""\b(instead of|rather than|replace|omit|drop|remove|without)\s+(?:the\s+)?[`'"]?"""
            if re.search(directive + re.escape(arg) + r"\b", value, flags=re.IGNORECASE):
                raise ValueError(f"Edit conflicts with required {name} argument {arg}")


def apply(files: Tree, edit: Edit, catalog) -> Tree:
    """One validated, isolated file change. Unmentioned paths are inherited."""
    if edit.component == "keep":
        targeted(edit)
        return files
    edit = targeted(edit)
    path = edit.path
    key, name = identify(path)
    value = edit.value.strip()
    updated = files.copy()
    if edit.operation == "remove" and name:
        if path not in files:
            raise ValueError("No matching file to remove")
        del updated[path]
    elif not value:
        raise ValueError("Empty edit")
    elif key in ALWAYS:
        parts = files[path].strip().split("\n\n")
        if edit.operation == "remove":
            if value not in parts:
                raise ValueError("No matching paragraph to remove")
            parts.remove(value)
        else:
            check_guidance(value, catalog)
            if edit.operation == "replace":
                parts = [value]
            elif value not in parts:
                parts.append(value)
        updated[path] = "\n\n".join(filter(None, parts)) + "\n"
    else:
        if edit.operation == "replace" and path not in files:
            raise ValueError("No matching file to replace")
        if key == "scripts" and not value.startswith("def "):
            script, sep, expression = value.partition("=")
            if not sep or script.strip() != name:
                raise ValueError("Expected name=expression matching the script filename")
            value = render_script(expression, catalog)
        if key == "plugins" and not value.startswith("export "):
            value = "export default " + compact({"beforeTool": value}) + " as const;"
        if key == "skills" and not value.startswith("---"):
            description = value.splitlines()[0][:110]
            value = f"---\nname: {name}\ndescription: {description}\n---\n{value}"
        updated[path] = value.rstrip() + "\n"
        if path in files and edit.operation == "add" and files[path] != updated[path]:
            raise ValueError("Use replace to change an existing named file")
    compile_tree(updated, catalog)
    return updated
