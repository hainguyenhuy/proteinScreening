"""Ollama and OpenAI-compatible chat endpoints with auditable structured responses."""

import json
import os
from datetime import datetime, timezone
from threading import Lock

import requests
from dotenv import dotenv_values
from pydantic import ValidationError

from .harness.tree import ALWAYS, NAMED
from .models import COMPONENTS, LAYERS
from .storage import ENV_FILE, compact


class Trace:
    def __init__(self, path):
        self.path = path
        self.round = 0
        self.actions = {}
        self._lock = Lock()

    def action(self, actor, kind, **details):
        key = f"R{self.round}A{len(self.actions) + 1}"
        row = {"actor": actor, "action": kind, **details}
        self.actions[key] = row
        self("action", action_id=key, record=row)
        return key

    def __call__(self, event, **payload):
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(
                compact(
                    {
                        "utc": datetime.now(timezone.utc).isoformat(),
                        "round": self.round,
                        "event": event,
                        **payload,
                    }
                )
                + "\n"
            )


def keyed(fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def call_grammar(names, choices):
    """Bind a tool choice to its own arguments. The registry still validates at execution."""

    def field(spec, defs):
        if "$ref" in spec:
            return field(defs[spec["$ref"].split("/")[-1]], defs)
        if "anyOf" in spec:
            variants = [
                field(v, defs) for v in spec["anyOf"] if v.get("type") != "null"
            ]
            return variants[0] if len(variants) == 1 else {"anyOf": variants}
        if "properties" in spec:
            return {
                **keyed({k: field(v, defs) for k, v in spec["properties"].items()}),
                "required": spec.get("required", []),
            }
        if "items" in spec:
            return {"type": "array", "items": field(spec["items"], defs)}
        return {k: spec[k] for k in ("type", "enum") if k in spec}

    calls = []
    for name in names:
        tool = choices["schemas"].get(name, {"properties": {}})
        args = field(tool, tool.get("$defs", {}))
        args["required"] = [
            k for k in args["required"] if k not in choices["automatic"]
        ]
        for key in ("sequence", "refresh", "overwrite"):
            args["properties"].pop(key, None)
        if "related" in args["properties"]:
            if choices["partners"]:
                args["properties"]["related"] = {
                    "type": "string",
                    "enum": choices["partners"],
                }
            else:
                del args["properties"]["related"]
        calls.append(keyed({"tool": {"type": "string", "const": name}, "args": args}))
    return {"anyOf": calls}


def schema_for(kind, choices):
    schema = kind.model_json_schema()
    defs = schema.get("$defs", {})
    props = schema["properties"]
    if "Edit" in defs:
        fields = defs["Edit"]["properties"]
        # Tie each editable component to its own path during generation as well as validation.
        alternatives = []
        for component in (*COMPONENTS, "keep"):
            spec = (
                {"pattern": "^" + NAMED[component] + "$"}
                if component in NAMED
                else {"const": ALWAYS.get(component, "")}
            )
            alternatives.append(
                keyed(
                    {
                        "component": {"type": "string", "const": component},
                        "path": {"type": "string", **spec},
                        "value": fields["value"],
                        "operation": fields["operation"],
                    }
                )
            )
        defs["Edit"] = {"anyOf": alternatives}
    if "checks" in props:
        verdict = props["checks"]["additionalProperties"]
        props["checks"] = keyed({key: verdict for key in choices["actions"]})
    if "composition" in props:
        if choices["final_round"]:
            props["report"] = {"$ref": "#/$defs/Prediction"}
            schema["required"].extend(["flag", "report"])
        else:
            del props["flag"], props["report"]
            del defs["Prediction"], defs["Hypothesis"]
        fields = {}
        for key in COMPONENTS:
            ids = choices["candidates"][key]
            field = {"type": "array", "items": {"type": "string"}, "maxItems": len(ids)}
            constrain(field, ids)
            fields[key] = field
        props["composition"] = keyed(fields)
    if "Connection" in defs:
        for key in ("source", "target"):
            defs["Connection"]["properties"][key]["enum"] = choices["flag"] or ["none"]
        if len(choices["flag"]) < 2:
            props["connections"]["maxItems"] = 0
        for layer in LAYERS:
            if layer in props:
                constrain(props[layer], choices[layer])
                if choices[layer]:
                    props[layer]["minItems"] = 1
    if "Call" in defs:
        constrain(props["skills"], choices.get("skills", []))
        schema["required"] = list(props)
        for layer in LAYERS:
            if layer in props:
                props[layer] = call_grammar(choices[layer], choices)
        defs["Call"] = call_grammar(choices["tools"], choices)
    if "Hypothesis" in defs:
        if choices["evidence"]:
            for field in ("evidence", "conditions"):
                constrain(defs["Hypothesis"]["properties"][field], choices[field])
        else:
            defs.get("Prediction", schema)["properties"]["hypotheses"]["maxItems"] = 0
    if "function_checks" in schema["properties"]:
        labels = choices["labels"]
        schema["properties"]["function_checks"] = {
            "type": "object",
            "properties": {label: {"$ref": "#/$defs/Check"} for label in labels},
            "required": labels,
            "additionalProperties": False,
        }
        if choices["studies_used"]:
            schema["properties"]["studies_used"]["minItems"] = 1
    for field in ("flag", "studies_used", "evidence"):
        if field in schema["properties"]:
            constrain(schema["properties"][field], choices[field])
    return schema


def constrain(field, values):
    if values:
        field["items"]["enum"] = values
    else:
        field["maxItems"] = 0


def unread_document_schema(schema, documents):
    """Limit document retrieval without restricting graph expansion from read nodes."""
    fields = schema["properties"]
    choices = fields["nodes"]
    nodes = choices["items"]["properties"]["node_id"]["enum"]
    offsets = {node: 0 for node in nodes}
    for page in documents:
        offsets[page["node_id"]] = page["document"].get("next_offset")

    groups = {}
    for node in nodes:
        offset = offsets[node]
        if offset is not None:
            groups.setdefault(offset, []).append(node)
    variants = [
        keyed({
            "node_id": {"type": "string", "enum": available},
            "offset": {"type": "integer", "const": offset},
        })
        for offset, available in groups.items()
    ]
    requests = {"const": []}
    if variants:
        requests = {
            **choices,
            "items": variants[0] if len(variants) == 1 else {"anyOf": variants},
            "maxItems": min(choices["maxItems"], sum(map(len, groups.values()))),
        }
    return keyed({**fields, "nodes": requests})


def bounded_selection(result, context):
    """Reuse cached reads and enforce the caller's exploration budget before execution."""
    if not isinstance(result, dict) or not isinstance(result.get("nodes"), list):
        return result
    cached = [
        {"node_id": doc["node_id"], "offset": doc["offset"]}
        for doc in context.get("documents", [])
    ]
    nodes = []
    for page in result["nodes"]:
        if page not in cached and page not in nodes:
            nodes.append(page)
    plan = {**result, "nodes": nodes}
    if context.get("remaining") == 0 and isinstance(result.get("expand"), list):
        plan["expand"] = []
    return plan


def structured_prompt(mission, backend, name, schema):
    """Show Ollama the text limits that its JSON grammar may not enforce."""
    if backend != "ollama":
        return mission
    limits = {}

    def visit(field, path):
        if "maxLength" in field:
            limits[path] = field["maxLength"]
        for key, child in field.get("properties", {}).items():
            visit(child, f"{path}.{key}" if path else key)
        if "items" in field and isinstance(field["items"], dict):
            visit(field["items"], path + "[]")
        for child in field.get("anyOf", []):
            visit(child, path)

    visit(schema, "")
    if not limits:
        return mission
    bounds = ", ".join(f"{k} <= {v}" for k, v in limits.items())
    return (
        f"{mission}\n\nRespond to {name} now. Maximum characters including spaces per field "
        f"({bounds}). Write concise phrases well below the limits."
    )


def validation_issue(error):
    """Give actionable feedback even when a long rejected value would hide the error."""
    if error.context:
        return validation_issue(max(error.context, key=lambda e: len(e.absolute_path)))
    path = ".".join(map(str, error.absolute_path))
    if error.validator in ("maxLength", "maxItems"):
        unit = "characters" if error.validator == "maxLength" else "items"
        return (
            f"{path} has {len(error.instance)} {unit}. Maximum {error.validator_value} "
            f"{unit}. Shorten this field and return the complete corrected JSON."
        )
    return f"{path} {error.message[:160]}"


class Chat:
    def __init__(self, mode=None):
        config = {**dotenv_values(ENV_FILE), **os.environ}
        tag = (config.get("OLLAMA_MODEL") or "").strip()
        self.mode = mode or ("ollama" if tag else "granite")
        self.http = requests.Session()
        self.http.trust_env = False
        self.endpoints = {
            "granite": (
                config.get("GRANITE_URL", "http://127.0.0.1:18080/v1"),
                config.get("GRANITE_MODEL", "local-llm"),
            ),
            "qwen": (
                config.get("QWEN_URL", "http://127.0.0.1:18081/v1"),
                config.get("QWEN_MODEL", "qwen3-32b"),
            ),
        }
        self.windows = {
            "granite": int(config.get("GRANITE_CONTEXT", "4096")),
            "qwen": int(config.get("QWEN_CONTEXT", "8192")),
        }

        if self.mode == "ollama":
            if not tag:
                raise ValueError("Set OLLAMA_MODEL in .env to an installed model tag")
            host = config.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
            if "://" not in host:
                host = "http://" + host
            self.endpoints["ollama"] = (host.rstrip("/"), tag)
            self.windows["ollama"] = int(config.get("OLLAMA_CONTEXT") or 131072)

    def _post(self, backend, url, json, timeout):
        if backend != "ollama":
            return self.http.post(url, json=json, timeout=timeout)
        payload = {
            "model": json["model"],
            "messages": json["messages"],
            "stream": False,
            "think": False,
            "format": json["response_format"]["json_schema"]["schema"],
            "options": {
                "num_ctx": self.windows[backend],
                **({"num_predict": json["max_tokens"]} if "max_tokens" in json else {}),
                "temperature": json["temperature"],
                "seed": json["seed"],
            },
        }
        host = self.endpoints[backend][0]
        try:
            return self.http.post(host + "/api/chat", json=payload, timeout=timeout)
        except requests.ConnectionError as exc:
            raise RuntimeError(f"Cannot connect to Ollama at {host}. Start ollama serve or set OLLAMA_HOST.") from exc

    @staticmethod
    def _result(backend, response):
        data = response.json()
        if backend != "ollama":
            return data
        if data.get("error") or not data.get("message"):
            raise RuntimeError(data.get("error") or "Ollama returned no message")
        return {
            "model": data.get("model"),
            "choices": [{"message": data["message"], "finish_reason": data.get("done_reason")}],
            "usage": {"prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count")},
        }

    def backend(self, role):
        if self.mode == "mixed":
            return (
                "qwen"
                if role in ("executor", "bio", "reflector", "chair", "constructor", "bio_rsi", "reflector_rsi", "chair_rsi")
                else "granite"
            )
        return self.mode

    def fits(self, role, mission, context, budget):
        key = self.backend(role)
        available = self.windows[key] - budget - 240
        content = mission + compact(context)
        if len(content.encode()) <= available:
            return True
        if key == "ollama":
            # Ollama has no llama.cpp /tokenize endpoint. Reserve room for JSON-heavy input.
            return len(content.encode()) <= 2 * available
        url = self.endpoints[key][0].rstrip("/").removesuffix("/v1")
        try:
            response = self.http.post(
                url + "/tokenize", json={"content": content}, timeout=(3, 15)
            )
            response.raise_for_status()
            return len(response.json()["tokens"]) <= available
        except (requests.RequestException, KeyError, ValueError):
            return False

    def ask(self, role, mission, context, kind, choices, log, budget=460):
        if role in ("explorer", "executor") and (
            "experience" in context
            or "experience_file" in context
            or context.get("field") == "experience"
        ):
            raise ValueError("Only reviewers may read prior experience")
        key = self.backend(role)
        url, model = self.endpoints[key]
        schema = schema_for(kind, choices)
        if not self.fits(role, mission, context, budget):
            raise ValueError(
                f"{role} {kind.__name__} exceeds context budget. No input was discarded."
            )
        messages = [
            {"role": "system", "content": mission},
            {"role": "user", "content": compact(context)},
        ]
        for attempt in range(2):
            log(
                "request",
                role=role,
                backend=key,
                model=model,
                attempt=attempt,
                messages=messages,
                schema=schema,
                max_tokens=budget,
            )
            response = self._post(
                key,
                url.rstrip("/") + "/chat/completions",
                json={
                    "model": model,
                    "messages": messages,
                    "temperature": 0,
                    "seed": 42,
                    "max_tokens": budget,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": kind.__name__, "schema": schema},
                    },
                },
                timeout=(8, 360),
            )
            if not response.ok:
                log(
                    "http_error",
                    role=role,
                    status=response.status_code,
                    detail=response.text[:400],
                )
                raise RuntimeError(
                    f"{key} {role} returned HTTP {response.status_code}, see trace"
                )
            data = self._result(key, response)
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
            log(
                "response",
                role=role,
                backend=key,
                model=data.get("model"),
                usage=data.get("usage"),
                finish=choice["finish_reason"],
                output=text,
            )
            try:
                result = kind.model_validate_json(text)
                return result
            except ValidationError as exc:
                errors = [(e["loc"], e["type"]) for e in exc.errors()]
                log("invalid_response", role=role, errors=errors)
                if role in ("explorer", "executor"):
                    log.action(role, "invalid_response", output=text, errors=errors)
                if self.fits(role, mission, context, budget + 220):
                    budget += 220
                messages[-1]["content"] = (
                    compact(context)
                    + "\nShorten output. Correct "
                    + json.dumps(errors[:3])
                )
        raise RuntimeError(f"{role} returned invalid {kind.__name__} twice, see trace")

    def structured(self, role, name, context, schema, log, budget, validate=None):
        """Validate structured responses. A None budget leaves output length to the backend."""
        from jsonschema import Draft202012Validator

        from .prompts import ALL_PROMPTS as PROMPTS

        if role == "constructor" and set(context) - {
            "target", "summary", "harness", "pages", "selected", "documents", "remaining", "nodes"
        }:
            raise ValueError("Invalid Constructor handoff")
        if role == "executor" and set(context) != {"graph"}:
            raise ValueError("Only a graph can reach the Executor")
        if role in ("explorer", "executor") and (
            set(context)
            & {"experience", "studies", "ground_truth", "prediction", "history"}
        ):
            raise ValueError("Invalid handoff")
        backend = self.backend(role)
        mission = structured_prompt(PROMPTS[role], backend, name, schema)
        url, model = self.endpoints[backend]
        validator = Draft202012Validator(schema)
        if role == "constructor" and name == "Select" and context.get("documents"):
            # Constrain generation. The original schema and action checks still validate the result.
            schema = unread_document_schema(schema, context["documents"])
        messages = [
            {"role": "system", "content": mission},
            {"role": "user", "content": compact(context)},
        ]
        if not self.fits(role, mission, context, budget or 0):
            raise ValueError(f"{role} {name} exceeds context window")
        for attempt in range(5):
            log(
                "request",
                role=role,
                backend=backend,
                model=model,
                contract=name,
                attempt=attempt,
                messages=messages,
                schema=schema,
                max_tokens=budget,
            )
            response = self._post(
                backend,
                url.rstrip("/") + "/chat/completions",
                json={
                    "model": model,
                    "temperature": 0.15 * attempt,
                    "seed": 42 + attempt,
                    "messages": messages,
                    "chat_template_kwargs": {"enable_thinking": False},
                    **({"max_tokens": budget} if budget is not None else {}),
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": name, "schema": schema},
                    },
                },
                timeout=(10, 900),
            )
            if not response.ok:
                log(
                    "http_error",
                    role=role,
                    status=response.status_code,
                    detail=response.text[:600],
                )
                raise RuntimeError(
                    f"{role} HTTP {response.status_code}: {response.text[:300]}"
                )
            data = self._result(backend, response)
            choice = data["choices"][0]
            output = choice["message"].get("content") or ""
            # Preserve the raw model output. Replay uses the same budget rules only for
            # responses recorded with this flag, never for older rejected attempts.
            selection = role == "constructor" and name == "Select"
            log(
                "response",
                role=role,
                contract=name,
                backend=backend,
                model=data.get("model"),
                usage=data.get("usage"),
                finish=choice["finish_reason"],
                output=output,
                **({"bounded_selection": True} if selection else {}),
            )
            try:
                result = json.loads(output)
                if selection:
                    plan = bounded_selection(result, context)
                    if plan != result:
                        log("selection_adjusted", role=role, plan=plan)
                    result = plan
                error = next(validator.iter_errors(result), None)
                if error:
                    raise ValueError(validation_issue(error))
                if validate:
                    validate(result)
                return result
            except (ValueError, KeyError, TypeError) as exc:
                issue = str(exc)[:250]
                log("invalid_response", role=role, detail=issue)
                if role in ("explorer", "executor"):
                    log.action(role, "invalid_response", output=output, detail=issue)
                if role in ("bio", "agent", "chair") and attempt >= 1:
                    # Remove unsupported file choices from the retry grammar. Keep
                    # all unproblematic formats and the option to retain the base.
                    from copy import deepcopy

                    schema = deepcopy(schema)
                    for variant in schema["anyOf"]:
                        field = "adopted_edits" if role == "chair" else "edits"
                        field_schema = variant["properties"][field]
                        if "items" not in field_schema:
                            continue
                        if "repeated key" in issue:
                            field_schema["maxItems"] = 1
                        variants = field_schema["items"]["anyOf"]
                        field_schema["items"]["anyOf"] = [
                            option
                            for option in variants
                            if option["properties"]["component"]["const"]
                            not in ("scripts", "plugins")
                            and (
                                attempt < 2
                                or option["properties"]["op"]["const"] == "add"
                            )
                        ]
                    validator = Draft202012Validator(schema)
                messages[-1]["content"] = (
                    compact(context) + "\nJSON validation error: " + issue
                )
        raise ValueError(f"{role} failed validation: {issue}")
