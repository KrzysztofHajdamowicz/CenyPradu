#!/usr/bin/env bash
# Wyzwala workflow „Scrape TGE Prices” przez workflow_dispatch.
#
# Zastępuje zawodny cron GitHub Actions (opóźnienia rzędu kilku–kilkunastu
# godzin). Uruchamiany przez timer systemd kilka razy dziennie: jeśli plik
# z cenami na jutro już jest w repo, kończy się bez wyzwalania workflow.
#
# Token (fine-grained PAT, uprawnienie Actions: read & write, tylko to repo):
#   - z systemd: LoadCredential=gh-token:... → $CREDENTIALS_DIRECTORY/gh-token
#   - ręcznie:   zmienna środowiskowa GH_TOKEN
#
# Zmienne opcjonalne:
#   CENYPRADU_REPO      owner/repo     (domyślnie krzysztofhajdamowicz/cenypradu)
#   CENYPRADU_WORKFLOW  plik workflow  (domyślnie scrape-prices.yml)
#   CENYPRADU_REF       gałąź          (domyślnie main)
#   DELIVERY_DATE       YYYY-MM-DD     (domyślnie jutro wg Europe/Warsaw)
#   DRY_RUN=1           tylko sprawdź, nie wyzwalaj

set -euo pipefail

REPO="${CENYPRADU_REPO:-krzysztofhajdamowicz/cenypradu}"
WORKFLOW="${CENYPRADU_WORKFLOW:-scrape-prices.yml}"
REF="${CENYPRADU_REF:-main}"
API="https://api.github.com"

log() { printf '%s\n' "$*" >&2; }

delivery_date="${DELIVERY_DATE:-$(TZ=Europe/Warsaw date -d tomorrow +%F)}"
if ! [[ "${delivery_date}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
  log "ERROR: nieprawidłowa data dostawy: '${delivery_date}' (oczekiwano YYYY-MM-DD)"
  exit 2
fi

token="${GH_TOKEN:-}"
if [ -z "${token}" ] && [ -n "${CREDENTIALS_DIRECTORY:-}" ] && [ -r "${CREDENTIALS_DIRECTORY}/gh-token" ]; then
  token="$(tr -d '[:space:]' <"${CREDENTIALS_DIRECTORY}/gh-token")"
fi
if [ -z "${token}" ]; then
  log "ERROR: brak tokenu (ustaw GH_TOKEN albo LoadCredential=gh-token:...)"
  exit 2
fi

auth=(-H "Authorization: Bearer ${token}"
  -H "Accept: application/vnd.github+json"
  -H "X-GitHub-Api-Version: 2022-11-28"
  -H "User-Agent: cenypradu-trigger")

# 1. Czy ceny na tę dobę są już w repo? (404 = brak, 200 = jest)
price_path="data/prices/${delivery_date:0:4}/${delivery_date:5:2}/${delivery_date}.json"
status="$(curl -sS -o /dev/null -w '%{http_code}' --retry 3 --retry-all-errors --max-time 30 \
  "${auth[@]}" "${API}/repos/${REPO}/contents/${price_path}?ref=${REF}")"

case "${status}" in
  200)
    log "Ceny na ${delivery_date} już są w repo (${price_path}) — nic do zrobienia."
    exit 0
    ;;
  404) ;;
  *)
    # Nie blokujemy wyzwolenia — najwyżej scraper sam stwierdzi, że plik istnieje.
    log "WARN: nie udało się sprawdzić ${price_path} (HTTP ${status}), wyzwalam mimo to."
    ;;
esac

if [ "${DRY_RUN:-0}" = "1" ]; then
  log "DRY_RUN: wyzwoliłbym ${WORKFLOW}@${REF} dla ${delivery_date}."
  exit 0
fi

# 2. workflow_dispatch (204 = przyjęte)
body="$(printf '{"ref":"%s","inputs":{"delivery_date":"%s"}}' "${REF}" "${delivery_date}")"
response="$(mktemp)"
trap 'rm -f "${response}"' EXIT

status="$(curl -sS -o "${response}" -w '%{http_code}' --retry 3 --retry-all-errors --max-time 30 \
  -X POST "${auth[@]}" -H "Content-Type: application/json" \
  -d "${body}" "${API}/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches")"

if [ "${status}" = "204" ]; then
  log "Wyzwolono ${WORKFLOW}@${REF} dla ${delivery_date}."
  exit 0
fi

log "ERROR: workflow_dispatch zwrócił HTTP ${status}:"
cat "${response}" >&2
log ""
exit 1
