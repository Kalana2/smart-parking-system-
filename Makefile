PYTHON ?= .venv/bin/python
NODE_SERVICES = verification-service history-service aggregator-service api-gateway

.PHONY: up down logs seed test-py test-node docs

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

seed:
	./infra/scripts/seed-db.sh

# One pytest run per service: they share module names (config, publisher).
test-py:
	@set -e; for d in services/*/tests; do \
		ls $$d/test_*.py >/dev/null 2>&1 || continue; $(PYTHON) -m pytest -q $$d; done

test-node:
	@set -e; for s in $(NODE_SERVICES); do \
		[ -s services/$$s/package.json ] || continue; npm --prefix services/$$s test; done

# The technical guide: built twice (for the contents page) in docs/build/ (git-ignored), then the PDF is copied to docs/.
docs:
	@mkdir -p docs/build; for i in 1 2; do pdflatex -interaction=nonstopmode -halt-on-error -output-directory docs/build docs/Smart_Parking_Technical_Guide.tex >/dev/null || { tail -20 docs/build/Smart_Parking_Technical_Guide.log; exit 1; }; done; cp docs/build/Smart_Parking_Technical_Guide.pdf docs/; echo docs/Smart_Parking_Technical_Guide.pdf
