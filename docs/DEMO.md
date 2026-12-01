# Demo run-of-show

A live walkthrough of the deployed demo, about 25 minutes. `scripts/demo.sh` drives the terminal
side: each step prints what to say, shows the command, and waits for Enter before running it.
This page adds what to have open, what to point at, and what to do when something misbehaves.

```bash
./scripts/demo.sh             # whole demo
./scripts/demo.sh 7           # jump to the load test
DEMO_AUTO=1 ./scripts/demo.sh # no pauses, for a rehearsal
```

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
| Tools on your laptop | `oc`, `curl`, `python3` |

Have these open in browser tabs:

1. **Dashboard:** Grafana's *Latency API - Custom Metric HPA*, or **Observe → Dashboards (Perses)**
   in project `hpa-demo`. Set the time range to the last 30 minutes and refresh to 10 s.
2. **HPA page:** console, **Workloads → HorizontalPodAutoscalers → keda-hpa-latency-api**.
3. **ScaledObject:** **Operators → Installed Operators → Custom Metrics Autoscaler → ScaledObject**
   in `hpa-demo`.
4. **Swagger UI:** `https://<route>/swagger-ui.html`.
5. **The slides**, if you're presenting them first.

Use a large terminal font; the watch lines are about 110 characters wide.

## Run-of-show

| Time | Script step | Show | Key message |
|---|---|---|---|
| 0:00 | 1 · What's deployed | Terminal | The app namespace holds only a Deployment, a ServiceMonitor and a ScaledObject. The platform provides monitoring and autoscaling. |
| 0:02 | 2 · The app | Terminal, then Swagger tab | A plain Spring Boot API. Its latency grows with the load on each pod. |
| 0:04 | 3 · The metric at the source | Terminal | One filter, one Micrometer Timer. Counters only grow; routes are templates. |
| 0:07 | 4 · Collected by OpenShift monitoring | Terminal, then **Observe → Metrics** | The exact query the autoscaler runs, answered by Thanos. |
| 0:09 | 5 · The autoscaler | ScaledObject tab, then HPA tab | KEDA turns the query into a standard HPA. `metricType: Value` because latency is an average. |
| 0:11 | 6 · Optional: slow pod without load | Terminal + dashboard | Change one pod's latency at runtime and the HPA adds a pod. Skip it if short on time. |
| 0:12 | 7 · Load test: scale out | **Dashboard**, terminal watch beside it | Latency crosses 200 ms, desired replicas jump, new pods absorb the load, latency comes back. |
| 0:24 | 8 · Scale in | Dashboard | Scale-in is deliberately slower: a 2-minute window, then at most half the pods every 30 s. |
| 0:27 | 9 · Dashboards | Dashboard | Walk the panels while scale-in finishes. |
| 0:29 | 10 · Wrap-up | Terminal | k6 errors stayed near zero; no custom code in the autoscaling path. |

## What to point at

**Step 3, the raw metric.** The `uri` label is `/api/products/{id}`, not `/api/products/17`, so
there's one series per route rather than one per ID. The `le` buckets are cumulative: the `+Inf`
bucket equals `_count`.

**Step 5, the ScaledObject and HPA.** On the HPA page, the metric shows as `s0-prometheus` with a
target *value* of 200. KEDA owns this HPA; you change behaviour on the ScaledObject.

**Step 7, the scale-out.** This is the part people remember. In the terminal watch:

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

**Step 8, the scale-in.** Nothing happens for two minutes after the load drops; that's the
stabilization window doing its job. Then replicas halve every 30 seconds at most.

## If something goes wrong

| Symptom | Likely cause | What to do on stage |
|---|---|---|
| "Thanos avg" shows `-` | No `/api` traffic since the pods started | Run step 3 or `./loadtest/run-local.sh smoke`; wait one scrape |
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

Step 6 resets the slow pod itself. If you interrupted it, the rollout restart above clears it.
