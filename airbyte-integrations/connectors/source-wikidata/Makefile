# Local dev and testing commands for source-wikidata.
#
# The source needs no credentials. `make config` creates secrets/config.json
# (git-ignored) from integration_tests/sample_config.json; set your contact there.
#
#   secrets/config.json                        local config (small: hospitals only)
#   integration_tests/invalid_config.json      bad endpoint, check must fail
#   integration_tests/configured_catalog.json  every stream
#   integration_tests/universities_catalog.json / organizations_catalog.json

SHELL := /bin/bash
.SHELLFLAGS := -o pipefail -c

CONNECTOR  := source-wikidata
IMAGE      := airbyte/$(CONNECTOR):dev
BASE_IMAGE := $(shell awk '/baseImage:/ {print $$2; exit}' metadata.yaml)
DOCKERFILE := ../../../docker-images/Dockerfile.manifest-only-connector
DOCKER_REPO   := $(shell awk '/dockerRepository:/ {print $$2; exit}' metadata.yaml)
IMAGE_VERSION := $(shell awk '/dockerImageTag:/ {print $$2; exit}' metadata.yaml)

CONFIG  ?= /work/secrets/config.json
INVALID ?= /work/integration_tests/invalid_config.json
CATALOG ?= /work/integration_tests/configured_catalog.json
PYTHON  ?= python3
DOCKER_RUN := docker run --rm -v "$(CURDIR):/work" $(IMAGE)

.PHONY: help config build spec gen-spec check check-invalid discover read unit-test test clean

help:  ## Show this help.
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) \
	  | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

config:  ## Create secrets/config.json from the sample config (if missing).
	@mkdir -p secrets
	@test -f secrets/config.json || cp integration_tests/sample_config.json secrets/config.json
	@echo "Edit secrets/config.json and set 'contact'."

build:  ## Build the dev Docker image from the manifest.
	docker buildx build --load \
	  -f $(DOCKERFILE) \
	  -t $(IMAGE) \
	  --label io.airbyte.name=$(DOCKER_REPO) \
	  --label io.airbyte.version=$(IMAGE_VERSION) \
	  --build-arg BASE_IMAGE=$(BASE_IMAGE) \
	  --build-arg CONNECTOR_NAME=$(CONNECTOR) \
	  .

spec:  ## Print the connector spec.
	docker run --rm $(IMAGE) spec

gen-spec:  ## Regenerate integration_tests/spec.json from the image.
	docker run --rm $(IMAGE) spec | jq -c 'select(.type == "SPEC") | .spec' | jq '.' > integration_tests/spec.json

check:  ## Run check with CONFIG (expect SUCCEEDED).
	$(DOCKER_RUN) check --config $(CONFIG)

check-invalid:  ## Run check with the invalid config (expect FAILED).
	$(DOCKER_RUN) check --config $(INVALID)

discover:  ## Discover streams.
	$(DOCKER_RUN) discover --config $(CONFIG)

read:  ## Read CATALOG with CONFIG; prints record counts per stream.
	$(DOCKER_RUN) read --config $(CONFIG) --catalog $(CATALOG) \
	  | jq -r 'select(.type == "RECORD") | .record.stream' | sort | uniq -c

unit-test:  ## Run unit tests (Poetry env in unit_tests/).
	cd unit_tests && poetry install --no-root -q && poetry run pytest -q

test: build  ## Run connector acceptance tests (needs secrets/config.json).
	airbyte-cdk connector test

clean:  ## Remove the dev image.
	-docker rmi $(IMAGE)
