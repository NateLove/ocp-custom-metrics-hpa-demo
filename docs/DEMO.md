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
| Apps running at 1 replica, latest build | `oc -n hpa-demo get deploy` (the HPAs settle back to 1 after a previous run). For the comparison, `concurrency-api` and `cpu-api` are deployed too (README Step 2c) |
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
| 0:12 | 7 · What's deployed | Terminal | The namespace holds a Deployment, a ServiceMonitor pointing at `/actuator/prometheus`, and a ScaledObject. The platform does the rest. With the comparison apps: three Deployments from one image. |
| 0:14 | 8 · Collected by OpenShift monitoring | Terminal, then **Observe → Metrics** | The exact query the autoscaler runs, answered by Thanos. |
| 0:16 | 9 · The autoscaler | ScaledObject tab, then HPA tab | KEDA turns the query into a standard HPA. `metricType: Value` because latency is an average. Then the other two: concurrency (`AverageValue`, a total split across pods) and plain CPU. |
| 0:18 | 10 · Optional: slow pod without load | Terminal + dashboard | Change one pod's latency at runtime and the HPA adds a pod. Skip it if short on time. |
| 0:19 | 11 · Load test: scale out | **Dashboard** (Compare apps row), terminal watch beside it | Same load on every app; each scales on its own signal, at a different moment, to a different pod count. |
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

> **Say:** This is deliberately a plain Spring Boot REST API, an in-memory product catalogue,
> nothing OpenShift-specific in the code. To demo autoscaling without a real database, each pod
> simulates load: its response time is 20 ms plus 1 ms for every request per second it's
> handling. More traffic per pod means slower responses; more pods means faster ones again.
>
> **Expect:** a product as JSON, and simulation settings showing `baseLatencyMs: 20`,
> `latencyPerRpsMs: 1.0` and a `currentRequestRate` near zero.
>
> **If asked "why simulate?":** a real bottleneck (CPU, a database) behaves less predictably on
> stage. The model keeps the demo repeatable, and it's tunable at runtime (step 10).

```bash
curl -sk https://$ROUTE/api/products/1 | python3 -m json.tool
curl -sk https://$ROUTE/api/admin/simulation | python3 -m json.tool
```

Or in the browser: `https://<route>/swagger-ui.html`. Use **Try it out** on `GET /api/products/{id}`
and `GET /api/admin/simulation`.

**2 · Two dependencies**

> **Say:** Spring Boot's metrics come from Micrometer, a vendor-neutral metrics API, a bit like
> SLF4J for metrics. Code records to a `MeterRegistry`; a registry implementation decides the
> export format. Two dependencies are all it takes:
> - `spring-boot-starter-actuator` brings Micrometer, creates the `MeterRegistry` bean, registers
>   built-in meters (JVM memory and GC, CPU, Tomcat, and a timer around every MVC request), and
>   adds the `/actuator` endpoints, including the health probes Kubernetes uses.
> - `micrometer-registry-prometheus` makes that registry Prometheus-backed and adds
>   `/actuator/prometheus`, the page OpenShift scrapes.
>
> The point is what's missing: no exporter, no sidecar, no code to publish anything.
>
> **If asked "what if we use Datadog / OTLP instead?":** swap the registry dependency. The code
> that records metrics doesn't change.
>
> **If asked "what if you remove the actuator?":** the app won't start, because the filter needs a
> `MeterRegistry` and nothing provides one. The probe URLs would 404 too.

```bash
grep -n -B1 -A1 -E '<artifactId>(spring-boot-starter-actuator|micrometer-registry-prometheus)</artifactId>' app/pom.xml
```

Or in the IDE: `app/pom.xml`, the `<dependencies>` section.

**3 · Configuration**

> **Say:** Everything metrics-related sits under `management`:
> - **Exposure.** Only `health` is served over HTTP by default. We list `prometheus` (for
>   OpenShift) and `metrics` (for humans) explicitly. Opt-in exposure is a deliberate security
>   default.
> - **Probes.** `/actuator/health/liveness` and `/readiness` for the Deployment's probes.
> - **A common tag.** Every series gets `application="latency-api"`, which is handy when several
>   apps share a Prometheus.
> - **SLO buckets for the built-in timer**, so we can compare Spring's own request timer with ours.
>
> **If asked about security:** in this demo actuator shares the app's port, so it's reachable
> through the Route. In production, set `management.server.port` to a separate port that only
> the ServiceMonitor uses.

```bash
awk '/^management:/{p=1} p&&/^# ---/{exit} p' app/src/main/resources/application.yaml
```

Or in the IDE: `app/src/main/resources/application.yaml`, the `management:` block.

**4 · Recording the Timer**

> **Say:** The custom metric is one servlet filter. Walk through it top to bottom:
> - **`shouldNotFilter`:** only `/api/**` is timed, and `/api/admin` is excluded. Health probes,
>   scrapes and Swagger never move the number we autoscale on.
> - **`doFilterInternal`:** the clock starts before the rest of the request and stops in a
>   `finally` block, so a request that throws is still timed. That's the latency a client sees,
>   minus the network.
> - **`record`:** by now Spring MVC has matched a controller, so the request carries the route
>   template. Tagging with `/api/products/{id}` rather than `/api/products/17` gives one series per
>   route, not one per ID. Unbounded label values are the classic way to overload Prometheus.
> - **`Timer.builder(...).register(registry)`** runs on every request but is cheap: Micrometer
>   looks the meter up by name and tags, so the first call creates the timer and later calls reuse
>   it. `record()` just updates a few counters.
> - **`SLO_BUCKETS`:** explicit histogram boundaries packed around the 200 ms target, accurate
>   percentiles where they matter, with far fewer series than an automatic histogram.
>
> **If asked "why not just use `http.server.requests`?":** you could. The custom timer gives
> control over the name, which paths count, the tags and the buckets. Step 6 shows both side by side.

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

> **Say:** A Timer accumulates; a gauge reports a value right now. Micrometer stores nothing for
> a gauge: it keeps a reference to an object or function and reads it at scrape time. In-flight
> requests come from an `AtomicInteger` the filter updates; the simulation gauges call functions
> on the simulator. That's why a gauge can't tell you what happened between scrapes.

```bash
grep -rn -E 'registry\.gauge\(|Gauge\.builder\(' app/src/main/java
```

Or in the IDE: the constructors of `ResponseTimeMetricsFilter` and `simulation/CapacitySimulator`.

**6 · What Spring Boot publishes**

> **Say:** Now the running app. The same Timer appears in two formats:
> - **`/actuator/metrics`** is JSON for humans: COUNT, TOTAL_TIME (seconds) and MAX, plus the tag
>   values seen so far.
> - **`/actuator/prometheus`** is the text format Prometheus scrapes. Micrometer turns
>   `app.api.response.time` into `app_api_response_time_seconds_*`: underscores, plus the base unit.
>
> In the Prometheus text, point to three things: `_count` and `_sum` only ever grow; the `le`
> buckets are cumulative, so `+Inf` equals `_count`; and the `uri` label is the template.
> Average latency later becomes `rate(sum) / rate(count)`.
>
> **Also say:** each request through the Route hits one pod, so these are one pod's totals. Nothing
> in the app adds up across pods; that happens in PromQL, which is the second half of the demo.
>
> **Expect:** `http_server_requests_seconds_count` for the same route tracks
> `app_api_response_time_seconds_count` closely.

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

> **Say:** Here's the handoff from Spring Boot to the platform. The app namespace holds a
> Deployment, a Service, a Route, a ServiceMonitor and a ScaledObject, and nothing else: no
> Prometheus, no autoscaler code. The ServiceMonitor is the whole contract with monitoring: scrape
> port `http`, path `/actuator/prometheus`, every 15 seconds.
>
> **With the comparison apps, also say:** the same image runs three times. latency-api scales on
> response time, concurrency-api on requests in progress, cpu-api on CPU with a standard HPA. All
> three will get exactly the same load, so any difference comes from the scaling signal.
>
> **Expect:** in **Observe → Targets**, one target per pod, all **Up**. Prometheus scrapes each
> pod directly, not through the Service, so every pod is counted.
>
> **If asked "who runs Prometheus?":** OpenShift's user-workload monitoring, managed by the
> Cluster Monitoring Operator. The platform team switches it on once; app teams only ship
> ServiceMonitors.

```bash
oc -n $NS get deploy,svc,route,servicemonitor
oc -n $NS get servicemonitor latency-api -o yaml | sed -n '/^spec:/,$p'
oc -n $NS get scaledobject,hpa
```

Or in the console: **Observe → Targets**, filtered to `hpa-demo`. The `latency-api` target is
**Up**, scraped every 15 s from `/actuator/prometheus`, one target per pod.

**8 · Collected by OpenShift monitoring**

> **Say:** Prometheus adds `pod`, `namespace` and `service` labels to everything it scrapes.
> Thanos Querier gives one query API over both the platform and user-workload Prometheus. This
> query is exactly what the autoscaler runs: rate of sum over rate of count, summed across all pods,
> times 1000 for milliseconds. Summing before dividing weights busy pods more than idle ones,
> which matches what clients experience.
>
> **Expect:** a value near the base latency (roughly 20–70 ms) at light traffic. "No data" means
> no `/api` requests in the last minute or two: run `traffic 30` again.
>
> **If asked about the `clamp_min`:** it avoids dividing by zero when there's no traffic, so the
> result is 0 rather than NaN.

In the console: **Observe → Metrics**, paste the value of `$AVG_Q` (`echo "$AVG_Q"`), and click
**Run queries**. Then try `app_api_response_time_seconds_count{namespace="hpa-demo"}` to show the
raw series with their `pod` labels. In the terminal:

```bash
traffic 30; echo "avg latency: $(q "$AVG_Q") ms"
```

**9 · The autoscaler**

> **Say:** We use the Custom Metrics Autoscaler, Red Hat's supported build of KEDA. The
> ScaledObject holds the PromQL query and a 200 ms threshold. KEDA generates a normal Kubernetes
> HPA from it and serves the value through the external metrics API. Notice `metricType: Value`:
> latency is an average, so the HPA uses it as-is. The default, `AverageValue`, would divide it by
> the number of pods, and latency would appear to fall just by adding pods.
>
> The HPA's rule is `desired = ceil(current × metric ÷ target)`, with a 10% dead band so it
> doesn't flap around 200. Scale-up acts immediately; scale-down waits two minutes.
>
> **If asked "can I edit the HPA?":** no. KEDA owns `keda-hpa-latency-api` and overwrites it;
> change the ScaledObject.
>
> **If asked about security:** KEDA queries Thanos on port 9092, which only returns data for one
> namespace, with a token that's only allowed to read `hpa-demo`.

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

**With the comparison apps:**

> **Say:** concurrency-api has its own ScaledObject. Its query is `sum(rate(..._sum[1m]))`: total
> time spent serving per second. By Little's law that's the average number of requests in
> progress, with no new metric needed. It uses `metricType: AverageValue`, so the HPA divides the
> total by the number of pods and aims for 10 each: `desired = ceil(total ÷ 10)`, proportional to
> load by construction.
>
> cpu-api has no ScaledObject at all: a plain `autoscaling/v2` HPA on CPU, 70% of each pod's CPU
> *request*. It reads CPU from the resource metrics API OpenShift already serves.
>
> **If asked "why does concurrency-api need scaling if its latency is flat?":** that's the point.
> It answers in ~100 ms however busy it is, so a latency HPA would never scale it, yet it needs
> more pods as load grows. Many real services behave like that until they suddenly fall over.

```bash
oc -n $NS get scaledobject,hpa
oc -n $NS get scaledobject concurrency-api -o yaml | sed -n '/triggers:/,$p'
oc -n $NS describe hpa cpu-api | sed -n '/^Metrics:/,/^Events:/p'
```

In the console, all three appear under **Workloads → HorizontalPodAutoscalers**:
`keda-hpa-latency-api`, `keda-hpa-concurrency-api` and `cpu-api`.

**10 · Optional: slow pod without load** (only with exactly 1 pod running)

> **Say:** We can trigger a scale-out without any load test. This sets the one running pod's base
> latency to 300 ms through its admin endpoint. The HPA sees about 320 ms and asks for
> `ceil(1 × 320 ÷ 200) = 2` pods. The new pod starts at the default 20 ms, so the average drops as
> traffic spreads, which is the feedback loop in miniature.
>
> **Expect:** two replicas within about 1–2 minutes. Remember to reset, or the slow pod stays slow
> until it's replaced.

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

> **Say:** k6 runs as a Job in its own namespace. It keeps a fixed request rate however slow the
> app gets, like real users who don't wait for each other. A test that waits for each response
> would slow down with the app and hide the latency. It ramps to 600 requests per second in three
> steps, holds, then drops.
>
> Narrate the three numbers as they move: latency climbs past 200 ms, desired replicas jumps, then
> latency comes back down as new pods take traffic. Then explain the lag: a 15 s scrape, a 1-minute
> `rate()` window, a 15 s HPA sync, and 20–40 s for a JVM to become ready, so 1–2 minutes from a
> load step to recovery.
>
> **With the comparison apps:** the test loads every deployed app with the same profile, each as
> its own k6 scenario. Watch the **Compare apps** row:
> - concurrency-api usually scales **first**: 10 requests in progress per pod is reached at about
>   100 req/s, and it ends highest, at about 6 pods at 600 req/s, with its latency flat throughout;
> - latency-api scales only once latency actually crosses 200 ms, settling at about 4 pods;
> - cpu-api tracks CPU, settling at about 5–7 pods, depending on how fast the nodes' CPUs are.
>
> **If asked "which is right?":** all three, for different services. Concurrency is the best
> general signal for request/response APIs; CPU for CPU-bound work; latency as an SLO check or a
> secondary trigger. A ScaledObject can combine triggers and the HPA takes the highest.
>
> **Expect:** at 600 req/s it settles at about **4 pods** and roughly 170 ms. That's inside the
> 10% band: `ceil(4 × 170 ÷ 200) = 4`, so it holds.
>
> **If asked "why does new load reach the new pods?":** the Service balances connections, not
> requests, so the app closes each connection after 50 requests and clients reconnect onto the
> new pods.
>
> **If asked "why does latency fall rather than flap?":** the simulation makes latency roughly
> proportional to per-pod load, which is what the HPA's formula assumes. Real services saturate,
> which is why latency is usually a secondary scaling signal (slide 12).

Use two terminals, with the dashboard open beside them.

```bash
# Terminal A: start the load test and stream k6's progress (about 15 minutes)
PEAK_RPS=600 STEP_DURATION=2m HOLD_DURATION=3m COOLDOWN=4m ./loadtest/run-in-cluster.sh

# All deployed apps are loaded; to limit it: APPS="latency-api cpu-api" ./loadtest/run-in-cluster.sh

# Terminal B: watch the autoscalers (one row per HPA)
oc -n hpa-demo get hpa -w
# or the fuller view, refreshing every 5 s
./loadtest/watch-hpa.sh
```

To check the latency number while it runs, in a third terminal (after the setup block): `q "$AVG_Q"`.

**12 · Scale in**

> **Say:** When load drops, nothing happens for about two minutes. The HPA keeps the highest
> recommendation from the last 120 seconds, so a brief dip doesn't remove pods. Then it removes at
> most half the pods every 30 seconds. Fast up, slow down is deliberate: removing capacity too
> early is worse than holding it a little longer.

Keep the HPA watch running after k6's last stage. To list the scaling decisions afterwards:

```bash
oc -n $NS get events --field-selector reason=SuccessfulRescale --sort-by=.lastTimestamp
```

**13 · Dashboards**

> **Say:** With the comparison apps, start with the **Compare apps** row at the top: ready replicas,
> latency, requests in progress per pod and CPU for all three, each with its own dashed target
> line. Then pick an app in the **App** selector for the detail rows below.
>
> Then walk the panels in this order:
> - the HPA input line crossing the dashed 200 ms target, then returning;
> - desired replicas stepping up and back down;
> - request rate per pod fanning out as pods arrive;
> - container CPU staying modest, which shows the latency comes from the model, not CPU throttling.
>
> If you show Perses, point out that it's inside the OpenShift console with the viewer's own
> permissions, with no separate login.
>
> For questions about one app, open its own dashboard (*latency-api · Response-time HPA*,
> *concurrency-api · Concurrency HPA*, *cpu-api · CPU HPA*). Each leads with that app's scaling
> signal against its target, per pod.
>
> Finish on **HPA Demo - Namespace Overview**: the platform view of the whole namespace. It shows
> every app's replicas, HPAs (including any at their maximum), traffic and resources, with nothing
> demo-specific in it. Any Spring Boot app with a ServiceMonitor would show up the same way.

- **Grafana:** `oc -n hpa-demo-grafana get route -o jsonpath='{.items[0].spec.host}'`, then the
  *Latency API - Custom Metric HPA* dashboard.
- **Perses:** console, **Observe → Dashboards (Perses)**, project `hpa-demo`.

**14 · Wrap-up**

> **Say:** Recap both halves. Spring Boot: two dependencies, a few lines of config, one filter
> recording a Micrometer Timer, published on `/actuator/prometheus`. OpenShift: a ServiceMonitor,
> user-workload monitoring and Thanos, and the Custom Metrics Autoscaler driving a standard HPA.
> There's no custom code anywhere in the autoscaling path.
>
> **Expect:** `http_req_failed` near 0% in k6's summary, even while latency spiked.
>
> **Close with the production caveat:** scale on request rate or concurrency first; latency only
> helps when the slowness is inside the scaled pods (slide 19).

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

**Step 11 with the comparison apps.** The script's watch prints one line per app, each with its
own metric against its own target:

```
HH:MM:SS
  latency-api      pods ready=4  desired=4  │ avg latency ms    171.3  (target 200)
  concurrency-api  pods ready=6  desired=6  │ in progress/pod     9.8  (target 10)
  cpu-api          pods ready=5  desired=6  │ CPU % of request      74  (target 70)
```

Point out that every app sits close to its own target, at a different pod count, under exactly
the same load.

**Step 12, the scale-in.** Nothing happens for two minutes after the load drops; that's the
stabilization window doing its job. Then replicas halve every 30 seconds at most. All three
HPAs share this policy, so they scale in together.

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
| cpu-api never scales | Image built before the CPU work mode | `curl -sk https://$(oc -n hpa-demo get route cpu-api -o jsonpath='{.spec.host}')/api/admin/simulation` should show `cpuWorkMs: 3.0`; if not, rebuild after the demo |
| cpu-api jumps up right after a restart | JVM start-up CPU | Expected; it settles after the 2-minute scale-down window |

To abort the load test: `oc -n hpa-demo-loadtest delete job k6-hpa-ramp`.

## Reset between runs

```bash
oc -n hpa-demo-loadtest delete job k6-hpa-ramp --ignore-not-found
oc -n hpa-demo rollout restart deploy                # all apps: resets simulation settings and counters
oc -n hpa-demo get hpa -w                           # wait for 1 replica each
```

Step 10 resets the slow pod itself. If you interrupted it, the rollout restart above clears it.
