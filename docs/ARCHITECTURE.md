# Architecture: Custom-Metric HPA on OpenShift

This document explains how the demo fits together and what each piece does internally.
The [README](../README.md) covers *how to run it*; this covers *how it works and why it's built this way*.

- [1. The big picture](#1-the-big-picture)
- [2. Namespaces and components](#2-namespaces-and-components)
- [3. The application](#3-the-application)
- [4. Build and deployment](#4-build-and-deployment)
- [5. Metric collection: OpenShift monitoring](#5-metric-collection-openshift-monitoring)
- [6. The HPA control loop](#6-the-hpa-control-loop)
- [7. Option A: Custom Metrics Autoscaler (KEDA)](#7-option-a-custom-metrics-autoscaler-keda)
- [8. Option B: prometheus-adapter](#8-option-b-prometheus-adapter)
- [9. Dashboards: Grafana and Perses](#9-dashboards-grafana-and-perses)
- [10. The load-test bench](#10-the-load-test-bench)
- [11. End-to-end timing](#11-end-to-end-timing)
- [12. Security and RBAC](#12-security-and-rbac)
- [13. Design decisions and production considerations](#13-design-decisions-and-production-considerations)
- [14. Comparing three scaling signals](#14-comparing-three-scaling-signals)

---

## 1. The big picture

The demo is a closed feedback loop: load raises response time, response time is measured and
published, an autoscaler compares it to a target, and the HPA changes the replica count, which
lowers response time again.

```mermaid
flowchart TB
  subgraph lt["hpa-demo-loadtest"]
    k6["k6 Job<br/>ramping-arrival-rate"]
  end

  subgraph app["hpa-demo"]
    svc["Service latency-api :8080"]
    route["Route (edge TLS)"]
    pods["latency-api pods<br/>filter → Micrometer Timer<br/>/actuator/prometheus"]
    sm["ServiceMonitor"]
    so["ScaledObject (A)"]
    hpa["HPA<br/>keda-hpa-latency-api (A)<br/>or latency-api (B)"]
    deploy["Deployment latency-api"]
  end

  subgraph uwm["openshift-user-workload-monitoring"]
    prom["Prometheus (user workload)<br/>+ Thanos sidecar"]
  end

  subgraph mon["openshift-monitoring"]
    tq["Thanos Querier<br/>:9091 all namespaces<br/>:9092 single-namespace tenancy"]
    ksm["kube-state-metrics<br/>(HPA / replica series)"]
    pprom["Platform Prometheus"]
  end

  subgraph keda["openshift-keda"]
    kop["keda-operator"]
    kms["keda-metrics-apiserver<br/>external.metrics.k8s.io"]
  end

  subgraph ad["custom-metrics-adapter"]
    pa["prometheus-adapter<br/>custom.metrics.k8s.io"]
  end

  subgraph gr["hpa-demo-grafana"]
    graf["Grafana + operator"]
  end

  subgraph coo["openshift-cluster-observability-operator"]
    perses["Perses + console plugin<br/>(dashboard lives in hpa-demo)"]
  end

  kcm["kube-controller-manager<br/>HPA controller"]

  k6 --> svc
  route --> svc
  svc --> pods
  sm -. "target discovery" .-> prom
  prom -- "scrape /actuator/prometheus every 15s" --> pods
  prom --> tq
  pprom --> tq
  ksm --> pprom
  so --> kop
  kop -- "PromQL :9092" --> tq
  kms -- gRPC --> kop
  pa -- "PromQL :9091" --> tq
  kcm -- "every 15s" --> kms
  kcm -. "option B" .-> pa
  kcm -- "scale" --> deploy
  deploy --> pods
  graf -- "PromQL :9091" --> tq
  perses -- "PromQL :9091" --> tq
```

---

## 2. Namespaces and components

| Namespace | What lives there | Managed by |
|---|---|---|
| `hpa-demo` | App Deployment, Service, Route, BuildConfig/ImageStream, ServiceMonitor, ScaledObject + TriggerAuthentication (A) or HPA (B), `thanos` SA; optionally the `concurrency-api` and `cpu-api` comparison apps with their own ScaledObject and HPA (section 14) | this repo (`deploy/01-app`, `02a`/`02b`) |
| `openshift-user-workload-monitoring` | Prometheus for user projects, Thanos sidecar | Cluster Monitoring Operator (enabled in `deploy/00-…`) |
| `openshift-monitoring` | Platform Prometheus, Thanos Querier, kube-state-metrics | Cluster Monitoring Operator |
| `openshift-keda` | Custom Metrics Autoscaler operator, KEDA operator, metrics apiserver, admission webhook | OLM (`deploy/02a-…/operator`) |
| `custom-metrics-adapter` | prometheus-adapter (option B only) | this repo (`deploy/02b-…`) |
| `hpa-demo-grafana` | Grafana Operator, Grafana instance, datasource, dashboard (option 3a) | OLM + this repo (`deploy/03-grafana`) |
| `openshift-cluster-observability-operator` | Cluster Observability Operator, Perses, the console plugin (option 3b). The `PersesDashboard` itself lives in `hpa-demo` | OLM + this repo (`deploy/03-perses`) |
| `hpa-demo-loadtest` | k6 Job and its script ConfigMap | this repo (`loadtest/`) |

Keeping the load generator in its own namespace means it can be created and torn down without
touching the system under test, and its own CPU use never appears in the app's metrics.

---

## 3. The application

`app/` is a Spring Boot 4.2 / Java 21 service. Its business logic is deliberately trivial (an
in-memory product catalog); everything interesting is in how it measures itself and how its
latency responds to load.

### 3.1 Request path

```mermaid
sequenceDiagram
  participant C as Client
  participant T as Tomcat (virtual thread)
  participant F as ResponseTimeMetricsFilter
  participant D as DispatcherServlet / ProductController
  participant S as CapacitySimulator
  participant R as ProductRepository
  participant M as Micrometer registry

  C->>T: GET /api/products/7
  T->>F: doFilterInternal
  F->>F: record start time, increment in-flight gauge
  F->>D: chain.doFilter
  D->>S: run(supplier)
  S->>S: rateEstimator.increment()
  S->>S: acquire semaphore permit (queue if none free)
  S->>S: sleep(base + perRps × currentRate ± jitter)
  S->>R: findById(7)
  R-->>S: Product
  S->>S: release permit
  S-->>D: Product
  D-->>F: response written (status 200)
  F->>F: decrement in-flight gauge, read route template
  F->>M: Timer(app.api.response.time, tags).record(elapsed)
  F-->>C: 200 OK
```

### 3.2 Recording the custom metric

`ResponseTimeMetricsFilter` (a `OncePerRequestFilter`, ordered near the front of the chain) is
the only place the custom metric is recorded.

- **Scope.** `shouldNotFilter` limits it to paths under `demo.metrics.path-prefix` (`/api/`) and
  excludes `demo.metrics.excluded-prefix` (`/api/admin/`). Actuator scrapes, health probes,
  Swagger UI and the admin knob therefore never influence the autoscaling signal.
- **What's timed.** Everything inside the filter: the simulator's queue wait and service time,
  controller logic, validation, and JSON serialization. That's the response time a client would
  see, minus network and router time.
- **Tags.** `method`, `uri`, `status`, `outcome`. `uri` is the matched route template
  (`HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE`, e.g. `/api/products/{id}`), never the raw
  path, which keeps the number of time series bounded. Requests that match no handler get
  `UNKNOWN`. If an exception escapes the chain while the response still says 2xx, the request is
  recorded as `500`.
- **Meter lookup.** `Timer.builder(...).register(registry)` is idempotent: Micrometer keys
  meters by name and tags and returns the existing timer after the first call, so the per-request
  cost is a map lookup and a few atomic updates.

A Micrometer `Timer` keeps no individual samples. Per tag combination it holds:

| State | Exposed as | Notes |
|---|---|---|
| count | `app_api_response_time_seconds_count` | monotonic counter |
| total time | `app_api_response_time_seconds_sum` | monotonic counter, seconds |
| SLO bucket counters | `app_api_response_time_seconds_bucket{le="…"}` | cumulative: 25, 50, 75, 100, 150, 200, 300, 500, 750 ms, 1, 2, 5, 10 s, +Inf |
| decaying max | `app_api_response_time_seconds_max` | gauge; rolls over a ~2 min window |

The SLO buckets are explicit and packed around the 200 ms target, so `histogram_quantile`
estimates are reasonably precise where they matter, and the series count stays small (14 buckets
per tag combination instead of the ~70 that `publishPercentileHistogram()` would add).

Gauges are different: `app_api_inflight_requests` wraps an `AtomicInteger`, and the
`app_simulation_*` gauges wrap functions. Nothing is stored; the value is read at scrape time.

### 3.3 Publishing

`micrometer-registry-prometheus` on the classpath makes Spring Boot auto-configure a
`PrometheusMeterRegistry`, and `management.endpoints.web.exposure.include` exposes it at
`/actuator/prometheus`. A scrape renders every meter in the Prometheus text format. Micrometer
converts `app.api.response.time` to `app_api_response_time_seconds_*`, adding the base unit.
The common tag `application="latency-api"` (`management.metrics.tags.application`) is added to
every series.

Each pod publishes only its own totals. There is no aggregation in the app; aggregation across
pods happens in PromQL.

### 3.4 The load model

To demonstrate autoscaling, latency has to rise with load and fall when replicas are added.
`CapacitySimulator` provides that:

```
serviceTime = baseLatencyMs + latencyPerRpsMs × λ_pod ± jitter
```

where `λ_pod` is the request rate this pod has received over the last
`rate-window-seconds` (5), measured by `RequestRateEstimator` (a ring of one-second buckets that
ignores the current, partial second). With the defaults (20 ms + 1 ms per req/s):

| req/s per pod | approx. response time |
|---|---|
| 50 | 70 ms |
| 100 | 120 ms |
| 180 | 200 ms (target) |
| 300 | 320 ms |

**Why linear?** The HPA assumes the metric is roughly inversely proportional to the replica
count (`desired = ceil(current × metric / target)`). With total load Λ spread over N pods,
`latency ≈ 20 + Λ/N`, which is close to that assumption. A realistic "fixed capacity then
queue" model (M/M/1-like) stays flat and then explodes at saturation; a proportional controller
facing that curve over-scales, sees latency collapse, scales in too far, saturates again, and
oscillates. Section 6.3 works through an example.

On top of the linear model a fair `Semaphore` (`max-concurrency`, 64) caps concurrent work per
pod. Above roughly 240 req/s per pod requests queue for a permit, adding real queueing delay. It
only applies far above the target, where it makes scale-up more aggressive, which is harmless.

A third knob, `cpu-work-ms` (default 0), adds a busy loop of real CPU work to every request,
so CPU usage tracks load. Only the `cpu-api` comparison app turns it on (section 14).

The simulator's settings are runtime-tunable per pod through `GET/PUT /api/admin/simulation`,
and exported as gauges (`app_simulation_request_rate`, `…_queue_depth`, `…_busy_workers`,
`…_max_concurrency`, `…_base_latency_milliseconds`).

### 3.5 Runtime configuration that matters for the demo

| Setting | Why |
|---|---|
| `spring.threads.virtual.enabled: true` | Each request runs on a virtual thread, so requests waiting in the simulator (sleeping or queued on the semaphore) don't exhaust Tomcat's 200-thread pool. Latency grows smoothly instead of the server refusing connections. |
| `server.tomcat.max-keep-alive-requests: 50` | Tomcat closes each keep-alive connection after 50 requests. Clients reconnect, so load re-balances onto newly added pods (the Service balances per connection). Because the server initiates the close, `TIME_WAIT` sockets land on the server rather than exhausting the load generator's ports. |
| `server.forward-headers-strategy: framework` | Honours the router's `X-Forwarded-*` headers so generated URLs (Swagger UI "Try it out") use `https://<route>`. |
| `server.shutdown: graceful` + `preStop` sleep 5 s | On scale-in the pod is removed from endpoints, keeps serving in-flight requests, then shuts down cleanly. |
| `management.endpoint.health.probes.enabled` | Exposes `/actuator/health/liveness` and `/readiness` for the probes. |

### 3.6 API surface

| Path | Purpose |
|---|---|
| `/api/products[/{id}]` | CRUD on the in-memory catalog (each pod has its own copy) |
| `/api/admin/simulation` | View/change the latency model on the pod that receives the call |
| `/swagger-ui.html`, `/v3/api-docs` | springdoc OpenAPI UI and spec (documents `/api/**` only) |
| `/actuator/prometheus`, `/actuator/metrics`, `/actuator/health/*` | Metrics and probes |

### 3.7 Container image

`app/Dockerfile` is a two-stage build on Red Hat UBI 9:

1. **Build** on `ubi9/openjdk-21` (has Maven): resolve dependencies in their own layer
   (`dependency:go-offline`), then `mvn package`. Changing source code doesn't re-download
   dependencies.
2. **Run** on `ubi9/openjdk-21-runtime`: copies only the fat JAR to `/deployments`. The image's
   `run-java.sh` entrypoint sizes the heap from the container memory limit
   (`JAVA_MAX_RAM_RATIO=70`) and `-XX:+ExitOnOutOfMemoryError` lets Kubernetes restart a pod
   that runs out of memory. Files are owned by group 0, so the image runs under OpenShift's
   `restricted-v2` SCC with an arbitrary UID.

---

## 4. Build and deployment

`deploy/01-app` (a Helm chart, installed into namespace `hpa-demo`; the same chart with
`values-{dev,qa,prod}.yaml` runs the CI/CD environments):

| Resource | Role |
|---|---|
| `BuildConfig` (Docker strategy, Binary source) | `oc start-build --from-dir=app` uploads the local `app/` folder and builds it with the Dockerfile inside the cluster. No external registry needed. |
| `ImageStream` | Receives the build output (`latency-api:latest`). `lookupPolicy.local` lets pods in the namespace reference it by short name. |
| `Deployment` | Runs the app. The `image.openshift.io/triggers` annotation rewrites the container image whenever the ImageStream tag moves, so a finished build rolls out automatically. |
| `Service` | Stable ClusterIP for in-cluster callers (the k6 Job) and the selector the ServiceMonitor uses. |
| `Route` | Edge-terminated TLS to the Service. `balance: roundrobin` and `disable_cookies` stop the router from pinning a client to one pod. |
| `ServiceMonitor` | Tells user-workload Prometheus to scrape the Service's pods (section 5). |

Deployment details that matter for autoscaling:

- **No `replicas` field.** The HPA owns the replica count. If the manifest set `replicas`, every
  `oc apply` or GitOps sync would reset it and fight the HPA.
- **`maxUnavailable: 0`.** Rollouts never drop below the replica count the HPA chose.
- **Requests and limits** (200m / 384Mi requested, 1 CPU / 512Mi limit). Requests drive
  scheduling; the HPA here doesn't use CPU, but the dashboard shows CPU per pod so you can tell
  whether latency is coming from the model or from throttling.
- **Startup probe** (up to ~2 min) holds liveness off while the JVM starts; the **readiness
  probe** keeps new pods out of the Service until they can serve. Until a pod is ready it gets no
  traffic, which is part of why scale-out takes 20–40 s to take effect.

---

## 5. Metric collection: OpenShift monitoring

### 5.1 User-workload monitoring

OpenShift runs two monitoring stacks:

- **Platform** (`openshift-monitoring`): cluster components, kube-state-metrics, cAdvisor and
  kubelet metrics.
- **User workload** (`openshift-user-workload-monitoring`): metrics from user projects,
  enabled by `enableUserWorkload: true` in `cluster-monitoring-config` (`deploy/00-…`).

Enabling user-workload monitoring starts a Prometheus Operator and a Prometheus (plus Thanos
Ruler) in `openshift-user-workload-monitoring`. That Prometheus watches `ServiceMonitor` and
`PodMonitor` objects in user namespaces.

### 5.2 From ServiceMonitor to samples

1. The ServiceMonitor selects Services labelled `app: latency-api` and names the port (`http`),
   path (`/actuator/prometheus`), interval (15 s) and timeout (10 s).
2. The Prometheus Operator turns it into scrape configuration. Prometheus discovers the
   Service's **endpoints** and scrapes each pod IP directly, bypassing Service load balancing,
   so every pod is scraped individually.
3. Each sample gets target labels: `namespace`, `service`, `pod`, `container`, `endpoint`,
   `job`, plus the app's own labels (`method`, `uri`, `status`, `application`, …). The `pod`
   label is what lets the prometheus-adapter map series to Pod objects; `service` is what the
   KEDA query filters on.
4. When a pod disappears (scale-in, rollout), its series stop and go stale. When a new pod
   appears, its counters start at zero. `rate()` and `increase()` handle both, so queries remain
   correct across scaling events.

### 5.3 Thanos Querier

Clients don't talk to either Prometheus directly. Thanos Querier in `openshift-monitoring` fans a
query out to the platform Prometheus replicas and the user-workload Prometheus (through its
Thanos sidecar), deduplicates the HA replicas, and returns one result. That's why one query can
mix app metrics (user workload) with kube-state-metrics (platform), as the dashboard does.

It exposes two ports, each behind an auth proxy:

| Port | Scope | Auth required | Used by |
|---|---|---|---|
| **9091** | All namespaces | Bearer token for a subject bound to `cluster-monitoring-view` | prometheus-adapter, Grafana, Perses, the console's Administrator view |
| **9092** ("tenancy") | One namespace, given by the `namespace` query parameter; `prom-label-proxy` injects `namespace="…"` into every selector | Bearer token allowed to `get pods` in that namespace | KEDA, the console's Developer view |

The 9092 path is why the KEDA setup only needs a namespace-scoped Role, not cluster-wide
monitoring access.

---

## 6. The HPA control loop

Both options end in a standard Kubernetes `HorizontalPodAutoscaler`, evaluated by the HPA
controller in `kube-controller-manager`. Understanding its algorithm explains most of the
demo's behaviour.

### 6.1 The algorithm

Every sync period (15 s by default) the controller:

1. Fetches the metric. For an **External** metric (option A) it calls `external.metrics.k8s.io`;
   for a **Pods** metric (option B) it calls `custom.metrics.k8s.io` and gets one value per pod.
2. Computes a ratio `r = current / target`. For Pods metrics, `current` is the average of the
   per-pod values. For External with `type: Value`, it's the single value. For External with
   `type: AverageValue`, it's the value divided by the current replica count.
3. If `|r − 1| ≤ 0.1` (the global tolerance), it does nothing. This dead band stops
   flapping around the target.
4. Otherwise `desired = ceil(currentReplicas × r)`, clamped to `[min, max]`.
5. Applies the `behavior` rules (6.2), then updates the Deployment's `spec.replicas`.

For Pods metrics the controller also handles pods without data. Pods that aren't ready yet, or
have no metric, are set aside. When scaling up they are counted as 0; when scaling down they are
counted as being at the target. This keeps the HPA from overreacting while new pods start.

### 6.2 Behaviour policies used here

```yaml
scaleUp:
  stabilizationWindowSeconds: 0          # act on the latest recommendation immediately
  selectPolicy: Max                      # whichever policy allows MORE change
  policies:
    - {type: Percent, value: 100, periodSeconds: 15}   # at most double every 15s
    - {type: Pods,    value: 2,   periodSeconds: 15}   # or +2 pods, if that's more
scaleDown:
  stabilizationWindowSeconds: 120        # use the HIGHEST recommendation from the last 2 min
  policies:
    - {type: Percent, value: 50, periodSeconds: 30}    # at most halve every 30s
```

- **Scale up fast:** at 1 replica the "+2 pods" policy wins (1 → 3); later "+100%" wins (3 → 6 → 10).
- **Scale down cautiously:** the stabilization window means a short dip in latency doesn't remove
  pods; only when every recommendation for two minutes is lower does the HPA scale in, and then
  by at most half per 30 s. The Kubernetes default window is 300 s; 120 s keeps the demo watchable.

### 6.3 Why latency is a tricky autoscaling signal

CPU and requests per second divide neatly by replica count, so the HPA's proportional formula
fits them. Latency doesn't necessarily:

- In a saturating system, latency is flat until capacity, then rises steeply. Worked example
  with 600 req/s and an M/M/1-style service: at 3 pods latency might be 2 s, so the HPA jumps to
  10 pods; at 10 pods latency drops to near the floor (say 40 ms), so the HPA recommends
  `ceil(10 × 40/200) = 2`; at 2 pods it saturates again. The scale-down window delays the cycle
  but doesn't remove it.
- With this demo's linear model at 600 req/s: 1 pod → ~620 ms → recommends 4; 4 pods → 150
  req/s each → ~170 ms → `r = 0.85`, outside the dead band, so it recommends `ceil(3.4) = 4`, and
  the HPA holds at 4. It converges.
- Latency can also rise for reasons replicas can't fix (a slow database, a downstream
  dependency). Scaling out then adds load to the bottleneck. See section 13.

### 6.4 What is scaled

The HPA writes `spec.replicas` on the Deployment through its `scale` subresource. The Deployment
controller creates or deletes pods; new pods pass the startup and readiness probes, join the
Service's endpoints, start receiving connections, and start publishing their own metric series.

---

## 7. Option A: Custom Metrics Autoscaler (KEDA)

The Custom Metrics Autoscaler is Red Hat's supported build of KEDA (`deploy/02a-…`).

### 7.1 Components

| Component | What it does |
|---|---|
| CMA operator (OLM) | Installs and manages KEDA from the `KedaController` resource |
| `keda-operator` | Watches `ScaledObject`s, creates and maintains an HPA for each, runs the scalers (here, Prometheus queries), handles activation and scale-to-zero |
| `keda-metrics-apiserver` | Registers `external.metrics.k8s.io` as an aggregated API. When the HPA asks for a value, it forwards the request to `keda-operator` over gRPC |
| `keda-admission` | Validating webhook; rejects bad ScaledObjects, e.g. a second autoscaler on the same Deployment |

### 7.2 From ScaledObject to HPA

```mermaid
sequenceDiagram
  participant HPA as HPA controller
  participant API as kube-apiserver
  participant KMS as keda-metrics-apiserver
  participant KO as keda-operator
  participant TQ as Thanos Querier :9092

  Note over KO: watches ScaledObject latency-api,<br/>creates HPA keda-hpa-latency-api<br/>(External metric, target Value 200)
  loop every 15s
    HPA->>API: GET external.metrics.k8s.io/.../s0-prometheus
    API->>KMS: (aggregated API)
    KMS->>KO: gRPC GetMetrics
    KO->>TQ: PromQL (bearer token, namespace=hpa-demo)
    TQ-->>KO: e.g. 312.4
    KO-->>KMS: 312.4
    KMS-->>HPA: 312400m
    HPA->>HPA: desired = ceil(replicas × 312.4/200)
  end
```

- `keda-operator` generates the HPA `keda-hpa-latency-api` from the ScaledObject's
  `minReplicaCount`, `maxReplicaCount`, `advanced.horizontalPodAutoscalerConfig.behavior` and
  triggers. Each trigger becomes one External metric, named by position and scaler type
  (typically `s0-prometheus`). You never edit this HPA directly; KEDA owns it.
- The HPA asks for the metric on its own 15 s sync. `pollingInterval` (15 s) is how often KEDA
  checks whether the scaler is **active**, which matters for scaling between 0 and 1 replica.
  With `minReplicaCount: 1` it only affects the ScaledObject's `ACTIVE` status.
- `ACTIVE=False` with no traffic is normal: the query returns 0, below the activation threshold.

### 7.3 The trigger

```yaml
type: prometheus
metricType: Value
metadata:
  serverAddress: https://thanos-querier.openshift-monitoring.svc.cluster.local:9092
  namespace: hpa-demo
  authModes: bearer
  threshold: "200"
  query: >-
    ( 1000 * sum(rate(app_api_response_time_seconds_sum{namespace="hpa-demo",service="latency-api"}[1m]))
      / clamp_min(sum(rate(app_api_response_time_seconds_count{namespace="hpa-demo",service="latency-api"}[1m])), 0.001)
    ) or vector(0)
```

- **The query** is the request-weighted average response time across all pods over the last
  minute, in ms. Summing before dividing weights busy pods more than idle ones, which is what a
  client would experience.
- **`clamp_min(..., 0.001)`** avoids dividing by zero (NaN) when there's no traffic, and
  **`or vector(0)`** returns 0 when the series doesn't exist yet (no requests since startup).
- **`metricType: Value`** makes the HPA compare the number as-is:
  `desired = ceil(current × value / 200)`. The default, `AverageValue`, would divide the value by
  the replica count first, which is right for totals like "total req/s" but wrong for an average
  latency: it would make latency look lower the more pods there are.
- **Authentication.** `TriggerAuthentication` passes `bearerToken` and `ca` from the
  `thanos-token` Secret (a service-account token for the `thanos` SA). The `thanos-metrics-reader`
  Role grants exactly what the 9092 proxy checks.

---

## 8. Option B: prometheus-adapter

Option B (`deploy/02b-…`) shows the generic Kubernetes path: a **custom metrics API** that a
plain `autoscaling/v2` HPA can consume with `type: Pods`. It's community software and not
supported by Red Hat on OpenShift.

### 8.1 How an aggregated metrics API works

```mermaid
flowchart LR
  hpa["HPA controller"] -->|"GET /apis/custom.metrics.k8s.io/v1beta2/<br/>namespaces/hpa-demo/pods/*/app_api_response_time_avg_ms"| api["kube-apiserver"]
  api -->|"APIService v1beta1/v1beta2.custom.metrics.k8s.io<br/>→ Service prometheus-adapter:443"| pa["prometheus-adapter"]
  pa -->|"PromQL :9091<br/>SA token, cluster-monitoring-view"| tq["Thanos Querier"]
```

- The **`APIService`** objects tell the API server to proxy the `custom.metrics.k8s.io` group to
  the adapter's Service. The `service.beta.openshift.io/inject-cabundle` annotation has the
  service-ca operator inject the CA, so the API server trusts the adapter's certificate.
- The **Service** annotation `serving-cert-secret-name` makes the service-ca operator issue that
  serving certificate into `prometheus-adapter-tls`.
- **RBAC.** `system:auth-delegator` and `extension-apiserver-authentication-reader` let the
  adapter authenticate and authorize callers through the main API server. A resource-reader role
  lets it map labels to namespaces and pods. `cluster-monitoring-view` lets it query Thanos on
  9091. `hpa-controller-custom-metrics` lets the HPA controller read the new API.

On a standard OpenShift cluster this API group is free: platform monitoring serves only
`metrics.k8s.io` (resource metrics) and KEDA serves `external.metrics.k8s.io`.

### 8.2 The adapter rule

```yaml
- seriesQuery: 'app_api_response_time_seconds_count{namespace!="",pod!=""}'
  resources:
    overrides:
      namespace: {resource: "namespace"}
      pod: {resource: "pod"}
  name:
    matches: "^app_api_response_time_seconds_count$"
    as: "app_api_response_time_avg_ms"
  metricsQuery: |
    1000 * sum(rate(app_api_response_time_seconds_sum{<<.LabelMatchers>>}[1m])) by (<<.GroupBy>>)
    / clamp_min(sum(rate(app_api_response_time_seconds_count{<<.LabelMatchers>>}[1m])) by (<<.GroupBy>>), 0.001)
```

- **Discovery.** Every `metrics-relist-interval` (1 m) the adapter runs `seriesQuery` to learn
  which metrics exist and which namespaces and pods they belong to.
- **Mapping.** `resources.overrides` ties the `namespace` and `pod` labels to Kubernetes
  resources, so the metric can be requested for pods.
- **Naming.** `name` publishes the series under a new name, `app_api_response_time_avg_ms`.
- **Query.** At request time the adapter fills `<<.LabelMatchers>>` (e.g.
  `namespace="hpa-demo",pod=~"latency-api-abc|latency-api-def"`) and `<<.GroupBy>>` (`pod`) and
  returns one value per pod.

The HPA uses `type: Pods` with `averageValue: "200"`, so it averages the per-pod values and
applies the algorithm in 6.1, including the not-ready and missing-metric rules. The averaging
differs slightly from option A: each pod counts equally regardless of its traffic, instead of
being weighted by request count. With even load balancing the results are nearly identical.

The rule also exposes `app_api_requests_per_second` per pod, which you could add as a second
HPA metric (the HPA takes the highest recommendation across metrics).

---

## 9. Dashboards: Grafana and Perses

The repo offers the same dashboard two ways, and both can run at once:

- **Grafana** (`deploy/03-grafana`, section 9.1): a separate Grafana instance with its own Route
  and login, run by the community Grafana Operator.
- **Perses** (`deploy/03-perses`, section 9.3): the dashboard appears inside the OpenShift console,
  run by Red Hat's Cluster Observability Operator. The app team only ships a `PersesDashboard`.

### 9.1 Grafana

`deploy/03-grafana` installs the community Grafana Operator (v5) and declares everything else
as custom resources:

| CR | What it produces |
|---|---|
| `Grafana grafana` | Deployment `grafana-deployment`, Service, edge Route. Labelled `dashboards: hpa-demo`. Pinned to `version: 12.2.0` (see below). Admin login read from the `grafana-admin` Secret. |
| `GrafanaDatasource thanos-querier` | Prometheus-type datasource `OpenShift Thanos` (uid `openshift-thanos`) pointing at Thanos Querier :9091. `valuesFrom` copies the `grafana-thanos-reader` service-account token into the `Authorization: Bearer …` header. Re-synced every minute. |
| `GrafanaDashboard latency-api` | The dashboard JSON, loaded from a ConfigMap the chart builds from `dashboards/*.json`. Re-synced every minute. |

Each CR selects its Grafana with `instanceSelector: {matchLabels: {dashboards: hpa-demo}}`.
The operator reconciles them by calling Grafana's HTTP API with the admin credentials.

Operational details learned the hard way:

- **Ephemeral storage.** The default Grafana Deployment has no persistent volume; its SQLite
  database lives in an `emptyDir`. Every new Grafana pod starts empty, and the operator
  re-creates the datasource and dashboard on its next resync. The 1-minute `resyncPeriod`
  keeps that gap short.
- **Admin password.** Grafana only applies `GF_SECURITY_ADMIN_PASSWORD` when it first creates
  its database. Changing the Secret takes effect on the next new pod (which, with ephemeral
  storage, is any restart). If the operator and Grafana disagree on the password, the operator
  logs `failed to authenticate with instance` and stops syncing.
- **Version pin.** Grafana 13.x installs its core datasource plugins (Prometheus, Loki, …) into
  `/usr/share/grafana/data/plugins-bundled/` at startup. The operator runs Grafana with a
  read-only root filesystem, so that fails and the Prometheus plugin is never registered
  ("Plugin not registered", "Data source not found"). 12.x has these plugins built in.

### 9.2 The Grafana dashboard

The dashboard (`deploy/03-grafana/instance/dashboards/latency-api-dashboard.json`) has four
variables: `datasource`, `namespace` and `pod` (both filled from kube-state-metrics, so they
work before any app traffic), and `target_ms`, which draws the HPA target line.

| Row | Panels | Data source |
|---|---|---|
| Autoscaling overview | Ready replicas, HPA desired, HPA input metric, p95, req/s, 5xx % | app metric + kube-state-metrics |
| (charts) | Avg response time vs target (overall + per pod); replicas ready vs desired vs min/max | same; scaling events as annotations |
| Custom metric | Percentiles, req/s per pod (stacked), by endpoint and status, avg by endpoint, in-flight and queued, simulated per-pod rate, built-in vs custom timer | `app_api_*`, `app_simulation_*`, `http_server_requests_*` |
| JVM & container | Container CPU, heap, GC pause, threads, process CPU, working set | cAdvisor + Micrometer JVM binders |

### 9.2.1 The namespace overview dashboard

A second dashboard, *HPA Demo - Namespace Overview*, covers every app in a namespace, generated
for both Grafana and Perses by `scripts/dashboards/gen_namespace_dashboard.py`. It avoids anything
demo-specific, so it works for any namespace:

| Section | Source | Joined on `app` by |
|---|---|---|
| Apps, pods, HPAs, HPAs at max | kube-state-metrics | `deployment` / `horizontalpodautoscaler` labels |
| Request rate, average and p95 latency, 5xx % | Spring Boot's `http_server_requests_seconds` (actuator excluded) | the `service` label the ServiceMonitor adds |
| CPU, CPU % of request, memory, restarts | cAdvisor and kube-state-metrics pod series | the pod name, `<deployment>-<hash>-<suffix>` |

Every query copies its grouping label into `app` with `label_replace`, so the Grafana table can
merge one row per app across all those sources. The pod-name mapping covers Deployment pods only;
StatefulSet or bare pods don't appear in the resource panels. Apps that aren't Spring Boot, or
don't have a ServiceMonitor, appear in the scaling and resource panels but not the traffic ones.

### 9.2.2 Per-app dashboards

`scripts/dashboards/gen_app_dashboards.py` generates one dashboard per demo app, for Grafana and
Perses. They share a layout so you can flip between them; only the *scaling signal* section
differs, because that's where the apps differ:

| Dashboard | Scaling-signal panels |
|---|---|
| latency-api · Response-time HPA | Average latency vs 200 ms (overall, per pod); the app's own per-pod req/s, which drives its latency |
| concurrency-api · Concurrency HPA | Requests in progress per pod vs 10; the total KEDA queries against target × ready pods; Little's-law concurrency vs the sampled in-flight gauge |
| cpu-api · CPU HPA | CPU % of request vs 70 (overall, per pod); used vs requested cores; CFS throttling per pod |

Each dashboard opens with a short note on how the app scales (Grafana only) and an overview: ready
and desired replicas, the scaling signal against its target, req/s, average latency and 5xx %.
Then come replicas against min/max, per-pod request rate, latency percentiles, requests by endpoint,
and JVM and container panels. A **Pod** dropdown narrows everything to selected pods.

### 9.3 Perses in the OpenShift console

`deploy/03-perses` shows the same dashboard without Grafana, using Red Hat's Cluster
Observability Operator (COO). It has been run end to end on a cluster with COO serving
`perses.dev/v1alpha2`.

```mermaid
flowchart LR
  user["Console user<br/>Observe → Dashboards (Perses)"] --> plugin["monitoring console plugin<br/>(UIPlugin)"]
  plugin --> perses["Perses<br/>openshift-cluster-observability-operator"]
  dash["PersesDashboard latency-api<br/>namespace hpa-demo"] -. "synced by the Perses operator" .-> perses
  gds["PersesGlobalDatasource<br/>thanos-querier-global-datasource"] -. synced .-> perses
  perses -- "PromQL :9091, service-CA TLS" --> tq["Thanos Querier"]
```

| Piece | API | Scope | Owner | Role |
|---|---|---|---|---|
| COO (`cluster-observability-operator`) | OLM | cluster | platform team | Manages UI plugins, the Perses operator and the Perses instance |
| `UIPlugin monitoring`, `type: Monitoring`, `monitoring.perses.enabled` | `observability.openshift.io/v1alpha1` | cluster | platform team | Adds **Observe → Dashboards (Perses)** to the console |
| `PersesGlobalDatasource thanos-querier-global-datasource` | `perses.dev/v1alpha2` | cluster | platform team | Default Prometheus datasource for every project |
| `PersesDashboard latency-api` | `perses.dev/v1alpha2` | `hpa-demo` | app team | The dashboard; each namespace is a Perses project |

Notes from running it:

- **The datasource is needed.** Enabling Perses creates one Thanos datasource,
  `accelerators-thanos-querier-datasource`. It is a project-scoped `PersesDatasource` in
  `openshift-cluster-observability-operator`, so only dashboards in that project can use it.
  `thanos-global-datasource.yaml` copies its settings into a cluster-wide
  `PersesGlobalDatasource`: Thanos Querier on 9091, TLS verified with the service CA at
  `/ca/service-ca.crt`, and a `<name>-secret` reference that the Perses operator generates.
- **Credentials.** The datasource carries no token of its own, so queries appear to run as the
  logged-in console user. A user without `cluster-monitoring-view` may see empty panels on 9091.
  Test with a non-admin user before relying on it.
- **Status.** A new `PersesDashboard` reports `Available=Unknown`, "Starting reconciliation", for a
  few seconds, then `Available=True`. A `Degraded` condition means Perses rejected part of the spec;
  the Perses operator's log names the field.
- **The panels.** `persesdashboard.yaml` was generated from the Grafana dashboard's queries: 18
  panels in three collapsible groups, with the same `namespace`, `pod` and `target_ms` variables.
  It leaves out Grafana-only features (scaling-event annotations, stacked areas) and three of the
  JVM panels.

How it differs from the Grafana option:

- **No second login or shared token.** Users stay in the console, and the dashboard list is
  filtered by OpenShift RBAC. COO installs `persesdashboard-{viewer,editor}-role` and
  `persesdatasource-{viewer,editor}-role`, which a RoleBinding scopes to a namespace.
- **The app team only ships a resource.** No instance, Secret, storage or version pin to manage,
  which removes all three Grafana problems in section 9.1.
- **Dashboards as code.** `PersesDashboard` (`perses.dev/v1alpha2`) nests the Perses dashboard
  spec under `spec.config`: `display`, `duration`, `variables`, `panels` (a map of id → panel)
  and `layouts` (grids whose items `$ref` panels). Panels that name no datasource use the default
  Prometheus datasource.
- **Trade-offs:** fewer panel types and plugins than Grafana, and Grafana alerts don't migrate;
  alerts belong in OpenShift Alerting as `PrometheusRule`s. Check the support status for your COO
  version, because it shipped first as a Technology Preview.

## 10. The load-test bench

`loadtest/` is independent of the app: a k6 script, a Helm chart that runs it as a Job in
`hpa-demo-loadtest`, and helper scripts.

### 10.1 Open model load

`hpa-ramp.js` uses k6's `ramping-arrival-rate` executor: k6 starts iterations at the
configured rate whether or not earlier ones have finished, adding virtual users (VUs, up to
`MAX_VUS`) as needed. This is an **open model**, like real users who don't wait for each
other. A closed model (a fixed number of VUs in a loop) slows down when the app slows down,
which hides the latency the HPA is supposed to react to.

Stages, as fractions of `PEAK_RPS`: baseline (≈1/12) for 1 m → 33% → 66% → 100% (3 m each) →
hold 5 m → drop to baseline over 1 m → hold baseline 5 m to watch scale-in. Requests are split
60% `GET /api/products/{id}`, 30% `GET /api/products?q=…`, 10% `POST /api/products`.

With `TARGETS` (several base URLs), each app gets its own scenario with the same stages, tagged
with the app's name, so the comparison apps receive identical load; `PEAK_RPS` is per app.
`run-in-cluster.sh` targets every demo app that has a Service in `hpa-demo`.

VUs needed ≈ arrival rate × response time. At 1500 req/s and 600 ms that's 900 VUs, so raise
`MAX_VUS` for high peaks or k6 reports `dropped_iterations`.

### 10.2 Connections and load balancing

A Kubernetes Service (kube-proxy / OVN) balances **connections**, not requests. With long-lived
keep-alive connections, pods added by the HPA would receive no traffic from existing clients.
Two settings handle this:

- k6 reuses connections (the default), and
- the app closes each connection after 50 requests (`max-keep-alive-requests`), so clients
  reconnect regularly and the new connections spread across all ready pods.

Opening a fresh connection per request instead (`NEW_CONNECTION_PER_ITERATION=true`) also
spreads load, but the client closes every connection, and each closed socket holds a local port
in `TIME_WAIT` for 60 s. With every connection going to the same ClusterIP:port, about 28,000
local ports allow roughly 470 new connections per second; above that k6 fails with
`connect: cannot assign requested address`.

### 10.3 Helpers

| Script | Purpose |
|---|---|
| `run-in-cluster.sh` | Renders the chart with `helm template` (`PEAK_RPS`, durations, `BASE_URL` as values), recreates the Job, streams logs |
| `run-local.sh` | Runs the same script from a workstation against the Route (local k6, or the k6 container via podman/docker) |
| `watch-hpa.sh` | Refreshing view of the HPA, its current metric value, pods, and rescale events |
| `scripts/verify-metrics.sh` | Checks each hop: app endpoint → scrape → Thanos → metrics API → HPA |

---

## 11. End-to-end timing

How long after a load change does the replica count respond?

| Stage | Typical delay |
|---|---|
| App's own rate window (latency model reacts) | ~5 s |
| Next Prometheus scrape | 0–15 s |
| `rate(...[1m])` reflects the new level | ~30–60 s to settle |
| HPA sync (and KEDA query) | 0–15 s |
| Pod scheduling, image pull, JVM start, readiness | ~20–40 s |
| New connections reach the new pod | seconds (keep-alive cap) |

So expect roughly **1–2 minutes** from a step in load to latency coming back toward target,
and at least 2 minutes (the scale-down window) plus a few 30-second steps to scale in. Shorter
`rate()` windows and scrape intervals make it faster but noisier.

---

## 12. Security and RBAC

| Identity | Permissions | Why |
|---|---|---|
| `hpa-demo/thanos` SA | Role `thanos-metrics-reader`: `get pods`; `get/list/watch pods,nodes` in `metrics.k8s.io` (namespace only) | KEDA queries Thanos :9092 for `hpa-demo` only |
| `custom-metrics-adapter/prometheus-adapter` SA | `system:auth-delegator`; `extension-apiserver-authentication-reader` (kube-system); read namespaces, pods, services, nodes; `cluster-monitoring-view` | Run as an aggregated API server and query Thanos :9091 |
| `kube-system/horizontal-pod-autoscaler` SA | `custom-metrics-server-resources` (read `custom.metrics.k8s.io`) | HPA controller reads the adapter's API |
| `hpa-demo-grafana/grafana-thanos-reader` SA | `cluster-monitoring-view` | Grafana reads app and platform metrics (kube-state-metrics, cAdvisor) |
| Console users of Perses | `persesdashboard-{viewer,editor}-role`, `persesdatasource-viewer-role` via RoleBinding in `hpa-demo` (`deploy/03-perses/rbac-example.yaml`); `cluster-monitoring-view` to see data on 9091 | See and edit the dashboard in their project only |

All workloads run under `restricted-v2`: non-root, no privilege escalation, all capabilities
dropped, `RuntimeDefault` seccomp.

Demo shortcuts to fix before production use:

- `/actuator/*`, Swagger UI and `/api/admin/simulation` are reachable through the Route. Move
  actuator to a separate `management.server.port` that only the ServiceMonitor uses, and remove
  or protect the admin endpoint.
- The Grafana admin password is committed in the repo. Create the Secret out-of-band or use
  OpenShift OAuth in front of Grafana.
- The Grafana datasource uses `tlsSkipVerify`. Mount the service CA instead.
- The Grafana and adapter tokens have cluster-wide monitoring read. For Grafana, a
  namespace-scoped token against 9092 would be enough if it only needs this app.

---

## 13. Design decisions and production considerations

| Decision | Reason | Production thought |
|---|---|---|
| Custom filter-based timer instead of only `http.server.requests` | Full control of name, tags, buckets and which paths count | Fine to scale on `http_server_requests_seconds` instead; filter on `uri` to exclude actuator |
| Average latency (`rate(sum)/rate(count)`) as the HPA input | Smooth, cheap, proportional to load in this model | Real services: prefer req/s or concurrency per pod as the primary signal, and keep latency as a secondary metric or an alert. Percentiles (p95) react to outliers and are noisy for scaling. |
| KEDA as the recommended option | Supported by Red Hat, namespace-scoped auth, no aggregated API to run | Same |
| `metricType: Value` | Latency is an average, not a total | Use `AverageValue` for totals like req/s |
| Linear latency model | Makes the proportional HPA converge | Real latency curves saturate; combine with CPU or req/s metrics, lean on stabilization windows, and set sensible `maxReplicas` |
| Short windows (15 s scrape, 1 m rate, 120 s scale-down) | Demo needs visible reactions within minutes | Longer windows avoid flapping on noisy traffic |
| Ephemeral Grafana | Zero setup | Add a PVC or use an external database; or use Perses in the console (9.3) |
| Two dashboard options | Grafana is familiar everywhere; Perses keeps users in the console with OpenShift RBAC | Platform team owns the instance and datasource either way; app teams ship only dashboard resources through GitOps |
| In-memory data per pod | No dependencies | Any real state needs an external store, or scaling gives inconsistent reads |

Two caveats apply to latency-based scaling in general:

1. **Scaling only helps when the bottleneck is in the scaled pods.** If latency comes from a
   database or a downstream service, adding replicas adds more load to that bottleneck and can
   make things worse. Watch CPU per pod and dependency latency alongside the HPA.
2. **Cold-start costs land on the metric.** New JVMs are slow for their first requests, so the
   average can briefly rise right after a scale-out. Readiness gating and the 0.1 tolerance
   absorb most of it.

---

## 14. Comparing three scaling signals

The same image also runs as two more Deployments in `hpa-demo`. All three get identical load
from k6, and each scales on a different signal, which makes the trade-offs visible on one
dashboard.

```mermaid
flowchart LR
  k6["k6: same profile<br/>per app"] --> la["latency-api"]
  k6 --> ca["concurrency-api"]
  k6 --> cp["cpu-api"]
  la -- "avg response time<br/>(Thanos, :9092)" --> k1["KEDA<br/>metricType: Value, 200"]
  ca -- "requests in progress<br/>(Thanos, :9092)" --> k2["KEDA<br/>metricType: AverageValue, 10"]
  cp -- "pod CPU<br/>(metrics.k8s.io)" --> h3["HPA<br/>Utilization 70%"]
  k1 --> hpa1["HPA keda-hpa-latency-api"]
  k2 --> hpa2["HPA keda-hpa-concurrency-api"]
```

| | `latency-api` | `concurrency-api` | `cpu-api` |
|---|---|---|---|
| Simulation | 20 ms + 1 ms per req/s per pod | constant ~100 ms | 5 ms + ~3 ms busy CPU work |
| CPU request | 200m | 200m | 500m |
| Signal | `1000 × sum(rate(_sum)) ÷ sum(rate(_count))` | `sum(rate(_sum[1m]))` | CPU used ÷ CPU requested |
| Source | Thanos :9092 via KEDA | Thanos :9092 via KEDA | resource metrics API |
| HPA metric type | External, `Value` | External, `AverageValue` | Resource, `Utilization` |
| Desired replicas | `ceil(n × ms ÷ 200)` | `ceil(total ÷ 10)` | `ceil(n × util ÷ 70)` |
| Manifests | `01-app/templates/autoscaling/scaledobject.yaml` | `…/scaledobject-concurrency.yaml` | `…/cpu-hpa.yaml` |

All three HPAs share min/max (1/10) and the behaviour policies of section 6.2, so differences
come from the signals alone.

### 14.1 Concurrency from Little's law

Little's law says the average number of requests in a system equals arrival rate × time each
spends there. Summed over a window, `app_api_response_time_seconds_sum` grows by exactly the
time spent serving requests, so

```promql
sum(rate(app_api_response_time_seconds_sum{service="concurrency-api"}[1m]))
```

is "seconds of serving per second", which is the average number of requests in progress across
all pods. It needs no new metric, and unlike the `app_api_inflight_requests` gauge it's an average
over the minute rather than a value sampled at scrape time.

Concurrency adds up across pods, so `metricType: AverageValue` is right: the HPA divides the total
by the replica count and aims for 10 per pod. That's `desired = ceil(total ÷ 10)`, proportional to
load by construction, so it converges without the care section 6.3 describes for latency.

`concurrency-api`'s response time stays at about 100 ms however busy it is. A latency HPA would
never scale it, yet it needs more pods as load grows. It's the most common real-world case:
services that don't slow down until they suddenly fall over.

### 14.2 CPU, the standard baseline

`cpu-api` uses an ordinary `autoscaling/v2` HPA with a `Resource` metric. No KEDA, no Prometheus
query: the HPA reads pod CPU from `metrics.k8s.io`, which OpenShift serves out of the box.

- **Utilisation is relative to the request.** `averageUtilization: 70` means 70% of the pod's CPU
  *request* (500m), so 350m per pod on average. The limit (1 CPU) only caps bursts.
- **It only tracks load when requests cost CPU.** `cpu-api` burns ~3 ms of CPU per request on
  purpose. `latency-api` and `concurrency-api` mostly sleep, so a CPU HPA on them would barely move,
  like any I/O-bound service waiting on a database.
- **Its pod count depends on the hardware.** The same req/s needs more pods on slower nodes or
  heavier requests, so CPU targets need re-tuning as code and infrastructure change.
- **Start-up noise.** JVM start-up burns CPU. The HPA leaves out pods that aren't ready, but a burst
  just after readiness can nudge it up; the scale-down window absorbs that.

### 14.3 What to look for during the load test

| Moment | latency-api | concurrency-api | cpu-api |
|---|---|---|---|
| First ramp step | Latency rises gradually; may not cross 200 ms | Concurrency per pod crosses 10 early; scales first | CPU crosses 70% at moderate load |
| Peak | Settles ~4 pods, ~170 ms | Settles ~6 pods, ~10 in progress per pod, latency still ~100 ms | Settles ~5–7 pods |
| What users feel | Latency spikes until pods arrive | Flat latency throughout | Latency mostly flat until CPU saturates |
| Scale-in | Same 2-minute window and halving for all three | | |

### 14.4 Which to use

| Signal | Strengths | Weaknesses | Good fit |
|---|---|---|---|
| Latency | Measures what users feel; target is an SLO | Not proportional to load; rises for reasons pods can't fix (a slow database) | Secondary signal or alert; services whose slowness is CPU or thread bound in the pod |
| Concurrency | Proportional to load; works for I/O-bound services; no tuning per hardware | Needs a per-pod capacity number (10 here) | Primary signal for request/response APIs (Knative's default) |
| CPU | No custom metrics or extra components; supported everywhere | Blind to I/O-bound work; depends on CPU requests and hardware; JVM warm-up noise | CPU-bound services; a safety net next to another signal |

These can be combined. A ScaledObject can list several triggers, for example concurrency plus
CPU, and the HPA takes the highest recommendation of all of them.

