"""Recover an interrupted task's exact, validated prefix from its own trace."""

import json
from collections import deque

from jsonschema import Draft202012Validator

from .prompts import ALL_PROMPTS as PROMPTS
from .storage import compact


class Replay:
    def __init__(self, trace, chat, registry):
        self.trace = trace
        self.chat = chat
        self.registry = registry
        self.queue = deque()
        with trace.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    break
                if event["event"] == "tool" and event["result"].get("cached"):
                    continue
                if event["event"] in ("request", "response", "tool"):
                    self.queue.append(event)

    def list_tools(self):
        return self.registry.list_tools()

    def call(self, name, arguments):
        if self.queue and self.queue[0]["event"] == "tool":
            row = self.queue[0]
            if row["tool"] == name and row["arguments"] == arguments:
                return self.queue.popleft()["result"]
        self.queue.clear()
        return self.registry.call(name, arguments)

    def structured(self, role, name, context, schema, log, budget, validate=None):
        backend = self.chat.backend(role)
        messages = [
            {"role": "system", "content": PROMPTS[role]},
            {"role": "user", "content": compact(context)},
        ]
        while len(self.queue) >= 2:
            req, reply = self.queue[0], self.queue[1]
            if req["event"] != "request" or reply["event"] != "response":
                break
            old = req["messages"]
            if not (
                req["role"] == role == reply["role"]
                and req["contract"] == name
                and req["model"] == self.chat.endpoints[backend][1]
                and req["round"] == log.round
                and old[0] == messages[0]
                and old[1]["content"].split("\nJSON validation error: ")[0]
                == messages[1]["content"]
            ):
                break
            self.queue.popleft()
            self.queue.popleft()
            try:
                result = json.loads(reply["output"])
                if not Draft202012Validator(schema).is_valid(result):
                    continue
                if validate:
                    validate(result)
            except (ValueError, KeyError, TypeError):
                continue
            for event in (req, reply):
                log(
                    event["event"],
                    **{
                        k: v
                        for k, v in event.items()
                        if k not in ("event", "round", "utc", "replay")
                    },
                    replay={"trace": str(self.trace), "utc": event["utc"]},
                )
            # Calls rejected only by an earlier validator may have recorded retries.
            while len(self.queue) >= 2 and self.queue[0].get("attempt", 0) > 0:
                self.queue.popleft()
                self.queue.popleft()
            return result
        self.queue.clear()
        return self.chat.structured(role, name, context, schema, log, budget, validate)
