# Everyday commands for MaaS-client. Run `make` or `make help` for the list.
#
# Environments are managed with uv: `make venv` creates $(VENV) and every
# target below uses that interpreter, so nothing needs to be activated.
#
# Variables (override on the command line, e.g. `make install EXTRAS=piper,realsense`):
#   UV           uv executable (default: uv)
#   VENV         virtualenv directory (default: .venv)
#   PY_VERSION   Python for `make venv` (default: 3.12; the ARX X5 needs 3.11)
#   EXTRAS       robot client extras, e.g. piper,realsense,uvc,jpeg (default: jpeg)
#   ROBOT_YAML   robot file for the robot-* targets (default: the mock robot)
#   INSTRUCTION  task text for robot-run (default: "pick up the red cube")
#   MODE         robot-run mode: dry_run | slow | live (default: the file's safety.start_mode)
#   STEPS        robot-run --max-steps (default: 300)
#   IMAGES       mock-gateway cameras, ROLE:HxW separated by spaces (default: front and wrist at 224x224)
#   PORT         mock-gateway port (default: 9000)
#   DEMO_PORT    make demo mock gateway port (default: 9100; 9000 is usually the platform gateway)
#   NAME, DOF    scaffold kind name and joint count (default: myarm, 6)
#   DOCS_HOST    host for docs-serve (default: 127.0.0.1)
#   DOCS_PORT    port for docs-serve (default: 3000)
#   NPM          npm executable for the docs (default: npm; needs Node 20 or newer)

UV          ?= uv
VENV        ?= .venv
PY_VERSION  ?= 3.12
EXTRAS      ?= jpeg
ROBOT_YAML  ?= packages/vla-maas-robot/robots/mock.yaml
INSTRUCTION ?= pick up the red cube
MODE        ?=
STEPS       ?= 300
IMAGES      ?= front:224x224 wrist:224x224
PORT        ?= 9000
DEMO_PORT   ?= 9100
NAME        ?= myarm
DOF         ?= 6
DOCS_HOST   ?= 127.0.0.1
DOCS_PORT   ?= 3000
NPM         ?= npm

PYTHON      := $(abspath $(VENV))/bin/python
ROBOTCTL    := $(abspath $(VENV))/bin/robotctl
PIP_INSTALL := $(UV) pip install --python $(PYTHON)
WEBSITE     := website
VENV_OK     := $(VENV)/bin/python

PROTOCOL := ./packages/vla-maas-protocol
ROBOT    := ./packages/vla-maas-robot
COMMA    := ,
EMPTY    :=
SPACE    := $(EMPTY) $(EMPTY)
ROBOT_EXTRAS := $(subst $(SPACE),,$(EXTRAS))

.DEFAULT_GOAL := help
.PHONY: help venv install install-dev install-docs \
        test test-protocol test-robot check-deps check \
        robot-detect robot-sdk robot-plugins robot-selftest robot-check robot-run robot-home robot-ui \
        mock-gateway demo scaffold \
        docs docs-build docs-serve docs-preview docs-deploy docs-clean clean distclean

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "; printf "Usage: make <target> [VAR=value]\n\n"} \
	  /^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5)} \
	  /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

##@ Environment (uv)

venv: $(VENV_OK) ## Create the uv virtualenv (VENV, PY_VERSION)

$(VENV_OK):
	$(UV) venv $(VENV) --python $(PY_VERSION)

##@ Install (uv pip into VENV; creates it if missing)

install: $(VENV_OK) ## Install the protocol and the robot client with EXTRAS (editable)
	$(PIP_INSTALL) -e $(PROTOCOL) -e "$(ROBOT)$(if $(ROBOT_EXTRAS),[$(ROBOT_EXTRAS)])"

install-dev: $(VENV_OK) ## install plus the test dependencies
	$(PIP_INSTALL) -e "$(PROTOCOL)[test]" -e "$(ROBOT)[test$(if $(ROBOT_EXTRAS),$(COMMA)$(ROBOT_EXTRAS))]"

install-docs: ## Install the Docusaurus site's packages (website/, npm ci)
	cd $(WEBSITE) && $(NPM) ci

##@ Test (what CI runs)

test: test-protocol test-robot ## Run both pytest suites

test-protocol: ## Protocol tests
	cd $(PROTOCOL) && $(PYTHON) -m pytest -q

test-robot: ## Robot client tests
	cd $(ROBOT) && $(PYTHON) -m pytest -q

check-deps: ## Fail if a server-side package (vllm, torch) is importable
	@! $(PYTHON) -c "import vllm" 2>/dev/null || { echo "vllm is installed in $(VENV)"; exit 1; }
	@! $(PYTHON) -c "import torch" 2>/dev/null || { echo "torch is installed in $(VENV)"; exit 1; }
	@echo "no server-side packages in $(VENV)"

check: test check-deps docs-build ## Everything CI checks: tests, dependencies, docs build

##@ Robot (robotctl; ROBOT_YAML picks the robot file)

robot-detect: ## Find the arm and cameras on this PC; never moves the arm
	$(ROBOTCTL) detect

robot-sdk: ## Vendor SDK status for every built-in driver
	$(ROBOTCTL) sdk

robot-plugins: ## List driver, camera and sensor kinds and where they come from
	$(ROBOTCTL) plugins

robot-selftest: ## Conformance checks of ROBOT_YAML's hardware; no gateway, no motion
	$(ROBOTCTL) selftest --robot $(ROBOT_YAML)

robot-check: ## Hardware, cameras and gateway handshake for ROBOT_YAML; no motion
	$(ROBOTCTL) check --robot $(ROBOT_YAML)

robot-run: ## One episode of ROBOT_YAML (INSTRUCTION, MODE, STEPS); slow and live ask first
	$(ROBOTCTL) run --robot $(ROBOT_YAML) --instruction "$(INSTRUCTION)" --max-steps $(STEPS) $(if $(MODE),--mode $(MODE))

robot-home: ## Move ROBOT_YAML's arm to its home pose (asks first)
	$(ROBOTCTL) home --robot $(ROBOT_YAML)

robot-ui: ## Local setup and run console in the browser
	$(ROBOTCTL) ui --robot $(ROBOT_YAML)

##@ Offline (no hardware, no cloud)

mock-gateway: ## A local gateway on PORT that holds the observed pose (IMAGES)
	$(ROBOTCTL) mock-gateway $(foreach i,$(IMAGES),--image $(i)) --port $(PORT)

demo: ## Mock gateway + mock robot: check and one dry_run episode, then stop the gateway
	@tmp=$$(mktemp -d); \
	  sed 's|ws://127.0.0.1:9000|ws://127.0.0.1:$(DEMO_PORT)|' packages/vla-maas-robot/robots/mock.yaml > "$$tmp/mock.yaml"; \
	  $(ROBOTCTL) mock-gateway $(foreach i,$(IMAGES),--image $(i)) --port $(DEMO_PORT) & gw=$$!; \
	  trap 'kill $$gw 2>/dev/null; rm -rf "$$tmp"' EXIT INT TERM; sleep 1; \
	  $(ROBOTCTL) check --robot "$$tmp/mock.yaml" && \
	  $(ROBOTCTL) run --robot "$$tmp/mock.yaml" --instruction "$(INSTRUCTION)" --max-steps 60

scaffold: ## Write a plugin package for a new arm (NAME, DOF) into maas-NAME
	$(ROBOTCTL) scaffold --name $(NAME) --dof $(DOF) --out maas-$(NAME)

##@ Docs (Docusaurus, in website/; pages in docs/)

docs: docs-serve ## Alias for docs-serve

docs-build: ## Build the site into website/build; broken links and anchors fail (what CI runs)
	cd $(WEBSITE) && $(NPM) run build

docs-serve: ## Serve the docs with live reload on DOCS_HOST:DOCS_PORT
	cd $(WEBSITE) && $(NPM) run start -- --host $(DOCS_HOST) --port $(DOCS_PORT)

docs-preview: docs-build ## Serve the built site, as it will be published
	cd $(WEBSITE) && $(NPM) run serve -- --host $(DOCS_HOST) --port $(DOCS_PORT)

docs-deploy: ## Publish the site to the gh-pages branch (GIT_USER=<you>)
	cd $(WEBSITE) && $(NPM) run deploy

docs-clean: ## Remove the built site and Docusaurus caches
	rm -rf $(WEBSITE)/build $(WEBSITE)/.docusaurus

##@ Housekeeping

clean: docs-clean ## Remove caches and build output
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache packages/*/.pytest_cache packages/*/build packages/*/*.egg-info

distclean: clean ## clean, and remove VENV and website/node_modules
	rm -rf $(VENV) $(WEBSITE)/node_modules
