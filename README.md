# OpenShift Custom Metric HPA Demo (Spring Boot)

A Spring Boot REST API that publishes a **custom response-time metric**, plus
everything needed to make an OpenShift HPA scale on it, a dashboard to watch it happen
(**Grafana**, or **Perses** inside the OpenShift console), and a separate **k6 test bench**
to drive load.

For a real-world comparison, the same image also runs as two more apps, each scaling on a
different signal under identical load:

| App | Scales on | Autoscaler |
|---|---|---|
| `latency-api` | Average response time (200 ms target) | KEDA, `metricType: Value` |
| `concurrency-api` | Requests in progress (10 per pod) | KEDA, `metricType: AverageValue` |
| `cpu-api` | CPU utilisation (70% of request) | Standard HPA, no custom metrics |

See [Step 2c](#step-2c-optional-comparison-apps-concurrency-and-cpu).

```mermaid
flowchart LR
  k6[k6 test bench<br/>loadtest/] -->|HTTP load| app[latency-api pods<br/>/api/products]
  app -->|/actuator/prometheus<br/>app_api_response_time_seconds| uwm[User Workload<br/>Prometheus]
  uwm --> thanos[Thanos Querier]
  thanos -->|:9092 tenancy| keda[Custom Metrics Autoscaler<br/>external.metrics.k8s.io]
  thanos -->|:9091| adapter[prometheus-adapter<br/>custom.metrics.k8s.io]
  keda --> hpa[HPA]
  adapter -.alternative.-> hpa
  hpa -->|scale| app
  thanos --> grafana[Grafana dashboard]
  thanos --> perses[Perses dashboard<br/>OpenShift console]
```

For a detailed walkthrough of every component and how they interact, see
**[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

For presenting, there’s a 20-slide deck with speaker notes:
**[docs/custom-metric-hpa-on-openshift.pptx](docs/custom-metric-hpa-on-openshift.pptx)**
(uses the Red Hat Display, Text and Mono fonts).

To run a live demo against a deployed cluster, use **[docs/DEMO.md](docs/DEMO.md)** (run-of-show)
with `./scripts/demo.sh`: an interactive walkthrough in two parts, first the Spring Boot code and config that create and publish the metric, then the OpenShift side that collects it and scales on it.

## What's in the repo

```
app/                                   Spring Boot 4.2 / Java 21 app + Dockerfile (UBI 9)
deploy/
  00-user-workload-monitoring/         enable monitoring for user-defined projects
  01-app/                              Helm chart: the three apps (Deployment, Service, Route, ServiceMonitor),
                                       the in-cluster build, KEDA ScaledObjects and the CPU HPA (switches in
                                       values.yaml); values-{dev,qa,prod}.yaml are the CI/CD environments
  02a-autoscaling-keda/                Option A (Red Hat supported): Custom Metrics Autoscaler operator chart + controller
  02b-autoscaling-prometheus-adapter/  Option B (community): prometheus-adapter chart + plain autoscaling/v2 HPA
  03-grafana/                          charts: Grafana Operator; Grafana instance, Thanos datasource, dashboards
  03-perses/                           Alternative: same dashboards as Perses in the OpenShift console (COO)
  04-cicd/                             Helm chart: Tekton CI/CD pipelines, tasks, GitHub poller (see "CI/CD with Tekton")
loadtest/                              k6 scripts, Helm chart for the in-cluster Job, run/watch helpers
scripts/verify-metrics.sh              checks every hop of the metric pipeline
scripts/demo.sh                        interactive live demo: Spring Boot side, then OpenShift (docs/DEMO.md)
scripts/dashboards/                    generators for the dashboards (comparison, namespace overview, per app)
```

## The app

| Endpoint | Description |
|---|---|
| `GET /api/products?q=&limit=` | list or search products |
| `GET /api/products/{id}` | get one product |
| `POST /api/products` | create (`{"name","category","price","stock"}`) |
| `PUT /api/products/{id}` / `DELETE /api/products/{id}` | update / delete |
| `GET, PUT /api/admin/simulation` | view or change the latency simulation on the pod that receives the call |
| `/swagger-ui.html` | Swagger UI (springdoc), "Try it out" works through the Route |
| `/v3/api-docs` | OpenAPI 3 spec (JSON; `/v3/api-docs.yaml` for YAML) |
| `/actuator/prometheus`, `/actuator/health/{liveness,readiness}` | metrics and probes |

Swagger UI is at `https://<route>/swagger-ui.html`. Calls you make from it to `/api/products`
go through the metrics filter like any other request, so they appear in the custom metric.
The UI's own static files and `/v3/api-docs` don't.

### The custom metric

`ResponseTimeMetricsFilter` wraps every `/api/**` request (except `/api/admin/**`) in a
Micrometer timer named `app.api.response.time`, tagged with `method`, `uri` (the route template, e.g.
`/api/products/{id}`), `status`, and `outcome`. It's exported as:

| Series | Use |
|---|---|
| `app_api_response_time_seconds_count` | request count → request rate |
| `app_api_response_time_seconds_sum` | total time → **average latency = rate(sum)/rate(count)** (the HPA input) |
| `app_api_response_time_seconds_bucket` | SLO buckets 25 ms – 10 s → p50/p95/p99 |
| `app_api_response_time_seconds_max` | max |
| `app_api_inflight_requests` | gauge of in-flight requests |
| `app_simulation_*` | simulation internals (per-pod request rate, queue depth, busy workers) |

### Why the latency responds to load

The demo needs latency that rises with load and falls when pods are added. Each pod simulates
this with:

```
serviceTime = base-latency-ms + latency-per-rps-ms × (req/s hitting this pod) ± jitter
```

Defaults are 20 ms + 1 ms per req/s: 50 rps/pod ≈ 70 ms, 100 ≈ 120 ms, 180 ≈ **200 ms (the HPA target)**.

Latency is deliberately close to **linear in per-pod load**. The HPA's formula,
`desired = ceil(current × metric / target)`, assumes that doubling replicas roughly halves the
metric. A hard "fixed capacity, then queue" model jumps sharply at saturation, and the HPA
reacts by scaling up and down repeatedly. A `max-concurrency` semaphore (64) still adds real
queueing at extreme load.

You can change all of these with `DEMO_SIMULATION_*` env vars on the Deployment, or at runtime:

```bash
ROUTE=$(oc -n hpa-demo get route latency-api -o jsonpath='{.spec.host}')
curl -sk -X PUT -H 'Content-Type: application/json' \
  -d '{"baseLatencyMs":150}' https://$ROUTE/api/admin/simulation   # only hits one pod
```

### Run locally

```bash
cd app
mvn spring-boot:run
curl localhost:8080/api/products/1
curl -s localhost:8080/actuator/prometheus | grep app_api_response_time
open http://localhost:8080/swagger-ui.html
# or with the container
podman build -t latency-api:local . && podman run --rm -p 8080:8080 latency-api:local
```

---

## Deploy on OpenShift

Prerequisites: OCP 4.14+, `oc` logged in as cluster-admin (operators, APIService, and
cluster-scoped RBAC need it), [Helm 3](https://helm.sh/docs/intro/install/), and access to
`redhat-operators` and `community-operators`.

Every part is a Helm chart under `deploy/` (and `loadtest/`). The commands below keep all the
releases in the `hpa-demo` namespace, so `helm list -n hpa-demo` shows what's installed.

### Step 0: enable user-workload monitoring

```bash
oc -n openshift-monitoring get configmap cluster-monitoring-config -o yaml   # does it exist?
# If NOT:
oc apply -f deploy/00-user-workload-monitoring/cluster-monitoring-config.yaml
# If it DOES exist, merge "enableUserWorkload: true" into data.config.yaml instead.

oc -n openshift-user-workload-monitoring get pods     # wait for prometheus-user-workload-*
```

### Step 1: build and deploy the app

**Option 1: in-cluster build (no registry needed)**

```bash
helm upgrade --install hpa-demo deploy/01-app -n hpa-demo --create-namespace
oc -n hpa-demo start-build latency-api --from-dir=app --follow
oc -n hpa-demo rollout status deploy/latency-api
```

The ImageStream trigger on the Deployment rolls it out automatically when the build finishes.

**Option 2: build with podman and push to your registry**

```bash
podman build -t quay.io/<org>/latency-api:1.0.0 app/
podman push quay.io/<org>/latency-api:1.0.0
helm upgrade --install hpa-demo deploy/01-app -n hpa-demo --create-namespace \
  --set build.enabled=false,imageTrigger.enabled=false \
  --set image.repository=quay.io/<org>/latency-api,image.tag=1.0.0
```

Smoke-test it, then confirm Prometheus is scraping it:

```bash
./loadtest/run-local.sh smoke
./scripts/verify-metrics.sh        # steps 1-3 should show data
```

You can also open **Console → Observe → Metrics** in the `hpa-demo` project and run
`app_api_response_time_seconds_count`.

### Step 2: wire the custom metric into an HPA (choose ONE option)

> Don't run both options against the same Deployment. Two HPAs targeting one Deployment will fight.

#### Option A: Custom Metrics Autoscaler / KEDA (Red Hat supported, recommended)

KEDA queries Thanos Querier with a namespace-scoped token. It serves the result on
`external.metrics.k8s.io` and creates and owns an HPA named `keda-hpa-latency-api`.

```bash
# 1. Operator
helm upgrade --install keda-operator deploy/02a-autoscaling-keda/operator -n hpa-demo
oc -n openshift-keda get csv -w                      # wait for Succeeded

# 2. Controller (KEDA operator + metrics API server)
oc apply -f deploy/02a-autoscaling-keda/controller/kedacontroller.yaml
oc -n openshift-keda get pods                        # keda-operator, keda-metrics-apiserver, keda-admission

# 3. Thanos reader SA + token + TriggerAuthentication + ScaledObjects (the app chart's keda.enabled)
helm upgrade hpa-demo deploy/01-app -n hpa-demo --reuse-values --set keda.enabled=true
oc -n hpa-demo get scaledobject latency-api          # READY=True, ACTIVE=True once metric flows
oc -n hpa-demo get hpa keda-hpa-latency-api
```

These are the OCP resources it adds and what each one does:

| Resource | Purpose |
|---|---|
| `ServiceAccount thanos` + token `Secret` | identity used to query Thanos |
| `Role/RoleBinding thanos-metrics-reader` | lets that SA read metrics for **this namespace only** via the `:9092` tenancy port |
| `TriggerAuthentication` | gives KEDA the bearer token and CA |
| `ScaledObject` | PromQL query, `threshold: "200"` (ms), `metricType: Value`, min 1 / max 10, scale behavior |

`metricType: Value` matters here. Latency is an average that should go **down** as replicas
go up, so the HPA uses the value as-is. With `AverageValue` the HPA would divide it by the
replica count, which is only right for totals such as total req/s.

#### Option B: prometheus-adapter + plain HPA (community, not supported)

This exposes a true per-pod custom metric, `app_api_response_time_avg_ms`, on
`custom.metrics.k8s.io`. A vanilla `autoscaling/v2` HPA then uses it with `type: Pods`.

```bash
helm upgrade --install prometheus-adapter deploy/02b-autoscaling-prometheus-adapter/adapter -n hpa-demo
oc -n custom-metrics-adapter rollout status deploy/prometheus-adapter
oc get apiservice v1beta1.custom.metrics.k8s.io       # AVAILABLE=True

# Metric visible through the API?
oc get --raw "/apis/custom.metrics.k8s.io/v1beta1/namespaces/hpa-demo/pods/*/app_api_response_time_avg_ms" | jq .

oc apply -f deploy/02b-autoscaling-prometheus-adapter/hpa/hpa.yaml
oc -n hpa-demo get hpa latency-api
```

The adapter reads Thanos on `:9091` as a SA bound to `cluster-monitoring-view`. It gets a
serving certificate from the service-ca operator, and the `APIService` CA bundle is injected
automatically. The rule in `adapter/configmap.yaml` also exposes `app_api_requests_per_second`
if you want a second metric.

### Step 2c (optional): comparison apps, concurrency and CPU

Two more Deployments of the **same image** run next to `latency-api` in `hpa-demo`, so all three
get identical load and you can compare how each autoscaling signal behaves.

| | `latency-api` | `concurrency-api` | `cpu-api` |
|---|---|---|---|
| Scales on | Average response time | Requests in progress | CPU utilisation |
| Autoscaler | KEDA ScaledObject | KEDA ScaledObject | `autoscaling/v2` HPA |
| Metric | `rate(sum)/rate(count)` in ms | `sum(rate(..._sum[1m]))` | pod CPU from `metrics.k8s.io` |
| Target | `200` (Value) | `10` per pod (AverageValue) | `70`% of the 500m request |
| HPA formula | `ceil(pods × ms ÷ 200)` | `ceil(total ÷ 10)` | `ceil(pods × util% ÷ 70)` |
| App behaviour | 20 ms + 1 ms per req/s per pod | constant ~100 ms | ~3 ms of real CPU per request |
| Approx. pods at 600 req/s | ~4 | ~6 | ~5–7 |

- **concurrency-api needs no new metric.** By Little's law, total time spent serving requests per
  second equals the average number of requests in progress, so `sum(rate(app_api_response_time_seconds_sum[1m]))`
  *is* the concurrency. Its latency stays flat at about 100 ms however busy it is, so a latency
  HPA would never scale it, but concurrency rises with load.
- **cpu-api needs no custom metric at all.** A plain HPA reads pod CPU from the resource metrics
  API. Each request burns about 3 ms of real CPU (`demo.simulation.cpu-work-ms`), so CPU tracks load.
  `averageUtilization` is a percentage of the CPU **request**, not the limit.
- All three HPAs use the same min/max (1/10) and the same scale-up and scale-down policies.

```bash
# The CPU work mode is new app code: rebuild first if your image predates it
oc -n hpa-demo start-build latency-api --from-dir=app --follow

# The app chart always deploys concurrency-api and cpu-api; switch on their autoscalers
helm upgrade hpa-demo deploy/01-app -n hpa-demo --reuse-values \
  --set keda.enabled=true,cpuHpa.enabled=true      # concurrency-api ScaledObject + CPU HPA for cpu-api
# With Option B on latency-api, leave its ScaledObject out:  --set keda.latency.enabled=false
oc -n hpa-demo rollout status deploy/concurrency-api
oc -n hpa-demo rollout status deploy/cpu-api

oc -n hpa-demo get scaledobject,hpa
```

`concurrency-api` uses KEDA, so it needs Option A's operator and TriggerAuthentication even if
`latency-api` uses Option B. `./loadtest/run-in-cluster.sh` loads every app that's deployed, and
the dashboards' **Compare apps** row shows all three side by side.

### Step 3: dashboards (Grafana, Perses, or both)

There are two ways to get the dashboard. Both show the same queries, and you can run them
side by side:

| | Grafana (3a) | Perses (3b) |
|---|---|---|
| Where you view it | Separate Grafana Route and login | OpenShift console, **Observe → Dashboards (Perses)** |
| Operator | Community Grafana Operator | Red Hat Cluster Observability Operator (COO) |
| Login and access | Local admin password; one service-account token reads all namespaces | Your OpenShift login; dashboards filtered by OpenShift RBAC |
| What the app team ships | A Grafana instance, datasource and dashboard | Only a `PersesDashboard` in `hpa-demo` |
| Dashboards | Comparison, namespace overview, and one per app (5) | The same five (fewer panels; no annotations, text or table) |

Both options ship five dashboards:

- **Latency API - Custom Metric HPA:** the demo apps in depth. A *Compare apps* row for
  latency-api, concurrency-api and cpu-api, then the custom metric, HPA and JVM detail for the app
  chosen in the **App** selector.
- **HPA Demo - Namespace Overview:** every app in the namespace, not just the demo apps.
  Deployments and HPAs from kube-state-metrics, including HPAs at their maximum. Traffic, latency
  and errors from Spring Boot's built-in `http.server.requests` timer, so any Spring Boot app
  appears. CPU, CPU against request, memory and restarts per app from container metrics. In Grafana
  there's also a one-row-per-app summary table.
- **One per app:** *latency-api · Response-time HPA*, *concurrency-api · Concurrency HPA* and
  *cpu-api · CPU HPA*. Each opens with how that app scales, then its scaling signal against its
  target, overall and per pod:
  - **latency-api:** average latency against 200 ms, plus the per-pod request rate that drives it;
  - **concurrency-api:** requests in progress per pod against 10, the total KEDA queries, and the
    Little's-law value next to the in-flight gauge;
  - **cpu-api:** CPU as % of request against 70%, used vs requested cores, and CPU throttling.

  The rest of each dashboard is the same: replicas, request rates, latency percentiles, and JVM and
  container stats.

The dashboards are generated by `scripts/dashboards/*.py`. Edit the generator and re-run it,
rather than hand-editing the JSON or YAML.

#### Step 3a: Grafana dashboard

```bash
helm upgrade --install grafana-operator deploy/03-grafana/operator -n hpa-demo
oc -n hpa-demo-grafana get csv -w                    # wait for grafana-operator Succeeded

helm upgrade --install grafana deploy/03-grafana/instance -n hpa-demo
oc -n hpa-demo-grafana get grafana,grafanadatasource,grafanadashboard

# URL
oc -n hpa-demo-grafana get route -o jsonpath='{.items[0].spec.host}{"\n"}'
```

The login is **admin / r3dh4t!**, set in `deploy/03-grafana/instance/templates/admin-credentials.yaml`.
This repo is public, so change it for anything other than a lab cluster. Grafana only reads the
admin password when it first creates its database. The operator's default instance has no
persistent storage, so a new pod picks up a changed password.

Open the dashboard **Latency API - Custom Metric HPA**. It has:

- **Autoscaling overview**: ready replicas, HPA desired replicas, the HPA input metric, p95, req/s, 5xx %
- **Avg response time vs HPA target**: overall (the exact HPA input) and per pod, with a target line (`target_ms` variable)
- **Replicas: ready vs desired vs max/min** from kube-state-metrics (works for either HPA option), plus annotations on scaling events
- Percentiles, req/s per pod (stacked, so you can watch load spread onto new pods), by endpoint and status, in-flight and queued requests, and the built-in `http.server.requests` timer next to the custom metric
- JVM and container metrics: CPU, heap, GC, threads, working set

The dashboard JSON (`deploy/03-grafana/instance/dashboards/latency-api-dashboard.json`) uses a
`datasource` variable. You can import it into any Grafana that has a Prometheus/Thanos
datasource able to see `hpa-demo`.

#### Step 3b: Perses dashboards in the OpenShift console

This puts the dashboard inside the OpenShift console, under **Observe → Dashboards (Perses)**.
It uses Red Hat's Cluster Observability Operator (COO), with no separate Grafana or login. The
platform team installs COO and the datasource once; the app team ships only a `PersesDashboard`
in its own namespace. It needs COO 1.5+ on OCP 4.15+. Red Hat first released Perses dashboards as
a Technology Preview, so check the support status for your COO version.

These steps have been run end to end on a cluster (COO serving `perses.dev/v1alpha2`).

```bash
# 1. Operator (platform team, once per cluster)
helm upgrade --install perses-operator deploy/03-perses/operator -n hpa-demo
oc -n openshift-cluster-observability-operator get csv -w   # wait for Succeeded

oc api-resources | grep -i uiplugin                          # appears once the CSV succeeds

# 2. Enable Perses in the console (cluster-scoped; if a `monitoring` UIPlugin
#    already exists, add the perses block to it instead)
oc get uiplugin
oc apply -f deploy/03-perses/uiplugin/uiplugin.yaml
oc get uiplugin monitoring -o jsonpath='{.status.conditions[*].type}{"\n"}'   # Reconciled Available
oc api-resources --api-group=perses.dev                      # the manifests use v1alpha2

# 3. A cluster-wide Thanos Querier datasource (platform team). A fresh COO install
#    has none, so this is normally needed. Check first:
oc get persesglobaldatasource
oc apply -f deploy/03-perses/datasource/thanos-global-datasource.yaml
oc get persesglobaldatasource thanos-querier-global-datasource \
  -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}{"\n"}'   # Available=True Degraded=False

# 4. The dashboard (app team)
helm upgrade --install perses-dashboards deploy/03-perses/dashboard -n hpa-demo
oc -n hpa-demo get persesdashboard latency-api \
  -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
#    "Starting reconciliation" right after creation is normal; it turns Available within a minute
```

Then open **Observe → Dashboards (Perses)**, pick project `hpa-demo`, and open
**Latency API - Custom Metric HPA**. It has the same panels as the Grafana dashboard (18 of the 24).

- **Why a global datasource:** COO does create a Thanos datasource,
  `accelerators-thanos-querier-datasource`, but it's a project-scoped `PersesDatasource` in
  `openshift-cluster-observability-operator`, so only dashboards in that project can use it.
  `thanos-global-datasource.yaml` copies its settings (Thanos Querier on :9091, service-CA TLS)
  into a cluster-wide `PersesGlobalDatasource`. The `…-secret` it names is created by the Perses
  operator; you don't create it.
- **Access:** `deploy/03-perses/rbac-example.yaml` shows how to let a team group view and edit
  dashboards in `hpa-demo` only, using the ClusterRoles COO installs.
- **Check with a non-admin user.** The datasource has no credentials of its own, so queries appear
  to run as the logged-in user against port 9091. A user without `cluster-monitoring-view` may
  see empty panels.
- **Editing:** you can edit the dashboard in the console, but the next `oc apply` overwrites it,
  because the `PersesDashboard` in Git is the source of truth. To start from the Grafana JSON
  instead, use the console's **Import** (it converts Grafana JSON), or
  `percli migrate -f latency-api-dashboard.json --online -o yaml`.
- **Generated file:** `persesdashboard.yaml` was generated from the same queries as the Grafana
  dashboard. If a panel errors, the console's panel editor shows which query or setting it rejected.

### Viewing the custom metric in the OpenShift console

You can query everything without Grafana:

- **Developer perspective:** **Observe → Metrics → Custom query**, with project `hpa-demo` selected.
  Queries are automatically limited to the project, so you can leave out `namespace="hpa-demo"`.
- **Administrator perspective:** **Observe → Metrics**. Keep the `namespace="hpa-demo"` filter, because it
  queries the whole cluster.

Paste an expression and click **Run queries**. To compare series, add several queries to the same chart
with **Add query**. Histogram `le` values are in **seconds**: `le="0.2"` means 200 ms.

**The HPA input** (exactly what the KEDA ScaledObject queries)

```promql
# Average response time across all pods, last 1m, in ms (target: 200)
1000 * sum(rate(app_api_response_time_seconds_sum{namespace="hpa-demo",service="latency-api"}[1m]))
  / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo",service="latency-api"}[1m])), 0.001)

# Same per pod (what the prometheus-adapter option feeds to the HPA)
1000 * sum by (pod) (rate(app_api_response_time_seconds_sum{namespace="hpa-demo"}[1m]))
  / clamp_min(sum by (pod) (rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m])), 0.001)
```

**Latency**

```promql
# Average by endpoint, ms
1000 * sum by (method, uri) (rate(app_api_response_time_seconds_sum{namespace="hpa-demo"}[1m]))
  / clamp_min(sum by (method, uri) (rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m])), 0.001)

# p95 in ms (swap 0.95 for 0.5 or 0.99)
1000 * histogram_quantile(0.95, sum by (le) (rate(app_api_response_time_seconds_bucket{namespace="hpa-demo"}[1m])))

# p95 per pod
1000 * histogram_quantile(0.95, sum by (pod, le) (rate(app_api_response_time_seconds_bucket{namespace="hpa-demo"}[1m])))

# % of requests answered within 200 ms over 5m (SLO view)
100 * sum(rate(app_api_response_time_seconds_bucket{namespace="hpa-demo", le="0.2"}[5m]))
  / sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[5m]))

# Slowest single request per pod in the recent window, ms
1000 * max by (pod) (app_api_response_time_seconds_max{namespace="hpa-demo"})
```

**Traffic and errors**

```promql
# Raw counters: one series per pod / method / uri / status (since pod start)
app_api_response_time_seconds_count{namespace="hpa-demo"}

# Requests per second: total, per pod, per endpoint + status
sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m]))
sum by (pod) (rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m]))
sum by (method, uri, status) (rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m]))

# Calls per endpoint in the last hour, across all pods (handles pod restarts)
sum by (method, uri) (increase(app_api_response_time_seconds_count{namespace="hpa-demo"}[1h]))

# 5xx error rate, %
100 * sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo", status=~"5.."}[1m]))
  / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo"}[1m])), 0.001)
```

**Load inside each pod** (gauges sampled at scrape time)

```promql
app_api_inflight_requests{namespace="hpa-demo"}           # requests in progress
app_simulation_request_rate{namespace="hpa-demo"}         # the pod's own 5s req/s estimate (drives latency)
app_simulation_queue_depth{namespace="hpa-demo"}          # waiting for a worker (only at extreme load)
app_simulation_busy_workers{namespace="hpa-demo"}         # of app_simulation_max_concurrency
app_simulation_base_latency_milliseconds{namespace="hpa-demo"}   # current base latency setting
```

**Autoscaling** (kube-state-metrics)

```promql
kube_horizontalpodautoscaler_status_current_replicas{namespace="hpa-demo"}
kube_horizontalpodautoscaler_status_desired_replicas{namespace="hpa-demo"}
kube_deployment_status_replicas_ready{namespace="hpa-demo", deployment="latency-api"}
```

**Compare with Spring Boot's built-in timer** (should track the custom metric closely)

```promql
1000 * sum(rate(http_server_requests_seconds_sum{namespace="hpa-demo", uri=~"/api/products.*"}[1m]))
  / clamp_min(sum(rate(http_server_requests_seconds_count{namespace="hpa-demo", uri=~"/api/products.*"}[1m])), 0.001)
```

The `app_api_*` series only appear after the first `/api` request since a pod started. If a
query returns nothing, send some traffic: `./loadtest/run-local.sh smoke`.

### Step 4: load test the HPA

The bench lives in `loadtest/` and runs in its own namespace, so it can be deployed and torn
down separately. It uses k6 with an **open model** (`ramping-arrival-rate`): the request rate
stays fixed however slow the app gets, which is how real traffic behaves. k6 reuses
keep-alive connections, and the app closes each connection after 50 requests
(`server.tomcat.max-keep-alive-requests`). That keeps connections turning over so traffic
re-balances onto new pods, without exhausting the load generator's local ports.

Load profile: baseline → 33% → 66% → 100% of `PEAK_RPS` (3 min each) → hold 5 min →
drop to baseline → 5 min cooldown to watch scale-in. That's about 22 minutes.

In-cluster, the test loads **every deployed app** (`latency-api`, plus `concurrency-api` and
`cpu-api` if you added them), each as its own k6 scenario with the same profile. `PEAK_RPS` is
per app. Choose apps with `APPS`, or pass URLs directly with `TARGETS`.

```bash
# Terminal 1: watch the HPA
./loadtest/watch-hpa.sh

# Terminal 2a: run in-cluster (recommended; hits the Service directly)
./loadtest/run-in-cluster.sh
PEAK_RPS=900 HOLD_DURATION=8m ./loadtest/run-in-cluster.sh
APPS="latency-api" ./loadtest/run-in-cluster.sh          # one app only

# Terminal 2b: or from your laptop through the Routes (latency-api unless APPS is set)
./loadtest/run-local.sh
APPS="latency-api concurrency-api cpu-api" PEAK_RPS=300 ./loadtest/run-local.sh
```

| `PEAK_RPS` (per app) | latency-api | concurrency-api | cpu-api |
|---|---|---|---|
| 300 | ~2 | ~3 | ~3 |
| 600 (default) | ~4 | ~6 | ~5–7 |
| 900 | ~5–6 | ~9 | ~8–10 |

cpu-api's numbers depend on how fast the nodes' CPUs are, which is part of the point: a CPU
target has to be re-tuned when hardware or request mix changes.

### What you should see

1. At baseline: 1 pod, latency ~30–70 ms.
2. As load steps up: average latency climbs past 200 ms, the HPA's desired replica count jumps, and new pods come up after ~20–30 s of JVM startup.
3. Req/s per pod spreads across the new pods and latency drops back under the target.
4. After the drop: the 120 s scale-down stabilization window passes, then the HPA scales in by up to 50% every 30 s.

Expect about 1–1.5 minutes between a load change and the scaling reaction. That comes from a
15 s scrape interval, a `rate()[1m]` window, 15 s KEDA polling or HPA sync, and pod startup.
It's worth calling out during the demo.

---

## CI/CD with Tekton (OpenShift Pipelines)

Everything above deploys by hand. The `deploy/04-cicd` chart and the app chart's
`values-dev.yaml`, `values-qa.yaml` and `values-prod.yaml` turn it into a GitOps delivery flow
with three environments:

| Environment | Namespace | Runs | Deployed by |
|---|---|---|---|
| dev | `hpa-demo-dev` | the latest build of `main` | image trigger on `hpa-demo-cicd/latency-api:latest` |
| qa | `hpa-demo-qa` | the release being tested | release pipeline commits the digest to `deploy/01-app/values-qa.yaml` |
| prod | `hpa-demo` | the last release that passed qa | release pipeline commits the digest to `deploy/01-app/values-prod.yaml` |

```
push to main ──► hpa-demo-ci
                 clone ─ unit tests ─ build (buildah) ─ Trivy scan ─ tag :latest ─ dev rollout ─ smoke test
                                         │
                                         └─ Tekton Chains signs the image + SLSA provenance

git tag v1.2.0 ─► hpa-demo-release
                 find the tagged build ─┬─ verify signature + provenance ─┬─ deploy qa ─ smoke test ─┬─ k6 ramp ─────────┬─ deploy prod ─ smoke test
                                        └─ re-scan (new CVEs?) ───────────┘                          └─ autoscaling gate ┘
```

- **No webhooks needed.** The cluster usually isn't reachable from GitHub, so a CronJob
  (`deploy/04-cicd/poller/poll.py`) checks the repo every 3 minutes and starts the pipelines. The
  release pipeline's own digest commits say `[skip ci]`, so they don't start CI.
- **Builds once, promotes the same image.** A release doesn't rebuild: it takes the image CI
  built for the tagged commit (`latency-api:<commit>`, tagged `latency-api:<release>` too), so
  qa and prod run exactly the bytes that were tested.
- **Supply chain checks.** Trivy (pinned by digest) fails a build on fixable CRITICAL CVEs, and a
  release re-scans in case new CVEs were published since. A release only ships images whose Tekton
  Chains signature and provenance verify against the cluster's signing key.
- **The autoscaling gate** is this demo's own test: k6 ramps all three apps in qa
  (`LOAD_PEAK_RPS`, default 450 req/s each) while `scale-check` waits for every app to reach at
  least 2 ready replicas. If KEDA or the HPA doesn't scale, prod isn't touched.
- **Argo CD shows what runs where.** qa and prod are the same Helm chart with a values file that
  pins an image digest; every promotion is a commit saying which release went where.

### Cutting a release

```bash
git tag v1.2.0 && git push origin v1.2.0
```

Within 3 minutes `hpa-demo-release` starts (console: Pipelines → hpa-demo-cicd, or
`tkn pipelinerun logs -f -n hpa-demo-cicd --last`). Tags must look like `v1`, `v1.2` or `v1.2.0`.
If several tags arrive at once, only the newest is released. To rerun a release, start the
pipeline from the console with `RELEASE` and `GIT_REVISION` set to the tag.

### Setting it up on another cluster

1. Install OpenShift Pipelines (it includes Tekton Chains) and set Chains to sign with a key:
   create `openshift-pipelines/signing-secrets` with your private key as `x509.pem` (ECDSA P-256),
   and set TektonConfig `spec.chain` to `artifacts.taskrun.format: in-toto`,
   `artifacts.taskrun.storage: oci`, `artifacts.oci.storage: oci`, `transparency.enabled: "false"`.
2. In `hpa-demo-cicd`: ConfigMap `signing-pubkey` (key `cosign.pub`, the public key) and Secret
   `hpa-demo-git` (key `token`): a fine-grained GitHub token with **Contents: read and write**
   on this repo, so the release pipeline can push the digests.
3. Point the `deploy/04-cicd` chart at your fork: `git.url` and `github.repo` in its values.yaml.
4. Deploy the `deploy/04-cicd` chart, and the `deploy/01-app` chart three times: with
   `values-dev.yaml` into `hpa-demo-dev`, `values-qa.yaml` into `hpa-demo-qa` and `values-prod.yaml`
   into `hpa-demo`. For example as four Argo CD Applications named `hpa-demo-cicd`, `hpa-demo-dev`,
   `hpa-demo-qa` and `hpa-demo-prod` (the release pipeline refreshes the last two by name), each
   with `destination.namespace` set and `source.helm.valueFiles`; give the dev one an
   ignoreDifferences on the Deployments' image. Plus the KEDA controller from
   `deploy/02a-autoscaling-keda/controller`.

## Tuning knobs

| Where | Knob | Effect |
|---|---|---|
| ScaledObject `threshold` / HPA `averageValue` | `200` | target average latency (ms) |
| ScaledObject / HPA `min`, `max` | 1 / 10 | replica bounds |
| `behavior.scaleDown.stabilizationWindowSeconds` | 120 | how long to hold before scaling in (default is 300) |
| Deployment env `DEMO_SIMULATION_LATENCY_PER_RPS_MS` | 1.0 | per-pod capacity (raise it so fewer req/s are needed per pod) |
| Deployment env `DEMO_SIMULATION_BASE_LATENCY_MS` | 20 | latency floor (keep it well below the target or the HPA never scales in) |
| concurrency-api ScaledObject `threshold` | 10 | requests in progress per pod |
| cpu-api HPA `averageUtilization` | 70 | % of the CPU request |
| cpu-api env `DEMO_SIMULATION_CPU_WORK_MS` | 3 | CPU per request (raise it to need more pods per req/s) |
| PromQL window `[1m]` | 1m | responsiveness vs noise |

## Troubleshooting

Run `./scripts/verify-metrics.sh` first. It checks each hop in order.

- **No `app_api_*` series in Thanos.** Check that user-workload monitoring is enabled (Step 0), that `oc -n hpa-demo get servicemonitor` shows the monitor, and look at Console → Observe → Targets.
- **ScaledObject not READY, or KEDA logs show x509 errors.** In `triggerauthentication.yaml`, change the `ca` key from `ca.crt` to `service-ca.crt`.
- **KEDA logs show 401/403.** Check that the `thanos-metrics-reader` RoleBinding exists in `hpa-demo` and that the query includes `namespace` (required on port 9092).
- **`custom.metrics.k8s.io` APIService not Available.** Check `oc -n custom-metrics-adapter logs deploy/prometheus-adapter` and that the `prometheus-adapter-tls` secret exists.
- **HPA shows `<unknown>`.** There's no traffic yet, or it's still the first minute after startup. Send traffic and wait about 1 minute.
- **Latency stays high after scaling.** Check the CPU-per-pod panel to see whether pods are CPU-throttled, or nodes are full and pods are `Pending`.
- **Grafana: no datasource, or "Data source not found".** Check the operator log for `failed to authenticate with instance` (the admin password changed and the pod kept its old database: delete the Grafana pod) or, on Grafana 13, `plugin not registered` (keep `version: "12.2.0"` in `grafana.yaml`).
- **Perses: `no matches for kind "UIPlugin"`.** COO isn't installed yet (`oc -n openshift-cluster-observability-operator get csv`), or the manifest uses the wrong group; it must be `observability.openshift.io/v1alpha1`.
- **Perses: dashboard panels show no data.** Check `oc get persesglobaldatasource` lists a datasource with `Available=True`, send some traffic, and test as a user with `cluster-monitoring-view`.
- **Perses: `PersesDashboard` stays in "Starting reconciliation" or turns Degraded.** Check `oc -n openshift-cluster-observability-operator get deploy | grep -i perses` and that deployment's logs for the rejected field.
- **cpu-api never scales.** The image predates the CPU work mode, so `DEMO_SIMULATION_CPU_WORK_MS` is ignored: rebuild (`oc -n hpa-demo start-build latency-api --from-dir=app --follow`). `GET /api/admin/simulation` on cpu-api should show `cpuWorkMs: 3.0`.
- **cpu-api scales up briefly right after a rollout.** JVM start-up burns CPU. The HPA ignores CPU from pods that aren't ready yet, but a burst just after readiness can still nudge it; the 2-minute scale-down window absorbs it.
- **Load doesn't spread to new pods.** The Service balances per connection, not per request. Lower `server.tomcat.max-keep-alive-requests` in the app so connections turn over faster.
- **k6 logs `connect: cannot assign requested address`.** The load generator ran out of local ports because it opened too many new connections; leave `NEW_CONNECTION_PER_ITERATION` unset. If the VU count sits at its maximum, raise `MAX_VUS`.

## Cleanup

```bash
helm template loadtest loadtest | oc delete --ignore-not-found -f -
helm uninstall grafana grafana-operator -n hpa-demo                   # if used
helm uninstall perses-dashboards -n hpa-demo                          # if used
oc delete -f deploy/03-perses/datasource/thanos-global-datasource.yaml               # if you created it
# Optionally (platform-wide): the monitoring UIPlugin, then COO's subscription and CSV
helm uninstall prometheus-adapter -n hpa-demo   # if used (also removes APIServices)
helm uninstall hpa-demo -n hpa-demo             # the apps, ScaledObjects and HPAs
oc delete project hpa-demo
# Optionally: KedaController, then `helm uninstall keda-operator -n hpa-demo` (before deleting
# the project) and the operator's CSV in openshift-keda
```
