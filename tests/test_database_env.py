"""MongoDB settings are resolved without connecting to the server."""

from unittest.mock import MagicMock, Mock

import pytest

from screening import storage


@pytest.fixture
def settings(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text(
        "MONGODB_URI=mongodb://user@db:27017/?authSource=admin\n"
        "MONGODB_PASSWORD='a@b#c:/${literal}'\n"
    )
    monkeypatch.setattr(storage, "ENV_FILE", path)
    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.delenv("MONGODB_PASSWORD", raising=False)
    client = MagicMock()
    client.return_value.__getitem__.return_value = "db"
    prompt = Mock(return_value="entered")
    monkeypatch.setattr(storage, "MongoClient", client)
    monkeypatch.setattr(storage.getpass, "getpass", prompt)
    return client, prompt


def test_project_credentials_and_override(settings, monkeypatch):
    client, prompt = settings
    with storage.database() as db:
        assert db == "db"
    assert client.call_args.kwargs["password"] == "a@b#c:/${literal}"
    monkeypatch.setenv("MONGODB_PASSWORD", "override")
    with storage.database():
        assert client.call_args.kwargs["password"] == "override"
    prompt.assert_not_called()


def test_external_uri_does_not_inherit_project_secret(settings, monkeypatch):
    client, prompt = settings
    monkeypatch.setenv("MONGODB_URI", "mongodb://user@other:27017")
    with storage.database():
        assert client.call_args.kwargs["password"] == "entered"
    prompt.assert_called_once_with("MongoDB password: ")


@pytest.mark.parametrize(
    "uri", ["mongodb://user:embedded@localhost", "mongodb://localhost"]
)
def test_complete_uri_needs_no_prompt(settings, monkeypatch, uri):
    client, prompt = settings
    monkeypatch.setenv("MONGODB_URI", uri)
    with storage.database():
        assert client.call_args.args == (uri,)
        assert "password" not in client.call_args.kwargs
    prompt.assert_not_called()
