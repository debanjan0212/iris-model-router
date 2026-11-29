"""The router. Callers speak the OpenAI chat completions API to iris; iris picks where the request goes.

The rules it holds, in the order a request meets them:
  1. Know who is calling (a sign-in token, or only this machine when no identity provider is set).
  2. A model that costs money is refused until IRIS_ALLOW_PAID=true. That switch is the only way.
  3. Each tenant has a daily allowance of paid requests, and no request may ask for more output than the limit.
  4. When a model is down the next one on its fallback list is tried, never a paid one while paid is off.
  5. The address a request goes to comes from the models file, never from the request.
Prompts and keys are never logged.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx2 as httpx
from aegis_contracts import Caller
from aegis_contracts.identity import NotAllowed, Verifier
from aegis_contracts.messages import TENANT
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .config import Entry, Models, load

log = logging.getLogger("iris")
# A provider answering one of these, any 5xx, or a redirect is the provider's trouble (or iris's key), not the caller's:
# try the next model. A redirect is never followed, so a request cannot be sent somewhere the models file does not name.
PROVIDER_TROUBLE = {401, 403, 408, 429}


@dataclass
class Settings:
    """Everything iris reads from the environment."""

    allow_paid: bool = False
    issuer: str = ""  # empty: no identity provider, so only callers on this machine are answered
    audience: str = "aegis-api"
    services: tuple[str, ...] = ("aegis-agents",)

    @classmethod
    def from_environment(cls) -> Settings:
        services = tuple(name.strip() for name in os.environ.get("IRIS_SERVICES", "aegis-agents").split(",") if name.strip())
        return cls(
            allow_paid=os.environ.get("IRIS_ALLOW_PAID", "").lower() == "true",
            issuer=os.environ.get("IRIS_ISSUER", ""),
            audience=os.environ.get("IRIS_AUDIENCE", "aegis-api"),
            services=services,
        )


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> JSONResponse:
    """An error in the shape OpenAI clients already know how to show."""
    kind = "invalid_request_error" if status < 500 else "server_error"
    return JSONResponse({"error": {"message": message, "type": kind, "code": code}}, status_code=status)


@dataclass
class Allowance:
    """How many paid requests each tenant has made today. Kept in memory: run one copy, or it is per copy."""

    per_day: int
    _day: str = ""
    _spent: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def take(self, tenant: str) -> bool:
        """Use one request from the tenant's allowance. False when there is none left."""
        today = datetime.now(UTC).date().isoformat()
        with self._lock:
            if today != self._day:
                self._day, self._spent = today, {}
            if self._spent.get(tenant, 0) >= self.per_day:
                return False
            self._spent[tenant] = self._spent.get(tenant, 0) + 1
            return True


def create_app(models: Models | None = None, settings: Settings | None = None) -> FastAPI:
    models = models or load(os.environ.get("IRIS_MODELS"))
    settings = settings or Settings.from_environment()
    limits = models.limits
    verifier = Verifier(settings.issuer, settings.audience, services=settings.services) if settings.issuer else None
    allowance = Allowance(limits.paid_requests_per_tenant_per_day)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        timeout = httpx.Timeout(limits.seconds_to_wait_for_a_model, connect=5)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            app.state.client = client
            yield

    app = FastAPI(title="iris-model-router", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Refused)
    async def refused(_: Request, why: Refused) -> JSONResponse:
        return _error(why.status, why.code, why.message)

    def caller_of(request: Request) -> Caller:
        if verifier is None:
            if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
                raise Refused(403, "no_sign_in_configured", "iris has no identity provider set, so it answers this machine only")
            return Caller(subject="this-machine", name="this machine", role="admin")
        try:
            return verifier.caller(request.headers.get("authorization"))
        except NotAllowed as why:
            log.warning("refused a caller: %s", why)
            raise Refused(401, "not_signed_in", "a valid sign-in token is required") from why

    def blocked(entry: Entry) -> Refused | None:
        """Why this entry cannot be used right now, if it cannot."""
        if entry.paid and not settings.allow_paid:
            message = f"'{entry.id}' costs money and paid models are switched off. Set IRIS_ALLOW_PAID=true to allow them"
            return Refused(403, "paid_models_off", message)
        missing = entry.missing()
        if missing:
            return Refused(503, "model_not_ready", f"'{entry.id}' is not set up on this machine. Missing: {', '.join(missing)}")
        return None

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/v1/models")
    def list_models(_: Caller = Depends(caller_of)) -> dict:  # noqa: B008 - how FastAPI declares a dependency
        entries = [
            {"id": e.id, "object": "model", "owned_by": "iris", "label": e.label, "paid": e.paid}
            | {"ready": not e.missing(), "missing": e.missing(), "default": e.id == models.default}
            for e in models.models
        ]
        return {"object": "list", "data": entries, "paid_models_allowed": settings.allow_paid}

    async def ask(entry: Entry, body: dict, stream: bool) -> Response | str:
        """Send the request to one provider. A Response to hand back, or a few words on why this provider failed."""
        limit_field = entry.output_limit_field
        asked_for = body.get(limit_field) or body.get("max_tokens") or body.get("max_completion_tokens")
        payload = {name: value for name, value in body.items() if name not in ("max_tokens", "max_completion_tokens")}
        payload["model"] = entry.provider_model()
        payload[limit_field] = (
            min(asked_for, limits.max_output_tokens) if isinstance(asked_for, int) else limits.max_output_tokens
        )
        headers = {"Accept-Encoding": "identity"}
        try:
            key = entry.key()
        except OSError:
            return "its key file could not be read"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        client: httpx.AsyncClient = app.state.client
        try:
            request = client.build_request("POST", f"{entry.address()}/chat/completions", json=payload, headers=headers)
            answer = await client.send(request, stream=True)
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            return f"could not be reached ({type(err).__name__})"
        if answer.status_code >= 500 or answer.status_code in PROVIDER_TROUBLE or 300 <= answer.status_code < 400:
            await answer.aclose()
            return f"answered HTTP {answer.status_code}"
        said = {"X-Iris-Model": entry.id}
        if stream and answer.status_code == 200:

            async def pipe():
                try:
                    async for chunk in answer.aiter_raw():
                        yield chunk
                finally:
                    await answer.aclose()

            return StreamingResponse(pipe(), media_type=answer.headers.get("content-type", "text/event-stream"), headers=said)
        content = await answer.aread()
        await answer.aclose()
        return Response(content, status_code=answer.status_code, media_type="application/json", headers=said)

    @app.post("/v1/chat/completions")
    async def chat(request: Request, caller: Caller = Depends(caller_of)) -> Response:  # noqa: B008
        started = time.monotonic()
        if caller.role == "read":
            raise Refused(403, "read_only", "people in the read group can list models but not use them")
        tenant = request.headers.get("x-aegis-tenant", "default") if caller.role == "service" else caller.tenant
        if not re.match(TENANT, tenant):
            raise Refused(400, "bad_tenant", "the X-Aegis-Tenant header is not a valid tenant name")

        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > limits.max_request_bytes:
                raise Refused(413, "request_too_large", f"a request may be at most {limits.max_request_bytes} bytes")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
            raise Refused(400, "bad_request", "the body must be a JSON object with a list of messages")

        wanted = body.get("model") or models.default
        entry = models.get(models.default if wanted == "auto" else wanted) if isinstance(wanted, str) else None
        if entry is None:
            raise Refused(404, "model_not_found", "no such model. GET /v1/models lists the ones iris knows")
        why_not = blocked(entry)
        if why_not:
            raise why_not

        failures = []
        for candidate in [entry, *(models.get(name) for name in entry.fallback)]:
            if candidate is not entry and blocked(candidate):
                continue  # a fallback that is paid while paid is off, or not set up, is passed over
            if candidate.paid and not allowance.take(tenant):
                failures.append(f"{candidate.id}: today's allowance of paid requests for this tenant is used up")
                continue
            answer = await ask(candidate, body, stream=body.get("stream") is True)
            took = int((time.monotonic() - started) * 1000)
            if isinstance(answer, Response):
                log.info(
                    "tenant=%s caller=%s asked=%s answered=%s status=%s ms=%s",
                    tenant, caller.subject, entry.id, candidate.id, answer.status_code, took,
                )  # fmt: skip
                return answer
            log.warning("tenant=%s asked=%s tried=%s which %s", tenant, entry.id, candidate.id, answer)
            failures.append(f"{candidate.id} {answer}")
        if any("allowance" in failure for failure in failures) and len(failures) == 1:
            raise Refused(429, "allowance_used_up", failures[0])
        raise Refused(502, "no_model_answered", "no model answered: " + "; ".join(failures))

    return app
