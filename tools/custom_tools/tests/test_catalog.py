"""Test the registration boundary and the harness's compact documentation."""

import json

import pytest

from tools._cli import main
from tools._common import Provider, tool
from tools._registry import ToolRegistry
from tools.catalog import AllTools
from tools.custom_tools import CustomTools
from tools.custom_tools._template import IdentifierTools
from tools.custom_tools.sync_docs import END, GUIDE, START, render_guide, sync_guide


def test_enabled_tools_are_visible_and_documented():
    with CustomTools() as custom, AllTools() as catalog:
        names = {s["name"] for s in catalog.list_tools()}
        assert {"aaindex_search", "intact_interactions", "atlas_design"} <= names
        assert {s["name"] for s in custom.list_tools()} <= names
    sync_guide(GUIDE, check=True)


def test_empty_catalog_and_unknown_name_are_distinct(capsys):
    assert main_with_args(capsys, ["--describe"]) == []
    with pytest.raises(SystemExit):
        main_with_args(capsys, ["--describe", "missing"])


def main_with_args(capsys, args):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.argv", ["tools", *args])
        assert main(ToolRegistry) == 0
    return json.loads(capsys.readouterr().out)


def test_registration_and_guide_sync_in_isolation(tmp_path, monkeypatch):
    class ExtraTools(Provider):
        @tool(value=3)
        def triple(self, value: int) -> int:
            """Use to triple a number. Returns three times the input."""
            return self.helper(value)

        def helper(self, value):
            return 3 * value

    # The workspace may already contain an enabled copy of the template.
    builtins = tuple(cls for cls in AllTools.providers if cls not in CustomTools.providers)
    added = (IdentifierTools, ExtraTools)
    monkeypatch.setattr(CustomTools, "providers", added)
    monkeypatch.setattr(AllTools, "providers", (*builtins, *added))
    with AllTools(tmp_path) as kit:
        assert kit.call("triple", {"value": 2})["result"] == 6
        assert kit.call("helper", {})["error"]["code"] == "not_found"
        assert kit.call("sequence_properties", {"sequence": "MAG"})["result"]["length"] == 3

    guide = tmp_path / "tool_document.md"
    original = f"Kept before\n{START}\nstale\n{END}\nKept after\n"
    guide.write_text(original)
    with pytest.raises(SystemExit, match="stale"):
        sync_guide(guide, check=True)
    assert guide.read_text() == original
    sync_guide(guide, check=False)
    updated = guide.read_text()
    assert updated.startswith(f"Kept before\n{START}\n- `triple` — Use to triple")
    assert updated.endswith(f"{END}\nKept after\n")
    assert updated.count("- `unique_identifiers`") == 1
    assert "stale" not in updated and "helper" not in updated
    sync_guide(guide, check=True)


def test_duplicate_name_cannot_replace_builtin(tmp_path):
    class Collision(Provider):
        @tool()
        def aaindex_get(self) -> str:
            """Duplicate built-in name."""
            return "duplicate"

    class BrokenCatalog(AllTools):
        providers = (*AllTools.providers, Collision)

    with pytest.raises(ValueError, match="Duplicate tool name aaindex_get"):
        BrokenCatalog(tmp_path)


def test_invalid_example_cannot_update_guide(tmp_path, monkeypatch):
    class InvalidExample(Provider):
        @tool(value="wrong type")
        def process(self, value: int) -> int:
            """Use to check an integer. Returns the input."""
            return value

    monkeypatch.setattr(CustomTools, "providers", (InvalidExample,))
    path = tmp_path / "guide.md"
    original = f"{START}\n{END}\n"
    path.write_text(original)
    with pytest.raises(ValueError, match="valid integer"):
        sync_guide(path, check=False)
    assert path.read_text() == original


def test_guide_requires_markers_and_descriptions():
    with pytest.raises(ValueError, match="markers"):
        render_guide("no markers", [])
    with pytest.raises(ValueError, match="description"):
        render_guide(f"{START}\n{END}", [{"name": "undocumented", "description": None}])
