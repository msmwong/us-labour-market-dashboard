#!/usr/bin/env bash
# Local runner for weekly US Labour Market Monitor refresh.
# Usage:
#   ./scripts/run_weekly_update.sh [--push]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
LOG_DIR="${REPO_DIR}/logs"
mkdir -p "${LOG_DIR}"
LOG_FILE="${LOG_DIR}/weekly_update.log"

PUSH=false
for arg in "$@"; do
  case "$arg" in
    --push) PUSH=true ;;
    -h|--help)
      echo "Usage: $0 [--push]"
      echo "  --push   Commit and push updated data/HTML to git remote origin main"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

ts() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }

{
  echo "=== [$(ts)] Starting US Labour Market Monitor refresh ==="
  cd "${REPO_DIR}"
  python3 update_dashboard.py

  if [[ "${PUSH}" == "true" ]]; then
    git add data/labour_data.json index.html us_labour_market_dashboard.html
    if git diff --cached --quiet; then
      echo "[$(ts)] No changes to commit."
    else
      git commit -m "chore(data): weekly FRED labour market refresh ($(date -u +%Y-%m-%d))"
      git push origin main
      echo "[$(ts)] Pushed updates to origin/main."
    fi
  fi
  echo "=== [$(ts)] Completed successfully ==="
} 2>&1 | tee -a "${LOG_FILE}"
