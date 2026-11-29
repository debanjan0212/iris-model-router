# iris-model-router

One door to every model. Agents and the console talk to iris in one language (the OpenAI chat completions API).
Iris decides where each request goes: a model on your own machine or cluster, or Azure, AWS or Google.

Switching model or cloud is picking a different `id`. No code changes anywhere else.

Part of the Aegis family: [aegis-contracts](https://github.com/debanjan0212/aegis-contracts) (the sign-in check it uses) ·
[aegis-guard](https://github.com/debanjan0212/aegis-guard) · [aegis-deploy](https://github.com/debanjan0212/aegis-deploy).

## The rules iris holds

1. **Paid models are off until you switch them on.** A request for a model marked `paid: true` is refused, before anything
   is sent, unless iris was started with `IRIS_ALLOW_PAID=true`. There is no other way to reach one.
2. **A ceiling on spend.** Each tenant gets a number of paid requests per day, and no request may ask for more output than
   the limit. Together they cap what a day can cost.
3. **A free model going down never becomes a bill.** When a model is down iris tries the next one on its fallback list,
   and skips paid ones while paid is off.
4. **The request cannot choose its destination.** Addresses come from the models file only. Redirects are not followed.
5. **A key is never sent over plain HTTP** to another machine, and never written in the models file or the log.
   Prompts are not logged either.

## Run it on your laptop with a local model

Costs nothing. Everything stays on your machine.

### Before you start

- Python 3.11 or newer.
- [Ollama](https://ollama.com) installed and running, with one model pulled that can use tools: `ollama pull <model>`.
  Ollama listens on `http://localhost:11434`. Any other server that speaks the OpenAI API works too (vLLM, llama.cpp).

### Do it

```bash
python3 -m venv .venv && . .venv/bin/activate
make install                  # exact versions, checked against their checksums
make run MODEL=<the model you pulled>
```

Iris is now on `http://localhost:8080`. With no identity provider set it answers this machine only.

### After

```bash
curl -s localhost:8080/v1/models                     # "local" shows "ready": true, the clouds show what they are missing
curl -s localhost:8080/v1/chat/completions -H 'content-type: application/json' \
  -d '{"messages":[{"role":"user","content":"Say hello in five words"}]}'
```

- The answer comes back with the header `x-iris-model: local`.
- Ask for `"model": "azure"` and you get `paid_models_off`. Nothing was sent anywhere.
- Any OpenAI client works: set its base URL to `http://localhost:8080/v1`.

## Use a cloud model

**This costs money.** Every request is billed by the cloud. Do the local run first.

### Before you start

- An account with the provider, a model you are allowed to use there, and a key for it.
- Decide the ceiling: `paid_requests_per_tenant_per_day` and `max_output_tokens` in the models file.

| id | What to set in the environment | Address iris calls |
|---|---|---|
| `azure` | `AZURE_OPENAI_ENDPOINT` (like `https://NAME.openai.azure.com`), `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_KEY` | `ENDPOINT/openai/v1` |
| `bedrock` | `AWS_REGION`, `BEDROCK_MODEL_ID`, `AWS_BEARER_TOKEN_BEDROCK` (an Amazon Bedrock API key) | `https://bedrock-runtime.REGION.amazonaws.com/openai/v1` |
| `vertex` | `VERTEX_LOCATION`, `GOOGLE_CLOUD_PROJECT`, `VERTEX_MODEL` (like `google/<model>`), `VERTEX_TOKEN_FILE` | `https://LOCATION-aiplatform.googleapis.com/v1/projects/PROJECT/locations/LOCATION/endpoints/openapi` |

Google takes an access token that lasts about an hour, so `VERTEX_TOKEN_FILE` names a file that something else keeps
fresh (`gcloud auth print-access-token > file` works for a test).

### Do it

```bash
export AZURE_OPENAI_ENDPOINT=... AZURE_OPENAI_DEPLOYMENT=... AZURE_OPENAI_API_KEY=...
IRIS_ALLOW_PAID=true make run MODEL=<your local model>
```

### After

- `curl -s localhost:8080/v1/models` shows the cloud entry with `"ready": true` and `"paid_models_allowed": true`.
- A request with `"model": "azure"` answers with `x-iris-model: azure`.
- Stop iris and start it without `IRIS_ALLOW_PAID` when you are done. Paid is off again.

## Run it for other services (on a cluster)

### Before you start

- An identity provider that speaks OpenID Connect (Keycloak from aegis-deploy), reachable over HTTPS.
- Tokens that carry the audience `aegis-api`, and a client for the agent service (default name `aegis-agents`)
  that can only issue tokens for itself, not for people.

### Do it

Start it with `python -m iris_router` and these settings. The three `AEGIS_` ones are the same in every Aegis service:

| Setting | Meaning | Default |
|---|---|---|
| `AEGIS_ISSUER` | The identity provider's issuer address. Setting it switches sign-in on and makes iris listen on all addresses | empty: this machine only |
| `AEGIS_AUDIENCE` | The audience a token must carry | `aegis-api` |
| `AEGIS_SERVICES` | Client ids allowed to call for a tenant, comma separated | `aegis-agents` |
| `AEGIS_JWKS_URL` | Where to fetch the sign-in keys from inside, when a pod cannot reach the address the tokens carry. Must be `https` | fetched from the issuer |
| `IRIS_ALLOW_PAID` | `true` allows paid models | off |
| `IRIS_MODELS` | Path to your own models file | the file in this package |
| `IRIS_PORT` | Port to listen on | `8080` |
| `SSL_CERT_FILE` | A certificate authority to trust, when the identity provider uses a private one | system store |

### After

| Who calls | List models | Use a model |
|---|---|---|
| No token, or a bad one | 401 | 401 |
| A person in the `read` group | yes | 403 |
| A person in the `admin` group | yes | yes, counted against their own tenant |
| A listed service | yes | yes, for the tenant in the `X-Aegis-Tenant` header |

`GET /healthz` needs no token. Use it for the health check.

## The container image

The image is `ghcr.io/debanjan0212/iris-model-router:<version>`, for amd64 and arm64. It is built on a base with no
shell and no package manager, runs as user 65532, and needs no writable files, so run it with a read-only filesystem.
A version is published once, when it reaches `main`, and never replaced. To publish a new one, raise `version` in
`pyproject.toml`.

```bash
make image      # builds iris-model-router:local on your machine (needs Docker)
```

Inside a container iris listens on this machine only until `AEGIS_ISSUER` is set, which means nothing outside the
container can reach it. That is on purpose: without sign-in it must not be reachable. On a cluster, set the sign-in
settings from the table above.

## Your own models file

Copy [`iris_router/models.yaml`](iris_router/models.yaml), change it, and set `IRIS_MODELS` to your copy. Every entry must
say `paid: true` or `paid: false`; there is no default. A misspelt setting stops iris from starting.

## If something goes wrong

| What you see | Why | What to do |
|---|---|---|
| `Say which local model` | `make run` needs the model name | `make run MODEL=<name>`; `ollama list` shows what you have |
| `model_not_ready ... Missing: IRIS_LOCAL_URL` | Iris was started without the local settings | Use `make run`, or set `IRIS_LOCAL_URL` and `IRIS_LOCAL_MODEL` |
| `no_model_answered: local could not be reached (ConnectError)` | Nothing is listening at the local address | Start Ollama. Check `curl localhost:11434/v1/models` |
| `no_model_answered: local answered HTTP 404` from Ollama | The model name is not one you pulled | `ollama pull <name>` or fix `MODEL` |
| `paid_models_off` | You asked for a paid model and the switch is off | That is the rule working. See "Use a cloud model" |
| `allowance_used_up` | The tenant used its paid requests for today | Wait for tomorrow (UTC) or raise the limit in the models file |
| `model_not_ready ... an https address` | An entry with a key, or a paid one, points at plain HTTP on another machine | Use the `https://` address |
| `not_signed_in` | The token is missing, expired or for another audience. Or iris has no `AEGIS_ISSUER` and the call came from another machine | Iris's own log has the reason on a `refused a caller` line |

## Work on iris

```bash
make check     # lint and 43 tests. The tests start stand-in providers on this machine; nothing leaves it
```

## Not here yet

- **No call to a real cloud has been made.** The three addresses follow each provider's documentation as of November 2026.
  The first real call waits for a go, because it costs money.
- **Cloud sign-in without a key** (workload identity). Today a cloud entry needs a key in the environment or a token in a file.
- **The allowance lives in memory**, per copy of iris. Run one copy, or the ceiling is per copy. It resets when iris restarts.
- Counting tokens. Iris counts requests; the provider's answer carries the token counts and the caller records them.
