#!/usr/bin/env bash
# Interactive walkthrough of the running demo. Each step prints what to say,
# shows the command, waits for Enter, then runs it.
#
# Part 1 (steps 1-6): the Spring Boot side - how the metrics are set up in code and
#   config, and what the running app publishes.
# Part 2 (steps 7-14): the OpenShift side - how the platform collects that metric
#   and autoscales on it.
#
#   ./scripts/demo.sh            # start at step 1
#   ./scripts/demo.sh 7          # jump to Part 2
#   ./scripts/demo.sh 11         # jump to the load test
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
LAST_STEP=14

# ------------------------------------------------------------------ output
B=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[1;31m'; CYAN=$'\033[36m'; GRN=$'\033[32m'; YEL=$'\033[33m'; R=$'\033[0m'
banner() { printf '\n%s━━━ Step %s/%s · %s ━━━%s\n' "$RED" "$1" "$LAST_STEP" "$2" "$R"; }
say()    { printf '%s' "$CYAN"; printf '%s\n' "$*" | fold -s -w 96; printf '%s' "$R"; }
note()   { printf '%s%s%s\n' "$DIM" "$*" "$R"; }
warn()   { printf '%s! %s%s\n' "$YEL" "$*" "$R"; }
pause()  { [[ "$DEMO_AUTO" == 1 ]] && { sleep 1; return; }; read -rsp "${DIM}  [Enter]${R}" _; echo; }
# Show a command, wait, run it.
run()    { printf '\n%s$ %s%s\n' "$B$GRN" "$*" "$R"; pause; eval "$@"; }
part()   { printf '\n%s██ %s%s\n' "$RED" "$*" "$R"; }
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
  # Comparison apps deployed alongside latency-api (same image, different scaling signals)
  APPS_PRESENT=()
  for a in latency-api concurrency-api cpu-api; do
    oc -n "$NS" get deploy "$a" >/dev/null 2>&1 && APPS_PRESENT+=("$a")
  done
}

hpa_for() { # the HPA that scales app $1 (KEDA-generated or plain)
  if oc -n "$NS" get hpa "keda-hpa-$1" >/dev/null 2>&1; then echo "keda-hpa-$1"
  elif oc -n "$NS" get hpa "$1" >/dev/null 2>&1; then echo "$1"; fi
}

# One line per app: replicas, and the HPA's current metric against its target
compare_block() {
  local a h ready desired cur tgt kind
  printf '%s%s%s\n' "$B" "$(date +%H:%M:%S)" "$R"
  for a in "${APPS_PRESENT[@]}"; do
    h=$(hpa_for "$a")
    ready=$(oc -n "$NS" get deploy "$a" -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
    if [[ -n "$h" ]]; then
      desired=$(oc -n "$NS" get hpa "$h" -o jsonpath='{.status.desiredReplicas}' 2>/dev/null)
      cur=$(oc -n "$NS" get hpa "$h" -o jsonpath='{.status.currentMetrics[0].external.current.value}{.status.currentMetrics[0].external.current.averageValue}{.status.currentMetrics[0].resource.current.averageUtilization}' 2>/dev/null)
      tgt=$(oc -n "$NS" get hpa "$h" -o jsonpath='{.spec.metrics[0].external.target.value}{.spec.metrics[0].external.target.averageValue}{.spec.metrics[0].resource.target.averageUtilization}' 2>/dev/null)
      case "$a" in
        latency-api)     kind="avg latency ms " ;;
        concurrency-api) kind="in progress/pod" ;;
        cpu-api)         kind="CPU % of request" ;;
        *)               kind="metric         " ;;
      esac
      [[ "$a" == concurrency-api && -n "$cur" ]] && cur=$(python3 -c 'import sys; v=sys.argv[1]; n=float(v[:-1])/1000 if v.endswith("m") else float(v); print("%.1f" % n)' "$cur" 2>/dev/null || echo "$cur")
      [[ "$a" == latency-api ]] && cur=$(qty "$cur")
      printf '  %-16s pods ready=%-2s desired=%-2s │ %s %7s  (target %s)\n' "$a" "${ready:-0}" "${desired:--}" "$kind" "${cur:--}" "${tgt:--}"
    else
      printf '  %-16s pods ready=%-2s  (no HPA)\n' "$a" "${ready:-0}"
    fi
  done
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
    if (( ${#APPS_PRESENT[@]} > 1 )); then compare_block; else status_line; fi
    [[ -n "$until_fn" ]] && $until_fn && break
    for _ in $(seq "$WATCH_INTERVAL"); do (( stop )) && break; sleep 1; done
  done
  trap - INT
}

# Print COUNT lines of FILE, starting at the first line matching PATTERN, with line numbers
code_at() {
  local f="$1" pat="$2" count="$3" n
  n=$(grep -n -m1 -E "$pat" "$f" | cut -d: -f1)
  [[ -z "$n" ]] && { warn "pattern not found in $f: $pat"; return; }
  printf '%s%s:%s%s\n' "$DIM" "$f" "$n" "$R"
  awk -v n="$n" -v c="$count" 'NR >= n && NR < n + c { printf "%4d  %s\n", NR, $0 }' "$f"
}
FILTER=app/src/main/java/com/redhat/demo/latency/metrics/ResponseTimeMetricsFilter.java

traffic() { # traffic <count> : light requests through the Route
  for _ in $(seq "$1"); do curl -sk -o /dev/null "https://$ROUTE/api/products/$(( RANDOM % 25 + 1 ))"; done
}

k6_done() {
  local s; s=$(oc -n "$K6_NS" get job k6-hpa-ramp -o jsonpath='{.status.succeeded}{.status.failed}' 2>/dev/null)
  [[ -n "$s" ]]
}
scaled_in() { # every app back at 1 ready pod
  local a
  for a in "${APPS_PRESENT[@]:-latency-api}"; do
    [[ "$(oc -n "$NS" get deploy "$a" -o jsonpath='{.status.readyReplicas}' 2>/dev/null)" == 1 ]] || return 1
  done
}

# ------------------------------------------------------------------ steps
# ================================ Part 1: Spring Boot =======================

step1() {
  part "Part 1 · Spring Boot: creating and publishing the metric"
  banner 1 "The app"
  say "A plain Spring Boot REST API: an in-memory product catalogue. Each pod's response time grows with the request rate it receives, so we can show autoscaling without a real backend."
  run "curl -sk https://$ROUTE/api/products/1 | python3 -m json.tool"
  run "curl -sk https://$ROUTE/api/admin/simulation | python3 -m json.tool"
  say "That's the latency model on this pod: 20 ms plus 1 ms for every request per second it's handling. Swagger UI lists the rest of the API:"
  note "  https://$ROUTE/swagger-ui.html"
  say "Before we deploy anything, let's see how this app produces its metrics."
}

step2() {
  banner 2 "Two dependencies"
  say "Spring Boot uses Micrometer, a vendor-neutral metrics API: code records to a MeterRegistry, and a registry implementation decides how the data is exported. Two dependencies set that up."
  run "grep -n -B1 -A1 -E '<artifactId>(spring-boot-starter-actuator|micrometer-registry-prometheus)</artifactId>' app/pom.xml"
  say "The actuator starter brings Micrometer and the management endpoints. Because the Prometheus registry is on the classpath, Spring Boot auto-configures a PrometheusMeterRegistry and an /actuator/prometheus endpoint. It also registers built-in meters for the JVM, the process, Tomcat, and every MVC request as http.server.requests. None of that needs code."
}

step3() {
  banner 3 "Configuration"
  say "The only metrics configuration lives under management in application.yaml."
  run "code_at app/src/main/resources/application.yaml '^management:' 20"
  say "Three things matter here. Exposure: actuator endpoints aren't served over HTTP unless listed, so prometheus is added. A common tag: every series gets application=latency-api. And SLO buckets for the built-in http.server.requests timer, so we can compare it with our own. Health probes are switched on for the Kubernetes liveness and readiness checks."
}

step4() {
  banner 4 "Recording the Timer"
  say "The custom metric is recorded in one servlet filter, ResponseTimeMetricsFilter. It only runs for the REST API: /api, excluding the admin endpoints, so scrapes, probes and Swagger never move the number we scale on."
  run "code_at $FILTER 'protected boolean shouldNotFilter' 5"
  say "It wraps the rest of the request. The clock starts before the chain and stops in a finally block, so requests that throw are timed too. An in-flight gauge goes up and down around it."
  run "code_at $FILTER 'protected void doFilterInternal' 16"
  say "After the chain returns, Spring MVC has matched a controller, so the route template is on the request. That becomes the uri tag: /api/products/{id}, never /api/products/17, which keeps the number of series bounded."
  run "code_at $FILTER 'private void record\\(' 15"
  say "Timer.builder(...).register(registry) is cheap to call on every request: Micrometer keys meters by name and tags, so the first call creates the timer and later calls reuse it. record() just updates a count, a running total, the max and the bucket counters."
  run "code_at $FILTER 'SLO_BUCKETS = \\{' 7"
  say "These service-level objectives are the histogram bucket boundaries, packed around the 200 ms target so percentiles are accurate where it matters."
}

step5() {
  banner 5 "Gauges"
  say "Not everything is a timer. Gauges report a current value, and Micrometer reads them at scrape time from a live object or function. Nothing is stored."
  run "grep -rn -E 'registry\\.gauge\\(|Gauge\\.builder\\(' app/src/main/java | sed 's|app/src/main/java/com/redhat/demo/latency/||'"
  say "In-flight requests come from an AtomicInteger the filter updates. The simulation gauges, such as the pod's own request rate, call a function on the simulator."
}

step6() {
  banner 6 "What Spring Boot publishes"
  say "Now the running app. Send some traffic, then look at the meters Micrometer holds. Each request through the Route reaches one pod, so these are that pod's numbers."
  run "traffic 30"
  run "curl -sk https://$ROUTE/actuator/metrics | python3 -c 'import json,sys; n=json.load(sys.stdin)[\"names\"]; print(len(n), \"meters, including:\"); [print(\"  \"+x) for x in n if x.startswith(\"app.\") or x in (\"http.server.requests\",\"jvm.memory.used\")]'"
  run "curl -sk 'https://$ROUTE/actuator/metrics/app.api.response.time?tag=uri:/api/products/%7Bid%7D' | python3 -c 'import json,sys; d=json.load(sys.stdin); [print(\"  %-10s %s\" % (m[\"statistic\"], m[\"value\"])) for m in d[\"measurements\"]]; [print(\"  tag %-8s %s\" % (t[\"tag\"], t[\"values\"])) for t in d[\"availableTags\"]]'"
  say "That's the Timer's state: a count, a total time in seconds and a max. Prometheus sees the same thing as text. Micrometer turns dots into underscores and adds the unit."
  run "curl -sk https://$ROUTE/actuator/prometheus | grep -E '^app_api_response_time_seconds_(count|sum)' | head -4"
  run "curl -sk https://$ROUTE/actuator/prometheus | grep '^app_api_response_time_seconds_bucket' | grep -F 'products/{id}' | grep -F 'status=\"200\"' | head -6"
  say "Buckets are cumulative: each counts the requests at or under its bound, and +Inf equals the count. Count and sum only ever grow, which is what lets PromQL compute rates and averages."
  run "curl -sk https://$ROUTE/actuator/prometheus | grep -E '^(app_api_inflight_requests|app_simulation_request_rate)'"
  run "curl -sk https://$ROUTE/actuator/prometheus | grep '^http_server_requests_seconds_count' | grep -F 'products/{id}' | grep -F 'status=\"200\"'"
  say "Those are the gauges, and Spring Boot's built-in http.server.requests timer for the same route. The custom timer gives us control over the name, tags, buckets and which paths count. That's the Spring Boot half: a filter, a Timer, and an endpoint Spring Boot provides."
}

# ================================ Part 2: OpenShift =========================

step7() {
  part "Part 2 · OpenShift: collecting the metric and scaling on it"
  banner 7 "What's deployed"
  say "Everything for the app lives in one namespace. There's no Prometheus and no autoscaler code here: a Deployment, a ServiceMonitor that asks OpenShift to scrape the endpoint we just saw, and a ScaledObject that tells the autoscaler what to watch."
  run "oc -n $NS get deploy,svc,route,servicemonitor"
  if (( ${#APPS_PRESENT[@]} > 1 )); then
    say "Three apps from the same image, each with its own autoscaler: latency-api scales on response time, concurrency-api on requests in progress, and cpu-api on CPU with a standard HPA. They'll all get the same load."
  fi
  run "oc -n $NS get servicemonitor latency-api -o jsonpath='{range .spec.endpoints[*]}port={.port} path={.path} interval={.interval}{\"\\n\"}{end}'"
  oc -n "$NS" get scaledobject >/dev/null 2>&1 && run "oc -n $NS get scaledobject"
  [[ -n "$HPA" ]] && run "oc -n $NS get hpa $HPA" || warn "No HPA found in $NS - apply deploy/02a or 02b first."
  [[ -n "$CONSOLE" ]] && note "  Console: $CONSOLE"
}

step8() {
  banner 8 "Collected by OpenShift monitoring"
  say "User-workload Prometheus scrapes every pod's /actuator/prometheus every 15 seconds and adds pod, namespace and service labels. Thanos Querier gives one query API over platform and user metrics. This is the exact query the autoscaler runs: rate of sum over rate of count, across all pods, in milliseconds."
  printf '%s%s%s\n' "$DIM" "  $AVG_Q" "$R"
  run "traffic 30; echo \"avg latency: \$(thanos \"\$AVG_Q\") ms   rate: \$(thanos \"\$RPS_Q\") req/s\""
  note "  Same query in the console: Observe → Metrics (paste the query above)."
}

step9() {
  banner 9 "The autoscaler"
  if [[ "$HPA" == keda-hpa-latency-api ]]; then
    say "We use the Custom Metrics Autoscaler, Red Hat's build of KEDA. The ScaledObject holds that query and a 200 ms threshold; KEDA generates and owns a normal HPA from it."
    run "oc -n $NS get scaledobject latency-api -o jsonpath='{range .status.conditions[*]}{.type}={.status}{\"\\n\"}{end}'"
    run "oc -n $NS get scaledobject latency-api -o jsonpath='{.spec.triggers[0].metadata.threshold}{\" ms threshold, metricType \"}{.spec.triggers[0].metricType}{\"\\n\"}'"
  else
    say "Here a plain autoscaling/v2 HPA reads a per-pod custom metric served by prometheus-adapter."
  fi
  [[ -n "$HPA" ]] && run "oc -n $NS describe hpa $HPA | sed -n '/^Metrics:/,/^Events:/p'"
  say "The HPA's rule: desired = ceil(current × metric ÷ target), with a 10% dead band. Scale-up is immediate; scale-down waits two minutes."
  if (( ${#APPS_PRESENT[@]} > 1 )); then
    say "The other two apps, for comparison. concurrency-api: a second ScaledObject whose query is sum(rate(..._sum[1m])) - total time spent per second, which by Little's law is the average number of requests in progress - with metricType AverageValue, so the HPA divides that total by the number of pods and aims for 10 each. cpu-api: a plain autoscaling/v2 HPA on CPU, 70% of the pods' CPU request, with no KEDA and no custom metric."
    run "oc -n $NS get scaledobject,hpa"
    oc -n "$NS" get scaledobject concurrency-api >/dev/null 2>&1 && \
      run "oc -n $NS get scaledobject concurrency-api -o jsonpath='{.spec.triggers[0].metricType}{\" threshold \"}{.spec.triggers[0].metadata.threshold}{\"\\n\"}{.spec.triggers[0].metadata.query}{\"\\n\"}'"
  fi
}

step10() {
  banner 10 "Optional: make it slow without any load"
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

step11() {
  banner 11 "Load test: scale out"
  say "Now real load. k6 runs as a Job in its own namespace and keeps a fixed request rate however slow the app gets: ramping to $PEAK_RPS req/s in three steps of $STEP_DURATION, holding for $HOLD_DURATION, then dropping back."
  note "  Open the dashboard now: Grafana (Latency API - Custom Metric HPA) or Observe → Dashboards (Perses), project $NS."
  run "PEAK_RPS=$PEAK_RPS ./loadtest/run-in-cluster.sh > $K6_LOG 2>&1 &"
  sleep 5
  if (( ${#APPS_PRESENT[@]} > 1 )); then
    say "All ${#APPS_PRESENT[@]} apps get exactly the same load. Watch each app's own signal against its own target: latency-api's average latency, concurrency-api's requests in progress per pod, cpu-api's CPU. They scale at different moments and settle at different pod counts. The Compare apps row on the dashboard shows the same thing."
  else
    say "Watch three numbers: latency climbs past 200, desired pods jumps, then latency comes back down as the new pods take traffic. Expect about 1-2 minutes of lag."
  fi
  watch_status 3600 k6_done
}

step12() {
  banner 12 "Scale in"
  say "Load has dropped. All the HPAs use the same scale-in policy, which is deliberately slower: the HPA keeps the highest recommendation of the last two minutes, then removes at most half the pods every 30 seconds."
  watch_status 600 scaled_in
}

step13() {
  banner 13 "Dashboards"
  local graf; graf=$(oc -n hpa-demo-grafana get route -o jsonpath='{.items[0].spec.host}' 2>/dev/null)
  [[ -n "$graf" ]] && note "  Grafana: https://$graf  →  Latency API - Custom Metric HPA"
  [[ -n "$graf" ]] && note "           and  HPA Demo - Namespace Overview (every app in the namespace)"
  [[ -n "$graf" ]] && note "           and  one per app: latency-api · Response-time HPA, concurrency-api · Concurrency HPA, cpu-api · CPU HPA"
  oc -n "$NS" get persesdashboard latency-api >/dev/null 2>&1 && note "  Perses:  ${CONSOLE:-<console>}  →  Observe → Dashboards (Perses), project $NS"
  (( ${#APPS_PRESENT[@]} > 1 )) && say "Start with the Compare apps row: ready replicas, latency, requests in progress per pod and CPU for all three apps, each with its target line. Then pick one app in the App selector for the detail below."
  say "Point out: the HPA input line crossing the dashed target, the desired-replicas step up and back down, request rate per pod spreading as pods are added, and container CPU staying modest - the latency here comes from the model, not from CPU throttling."
  say "Finish on the Namespace Overview dashboard: every app's replicas, HPAs - including any stuck at their maximum - traffic and resources, with nothing demo-specific in it."
}

step14() {
  banner 14 "Wrap-up"
  if [[ -s "$K6_LOG" ]]; then
    say "k6's summary: errors should stay near zero even while latency spiked."
    run "grep -E 'http_req_failed|http_req_duration|iterations\\.|dropped_iterations' $K6_LOG | tail -6"
  fi
  say "Recap. Spring Boot side: two dependencies, a few lines of config, one filter recording a Micrometer Timer, published on /actuator/prometheus. OpenShift side: a ServiceMonitor, user-workload monitoring and Thanos, and the Custom Metrics Autoscaler driving a standard HPA. No custom code in the autoscaling path."
  (( ${#APPS_PRESENT[@]} > 1 )) && say "The comparison: latency scales on what users feel but only works when slowness is in the pods; concurrency scales in proportion to load and is the best general signal for request/response APIs; CPU needs no custom metrics but only tracks load when requests are CPU-bound and requests are sized right."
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
printf '%sCustom-metric HPA demo%s  namespace=%s  HPA=%s  route=%s  apps=%s\n' "$B" "$R" "$NS" "${HPA:-none}" "$ROUTE" "${APPS_PRESENT[*]:-latency-api}"

for (( i = START; i <= LAST_STEP; i++ )); do
  "step$i"
  (( i < LAST_STEP )) && { printf '\n'; note "  Next: step $((i + 1)). [Enter]"; pause; }
done
printf '\n%sDone.%s\n' "$B" "$R"
