"""Update only the generated custom-tool list in the agent guide."""

import argparse
import json
from pathlib import Path

from ..catalog import AllTools
from . import CustomTools

GUIDE = Path(__file__).resolve().parents[1] / "tool_document.md"
START = "<!-- custom_tools:start -->"
END = "<!-- custom_tools:end -->"


def render_guide(original: str, specs: list[dict]) -> str:
    if (
        original.count(START) != 1
        or original.count(END) != 1
        or original.index(END) < original.index(START)
    ):
        raise ValueError("Expected one ordered pair of custom_tools markers in tool_document.md.")
    before, _, rest = original.partition(START)
    _, _, after = rest.partition(END)
    lines = [before + START]
    for spec in sorted(specs, key=lambda item: item["name"]):
        name = spec["name"]
        description = " ".join((spec["description"] or "").split())
        if not description or START in description or END in description:
            raise ValueError(f"{name} needs a tool description without guide markers.")
        lines.append(f"- `{name}` — {description}")
    lines.append(END + after)
    return "\n".join(lines)


def sync_guide(path: Path, *, check: bool) -> None:
    # Construct the combined registry to reject collisions with built-ins before writing.
    with AllTools(), CustomTools() as custom:
        specs = custom.list_tools()
        for spec in specs:
            custom._tools[spec["name"]].inputs.model_validate(spec["example"])
        json.dumps(specs, allow_nan=False)

    original = path.read_text(encoding="utf-8")
    updated = render_guide(original, specs)
    if updated != original:
        if check:
            raise SystemExit("Custom descriptions are stale. Run python -m tools.custom_tools.sync_docs")
        path.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail on stale descriptions without writing."
    )
    sync_guide(GUIDE, check=parser.parse_args().check)
