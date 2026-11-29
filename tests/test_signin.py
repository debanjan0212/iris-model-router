"""Who may call iris. With an identity provider: a token decides. Without one: this machine only."""

import pytest
from aegis_contracts.testing import AUDIENCE, Provider

from iris_router.app import Settings
from tests.conftest import HELLO


@pytest.fixture(scope="module")
def keycloak():
    provider = Provider()
    yield provider
    provider.stop()


@pytest.fixture
def signed_in(iris, keycloak):
    """iris with sign-in switched on, reached from another machine."""
    return iris(settings=Settings(allow_paid=True, issuer=keycloak.issuer, audience=AUDIENCE), client=("10.0.0.7", 40000))


def test_without_an_identity_provider_only_this_machine_is_answered(iris, local):
    from_elsewhere = iris(client=("10.0.0.7", 40000))
    assert from_elsewhere.post("/v1/chat/completions", json=HELLO).json()["error"]["code"] == "no_sign_in_configured"
    assert from_elsewhere.get("/v1/models").status_code == 403
    assert from_elsewhere.get("/healthz").status_code == 200, "the health check needs no sign-in"
    assert local.requests == []


def test_with_sign_in_on_a_request_without_a_valid_token_is_refused(signed_in, keycloak, local):
    assert signed_in.post("/v1/chat/completions", json=HELLO).status_code == 401
    wrong_audience = keycloak.bearer(groups=["admin"], aud="something-else")
    refused = signed_in.post("/v1/chat/completions", json=HELLO, headers=wrong_audience)
    assert refused.status_code == 401 and refused.json()["error"]["code"] == "not_signed_in"
    assert "InvalidAudience" not in refused.text, "the caller is not told why; the log is"
    assert local.requests == []


def test_a_reader_can_list_models_and_cannot_use_them(signed_in, keycloak, local):
    reader = keycloak.bearer(groups=["read"])
    assert signed_in.get("/v1/models", headers=reader).status_code == 200
    assert signed_in.post("/v1/chat/completions", json=HELLO, headers=reader).json()["error"]["code"] == "read_only"
    assert local.requests == []


def test_an_admin_can_use_a_model(signed_in, keycloak):
    assert signed_in.post("/v1/chat/completions", json=HELLO, headers=keycloak.bearer(groups=["admin"])).status_code == 200


def test_the_agent_service_calls_for_a_tenant_and_each_tenant_has_its_own_allowance(iris, keycloak, cloud):
    settings = Settings(allow_paid=True, issuer=keycloak.issuer, audience=AUDIENCE)
    client = iris(settings=settings, client=("10.0.0.7", 40000), paid_requests_per_tenant_per_day=1)
    service = keycloak.bearer(azp="aegis-agents")

    def ask(tenant):
        return client.post("/v1/chat/completions", json=HELLO | {"model": "cloud"}, headers=service | {"X-Aegis-Tenant": tenant})

    assert ask("acme").headers["x-iris-model"] == "cloud"
    assert ask("acme").headers["x-iris-model"] == "local", "acme used its one paid request"
    assert ask("globex").headers["x-iris-model"] == "cloud", "globex still has its own"
    assert ask("Not A Tenant").json()["error"]["code"] == "bad_tenant"


def test_a_person_cannot_pick_their_tenant_with_a_header(iris, keycloak, cloud):
    settings = Settings(allow_paid=True, issuer=keycloak.issuer, audience=AUDIENCE)
    client = iris(settings=settings, client=("10.0.0.7", 40000), paid_requests_per_tenant_per_day=1)
    admin = keycloak.bearer(groups=["admin"], tenant="acme")
    for pretend in ("globex", "initech"):
        client.post("/v1/chat/completions", json=HELLO | {"model": "cloud"}, headers=admin | {"X-Aegis-Tenant": pretend})
    assert len(cloud.requests) == 1, "both requests counted against acme, whatever the header said"
