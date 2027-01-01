MDLINT ?= markdownlint-cli2
# `make fmt` and `make check-fmt` call mdtablefix directly. `--git` selects the
# Markdown files Git tracks and `--include-untracked` adds the untracked files
# Git does not ignore, so a new document is formatted before it is staged.
# Both modes need mdtablefix 0.6.0 or later; CI pins the version at the
# install-mdtablefix step.
MDTABLEFIX ?= mdtablefix
MDTABLEFIX_SELECT = --git --include-untracked
MDTABLEFIX_RULES = --wrap --renumber --breaks --ellipsis --fences
NIXIE ?= nixie
TOOLS = $(MDLINT) uv makeutil
VENV_TOOLS = pytest
SKYLOS_VERSION = 4.33.2
# Skylos parses source using its own Python AST, so Python 3.14 prevents
# phantom dead-code findings from newer syntax older tool runtimes cannot parse.
SKYLOS_CLI = $(UV_GATE) tool --python 3.14 --from 'skylos==$(SKYLOS_VERSION)' -- skylos
SKYLOS = $(SKYLOS_CLI) --config-file pyproject.toml
SKYLOS_PRODUCTION_TARGETS ?= ghillie
SKYLOS_EXCLUDE_FOLDERS ?= tests
SKYLOS_WHITELIST_LOCK ?= .skylos-whitelist.lock

# Every uv call goes through the vendored helper, which cleans the environment,
# uses the global uv cache, runs offline first and goes online at most once. See
# https://github.com/leynos/shared-actions/tree/main/uv_gate for the contract.
# Called directly: typos-config-builder at a release tag, which the spelling
# baseline requires.
UV_GATE ?= python3 scripts/uv_gate.py
UV ?= uv
# The helper finds uv on PATH, so a caller's UV=/path/to/uv is honoured by putting
# that uv's directory first on PATH for every recipe.
export PATH := $(if $(findstring /,$(UV)),$(patsubst %/,%,$(dir $(UV))):)$(PATH)
# The CV-005 CodeScene contracts live in shared-actions and run from a full
# commit, so a fix is a pin bump. `.github/cv005.toml` holds this repository's
# only parameters.
CV005_CONTRACTS_REF ?= 88977798a5c3bae1549afb99642529488c665276
CV005_CONTRACTS = $(UV_GATE) tool --python 3.13 --from 'git+https://github.com/leynos/shared-actions@$(CV005_CONTRACTS_REF)\#subdirectory=packages/cv005-contracts' -- cv005-contracts


# One pinned ruff for every gate. An unpinned `uv tool install ruff` in CI is
# what turned main red: it followed upstream into a release that formats Python
# inside Markdown fences, against a tree formatted by an older one.
RUFF_VERSION ?= 0.15.21
RUFF = $(UV_GATE) tool --from ruff@$(RUFF_VERSION) -- ruff

# Interrogate scans each target recursively, subject to its default exclusions
# (check a new file against the verbose report). Add a new Python directory to
# the targets. Python 3.14 is required: interrogate parses the source with the
# interpreter that runs it, and this code uses template strings.
INTERROGATE_VERSION ?= 1.7.0
INTERROGATE_TARGETS ?= ghillie scripts tests
# Level 2 prints a MISSED row per undocumented definition, which the
# `interrogate` target fails on: the rounded percentage alone passes a lone gap.
INTERROGATE_FLAGS ?= -vv --no-color --ext pyi --fail-under 100
INTERROGATE = $(UV_GATE) tool --python 3.14 --from 'interrogate==$(INTERROGATE_VERSION)' -- interrogate

.PHONY: prepare help all clean build build-release check-architecture lint interrogate fmt check-fmt \
        markdownlint nixie test typecheck helm-lint helm-test \
        docker-build docker-run spelling \
        skylos-allow \
        $(TOOLS) $(VENV_TOOLS) test-workflow-contracts

prepare: ## Install the locked development environment, offline first
	$(UV_GATE) prepare --group dev

.DEFAULT_GOAL := all

test-workflow-contracts: ## Check the CV-005 CodeScene workflow contracts
	$(CV005_CONTRACTS) check --repository .

all: build check-fmt lint typecheck test spelling test-workflow-contracts

build: uv prepare ## Build virtual-env and install deps

build-release: ## Build artefacts (sdist & wheel)
	python -m build --sdist --wheel

clean: ## Remove build artifacts
	rm -rf build dist *.egg-info \
	  .mypy_cache .pytest_cache .coverage coverage.* \
	  lcov.info htmlcov .venv
	find . -type d -name '__pycache__' -print0 | xargs -0 -r rm -rf

define ensure_tool
	@command -v $(1) >/dev/null 2>&1 || { \
	  printf "Error: '%s' is required, but not installed\n" "$(1)" >&2; \
	  exit 1; \
	}
endef

define ensure_tool_venv
	@$(UV_GATE) run -- which $(1) >/dev/null 2>&1 || { \
	  printf "Error: '%s' is required in the virtualenv, but is not installed\n" "$(1)" >&2; \
	  exit 1; \
	}
endef

ifneq ($(strip $(TOOLS)),)
$(TOOLS): ## Verify required CLI tools
	$(call ensure_tool,$@)
endif


ifneq ($(strip $(VENV_TOOLS)),)
.PHONY: $(VENV_TOOLS)
$(VENV_TOOLS): prepare ## Verify required CLI tools in venv
	$(call ensure_tool_venv,$@)
endif

fmt: uv $(MDLINT) ## Format sources
	$(RUFF) format
	$(RUFF) check --select I --fix
	$(MDTABLEFIX) --in-place $(MDTABLEFIX_SELECT) $(MDTABLEFIX_RULES)
	@unset FORCE_COLOR; $(MDLINT) --fix "**/*.md"

check-fmt: uv ## Verify formatting
	$(RUFF) format --check
	$(MDTABLEFIX) --check $(MDTABLEFIX_SELECT) $(MDTABLEFIX_RULES)

check-architecture: build ## Run hexagonal architecture import checks
	$(UV_GATE) run -- python scripts/check_architecture.py

interrogate: ## Enforce complete Python docstring coverage
	@report="$$($(INTERROGATE) $(INTERROGATE_FLAGS) $(INTERROGATE_TARGETS))"; \
	  status=$$?; \
	  printf '%s\n' "$$report"; \
	  test "$$status" -eq 0 || exit "$$status"; \
	  found=0; \
	  printf '%s\n' "$$report" | grep '| *MISSED *|' >/dev/null || found=$$?; \
	  if test "$$found" -ne 1; then \
	    printf '%s\n' 'interrogate: undocumented definitions remain (or the MISSED check failed); see above' >&2; \
	    exit 1; \
	  fi

lint: check-architecture interrogate yamllint actionlint ## Run linters
	$(RUFF) check
	$(SKYLOS) $(SKYLOS_PRODUCTION_TARGETS) --exclude $(SKYLOS_EXCLUDE_FOLDERS) \
		--category dead_code --gate \
		--format concise --no-upload --no-provenance --no-grep-verify

skylos-allow: export SKYLOS_SYMBOL = $(value SYMBOL)
skylos-allow: export SKYLOS_REASON = $(value REASON)
skylos-allow: ## Document one named Skylos exception, not an entry point
	@case "$${SKYLOS_SYMBOL}" in *[![:space:]]*) ;; *) \
	  printf "Error: SYMBOL is required for a named whitelist exception\\n" >&2; \
	  exit 2;; esac
	@case "$${SKYLOS_REASON}" in *[![:space:]]*) ;; *) \
	  printf "Error: REASON is required for a named whitelist exception\\n" >&2; \
	  exit 2;; esac
	flock "$(SKYLOS_WHITELIST_LOCK)" env $(SKYLOS_CLI) whitelist "$${SKYLOS_SYMBOL}" --reason "$${SKYLOS_REASON}"

typecheck: build ## Run typechecking
	$(UV_GATE) run -- ty --version
	$(UV_GATE) run -- ty check

markdownlint: spelling $(MDLINT) ## Lint Markdown files and enforce spelling
	$(MDLINT) '**/*.md'

TYPOS_CONFIG_BUILDER_VERSION ?= v0.1.4
TYPOS_CONFIG_BUILDER = $(UV) tool run --python 3.14 --from \
	"git+https://github.com/leynos/typos-config-builder.git@$(TYPOS_CONFIG_BUILDER_VERSION)" \
	typos-config-builder

spelling: ## Enforce en-GB-oxendict spelling in prose
	$(TYPOS_CONFIG_BUILDER) gate --repository .

nixie: ## Validate Mermaid diagrams
	$(call ensure_tool,nixie)
	$(NIXIE) --no-sandbox

test: build uv makeutil $(VENV_TOOLS) test-workflow-contracts ## Run tests
	$(UV_GATE) run -- pytest -v -n auto

helm-lint: ## Lint the Helm chart
	@if ! command -v helm >/dev/null 2>&1; then \
	  if [ "$${HELM_LINT_SKIP_MISSING:-}" = "1" ]; then \
	    printf "Warning: 'helm' is not installed, skipping helm-lint (HELM_LINT_SKIP_MISSING=1)\n" >&2; \
	    exit 0; \
	  else \
	    printf "Error: 'helm' is not installed. Install helm or set HELM_LINT_SKIP_MISSING=1 to skip.\n" >&2; \
	    exit 1; \
	  fi; \
	fi
	helm lint charts/ghillie

helm-test: build $(VENV_TOOLS) ## Run Helm chart tests
	$(UV_GATE) run -- pytest tests/helm -v

docker-build: ## Build Docker image
	docker build -t ghillie:local .

docker-run: docker-build ## Run Docker container locally
	docker run --rm -p 8080:8080 ghillie:local

# =============================================================================
# Local k3d preview environment
# =============================================================================

.PHONY: local-k8s-up local-k8s-down local-k8s-status local-k8s-logs

local-k8s-up: ## Create local k3d preview environment
	$(UV_GATE) script -- scripts/local_k8s.py up

local-k8s-down: ## Delete local k3d preview environment
	$(UV_GATE) script -- scripts/local_k8s.py down

local-k8s-status: ## Show local preview environment status
	$(UV_GATE) script -- scripts/local_k8s.py status

local-k8s-logs: ## Tail logs from local preview environment
	$(UV_GATE) script -- scripts/local_k8s.py logs --follow

help: ## Show available targets
	@grep -E '^[a-zA-Z0-9_-]+:.*##' $(MAKEFILE_LIST) | \
	awk 'BEGIN {FS=":"; printf "Available targets:\n"} {printf "  %-20s %s\n", $$1, $$2}'

YAMLLINT ?= yamllint
ACTIONLINT ?= actionlint

.PHONY: yamllint actionlint

# yamllint reads `.yamllint.yml`, which extends `.yamllint-estate.yml`, and
# resolves that path against the current directory, so run it from the root.
yamllint: SHELL := bash
yamllint: .SHELLFLAGS := -eo pipefail -c
yamllint: ## Lint every tracked YAML file strictly
	git ls-files -z '*.yml' '*.yaml' | xargs -0 -r $(YAMLLINT) --strict --

actionlint: ## Lint the GitHub Actions workflows (and their shell scripts when ShellCheck is on PATH)
	$(ACTIONLINT)
