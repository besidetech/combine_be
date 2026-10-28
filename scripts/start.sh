#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
python3 scripts/bootstrap.py
case "${1:-dev}" in
 dev) combine_compose=(-f compose.yaml -f compose.dev.yaml) ;;
 prod) combine_compose=(-f compose.yaml) ;;
 *) echo 'Uso: bash scripts/start.sh [dev|prod]' >&2; exit 2 ;;
esac
docker compose "${combine_compose[@]}" build
docker compose "${combine_compose[@]}" run --rm --no-deps migrate
docker compose "${combine_compose[@]}" up -d --no-build api worker frontend
