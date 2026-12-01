#!/usr/bin/env bash
# Interactive walkthrough of the running demo. Each step prints what to say,
# shows the command, waits for Enter, then runs it.
#
#   ./scripts/demo.sh            # start at step 1
#   ./scripts/demo.sh 7          # jump to step 7 (load test)
#   DEMO_AUTO=1 ./scripts/demo.sh   # no pauses (rehearsal / recording)
#
# Environment:
#   NS               app namespace                     (hpa-demo)
#   PEAK_RPS         load-test peak                    (600 -> about 4 pods)
#   STEP_DURATION    each ramp step                    (2m; shorter than the README run)
#   HOLD_DURATION    hold at peak                      (3m)
#   COOLDOWN         low-load tail for scale-in        (4m)
#   WATCH_INTERVAL   seconds between status lines      (15)
#
# Needs: oc (logged in, with cluster-monitoring-view for Thanos), curl, python3.
# See docs/DEMO.md for the presenter's run-of-show.
set -uo pipefail
cd "$(dirname "$0")/.."

NS="${NS:-hpa-demo}"
START="${1:-1}"
PEAK_RPS="${PEAK_RPS:-600}"
export STEP_DURATION="${STEP_DURATION:-2m}" HOLD_DURATION="${HOLD_DURATION:-3m}" COOLDOWN="${COOLDOWN:-4m}"
WATCH_INTERVAL="${WATCH_INTERVAL:-15}"
DEMO_AUTO="${DEMO_AUTO:-0}"
K6_NS=hpa-demo-loadtest
K6_LOG="${TMPDIR:-/tmp}/hpa-demo-k6.log"
LAST_STEP=10

# ------------------------------------------------------------------ output
B=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[1;31m'; CYAN=$'\033[36m'; GRN=$'\033[32m'; YEL=$'\033[33m'; R=$'\033[0m'
banner() { printf '\n%s━━━ Step %s/%s · %s ━━━%s\n' "$RED" "$1" "$LAST_STEP" "$2" "$R"; }
say()    { printf '%s' "$CYAN"; printf '%s\n' "$*" | fold -s -w 96; printf '%s' "$R"; }
note()   { printf '%s%s%s\n' "$DIM" "$*" "$R"; }
warn()   { printf '%s! %s%s\n' "$YEL" "$*" "$R"; }
pause()  { [[ "$DEMO_AUTO" == 1 ]] && { sleep 1; return; }; read -rsp "${DIM}  [Enter]${R}" _; echo; }
# Show a command, wait, run it.
run()    { printf '\n%s$ %s%s\n' "$B$GRN" "$*" "$R"; pause; eval "$@"; }
ask()    { [[ "$DEMO_AUTO" == 1 ]] && return 1; local a; read -rp "${YEL}$* [y/N] ${R}" a; [[ "$a" =~ ^[Yy] ]]; }

# ------------------------------------------------------------------ helpers
ROUTE= ; THANOS= ; TOKEN= ; HPA= ; CONSOLE=
AVG_Q="1000 * sum(rate(app_api_response_time_seconds_sum{namespace=\"$NS\",service=\"latency-api\"}[1m])) / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace=\"$NS\",service=\"latency-api\"}[1m])), 0.001)"
RPS_Q="sum(rate(app_api_response_time_seconds_count{namespace=\"$NS\",service=\"latency-api\"}[1m]))"

discover() {
  ROUTE=$(oc -n "$NS" get route latency-api -o jsonpath='{.spec.host}' 2>/dev/null)
  THANOS=$(oc -n openshift-monitoring get route thanos-querier -o jsonpath='{.spec.host}' 2>/dev/null)
  TOKEN=$(oc whoami -t 2>/dev/null)
  CONSOLE=$(oc whoami --show-console 2>/dev/null)
  if oc -n "$NS" get hpa keda-hpa-latency-api >/dev/null 2>&1; then HPA=keda-hpa-latency-api
  elif oc -n "$NS" get hpa latency-api >/dev/null 2>&1; then HPA=latency-api
  else HPA=""; fi
}

# PromQL instant query against Thanos Querier -> one number, "-" if empty
thanos() {
  [[ -z "$THANOS" || -z "$TOKEN" ]] && { echo "?"; return; }
  curl -sk -H "Authorization: Bearer $TOKEN" --data-urlencode "query=$1" "https://$THANOS/api/v1/query" \
    | python3 -c '
import json, sys
try:
    r = json.load(sys.stdin)["data"]["result"]
    print("%.1f" % float(r[0]["value"][1]) if r else "-")
except Exception:
    print("?")'
}

# Kubernetes quantity ("312400m", "87") -> plain number
qty() { python3 -c 'import sys; v=sys.argv[1]; print("%.1f" % (float(v[:-1])/1000 if v.endswith("m") else float(v)) if v else "-")' "${1:-}" 2>/dev/null || echo "${1:--}"; }

hpa_metric() {
  [[ -z "$HPA" ]] && { echo "-"; return; }
  qty "$(oc -n "$NS" get hpa "$HPA" -o jsonpath='{.status.currentMetrics[0].external.current.value}{.status.currentMetrics[0].pods.current.averageValue}' 2>/dev/null)"
}

status_line() {
  local ready desired
  ready=$(oc -n "$NS" get deploy latency-api -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
  desired=$( [[ -n "$HPA" ]] && oc -n "$NS" get hpa "$HPA" -o jsonpath='{.status.desiredReplicas}' 2>/dev/null )
  printf '%s  pods ready=%-2s desired=%-2s │ HPA sees %7s ms (target 200) │ Thanos avg %7s ms │ %7s req/s\n' \
    "$(date +%H:%M:%S)" "${ready:-0}" "${desired:--}" "$(hpa_metric)" "$(thanos "$AVG_Q")" "$(thanos "$RPS_Q")"
}

# Watch until Ctrl-C, a time limit (seconds), or a condition function returns 0
watch_status() {
  local limit="$1" until_fn="${2:-}" stop=0 start=$SECONDS
  note "  Ctrl-C ends the watch and moves on."
  trap 'stop=1' INT
  while (( stop == 0 && SECONDS - start < limit )); do
    status_line
    [[ -n "$until_fn" ]] && $until_fn && break
    for _ in $(seq "$WATCH_INTERVAL"); do (( stop )) && break; sleep 1; done
  done
  trap - INT
}

traffic() { # traffic <count> : light requests through the Route
  for _ in $(seq "$1"); do curl -sk -o /dev/null "https://$ROUTE/api/products/$(( RANDOM % 25 + 1 ))"; done
}

k6_done() {
  local s; s=$(oc -n "$K6_NS" get job k6-hpa-ramp -o jsonpath='{.status.succeeded}{.status.failed}' 2>/dev/null)
  [[ -n "$s" ]]
}
scaled_in() { [[ "$(oc -n "$NS" get deploy latency-api -o jsonpath='{.status.readyReplicas}' 2>/dev/null)" == 1 ]]; }

# ------------------------------------------------------------------ steps
step1() {
  banner 1 "What's deployed"
  say "Everything for the app lives in one namespace. There is no Prometheus and no autoscaler code here: just a Deployment, a ServiceMonitor that asks OpenShift to scrape it, and a ScaledObject that tells the autoscaler what to watch."
  run "oc -n $NS get deploy,svc,route,servicemonitor"
  oc -n "$NS" get scaledobject >/dev/null 2>&1 && run "oc -n $NS get scaledobject"
  [[ -n "$HPA" ]] && run "oc -n $NS get hpa $HPA" || warn "No HPA found in $NS - apply deploy/02a or 02b first."
  note "  App:     https://$ROUTE"
  note "  Swagger: https://$ROUTE/swagger-ui.html"
  [[ -n "$CONSOLE" ]] && note "  Console: $CONSOLE"
}

step2() {
  banner 2 "The app"
  say "A plain Spring Boot REST API: an in-memory product catalogue. Each pod's response time grows with the request rate it receives, so we can show autoscaling without a real backend."
  run "curl -sk https://$ROUTE/api/products/1 | python3 -m json.tool"
  run "curl -sk https://$ROUTE/api/admin/simulation | python3 -m json.tool"
  say "That's the latency model on this pod: 20 ms plus 1 ms for every request per second it's handling. Swagger UI lists the rest of the API."
}

step3() {
  banner 3 "The metric at the source"
  say "A servlet filter times every /api request with a Micrometer Timer. Spring Boot publishes it on /actuator/prometheus. Let's send a few requests and look at the raw output."
  run "traffic 30"
  run "curl -sk https://$ROUTE/actuator/prometheus | grep -E '^app_api_response_time_seconds_(count|sum)' | head -6"
  say "Counters only grow: a count of requests and the total seconds spent, per route and status. The route is a template - /api/products/{id} - so the number of series stays bounded."
  run "curl -sk https://$ROUTE/actuator/prometheus | grep -E '^app_api_response_time_seconds_bucket.*products/\\{id\\}.*status=\"200\"' | head -8"
  say "Histogram buckets give percentiles. Average latency is just rate(sum) divided by rate(count)."
}

step4() {
  banner 4 "Collected by OpenShift monitoring"
  say "User-workload Prometheus scrapes each pod every 15 seconds. Thanos Querier gives one query API over platform and user metrics. This is the exact query the autoscaler runs:"
  printf '%s%s%s\n' "$DIM" "  $AVG_Q" "$R"
  run "traffic 30; echo \"avg latency: \$(thanos \"\$AVG_Q\") ms   rate: \$(thanos \"\$RPS_Q\") req/s\""
  note "  Same query in the console: Observe → Metrics (paste the query above)."
}

step5() {
  banner 5 "The autoscaler"
  if [[ "$HPA" == keda-hpa-latency-api ]]; then
    say "We use the Custom Metrics Autoscaler, Red Hat's build of KEDA. The ScaledObject holds the query and a 200 ms threshold; KEDA generates and owns a normal HPA from it."
    run "oc -n $NS get scaledobject latency-api -o jsonpath='{range .status.conditions[*]}{.type}={.status}{\"\\n\"}{end}'"
    run "oc -n $NS get scaledobject latency-api -o jsonpath='{.spec.triggers[0].metadata.threshold}{\" ms threshold, metricType \"}{.spec.triggers[0].metricType}{\"\\n\"}'"
  else
    say "Here a plain autoscaling/v2 HPA reads a per-pod custom metric served by prometheus-adapter."
  fi
  [[ -n "$HPA" ]] && run "oc -n $NS describe hpa $HPA | sed -n '/^Metrics:/,/^Events:/p'"
  say "The HPA's rule: desired = ceil(current × metric ÷ target), with a 10% dead band. Scale-up is immediate; scale-down waits two minutes."
}

step6() {
  banner 6 "Optional: make it slow without any load"
  say "We can push one pod over the target without a load test, by changing its simulated latency at runtime."
  local ready; ready=$(oc -n "$NS" get deploy latency-api -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
  if [[ "$ready" != 1 ]]; then warn "Needs exactly 1 ready pod (have ${ready:-0}); skipping."; return; fi
  ask "Run this step?" || { note "  Skipped."; return; }
  local pod; pod=$(oc -n "$NS" get pods -l app=latency-api -o jsonpath='{.items[0].metadata.name}')
  oc -n "$NS" port-forward "pod/$pod" 18080:8080 >/dev/null 2>&1 & local pf=$!
  sleep 2
  run "curl -s -X PUT -H 'Content-Type: application/json' -d '{\"baseLatencyMs\":300}' localhost:18080/api/admin/simulation | python3 -m json.tool"
  say "About 320 ms on one pod: the HPA should ask for ceil(1 × 320 ÷ 200) = 2 pods. Light traffic keeps the average flowing."
  ( for _ in $(seq 400); do curl -sk -o /dev/null "https://$ROUTE/api/products/1"; sleep 0.3; done ) & local tr=$!
  watch_status 240
  say "The new pod has the default 20 ms, so the average falls back as traffic spreads. Resetting the slow pod:"
  kill "$tr" 2>/dev/null
  run "curl -s -X PUT -H 'Content-Type: application/json' -d '{\"baseLatencyMs\":20}' localhost:18080/api/admin/simulation | python3 -m json.tool"
  kill "$pf" 2>/dev/null
  note "  The HPA scales back to 1 after its 2-minute scale-down window."
}

step7() {
  banner 7 "Load test: scale out"
  say "Now real load. k6 runs as a Job in its own namespace and keeps a fixed request rate however slow the app gets: ramping to $PEAK_RPS req/s in three steps of $STEP_DURATION, holding for $HOLD_DURATION, then dropping back."
  note "  Open the dashboard now: Grafana (Latency API - Custom Metric HPA) or Observe → Dashboards (Perses), project $NS."
  run "PEAK_RPS=$PEAK_RPS ./loadtest/run-in-cluster.sh > $K6_LOG 2>&1 &"
  sleep 5
  say "Watch three numbers: latency climbs past 200, desired pods jumps, then latency comes back down as the new pods take traffic. Expect about 1-2 minutes of lag."
  watch_status 3600 k6_done
}

step8() {
  banner 8 "Scale in"
  say "Load has dropped. Scale-in is deliberately slower: the HPA keeps the highest recommendation of the last two minutes, then removes at most half the pods every 30 seconds."
  watch_status 600 scaled_in
}

step9() {
  banner 9 "Dashboards"
  local graf; graf=$(oc -n hpa-demo-grafana get route -o jsonpath='{.items[0].spec.host}' 2>/dev/null)
  [[ -n "$graf" ]] && note "  Grafana: https://$graf  →  Latency API - Custom Metric HPA"
  oc -n "$NS" get persesdashboard latency-api >/dev/null 2>&1 && note "  Perses:  ${CONSOLE:-<console>}  →  Observe → Dashboards (Perses), project $NS"
  say "Point out: the HPA input line crossing the dashed target, the desired-replicas step up and back down, request rate per pod spreading as pods are added, and container CPU staying modest - the latency here comes from the model, not from CPU throttling."
}

step10() {
  banner 10 "Wrap-up"
  if [[ -s "$K6_LOG" ]]; then
    say "k6's summary: errors should stay near zero even while latency spiked."
    run "grep -E 'http_req_failed|http_req_duration|iterations\\.|dropped_iterations' $K6_LOG | tail -6"
  fi
  say "Recap: one filter and a Micrometer Timer, scraped by OpenShift monitoring, queried by the Custom Metrics Autoscaler, scaling a standard HPA. No custom code in the autoscaling path."
  if oc -n "$K6_NS" get job k6-hpa-ramp >/dev/null 2>&1 && ask "Delete the k6 job?"; then
    run "oc -n $K6_NS delete job k6-hpa-ramp"
  fi
}

# ------------------------------------------------------------------ main
command -v oc >/dev/null || { echo "oc not found"; exit 1; }
oc whoami >/dev/null 2>&1 || { echo "Not logged in: oc login first"; exit 1; }
discover
[[ -z "$ROUTE" ]] && { echo "No route latency-api in $NS - deploy the app first (README Step 1)"; exit 1; }
[[ -z "$THANOS" ]] && warn "No thanos-querier route; Thanos numbers will show '?'."
printf '%sCustom-metric HPA demo%s  namespace=%s  HPA=%s  route=%s\n' "$B" "$R" "$NS" "${HPA:-none}" "$ROUTE"

for (( i = START; i <= LAST_STEP; i++ )); do
  "step$i"
  (( i < LAST_STEP )) && { printf '\n'; note "  Next: step $((i + 1)). [Enter]"; pause; }
done
printf '\n%sDone.%s\n' "$B" "$R"
