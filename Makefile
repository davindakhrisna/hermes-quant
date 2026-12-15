.PHONY: test lint verify-config

test:
	bash scripts/test/unit.sh

lint:
	cd src/brain && ruff check .
	cd src/core && go vet ./...
	find scripts -name '*.sh' -exec shellcheck {} +

verify-config:
	docker compose --env-file .env.example config -q
