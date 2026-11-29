"""The models file: which models exist, where they live, and which of them cost money.

Nothing secret is ever written in the file. A key is named (an environment variable or a file) and read
only at the moment a request is sent.
"""

from __future__ import annotations

import os
import re
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

_VARIABLE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
_THIS_MACHINE = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?(/|$)")


class BadModelsFile(Exception):
    """The models file cannot be read or says something this version does not understand."""


def _filled(text: str) -> str:
    """`${NAME}` replaced from the environment. A name that is not set stays as it is, so it is easy to spot."""
    return _VARIABLE.sub(lambda found: os.environ.get(found.group(1)) or found.group(0), text)


class _Strict(BaseModel):
    # A misspelt setting is an error. It must never quietly become the default.
    model_config = ConfigDict(extra="forbid")


class Entry(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")
    label: str
    url: str  # the address that ends where `/chat/completions` begins
    model: str  # what the provider calls the model
    paid: bool  # no default on purpose: every entry says whether using it costs money
    key_env: str = ""
    key_file: str = ""  # for keys that something else refreshes, such as a cloud access token
    fallback: list[str] = []  # who to try, in order, when this one is down
    output_limit_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"

    @model_validator(mode="after")
    def _one_key(self) -> Entry:
        if self.key_env and self.key_file:
            raise ValueError(f"{self.id}: give key_env or key_file, not both")
        return self

    def address(self) -> str:
        return _filled(self.url).rstrip("/")

    def provider_model(self) -> str:
        return _filled(self.model)

    def key(self) -> str:
        if self.key_env:
            return os.environ.get(self.key_env, "")
        if self.key_file:
            return Path(_filled(self.key_file)).read_text().strip()
        return ""

    def missing(self) -> list[str]:
        """What stops this entry from working on this machine. An empty list means it is ready."""
        names = _VARIABLE.findall(self.url + self.model + self.key_file) + ([self.key_env] if self.key_env else [])
        missing = [name for name in dict.fromkeys(names) if not os.environ.get(name)]
        if not missing and self.key_file and not Path(_filled(self.key_file)).is_file():
            missing.append(f"the file {_filled(self.key_file)}")
        address = self.address()
        needs_tls = self.paid or self.key_env or self.key_file
        if not missing and needs_tls and not address.startswith("https://") and not _THIS_MACHINE.match(address):
            missing.append("an https address (a key is never sent over plain http)")
        return missing


class Limits(_Strict):
    max_request_bytes: int = Field(default=1_000_000, gt=0)
    max_output_tokens: int = Field(default=4096, gt=0)
    # Each tenant's allowance of calls to paid models per day. With the two limits above it puts a ceiling on a day's spend.
    paid_requests_per_tenant_per_day: int = Field(default=200, ge=0)
    seconds_to_wait_for_a_model: float = Field(default=120, gt=0)


class Models(_Strict):
    default: str
    limits: Limits = Limits()
    models: list[Entry]

    @model_validator(mode="after")
    def _consistent(self) -> Models:
        ids = [entry.id for entry in self.models]
        if len(ids) != len(set(ids)):
            raise ValueError("two models have the same id")
        if self.default not in ids:
            raise ValueError(f"the default model '{self.default}' is not in the list")
        for entry in self.models:
            unknown = [name for name in entry.fallback if name not in ids or name == entry.id]
            if unknown:
                raise ValueError(f"{entry.id}: fallback names {unknown}, which is itself or not in the list")
        return self

    def get(self, model_id: str) -> Entry | None:
        return next((entry for entry in self.models if entry.id == model_id), None)


def load(path: str | Path | None = None) -> Models:
    """Read a models file. With no path, the one shipped in this package."""
    try:
        text = Path(path).read_text() if path else resources.files("iris_router").joinpath("models.yaml").read_text()
        return Models.model_validate(yaml.safe_load(text))
    except (OSError, yaml.YAMLError, ValidationError) as err:
        raise BadModelsFile(str(err)) from err
