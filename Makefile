PYTHON := uv run --frozen python
MODELS ?= maia3-5m
.PHONY: install fetch-artifacts verify-checksums export-schemas test test-regression test-metamorphic test-integration bench

install:
	uv sync --frozen
	uv pip check
	$(PYTHON) scripts/verify_install.py

fetch-artifacts:
	$(PYTHON) scripts/artifacts.py fetch --models $(MODELS)

verify-checksums:
	$(PYTHON) scripts/artifacts.py verify

export-schemas:
	$(PYTHON) scripts/export_schemas.py

test:
	$(PYTHON) -m pytest tests/

test-regression test-metamorphic test-integration:
	$(PYTHON) -m pytest tests/$(patsubst test-%,%,$@)/

bench:
	$(PYTHON) -m chess_coach.eval_bench

.PHONY: engine-image
engine-image:
	docker build -f Dockerfile.engine --target runtime-cpu .
