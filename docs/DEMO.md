# Demo run-of-show

A live walkthrough of the deployed demo, about 40 minutes, in two parts of roughly equal weight:

- **Part 1 · Spring Boot (steps 1–6, ~12 min):** how the app creates and publishes the metric:
  the two dependencies, the `management` config, the filter that records the Micrometer Timer,
  the gauges, and what the running app serves on `/actuator/metrics` and `/actuator/prometheus`.
- **Part 2 · OpenShift (steps 7–14, ~28 min):** how the platform collects that metric and scales
  on it: the ServiceMonitor, Thanos, the Custom Metrics Autoscaler and HPA, then a live load test.

`scripts/demo.sh` drives the terminal side: each step prints what to say, shows the command (or
the real source lines from the repo), and waits for Enter before running it. This page adds what
to have open, what to point at, and what to do when something misbehaves.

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
