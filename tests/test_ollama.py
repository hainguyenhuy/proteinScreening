from types import SimpleNamespace

import pytest

from screening import llm


@pytest.mark.parametrize("role", ["constructor", "bio_rsi", "graph_rsi", "chair_rsi", "reflector_rsi"])
def test_model_from_env(tmp_path, monkeypatch, role):
    path = tmp_path / ".env"
    path.write_text('OLLAMA_MODEL="example:8b"\n')
    monkeypatch.setattr(llm, "ENV_FILE", path)
    for name in ("OLLAMA_MODEL", "OLLAMA_HOST", "OLLAMA_CONTEXT"):
        monkeypatch.delenv(name, raising=False)
    chat = llm.Chat()
    schema = llm.keyed({"answer": {"type": "integer"}})

    def send(url, json, timeout):
        assert url == "http://127.0.0.1:11434/api/chat"
        assert json["model"] == "example:8b"
        assert json["stream"] is False
        assert json["format"] == schema
        assert json["options"]["num_predict"] == 300
        return SimpleNamespace(ok=True, json=lambda: {"message": {"content": '{"answer": 5}'}})

    monkeypatch.setattr(chat.http, "post", send)
    result = chat.structured(role, "Example", {}, schema, llm.Trace(tmp_path / "trace"), 300)
    assert result == {"answer": 5}
    assert llm.Chat("granite").mode == "granite"
    path.write_text("OLLAMA_MODEL=other:7b\n")
    assert llm.Chat().endpoints["ollama"][1] == "other:7b"
    path.write_text("")
    assert llm.Chat().mode == "granite"


def test_ollama_limits_and_retry_replay(tmp_path, monkeypatch):
    from screening.replay import Replay

    monkeypatch.setenv("OLLAMA_MODEL", "test")
    chat = llm.Chat()
    schema = llm.keyed({"goal": {"type": "string", "maxLength": 200}})
    answers = iter(["x" * 275, "Check the target."])
    calls = []

    def send(url, json, timeout):
        import json as codec

        calls.append([m["content"] for m in json["messages"]])
        output = codec.dumps({"goal": next(answers)})
        return SimpleNamespace(ok=True, json=lambda: {"message": {"content": output}})

    monkeypatch.setattr(chat.http, "post", send)
    trace = llm.Trace(tmp_path / "trace")
    args = ("constructor", "Select", {}, schema)
    result = chat.structured(*args, trace, 750)
    assert result == {"goal": "Check the target."}
    assert "goal <= 200" in calls[0][0]
    assert "goal has 275 characters. Maximum 200 characters" in calls[1][1]
    assert "x" * 200 not in calls[1][1]
    replay = Replay(trace.path, chat, None)
    assert replay.structured(*args, llm.Trace(tmp_path / "retry"), 750) == result
    assert len(calls) == 2


def test_selection_grammar_only_offers_unread_document_pages():
    from jsonschema import Draft202012Validator
    from screening.constructor import _selection

    schema = _selection(["T", "B", "C"], ["E1"], False, True)
    docs = [
        {"node_id": "T", "document": {}},
        {"node_id": "B", "document": {"next_offset": 600}},
    ]
    limited = llm.unread_document_schema(schema, docs)
    check = Draft202012Validator(limited)
    plan = {"goal": "Inspect", "edges": [],
            "expand": [{"node_id": "T", "offset": 0, "kind": "STRING"}]}
    assert check.is_valid(dict(plan, nodes=[]))
    assert check.is_valid(dict(plan, nodes=[{"node_id": "B", "offset": 600},
                                            {"node_id": "C", "offset": 0}]))
    for node in ("T", "B"):
        assert not check.is_valid(dict(plan, nodes=[{"node_id": node, "offset": 0}]))
    docs.extend([{"node_id": node, "document": {}} for node in ("B", "C")])
    assert llm.unread_document_schema(schema, docs)["properties"]["nodes"] == {"const": []}


def test_cached_reads_and_last_step_survive_two_restarts(tmp_path, monkeypatch):
    import json as codec
    from screening.constructor import _selection
    from screening.replay import Replay

    monkeypatch.setenv("OLLAMA_MODEL", "test")
    chat = llm.Chat()
    old = {"node_id": "T", "offset": 0}
    new = {"node_id": "B", "offset": 0}
    plan = {
        "goal": "Read B", "edges": ["E1"], "nodes": [old, new, new],
        "expand": [{**new, "kind": "STRING"}],
    }
    context = {"documents": [{**old, "document": {}}], "remaining": 0}
    schema = _selection(["T", "B"], ["E1"], False, False)
    calls = iter([plan, dict(plan, goal="x" * 201), dict(plan, goal="Another action")])

    def send(url, json, timeout):
        output = codec.dumps(next(calls))
        return SimpleNamespace(ok=True, json=lambda: {"message": {"content": output}})

    monkeypatch.setattr(chat.http, "post", send)
    client = chat
    for i in range(3):
        log = llm.Trace(tmp_path / str(i))
        for goal in ("Read B", "Another action"):
            result = client.structured("constructor", "Select", context, schema, log, 750)
            assert result == {"goal": goal, "nodes": [new], "expand": [], "edges": ["E1"]}
        client = Replay(log.path, chat, None)
