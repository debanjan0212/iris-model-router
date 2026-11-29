# Changelog

## Unreleased

- A container image, published to ghcr.io when a new version reaches `main`. Built from checksummed wheels only, on a base
  with no shell, not root, read-only.
- Sign-in through the shared front door, with the same `AEGIS_` settings as every other service.

## 0.1.0

- `POST /v1/chat/completions` and `GET /v1/models` in the OpenAI shape, with streaming passed through.
- A models file with a local entry and entries for Azure OpenAI, Amazon Bedrock and Google Vertex AI.
- Paid models off by default, a daily allowance per tenant, a cap on output, fallback that never turns free into paid.
- Sign-in through any OpenID Connect provider, or this machine only when none is set.
