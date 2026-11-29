# Security

Iris sits between everything that asks a model something and every model. Two things matter most here: prompts must
not leak, and nothing may cost money without a decision.

## What it defends, and how it is tested

| Threat | The rule | Tested with |
|---|---|---|
| Spending by accident | Paid models are refused unless `IRIS_ALLOW_PAID=true`, before anything is sent | a paid request with the switch off; the provider sees nothing |
| A free model failing over to a paid one | Paid fallbacks are skipped while paid is off | the local model answering 503 |
| Runaway spend once paid is on | A daily allowance of paid requests per tenant, and a cap on output per request | the allowance running out; a request asking for 100,000 tokens |
| One tenant using another's allowance | A person's tenant comes from their token. Only a listed service may name a tenant | a person sending the header for another tenant |
| An unknown caller | With an identity provider: a valid token for our audience. Without: this machine only | no token, wrong audience, a call from another address |
| A reader using models | The `read` group can list and nothing else | a reader's chat request |
| A request choosing where it goes | Addresses come from the models file. Redirects are not followed | made-up model names |
| A key on the wire in the clear | An entry with a key, or a paid one, must be `https` (or this machine) | plain HTTP to another machine |
| A key or a prompt in the log | Neither is ever logged. The log has tenant, caller, model, status and time | a failing paid call, then the whole log is searched |
| A typo in the models file | Unknown settings, a missing `paid`, a bad fallback all stop iris from starting | nine broken files |
| An oversized request | Bodies over the limit are refused while being read | a body five times the limit |

## What it does not cover

- **What a prompt contains.** Iris passes prompts through. Taking secrets out of them is the caller's job (aegis-guard does it).
- **What the provider does with a prompt.** A cloud model sees everything it is sent. Use the local model for anything that must not leave.
- **The allowance across restarts or several copies.** It is in memory. See the README.
- **Many requests from a signed-in caller to a free model.** There is no rate limit on free models.

## Dependencies

`fastapi`, `uvicorn`, `httpx2`, `pydantic`, `PyYAML` (only `safe_load`), `PyJWT` with `cryptography`, and aegis-contracts at a
pinned commit. Versions and checksums are in `requirements.lock`. The weekly security run audits them.

## Reporting a problem

Open a private report under the repository's **Security** tab, "Report a vulnerability". Do not open a public issue.
