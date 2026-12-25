.DEFAULT_GOAL := help

COMPOSE ?= docker compose
SERVICE ?=
PROFILE ?=
BUILD ?= 0

PROFILES := incident inventory mcp keycloak identity knowledge dashboard website auth aggregator telemetry reporting infrastructure celery
SELECT_PROFILE = $(if $(strip $(PROFILE)),--profile '$(PROFILE)',$(if $(strip $(SERVICE)),,--profile '*'))
SELECT_SERVICE = $(if $(strip $(SERVICE)),'$(SERVICE)')
BUILD_OPTION = $(if $(filter 1,$(BUILD)),--build)

.PHONY: help up stop down build logs ps check-selection check-profile-alias $(PROFILES)

help:
	@printf '%s\n' \
	  'make up                          Start all services' \
	  'make up SERVICE=inventory-api    Start one service and its dependencies' \
	  'make up PROFILE=incident         Start a profile' \
	  'make incident                    Start a profile by name' \
	  'make up BUILD=1                  Build images and start services' \
	  'make build [SERVICE=name]        Build images' \
	  'make stop [SERVICE=name|PROFILE=name]  Stop services' \
	  'make down                        Remove containers, preserving volumes' \
	  'make ps                          Show all service states' \
	  'make logs [SERVICE=name|PROFILE=name]  Follow logs' \
	  'Profiles: $(PROFILES)' \
	  'Reporting profile includes local Prefect server/worker at http://localhost:4200.' \
	  'Stopping a profile also stops its shared services.'

check-selection:
	@if [ -n "$(strip $(SERVICE))" ] && [ -n "$(strip $(PROFILE))" ]; then \
	  printf '%s\n' 'Choose either SERVICE or PROFILE, not both.' >&2; exit 1; \
	fi

check-profile-alias:
	@if [ -n "$(strip $(SERVICE))$(strip $(PROFILE))" ]; then \
	  printf '%s\n' 'Use make up to select a service or profile.' >&2; exit 1; \
	fi

up: check-selection
	$(COMPOSE) $(SELECT_PROFILE) up -d $(BUILD_OPTION) $(SELECT_SERVICE)

$(PROFILES): check-profile-alias
	$(COMPOSE) --profile '$@' up -d $(BUILD_OPTION)

stop: check-selection
	$(COMPOSE) $(SELECT_PROFILE) stop $(SELECT_SERVICE)

down:
	@if [ -n "$(strip $(SERVICE))$(strip $(PROFILE))" ]; then \
	  printf '%s\n' 'Use make stop to select a service or profile.' >&2; exit 1; \
	fi
	$(COMPOSE) --profile '*' down

build: check-selection
	$(COMPOSE) $(SELECT_PROFILE) build $(SELECT_SERVICE)

logs: check-selection
	$(COMPOSE) $(SELECT_PROFILE) logs -f $(SELECT_SERVICE)

ps:
	$(COMPOSE) --profile '*' ps -a