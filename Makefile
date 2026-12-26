.PHONY: lint typecheck test ci release

lint:
	ruff check .

typecheck:
	mypy ai_service_fastapi scripts

ci:
	python scripts/ci_checks.py

test:
	pytest tests/unit tests/security -q

release: lint typecheck ci test
	@echo "Release gate passed. Follow docs/deploy.md for production deployment."
