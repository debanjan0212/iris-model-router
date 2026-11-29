# The same commands run on a laptop and in CI.
.PHONY: install lint test run image lock check

PORT ?= 8080
IMAGE ?= iris-model-router:local
# Ollama's address on this machine. Set MODEL to a model you pulled:  make run MODEL=<name>
LOCAL_URL ?= http://localhost:11434/v1
MODEL ?=

install:  ## everything the checks need, by exact version and checksum, then the Aegis packages by commit
	pip install --require-hashes -r requirements.lock
	pip install --no-deps --no-build-isolation -r requirements-aegis.txt
	pip install --no-deps --no-build-isolation -e .

lint:
	ruff check .
	ruff format --check .

test:
	pytest -q

run:  ## start iris on this machine, in front of a local model. No sign-in, so it answers this machine only
	@test -n "$(MODEL)" || { echo "Say which local model:  make run MODEL=<a model you pulled with ollama>"; exit 1; }
	IRIS_LOCAL_URL=$(LOCAL_URL) IRIS_LOCAL_MODEL=$(MODEL) IRIS_PORT=$(PORT) python -m iris_router

image:  ## build the container image (needs Docker)
	docker build --tag $(IMAGE) .

lock:  ## after changing dependencies in pyproject.toml (needs uv). One file for the checks, one for the image
	uv pip compile pyproject.toml --extra dev --universal --generate-hashes --python-version 3.11 -o requirements.lock
	uv pip compile pyproject.toml --universal --generate-hashes --python-version 3.11 -o requirements-run.lock

check: lint test
