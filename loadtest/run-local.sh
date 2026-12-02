#!/usr/bin/env bash
# Run the k6 ramp from your workstation through the OpenShift Route.
# Uses a local k6 binary if present, otherwise the grafana/k6 container via podman/docker.
#   ./loadtest/run-local.sh                    # full ramp
#   ./loadtest/run-local.sh smoke              # 30s sanity check
#   PEAK_RPS=300 ./loadtest/run-local.sh
#
# Note: a single laptop may struggle to generate >500 req/s over TLS with fresh
# connections; use run-in-cluster.sh for bigger peaks.
set -euo pipefail
cd "$(dirname "$0")"

SCRIPT="hpa-ramp.js"
[[ "${1:-}" == "smoke" ]] && SCRIPT="smoke.js"

# Targets: TARGETS (comma-separated URLs), else BASE_URL, else the Routes of APPS
# (default: latency-api only; APPS="latency-api concurrency-api cpu-api" for all three).
if [[ -z "${TARGETS:-}" ]]; then
  if [[ -n "${BASE_URL:-}" ]]; then
    TARGETS="$BASE_URL"
  else
    for a in ${APPS:-latency-api}; do
      HOST=$(oc -n hpa-demo get route "$a" -o jsonpath='{.spec.host}' 2>/dev/null) || continue
      [[ -n "$HOST" ]] && TARGETS="${TARGETS:+$TARGETS,}https://$HOST"
    done
  fi
fi
[[ -z "${TARGETS:-}" ]] && { echo "No targets found" >&2; exit 1; }
echo "Targets: $TARGETS  script: $SCRIPT  peak: ${PEAK_RPS:-600} req/s per target"

K6_ENV=(-e "TARGETS=$TARGETS")
for v in PEAK_RPS STEP_DURATION HOLD_DURATION COOLDOWN MAX_VUS NEW_CONNECTION_PER_ITERATION; do
  [[ -n "${!v:-}" ]] && K6_ENV+=(-e "$v=${!v}")
done

if command -v k6 >/dev/null 2>&1; then
  exec k6 run "${K6_ENV[@]}" "k6/$SCRIPT"
fi

ENGINE=$(command -v podman || command -v docker || true)
if [[ -z "$ENGINE" ]]; then
  echo "Install k6 (https://grafana.com/docs/k6/latest/set-up/install-k6/) or podman/docker" >&2
  exit 1
fi
exec "$ENGINE" run --rm -i -v "$PWD/k6:/scripts:Z" docker.io/grafana/k6:latest run "${K6_ENV[@]}" "/scripts/$SCRIPT"
