"""A framework-neutral, explicitly allowlisted function interface."""

from copy import deepcopy
from inspect import getdoc, getmembers, ismethod, signature
from pathlib import Path
from typing import get_type_hints

from pydantic import ConfigDict, TypeAdapter, ValidationError, create_model
from requests import RequestException

from ._common import DATA, client


class Tool:
    def __init__(self, method):
        self.method = method
        types = get_type_hints(method, include_extras=True)
        fields = {
            name: (types[name], ... if arg.default is arg.empty else arg.default)
            for name, arg in signature(method).parameters.items()
        }
        self.inputs = create_model(
            method.__name__ + "_input",
            __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False),
            **fields,
        )
        self.outputs = TypeAdapter(types["return"])

    def describe(self):
        return {
            "name": self.method.__name__,
            "description": getdoc(self.method),
            "input_schema": self.inputs.model_json_schema(),
            "output_schema": self.outputs.json_schema(),
            "example": deepcopy(self.method.example),
        }

    def invoke(self, arguments):
        parsed = self.inputs.model_validate(arguments)
        result = self.method(**dict(parsed))
        return self.outputs.dump_python(self.outputs.validate_python(result), mode="json")


class ToolRegistry:
    """Reuse one instance per agent session. Call close() or use a with block."""

    providers = ()

    def __init__(self, data_dir: str | Path = DATA):
        self.session = client()
        self._tools = {}
        for cls in self.providers:
            for name, method in getmembers(cls(data_dir, self.session), ismethod):
                if hasattr(method, "example"):
                    if name in self._tools:
                        raise ValueError(f"Duplicate tool name {name}")
                    self._tools[name] = Tool(method)

    def list_tools(self) -> list[dict]:
        """Return JSON Schema for each tool's arguments and successful result."""
        return [tool.describe() for tool in self._tools.values()]

    def call(self, name: str, arguments: dict) -> dict:
        """Return a JSON-ready result or a structured, recoverable error."""
        try:
            if name not in self._tools:
                raise LookupError(f"Unknown tool {name!r}. Consult list_tools().")
            return {"ok": True, "tool": name, "result": self._tools[name].invoke(arguments)}
        except ValidationError as exc:
            code = "invalid_input" if exc.title == name + "_input" else "invalid_result"
            message = str(exc)
        except RequestException as exc:
            code = (
                "not_found"
                if exc.response is not None and exc.response.status_code == 404
                else "network_error"
            )
            message = str(exc)
        except (FileNotFoundError, LookupError) as exc:
            code, message = "not_found", str(exc)
        except ValueError as exc:
            code, message = "invalid_data", str(exc)
        except Exception as exc:  # noqa: BLE001
            # Keep library and parser failures at the tool boundary.
            code, message = "tool_error", f"{type(exc).__name__}: {exc}"
        return {"ok": False, "tool": name, "error": {"code": code, "message": message}}

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
