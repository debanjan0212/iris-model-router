"""The models file: mistakes are refused when it is read, and a key never travels over plain http."""

import pytest

from iris_router.config import BadModelsFile, Models, load


def test_the_file_shipped_with_iris_is_valid_and_only_the_local_model_is_free():
    models = load()
    assert models.default == "local"
    assert {entry.id: entry.paid for entry in models.models} == {"local": False, "azure": True, "bedrock": True, "vertex": True}
    assert all(entry.url.startswith(("https://", "${")) for entry in models.models if entry.paid)


LOCAL = {"id": "local", "label": "Local", "url": "http://localhost:11434/v1", "model": "m", "paid": False}
MISTAKES = {
    "an entry that does not say whether it costs money": {
        "default": "local",
        "models": [{k: v for k, v in LOCAL.items() if k != "paid"}],
    },
    "a misspelt setting": {"default": "local", "models": [LOCAL | {"payed": True}]},
    "a default that is not in the list": {"default": "cloud", "models": [LOCAL]},
    "two entries with one id": {"default": "local", "models": [LOCAL, LOCAL]},
    "a fallback nobody defined": {"default": "local", "models": [LOCAL | {"fallback": ["cloud"]}]},
    "a fallback to itself": {"default": "local", "models": [LOCAL | {"fallback": ["local"]}]},
    "two places for one key": {"default": "local", "models": [LOCAL | {"key_env": "A_KEY", "key_file": "/run/key"}]},
    "an id with a space in it": {"default": "my model", "models": [LOCAL | {"id": "my model"}]},
    "a limit of zero": {"default": "local", "limits": {"max_output_tokens": 0}, "models": [LOCAL]},
}


@pytest.mark.parametrize("why", MISTAKES)
def test_mistake(why, tmp_path):
    import yaml

    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(MISTAKES[why]))
    with pytest.raises(BadModelsFile):
        load(path)


def test_a_missing_or_broken_file_is_a_clear_error(tmp_path):
    with pytest.raises(BadModelsFile):
        load(tmp_path / "nowhere.yaml")
    (tmp_path / "broken.yaml").write_text("default: [")
    with pytest.raises(BadModelsFile):
        load(tmp_path / "broken.yaml")


def entry(**changes):
    return Models.model_validate(
        {"default": "m", "models": [{"id": "m", "label": "M", "model": "x", "paid": False} | changes]}
    ).models[0]


def test_a_key_is_never_sent_over_plain_http_to_another_machine(monkeypatch):
    monkeypatch.setenv("A_KEY", "k" * 24)
    assert entry(url="http://models.internal:8000/v1", key_env="A_KEY").missing() == [
        "an https address (a key is never sent over plain http)"
    ]
    assert entry(url="http://models.internal:8000/v1", paid=True).missing() != [], "a paid model must be reached over https too"
    assert entry(url="https://models.internal/v1", key_env="A_KEY").missing() == []
    assert entry(url="http://localhost:11434/v1", key_env="A_KEY").missing() == []
    assert entry(url="http://ollama.agents.svc:11434/v1").missing() == [], "a free model with no key may be plain http"


def test_names_in_braces_are_filled_from_the_environment_and_listed_when_missing(monkeypatch):
    one = entry(url="https://${TEST_REGION}.example/v1", model="${TEST_MODEL}")
    assert one.missing() == ["TEST_REGION", "TEST_MODEL"]
    monkeypatch.setenv("TEST_REGION", "south")
    monkeypatch.setenv("TEST_MODEL", "big")
    assert (one.missing(), one.address(), one.provider_model()) == ([], "https://south.example/v1", "big")
