#!/usr/bin/env bash
# Offline unit, lint, and compose validation suite across all planes.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

(cd src/core && go vet ./... && go test ./...)
(cd src/brain && python -m unittest discover -s tests -t . && ruff check .)
python -m unittest discover -s src/bridge -p "test_*.py"
(cd src/engine && python -m unittest discover -s . -p "test_*.py")
python -m unittest discover -s src/tools-plugin -p "test_*.py"
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s src/dashboard/dashboard -p "test_*.py"
find scripts -name '*.sh' -exec shellcheck {} +
bash scripts/verify/check-theme.sh
bash scripts/test/theme-check.sh
docker compose --env-file .env.example config -q
bash scripts/test/compose-ram.sh
bash scripts/test/ops-scripts.sh
