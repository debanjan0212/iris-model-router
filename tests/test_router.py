"""What iris does with a request: where it goes, what is changed on the way, and when it is refused."""

import json
import logging

import pytest

from tests.conftest import HELLO


def chat(client, **changes):
    return client.post("/v1/chat/completions", json=HELLO | changes)


def test_a_request_with_no_model_goes_to_the_default_under_the_providers_own_name(iris, local, cloud):
    answer = chat(iris(), tools=[{"type": "function", "function": {"name": "list_pods"}}], temperature=0)
    assert answer.status_code == 200
    assert answer.json()["choices"][0]["message"]["content"] == "hello from local"
    assert answer.headers["x-iris-model"] == "local"
    path, headers, sent = local.requests[0]
    assert path == "/v1/chat/completions"
    assert sent["model"] == "small-model", "callers say 'local'; the provider is told its own name for the model"
    assert sent["messages"] == HELLO["messages"] and sent["tools"] and sent["temperature"] == 0, "the rest passes through"
    assert "Authorization" not in headers, "a model with no key is sent no key"
    assert cloud.requests == []


def test_auto_means_the_default(iris, local):
    assert chat(iris(), model="auto").headers["x-iris-model"] == "local"


def test_a_paid_model_is_refused_until_the_switch_is_on_and_never_reached(iris, cloud):
    answer = chat(iris(allow_paid=False), model="cloud")
    assert answer.status_code == 403
    assert answer.json()["error"]["code"] == "paid_models_off"
    assert cloud.requests == [], "refusing must happen before anything is sent"


def test_with_the_switch_on_the_paid_model_gets_the_request_and_its_key(iris, cloud, monkeypatch):
    answer = chat(iris(allow_paid=True), model="cloud")
    assert answer.status_code == 200 and answer.headers["x-iris-model"] == "cloud"
    _, headers, sent = cloud.requests[0]
    assert headers["Authorization"].startswith("Bearer the-key-")
    assert sent["model"] == "big-model"


def test_a_key_kept_in_a_file_is_read_again_for_every_request(iris, models, cloud, tmp_path, monkeypatch):
    from aegis_contracts.identity import Door
    from fastapi.testclient import TestClient

    from iris_router.app import Settings, create_app

    token = tmp_path / "token"
    token.write_text("first-" + "a" * 20 + "\n")
    built = models()
    built.models[1].key_env, built.models[1].key_file = "", str(token)
    with TestClient(create_app(built, Settings(allow_paid=True), Door()), client=("127.0.0.1", 50000)) as client:
        chat(client, model="cloud")
        token.write_text("second-" + "b" * 20)
        chat(client, model="cloud")
    sent = [headers["Authorization"] for _, headers, _ in cloud.requests]
    assert sent[0].startswith("Bearer first-") and sent[1].startswith("Bearer second-")


def test_a_request_cannot_ask_for_more_output_than_the_limit(iris, local, cloud):
    client = iris(allow_paid=True, max_output_tokens=500)
    chat(client, max_tokens=100_000)
    chat(client)
    chat(client, max_tokens=50)
    chat(client, model="cloud", max_tokens=100_000)
    assert [sent["max_tokens"] for _, _, sent in local.requests] == [500, 500, 50]
    _, _, to_cloud = cloud.requests[0]
    assert to_cloud["max_completion_tokens"] == 500 and "max_tokens" not in to_cloud, "each provider gets the field it accepts"


def test_each_tenant_has_a_daily_allowance_of_paid_requests(iris, cloud, local):
    client = iris(allow_paid=True, paid_requests_per_tenant_per_day=2)
    cloud_only = {"model": "cloud"}
    assert [chat(client, **cloud_only).status_code for _ in range(2)] == [200, 200]
    over = chat(client, **cloud_only)
    assert over.headers["x-iris-model"] == "local", "over the allowance, the free fallback answers instead"
    assert len(cloud.requests) == 2
    assert chat(client).status_code == 200, "the free model is never counted"


def test_over_the_allowance_with_no_free_fallback_is_refused(iris, models, cloud):
    from aegis_contracts.identity import Door
    from fastapi.testclient import TestClient

    from iris_router.app import Settings, create_app

    built = models(paid_requests_per_tenant_per_day=1)
    built.models[1].fallback = []
    with TestClient(create_app(built, Settings(allow_paid=True), Door()), client=("127.0.0.1", 50000)) as client:
        assert chat(client, model="cloud").status_code == 200
        refused = chat(client, model="cloud")
    assert refused.status_code == 429 and refused.json()["error"]["code"] == "allowance_used_up"
    assert len(cloud.requests) == 1


@pytest.mark.parametrize("trouble", [500, 503, 429, 401])
def test_when_a_model_is_down_the_next_one_answers(trouble, iris, local, cloud):
    cloud.status = trouble
    answer = chat(iris(allow_paid=True), model="cloud")
    assert answer.status_code == 200 and answer.headers["x-iris-model"] == "local"


def test_when_a_model_cannot_be_reached_at_all_the_next_one_answers(iris, local, cloud):
    client = iris(allow_paid=True)
    local.stop()
    answer = chat(client)
    assert answer.status_code == 200 and answer.headers["x-iris-model"] == "cloud"


def test_a_free_model_being_down_never_moves_the_request_to_a_paid_one_while_paid_is_off(iris, local, cloud):
    local.status = 503
    answer = chat(iris(allow_paid=False))
    assert answer.status_code == 502 and answer.json()["error"]["code"] == "no_model_answered"
    assert cloud.requests == []


def test_a_mistake_in_the_request_comes_back_as_the_provider_said_it_and_is_not_retried(iris, local, cloud):
    local.status = 400
    answer = chat(iris(allow_paid=True))
    assert answer.status_code == 400 and answer.json() == {"error": {"message": "no"}}
    assert cloud.requests == []


def test_a_streamed_answer_arrives_piece_by_piece_unchanged(iris, local):
    client = iris()
    with client.stream("POST", "/v1/chat/completions", json=HELLO | {"stream": True}) as answer:
        text = "".join(answer.iter_text())
        assert answer.headers["content-type"].startswith("text/event-stream")
    pieces = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]
    assert [piece["choices"][0]["delta"]["content"] for piece in pieces] == ["hel", "lo"]
    assert text.rstrip().endswith("data: [DONE]")


BAD_REQUESTS = {
    "a model nobody defined": (HELLO | {"model": "gpt-9000"}, 404, "model_not_found"),
    "a model name that is not text": (HELLO | {"model": ["local"]}, 404, "model_not_found"),
    "no messages": ({"model": "local"}, 400, "bad_request"),
    "empty messages": ({"messages": []}, 400, "bad_request"),
    "a list where an object should be": ([1, 2], 400, "bad_request"),
}


@pytest.mark.parametrize("why", BAD_REQUESTS)
def test_bad_request(why, iris, local):
    body, status, code = BAD_REQUESTS[why]
    answer = iris().post("/v1/chat/completions", json=body)
    assert (answer.status_code, answer.json()["error"]["code"]) == (status, code)
    assert local.requests == []


def test_not_json_and_too_large_are_refused(iris, local):
    client = iris(max_request_bytes=2000)
    assert client.post("/v1/chat/completions", content=b"{not json").status_code == 400
    huge = HELLO | {"padding": "x" * 5000}
    assert client.post("/v1/chat/completions", json=huge).json()["error"]["code"] == "request_too_large"
    assert local.requests == []


def test_a_model_that_is_not_set_up_says_what_is_missing(iris, monkeypatch):
    monkeypatch.delenv("TEST_CLOUD_KEY")
    client = iris(allow_paid=True)
    answer = chat(client, model="cloud")
    assert answer.status_code == 503 and "TEST_CLOUD_KEY" in answer.json()["error"]["message"]
    listed = {entry["id"]: entry for entry in client.get("/v1/models").json()["data"]}
    assert listed["cloud"]["ready"] is False and listed["cloud"]["missing"] == ["TEST_CLOUD_KEY"]
    assert listed["local"] == {"id": "local", "object": "model", "owned_by": "iris", "label": "Local", "paid": False} | {
        "ready": True,
        "missing": [],
        "default": True,
    }


def test_neither_the_question_nor_the_key_is_written_to_the_log(iris, cloud, caplog):
    caplog.set_level(logging.DEBUG)
    cloud.status = 500
    chat(iris(allow_paid=True), model="cloud", messages=[{"role": "user", "content": "my private question"}])
    assert "tenant=default" in caplog.text and "asked=cloud" in caplog.text
    assert "the-key-" not in caplog.text and "private question" not in caplog.text
