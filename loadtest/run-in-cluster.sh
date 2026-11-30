#!/usr/bin/env bash
# Run the k6 ramp as a Job inside the cluster and stream its output.
#   ./loadtest/run-in-cluster.sh
#   PEAK_RPS=900 HOLD_DURATION=8m ./loadtest/run-in-cluster.sh
set -euo pipefail
cd "$(dirname "$0")"

NS=hpa-demo-loadtest
BASE_URL="${BASE_URL:-http://latency-api.hpa-demo.svc.cluster.local:8080}"
PEAK_RPS="${PEAK_RPS:-600}"
STEP_DURATION="${STEP_DURATION:-3m}"
HOLD_DURATION="${HOLD_DURATION:-5m}"
COOLDOWN="${COOLDOWN:-5m}"

# Jobs are immutable - remove any previous run first
oc -n "$NS" delete job k6-hpa-ramp --ignore-not-found --wait=true 2>/dev/null || true

# Render the kustomization and override the env values that follow each name
oc kustomize . | awk \
  -v url="$BASE_URL" -v peak="$PEAK_RPS" -v step="$STEP_DURATION" -v hold="$HOLD_DURATION" -v cool="$COOLDOWN" '
  function setnext(v) { print; getline; sub(/value: .*/, "value: \"" v "\""); print }
  /- name: BASE_URL$/      { setnext(url);  next }
  /- name: PEAK_RPS$/      { setnext(peak); next }
  /- name: STEP_DURATION$/ { setnext(step); next }
  /- name: HOLD_DURATION$/ { setnext(hold); next }
  /- name: COOLDOWN$/      { setnext(cool); next }
  { print }' | oc apply -f -

echo "Waiting for k6 pod..."
oc -n "$NS" wait --for=condition=Ready pod -l job-name=k6-hpa-ramp --timeout=180s || true
echo "Streaming k6 output. Ctrl-C stops streaming only; to abort the test:"
echo "  oc -n $NS delete job k6-hpa-ramp"
oc -n "$NS" logs -f job/k6-hpa-ramp
