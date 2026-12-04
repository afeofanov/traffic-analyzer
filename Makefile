.PHONY: help openspec-validate test lint build state

help:
	@echo "make openspec-validate  — openspec validate --all --strict"
	@echo "make test               — go test ./..."
	@echo "make lint               — go vet + golangci-lint"
	@echo "make build              — go build ./..."
	@echo "make state              — validate process/state.json"

openspec-validate:
	openspec validate --all --strict
	openspec schema validate spec-driven-arch

test:
	@if [ -f go.mod ]; then go test ./...; else echo "go.mod not found"; fi

lint:
	@if [ -f go.mod ]; then go vet ./... && golangci-lint run; else echo "go.mod not found"; fi

build:
	@if [ -f go.mod ]; then go build ./...; else echo "go.mod not found"; fi

state:
	python3 process/scripts/validate_state.py process/state.json
