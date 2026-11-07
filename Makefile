.PHONY: help bootstrap test-contracts test-unit test-gateway test-all up down config

help:
	@echo "Available commands:"
	@echo "  make bootstrap       - Create local .env files from .env.example if missing"
	@echo "  make test-contracts  - Run contract & catalog invariant tests"
	@echo "  make test-unit       - Run offline unit tests"
	@echo "  make test-gateway    - Run API Gateway Go unit tests"
	@echo "  make test-all        - Run all offline test suites"
	@echo "  make config          - Validate docker compose configuration"
	@echo "  make up              - Start local Docker Compose services"
	@echo "  make down            - Stop local Docker Compose services"

bootstrap:
	./scripts/bootstrap.sh

test-contracts:
	python3 -m unittest discover -s tests/contracts -v

test-unit:
	python3 -m unittest discover -s tests/unit -v

test-gateway:
	cd services/api-gateway && go test ./... -count=1

test-all: test-contracts test-unit test-gateway

config:
	docker compose config -q

up:
	docker compose up -d

down:
	docker compose down
