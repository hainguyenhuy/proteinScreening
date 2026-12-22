"""Copy this test alongside a new provider, then adapt the import and cases."""

from tools._registry import ToolRegistry
from tools.custom_tools._template import IdentifierTools


class DraftTools(ToolRegistry):
    providers = (IdentifierTools,)


def test_unique_identifiers(tmp_path):
    with DraftTools(tmp_path) as kit:
        (spec,) = kit.list_tools()
        reply = kit.call("unique_identifiers", spec["example"])
        assert reply["ok"], reply
        assert reply["result"] == {"identifiers": ["P35637", "Q99873"], "duplicates_removed": 1}
        bad = kit.call("unique_identifiers", {"identifiers": [" "]})
        assert bad["error"]["code"] == "invalid_data"
        wrong_type = kit.call("unique_identifiers", {"identifiers": "P35637"})
        assert wrong_type["error"]["code"] == "invalid_input"
