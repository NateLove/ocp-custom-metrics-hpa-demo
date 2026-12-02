#!/usr/bin/env bash
# Live view of the autoscaler while a load test runs.
#   ./loadtest/watch-hpa.sh            (refresh every 5s)
set -uo pipefail
NS="${NS:-hpa-demo}"
INTERVAL="${INTERVAL:-5}"

while true; do
  clear
  date
  echo
  echo "== HPA ======================================================================"
  oc -n "$NS" get hpa -o wide 2>/dev/null
  echo
  echo "== HPA current metric value =================================================="
  oc -n "$NS" get hpa -o jsonpath='{range .items[*]}{.metadata.name}{": "}{range .status.currentMetrics[*]}{.type}{" "}{.pods.metric.name}{.external.metric.name}{.resource.name}{" = "}{.pods.current.averageValue}{.external.current.value}{.external.current.averageValue}{.resource.current.averageUtilization}{"\n"}{end}{end}' 2>/dev/null
  echo
  echo "== Pods ====================================================================="
  oc -n "$NS" get pods -l 'app in (latency-api,concurrency-api,cpu-api)' -o wide 2>/dev/null
  echo
  echo "== Recent scaling events ===================================================="
  oc -n "$NS" get events --field-selector reason=SuccessfulRescale --sort-by=.lastTimestamp 2>/dev/null | tail -5
  sleep "$INTERVAL"
done
