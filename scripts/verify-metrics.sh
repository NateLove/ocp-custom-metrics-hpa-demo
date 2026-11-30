#!/usr/bin/env bash
# Walks the metric pipeline end to end and shows where it breaks, if it does:
#   app /actuator/prometheus -> user-workload Prometheus -> Thanos Querier
#   -> (custom|external).metrics.k8s.io -> HPA
set -uo pipefail
NS="${NS:-hpa-demo}"
QUERY='1000 * sum(rate(app_api_response_time_seconds_sum{namespace="'$NS'",service="latency-api"}[1m])) / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace="'$NS'",service="latency-api"}[1m])), 0.001)'

step() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; }

step "1. App exposes the custom metric (first pod)"
POD=$(oc -n "$NS" get pods -l app=latency-api -o jsonpath='{.items[0].metadata.name}')
# Uses the API server's pod proxy, so no curl is needed inside the container
oc get --raw "/api/v1/namespaces/$NS/pods/$POD:8080/proxy/actuator/prometheus" \
  | grep -E '^app_api_response_time_seconds_(count|sum)' | head -6 \
  || echo "!! no samples yet - send some traffic first (./loadtest/run-local.sh smoke)"

step "2. User workload monitoring is scraping the target"
oc -n openshift-user-workload-monitoring get pods -l app.kubernetes.io/name=prometheus --no-headers 2>/dev/null \
  || echo "!! user workload monitoring not running - apply deploy/00-user-workload-monitoring"
oc -n "$NS" get servicemonitor latency-api --no-headers

step "3. Thanos Querier returns the HPA query"
THANOS=$(oc -n openshift-monitoring get route thanos-querier -o jsonpath='{.spec.host}')
curl -sk -H "Authorization: Bearer $(oc whoami -t)" \
  --data-urlencode "query=$QUERY" "https://$THANOS/api/v1/query" \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print(r.get("status"), [x["value"][1] for x in r.get("data",{}).get("result",[])], "(avg ms)")'

step "4a. custom.metrics.k8s.io (prometheus-adapter path)"
if oc get apiservice v1beta1.custom.metrics.k8s.io >/dev/null 2>&1; then
  oc get --raw "/apis/custom.metrics.k8s.io/v1beta1/namespaces/$NS/pods/*/app_api_response_time_avg_ms" \
    | python3 -c 'import json,sys; [print(i["describedObject"]["name"], i["value"]) for i in json.load(sys.stdin)["items"]]'
else
  echo "(not installed)"
fi

step "4b. external.metrics.k8s.io (KEDA / Custom Metrics Autoscaler path)"
if oc -n "$NS" get scaledobject latency-api >/dev/null 2>&1; then
  oc -n "$NS" get scaledobject latency-api
  METRIC=$(oc -n "$NS" get hpa keda-hpa-latency-api -o jsonpath='{.spec.metrics[0].external.metric.name}' 2>/dev/null)
  [[ -n "$METRIC" ]] && oc get --raw \
    "/apis/external.metrics.k8s.io/v1beta1/namespaces/$NS/$METRIC?labelSelector=scaledobject.keda.sh%2Fname%3Dlatency-api"
  echo
else
  echo "(not installed)"
fi

step "5. HPA status"
oc -n "$NS" get hpa
oc -n "$NS" describe hpa | sed -n '/Metrics:/,/Events:/p'
