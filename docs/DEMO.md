# Demo run-of-show

A live walkthrough of the deployed demo, about 40 minutes, in two parts of roughly equal weight:

- **Part 1 · Spring Boot (steps 1–6, ~12 min):** how the app creates and publishes the metric:
  the two dependencies, the `management` config, the filter that records the Micrometer Timer,
  the gauges, and what the running app serves on `/actuator/metrics` and `/actuator/prometheus`.
- **Part 2 · OpenShift (steps 7–14, ~28 min):** how the platform collects that metric and scales
  on it: the ServiceMonitor, Thanos, the Custom Metrics Autoscaler and HPA, then a live load test.

There are two ways to run it:

- **With the script:** `scripts/demo.sh` drives the terminal side. Each step prints what to say,
  shows the command (or the real source lines from the repo), and waits for Enter before running it.
- **By hand:** [Running it by hand](#running-it-by-hand) has the same 14 steps as plain commands
  to copy and paste, plus where to show each thing in the console or your IDE instead.

Either way, this page covers what to have open, what to point at, and what to do when something
misbehaves.

```bash
./scripts/demo.sh             # whole demo
./scripts/demo.sh 7           # start at Part 2
./scripts/demo.sh 11          # jump to the load test
DEMO_AUTO=1 ./scripts/demo.sh # no pauses, for a rehearsal
```

Run it from a clone of the repo: Part 1 prints code and config straight from `app/`.

The demo script's load test is shorter than the README's (2-minute steps, 3-minute hold,
4-minute cool-down; about 15 minutes in total). Change it with `PEAK_RPS`, `STEP_DURATION`,
`HOLD_DURATION` and `COOLDOWN`.

## Before the audience arrives

| Check | How |
|---|---|
| Logged in with `cluster-monitoring-view` or cluster-admin | `oc whoami`; the script reads Thanos with your token |
| App running at 1 replica, latest build | `oc -n hpa-demo get deploy latency-api` (the HPA settles back to 1 after a previous run) |
| Autoscaler ready | `oc -n hpa-demo get scaledobject latency-api` shows `READY=True`, or the HPA has a current value |
| No leftover load test | `oc -n hpa-demo-loadtest get job` is empty |
| Metric pipeline healthy | `./scripts/verify-metrics.sh` |
| Warm-up | `./loadtest/run-local.sh smoke`, so the JVM is warm and the dashboards have data |
| Tools on your laptop | `oc`, `curl`, `python3`, and a clone of this repo at the deployed version |

Have these open in browser tabs:

1. **Dashboard:** Grafana's *Latency API - Custom Metric HPA*, or **Observe → Dashboards (Perses)**
   in project `hpa-demo`. Set the time range to the last 30 minutes and refresh to 10 s.
2. **HPA page:** console, **Workloads → HorizontalPodAutoscalers → keda-hpa-latency-api**.
3. **ScaledObject:** **Operators → Installed Operators → Custom Metrics Autoscaler → ScaledObject**
   in `hpa-demo`.
4. **Swagger UI:** `https://<route>/swagger-ui.html`.
5. **Your IDE** with `ResponseTimeMetricsFilter.java` and `application.yaml` open, if you'd rather
   show Part 1's code there than in the terminal.
6. **The slides**, if you're presenting them first. Slides 4–8 cover the same ground as Part 1.

Use a large terminal font; the watch lines are about 110 characters wide.

## Run-of-show

| Time | Script step | Show | Key message |
|---|---|---|---|
| | **Part 1 · Spring Boot** | | |
| 0:00 | 1 · The app | Terminal, then Swagger tab | A plain Spring Boot API whose latency grows with the load on each pod. |
| 0:02 | 2 · Two dependencies | Terminal (`pom.xml`) | Actuator brings Micrometer; the Prometheus registry on the classpath makes Boot create the registry and `/actuator/prometheus`. No code to publish. |
| 0:04 | 3 · Configuration | Terminal (`application.yaml`) | Expose the endpoint, add a common `application` tag, SLO buckets for the built-in timer. |
| 0:06 | 4 · Recording the Timer | Terminal (filter source) | One filter: scope to `/api`, time in a `finally`, tag the route template, `Timer.builder(...).register().record()`. |
| 0:09 | 5 · Gauges | Terminal | Gauges are read live at scrape time from an `AtomicInteger` or a function. |
| 0:10 | 6 · What Spring Boot publishes | Terminal | The same Timer three ways: `/actuator/metrics` JSON, Prometheus text, next to Boot's built-in `http.server.requests`. |
| | **Part 2 · OpenShift** | | |
| 0:12 | 7 · What's deployed | Terminal | The namespace holds a Deployment, a ServiceMonitor pointing at `/actuator/prometheus`, and a ScaledObject. The platform does the rest. |
| 0:14 | 8 · Collected by OpenShift monitoring | Terminal, then **Observe → Metrics** | The exact query the autoscaler runs, answered by Thanos. |
| 0:16 | 9 · The autoscaler | ScaledObject tab, then HPA tab | KEDA turns the query into a standard HPA. `metricType: Value` because latency is an average. |
| 0:18 | 10 · Optional: slow pod without load | Terminal + dashboard | Change one pod's latency at runtime and the HPA adds a pod. Skip it if short on time. |
| 0:19 | 11 · Load test: scale out | **Dashboard**, terminal watch beside it | Latency crosses 200 ms, desired replicas jump, new pods absorb the load, latency comes back. |
| 0:32 | 12 · Scale in | Dashboard | Scale-in is deliberately slower: a 2-minute window, then at most half the pods every 30 s. |
| 0:36 | 13 · Dashboards | Dashboard | Walk the panels while scale-in finishes. |
| 0:38 | 14 · Wrap-up | Terminal | Recap both halves; k6 errors stayed near zero; no custom code in the autoscaling path. |

## Running it by hand

The same 14 steps without `demo.sh`. Run the commands from the repo root. Each step names the
console or IDE view to use if you'd rather not stay in the terminal.

### Setup (once per terminal)

```bash
NS=hpa-demo
ROUTE=$(oc -n $NS get route latency-api -o jsonpath='{.spec.host}')
THANOS=$(oc -n openshift-monitoring get route thanos-querier -o jsonpath='{.spec.host}')
TOKEN=$(oc whoami -t)
AVG_Q='1000 * sum(rate(app_api_response_time_seconds_sum{namespace="hpa-demo",service="latency-api"}[1m])) / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo",service="latency-api"}[1m])), 0.001)'

# Query Thanos and print one number
q() { curl -sk -H "Authorization: Bearer $TOKEN" --data-urlencode "query=$1" "https://$THANOS/api/v1/query" \
      | python3 -c 'import json,sys; r=json.load(sys.stdin)["data"]["result"]; print(r[0]["value"][1] if r else "no data")'; }

# Send N light requests through the Route
traffic() { for _ in $(seq "$1"); do curl -sk -o /dev/null "https://$ROUTE/api/products/$(( RANDOM % 25 + 1 ))"; done; }
```

### Part 1 · Spring Boot

**1 · The app**

```bash
curl -sk https://$ROUTE/api/products/1 | python3 -m json.tool
curl -sk https://$ROUTE/api/admin/simulation | python3 -m json.tool
```

Or in the browser: `https://<route>/swagger-ui.html`. Use **Try it out** on `GET /api/products/{id}`
and `GET /api/admin/simulation`.

**2 · Two dependencies**

```bash
grep -n -B1 -A1 -E '<artifactId>(spring-boot-starter-actuator|micrometer-registry-prometheus)</artifactId>' app/pom.xml
```

Or in the IDE: `app/pom.xml`, the `<dependencies>` section.

**3 · Configuration**

```bash
awk '/^management:/{p=1} p&&/^# ---/{exit} p' app/src/main/resources/application.yaml
```

Or in the IDE: `app/src/main/resources/application.yaml`, the `management:` block.

**4 · Recording the Timer**

This one works best in the IDE: open
`app/src/main/java/com/redhat/demo/latency/metrics/ResponseTimeMetricsFilter.java` and walk through
`shouldNotFilter`, `doFilterInternal`, `record` and `SLO_BUCKETS`, top to bottom. In the terminal:

```bash
F=app/src/main/java/com/redhat/demo/latency/metrics/ResponseTimeMetricsFilter.java
grep -n -A4  'protected boolean shouldNotFilter' $F
grep -n -A14 'protected void doFilterInternal'  $F
grep -n -A14 'private void record('             $F
grep -n -A6  'SLO_BUCKETS = {'                  $F
```

**5 · Gauges**

```bash
grep -rn -E 'registry\.gauge\(|Gauge\.builder\(' app/src/main/java
```

Or in the IDE: the constructors of `ResponseTimeMetricsFilter` and `simulation/CapacitySimulator`.

**6 · What Spring Boot publishes**

```bash
traffic 30

# The meters Micrometer holds (names), and the Timer's state as JSON
curl -sk https://$ROUTE/actuator/metrics | python3 -m json.tool | grep -E '"app\.|http.server.requests'
curl -sk "https://$ROUTE/actuator/metrics/app.api.response.time?tag=uri:/api/products/%7Bid%7D" | python3 -m json.tool

# The same Timer as Prometheus text (labels are sorted, so filter on each separately)
curl -sk https://$ROUTE/actuator/prometheus | grep -E '^app_api_response_time_seconds_(count|sum)' | head -4
curl -sk https://$ROUTE/actuator/prometheus | grep '^app_api_response_time_seconds_bucket' | grep -F 'products/{id}' | grep -F 'status="200"'
curl -sk https://$ROUTE/actuator/prometheus | grep -E '^(app_api_inflight_requests|app_simulation_request_rate)'

# Spring Boot's built-in timer for the same route
curl -sk https://$ROUTE/actuator/prometheus | grep '^http_server_requests_seconds_count' | grep -F 'products/{id}' | grep -F 'status="200"'
```

Or in the browser: open `https://<route>/actuator/prometheus` and use Find for
`app_api_response_time_seconds`. The raw page is long, but seeing it unfiltered makes the point
that this is all Prometheus needs.

### Part 2 · OpenShift

**7 · What's deployed**

```bash
oc -n $NS get deploy,svc,route,servicemonitor
oc -n $NS get servicemonitor latency-api -o yaml | sed -n '/^spec:/,$p'
oc -n $NS get scaledobject,hpa
```

Or in the console: **Observe → Targets**, filtered to `hpa-demo`. The `latency-api` target is
**Up**, scraped every 15 s from `/actuator/prometheus`, one target per pod.

**8 · Collected by OpenShift monitoring**

In the console: **Observe → Metrics**, paste the value of `$AVG_Q` (`echo "$AVG_Q"`), and click
**Run queries**. Then try `app_api_response_time_seconds_count{namespace="hpa-demo"}` to show the
raw series with their `pod` labels. In the terminal:

```bash
traffic 30; echo "avg latency: $(q "$AVG_Q") ms"
```

**9 · The autoscaler**

In the console:
- **Operators → Installed Operators → Custom Metrics Autoscaler → ScaledObject → latency-api**:
  the YAML tab for the query, threshold and `metricType`; the Details tab for its conditions.
- **Workloads → HorizontalPodAutoscalers → keda-hpa-latency-api**: the current value against the
  target of 200, and min, max and current replicas.

In the terminal:

```bash
oc -n $NS describe scaledobject latency-api | sed -n '/Triggers:/,/Events:/p'
oc -n $NS describe hpa keda-hpa-latency-api | sed -n '/^Metrics:/,/^Events:/p'
```

**10 · Optional: slow pod without load** (only with exactly 1 pod running)

```bash
oc -n $NS port-forward deploy/latency-api 18080:8080 &
curl -s -X PUT -H 'Content-Type: application/json' -d '{"baseLatencyMs":300}' localhost:18080/api/admin/simulation
( for _ in $(seq 400); do curl -sk -o /dev/null https://$ROUTE/api/products/1; sleep 0.3; done ) &
oc -n $NS get hpa -w            # expect 2 replicas within ~1-2 minutes; Ctrl-C when it scales
```

Reset afterwards:

```bash
curl -s -X PUT -H 'Content-Type: application/json' -d '{"baseLatencyMs":20}' localhost:18080/api/admin/simulation
kill %2 %1                      # stop the traffic loop and the port-forward
```

**11 · Load test: scale out**

Use two terminals, with the dashboard open beside them.

```bash
# Terminal A: start the load test and stream k6's progress (about 15 minutes)
PEAK_RPS=600 STEP_DURATION=2m HOLD_DURATION=3m COOLDOWN=4m ./loadtest/run-in-cluster.sh

# Terminal B: watch the autoscaler
oc -n hpa-demo get hpa -w
# or the fuller view, refreshing every 5 s
./loadtest/watch-hpa.sh
```

To check the latency number while it runs, in a third terminal (after the setup block): `q "$AVG_Q"`.

**12 · Scale in**

Keep the HPA watch running after k6's last stage. To list the scaling decisions afterwards:

```bash
oc -n $NS get events --field-selector reason=SuccessfulRescale --sort-by=.lastTimestamp
```

**13 · Dashboards**

- **Grafana:** `oc -n hpa-demo-grafana get route -o jsonpath='{.items[0].spec.host}'`, then the
  *Latency API - Custom Metric HPA* dashboard.
- **Perses:** console, **Observe → Dashboards (Perses)**, project `hpa-demo`.

**14 · Wrap-up**

k6 prints its summary in terminal A when the run ends: look at `http_req_failed` and
`http_req_duration`. Then clean up:

```bash
oc -n hpa-demo-loadtest delete job k6-hpa-ramp
```

## What to point at

**Step 2, the dependencies.** The point is what's *not* there: no exporter, no sidecar, no
metrics code to publish anything. Micrometer is the API the code writes to; the registry on the
classpath decides the format. Swap in a different registry and the same code exports elsewhere.

**Step 4, the filter.** Three lines carry the design:
- the `finally` block, so a request that throws is still timed;
- `HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE`, which turns `/api/products/17` into the
  `/api/products/{id}` route template and keeps the number of series bounded;
- `.register(registry)`, which looks the timer up by name and tags rather than creating one per request.

**Step 6, what Spring Boot publishes.** The same Timer appears as `app.api.response.time` in
`/actuator/metrics` (COUNT, TOTAL_TIME, MAX) and as `app_api_response_time_seconds_*` in
Prometheus text: dots become underscores and the base unit is appended. Also note that each
request through the Route hits one pod, so these numbers are a single pod's. Summing across pods
happens later, in PromQL. In the Prometheus text, labels come out in alphabetical order; point
to `uri="/api/products/{id}"` (the template, not an ID) and the `le` buckets, which are cumulative:
the `+Inf` bucket always equals `_count`.

**Step 9, the ScaledObject and HPA.** On the HPA page, the metric shows as `s0-prometheus` with a
target *value* of 200. KEDA owns this HPA; you change behaviour on the ScaledObject.

**Step 11, the scale-out.** This is the part people remember. In the terminal watch:

```
HH:MM:SS  pods ready=1  desired=1  │ HPA sees    65.0 ms (target 200) │ Thanos avg    64.8 ms │    50.0 req/s
HH:MM:SS  pods ready=1  desired=2  │ HPA sees   290.3 ms (target 200) │ Thanos avg   285.1 ms │   240.2 req/s
HH:MM:SS  pods ready=2  desired=2  │ HPA sees   165.7 ms (target 200) │ Thanos avg   170.9 ms │   298.4 req/s
```

- **The lag.** "HPA sees" lags "Thanos avg" by up to 15 s, and both lag the real load by about a
  minute. Say why: 15 s scrape interval, a 1-minute `rate()` window, 15 s HPA sync, and 20–40 s for
  a JVM to become ready.
- **The ratio.** With the default model, 600 req/s settles at about **4 pods** and roughly 170 ms.
  The ratio 170/200 = 0.85 is outside the 10% dead band, but `ceil(4 × 0.85) = 4`, so it holds.
- **The dashboard.** Watch the HPA input line cross the dashed 200 ms target, *Request rate per pod*
  fan out as pods arrive, and *Container CPU* stay modest. The latency comes from the simulation
  model, not from CPU throttling.

**Step 12, the scale-in.** Nothing happens for two minutes after the load drops; that's the
stabilization window doing its job. Then replicas halve every 30 seconds at most.

## If something goes wrong

| Symptom | Likely cause | What to do on stage |
|---|---|---|
| "Thanos avg" shows `-` | No `/api` traffic since the pods started | Run step 6 or `./loadtest/run-local.sh smoke`; wait one scrape |
| "Thanos avg" shows `?` | Token can't read Thanos, or no `thanos-querier` route | Use a cluster-admin login; the HPA numbers still work |
| "HPA sees" shows `-` | KEDA hasn't produced a value yet | Check `oc -n hpa-demo describe scaledobject latency-api`; usually resolves within 30 s of traffic |
| Desired replicas rise but pods stay Pending | Not enough cluster capacity | Point it out: the HPA did its job, the scheduler can't place pods. Lower `PEAK_RPS` next time |
| Replicas don't drop after the test | Still inside the 2-minute window, or the k6 cool-down is still sending traffic | Keep talking through the dashboards; it resolves on its own |
| k6 reports `dropped_iterations` | Not enough virtual users at the peak | Harmless for the demo; raise `MAX_VUS` for the next run |
| Load doesn't spread to new pods | Long-lived connections | The app closes each connection after 50 requests; confirm the latest build is deployed |

To abort the load test: `oc -n hpa-demo-loadtest delete job k6-hpa-ramp`.

## Reset between runs

```bash
oc -n hpa-demo-loadtest delete job k6-hpa-ramp --ignore-not-found
oc -n hpa-demo rollout restart deploy/latency-api   # resets simulation settings and counters
oc -n hpa-demo get hpa -w                           # wait for 1 replica
```

Step 10 resets the slow pod itself. If you interrupted it, the rollout restart above clears it.
