# Adding a tool as an agent

Use this folder when a task needs a reusable operation that the [tool guide](../tool_document.md) does not cover. First check `python -m tools` for existing tools you can combine. Run the commands below from the project root with the virtual environment activated.

An agent with workspace write access can draft Python here. Only classes explicitly imported and listed in [CustomTools](__init__.py) are enabled. Their Python runs with the harness process's permissions. Keep the registration step separate from ordinary tool calls. Import only code you trust.

## 1. Draft and test

Copy the disabled [provider template](_template.py) and [offline test](tests/test_template.py). This example uses the name `identifiers`. Choose unused filenames for your tool.

```bash
cp -n tools/custom_tools/_template.py tools/custom_tools/identifiers.py
cp -n tools/custom_tools/tests/test_template.py tools/custom_tools/tests/test_identifiers.py
```

Change the copied test import to `from tools.custom_tools.identifiers import IdentifierTools`. Adapt the class, method, return type and test cases together.

- Inherit from `Provider`. Use `self.data` for project data and `self.session` for HTTP calls. Leave file and network operations inside methods so discovery has no side effects.
- Decorate each callable method with `@tool(...)` containing valid example arguments. Give it a unique snake_case name. Helpers without the decorator stay private.
- Type every argument and the return value. Use `typing_extensions.TypedDict` for structured results. Return the result itself. The registry handles validation and the `ok` or `error` response.
- Write a short docstring explaining when to call the tool, what it returns and how to interpret the result. This text appears in both the runtime catalog and the Markdown guide.
- Exercise the method through the draft registry in the test. Check a valid result, a meaningful edge case and invalid input. Use temporary data and mocked services for offline tests.

```bash
python -m pytest -q tools/custom_tools/tests/test_identifiers.py
```

## 2. Enable the provider

Import the new class in [`__init__.py`](__init__.py) and append it to `CustomTools.providers`. Preserve any existing providers. For the first provider the relevant lines look like this.

```python
from .._registry import ToolRegistry
from .identifiers import IdentifierTools


class CustomTools(ToolRegistry):
    providers = (IdentifierTools,)
```

## 3. Update the guide and verify

```bash
python -m tools.custom_tools.sync_docs
python -m tools --describe unique_identifiers
python -m tools unique_identifiers '{"identifiers":["P35637","P35637","Q99873"]}'
python -m pytest -q tools/custom_tools/tests
```

The example returns two IDs in first-seen order and `duplicates_removed=1`. Use your own registered name and arguments after adapting the example.

The sync command checks name collisions across all groups, validates example inputs and updates only the marked section of [tool_document.md](../tool_document.md). It does not run example calls. Use `python -m tools.custom_tools.sync_docs --check` to detect stale descriptions without writing.

The harness can use `from tools.catalog import AllTools` with the standard `list_tools()` and `call(name, arguments)` interface. Restart an already running Python harness and refresh its catalog after registration. To disable a provider, remove its tuple entry and import, then repeat the sync and checks.
