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
