#!/usr/bin/env bash
# Run the k6 ramp as a Job inside the cluster and stream its output.
# By default it loads all three apps (latency-api, concurrency-api, cpu-api) with
# the same profile, so their autoscaling can be compared side by side.
#   ./loadtest/run-in-cluster.sh
#   PEAK_RPS=900 HOLD_DURATION=8m ./loadtest/run-in-cluster.sh
#   APPS="latency-api" ./loadtest/run-in-cluster.sh          # just one app
#   APPS="latency-api cpu-api" ./loadtest/run-in-cluster.sh
set -euo pipefail
cd "$(dirname "$0")"

NS=hpa-demo-loadtest
APPS="${APPS:-latency-api concurrency-api cpu-api}"
if [[ -z "${TARGETS:-}" ]]; then
  if [[ -n "${BASE_URL:-}" ]]; then
    TARGETS="$BASE_URL"
  else
    TARGETS=""
    for a in $APPS; do
      if oc -n hpa-demo get svc "$a" >/dev/null 2>&1; then
        TARGETS="${TARGETS:+$TARGETS,}http://$a.hpa-demo.svc.cluster.local:8080"
      else
        echo "skipping $a: no Service in hpa-demo" >&2
      fi
    done
  fi
fi
[[ -z "$TARGETS" ]] && { echo "No targets: deploy the apps first (deploy/01-app)" >&2; exit 1; }
echo "Targets: $TARGETS"
PEAK_RPS="${PEAK_RPS:-600}"
STEP_DURATION="${STEP_DURATION:-3m}"
HOLD_DURATION="${HOLD_DURATION:-5m}"
COOLDOWN="${COOLDOWN:-5m}"

# Jobs are immutable - remove any previous run first
oc -n "$NS" delete job k6-hpa-ramp --ignore-not-found --wait=true 2>/dev/null || true

# Render the kustomization and override the env values that follow each name
oc kustomize . | awk \
  -v url="$TARGETS" -v peak="$PEAK_RPS" -v step="$STEP_DURATION" -v hold="$HOLD_DURATION" -v cool="$COOLDOWN" '
  function setnext(v) { print; getline; sub(/value: .*/, "value: \"" v "\""); print }
  /- name: TARGETS$/       { setnext(url);  next }
  /- name: PEAK_RPS$/      { setnext(peak); next }
  /- name: STEP_DURATION$/ { setnext(step); next }
  /- name: HOLD_DURATION$/ { setnext(hold); next }
  /- name: COOLDOWN$/      { setnext(cool); next }
  { print }' | oc apply -f -

# Wait for the k6 container to start (or the pod to finish) before streaming.
# `oc wait` can't be used straight away: with a label selector it fails at once
# if the Job hasn't created its pod yet, and `oc logs` fails while the
# container is still being created (e.g. pulling the k6 image).
echo "Waiting for k6 pod..."
phase=""
for _ in $(seq 1 120); do
  phase=$(oc -n "$NS" get pods -l job-name=k6-hpa-ramp \
    -o jsonpath='{.items[0].status.phase}' 2>/dev/null || true)
  case "$phase" in Running|Succeeded|Failed) break ;; esac
  sleep 3
done
case "$phase" in
  Running|Succeeded|Failed) ;;
  *)
    echo "k6 pod didn't start within 6 minutes (phase: ${phase:-none}). Check:" >&2
    echo "  oc -n $NS describe pod -l job-name=k6-hpa-ramp" >&2
    exit 1 ;;
esac

echo "Streaming k6 output. Ctrl-C stops streaming only; to abort the test:"
echo "  oc -n $NS delete job k6-hpa-ramp"
oc -n "$NS" logs -f job/k6-hpa-ramp
