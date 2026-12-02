"""Generate deploy/03-perses/dashboard/persesdashboard.yaml (PersesDashboard, perses.dev/v1alpha2).

  python3 scripts/dashboards/gen_perses_dashboard.py deploy/03-perses/dashboard/persesdashboard.yaml

Mirrors the Grafana dashboard's panels. Panels use no explicit datasource, so Perses
uses the default Prometheus datasource (the Thanos Querier global datasource).
"""
import sys
import yaml

SEL = 'namespace="$namespace", service="$app", pod=~"$pod"'
APPS = 'latency-api|concurrency-api|cpu-api'
C_SEL = 'namespace="$namespace", service=~"' + APPS + '"'
API = "app_api_response_time_seconds"
AVG_ALL = (f"1000 * sum(rate({API}_sum{{{SEL}}}[1m])) / "
           f"clamp_min(sum(rate({API}_count{{{SEL}}}[1m])), 0.001)")
AVG_POD = (f"1000 * sum by (pod) (rate({API}_sum{{{SEL}}}[1m])) / "
           f"clamp_min(sum by (pod) (rate({API}_count{{{SEL}}}[1m])), 0.001)")
RPS_ALL = f"sum(rate({API}_count{{{SEL}}}[1m]))"
HPA_SEL = 'namespace="$namespace", horizontalpodautoscaler=~".*$app"'


def q(p):
    return f"1000 * histogram_quantile({p}, sum by (le) (rate({API}_bucket{{{SEL}}}[1m])))"


def query(expr, legend=None):
    spec = {"query": expr}
    if legend:
        spec["seriesNameFormat"] = legend
    return {"kind": "TimeSeriesQuery",
            "spec": {"plugin": {"kind": "PrometheusTimeSeriesQuery", "spec": spec}}}


def stat(name, expr, unit="decimal", desc=None):
    display = {"name": name}
    if desc:
        display["description"] = desc
    return {"kind": "Panel", "spec": {
        "display": display,
        "plugin": {"kind": "StatChart", "spec": {
            "calculation": "last-number",
            "format": {"unit": unit},
        }},
        "queries": [query(expr)],
    }}


def ts(name, queries, unit="decimal", desc=None):
    display = {"name": name}
    if desc:
        display["description"] = desc
    return {"kind": "Panel", "spec": {
        "display": display,
        "plugin": {"kind": "TimeSeriesChart", "spec": {
            "legend": {"position": "bottom"},
            "yAxis": {"format": {"unit": unit}, "min": 0},
        }},
        "queries": [query(e, l) for e, l in queries],
    }}


panels = {}
layouts = []


def group(title, items):
    """items: list of (panel_id, panel, width, height); placed left-to-right, wrapping at 24."""
    x = y = row_h = 0
    grid_items = []
    for pid, panel, w, h in items:
        if x + w > 24:
            x, y, row_h = 0, y + row_h, 0
        panels[pid] = panel
        grid_items.append({"x": x, "y": y, "width": w, "height": h,
                           "content": {"$ref": f"#/spec/panels/{pid}"}})
        x += w
        row_h = max(row_h, h)
    layouts.append({"kind": "Grid", "spec": {
        "display": {"title": title, "collapse": {"open": True}},
        "items": grid_items,
    }})


C_READY = 'sum by (deployment) (kube_deployment_status_replicas_ready{namespace="$namespace", deployment=~"' + APPS + '"})'
group("Compare apps: three autoscaling signals", [
    ("cmpReplicas", ts("Ready replicas per app", [(C_READY, "{{deployment}}")], "decimal",
        "Same load on all three apps; each scales on a different signal."), 8, 8),
    ("cmpLatency", ts("Avg response time per app", [
        (f"1000 * sum by (service) (rate({API}_sum{{{C_SEL}}}[1m])) / clamp_min(sum by (service) (rate({API}_count{{{C_SEL}}}[1m])), 0.001)", "{{service}}"),
        ("vector($target_ms)", "latency-api target"),
    ], "milliseconds", "latency-api scales on this. concurrency-api stays near 100 ms whatever the load."), 8, 8),
    ("cmpRate", ts("Request rate per app (req/s)", [
        (f"sum by (service) (rate({API}_count{{{C_SEL}}}[1m]))", "{{service}}"),
    ]), 8, 8),
    ("cmpConcurrency", ts("Requests in progress per pod", [
        (f"sum by (service) (rate({API}_sum{{{C_SEL}}}[1m])) / on (service) group_left() "
         'label_replace(' + C_READY + ', "service", "$1", "deployment", "(.*)")', "{{service}}"),
        ("vector(10)", "concurrency-api target"),
    ], "decimal", "Little's law: time spent per second = average requests in progress. concurrency-api scales on this (KEDA AverageValue)."), 8, 8),
    ("cmpCpu", ts("CPU, % of request", [
        ('100 * sum by (container) (rate(container_cpu_usage_seconds_total{namespace="$namespace", container=~"' + APPS + '"}[1m])) / '
         'sum by (container) (kube_pod_container_resource_requests{namespace="$namespace", resource="cpu", container=~"' + APPS + '"})', "{{container}}"),
        ("vector(70)", "cpu-api target"),
    ], "percent", "CPU as a percentage of the pods' CPU requests, the measure a CPU HPA uses. cpu-api scales on this."), 8, 8),
    ("cmpDesired", ts("HPA desired replicas", [
        ('max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_desired_replicas{namespace="$namespace"})', "{{horizontalpodautoscaler}}"),
    ]), 8, 8),
])

group("Selected app: autoscaling overview", [
    ("readyReplicas", stat("Ready replicas",
        'sum(kube_deployment_status_replicas_ready{namespace="$namespace", deployment="$app"})'), 4, 4),
    ("desiredReplicas", stat("HPA desired replicas",
        f"max(kube_horizontalpodautoscaler_status_desired_replicas{{{HPA_SEL}}})"), 4, 4),
    ("avgLatency", stat("Avg response time (HPA metric)", AVG_ALL, "milliseconds",
        "Request-weighted average of app_api_response_time_seconds over 1m: the value the autoscaler compares to the target."), 4, 4),
    ("p95Latency", stat("p95 response time", q(0.95), "milliseconds"), 4, 4),
    ("requestRate", stat("Request rate (req/s)", RPS_ALL), 4, 4),
    ("errorRate", stat("Error rate (5xx)",
        f'100 * sum(rate({API}_count{{{SEL}, status=~"5.."}}[1m])) / clamp_min({RPS_ALL}, 0.001)', "percent"), 4, 4),
    ("latencyVsTarget", ts("Avg response time (custom metric) vs HPA target", [
        (AVG_ALL, "all pods (HPA input)"),
        (AVG_POD, "{{pod}}"),
        ("vector($target_ms)", "HPA target"),
    ], "milliseconds", "Per-pod and overall average response time. The HPA aims to keep the overall value at the target."), 12, 8),
    ("replicas", ts("Replicas: ready vs HPA desired vs min/max", [
        ('sum(kube_deployment_status_replicas_ready{namespace="$namespace", deployment="$app"})', "ready"),
        (f"max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_desired_replicas{{{HPA_SEL}}})", "desired ({{horizontalpodautoscaler}})"),
        (f"max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_max_replicas{{{HPA_SEL}}})", "max"),
        (f"max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_min_replicas{{{HPA_SEL}}})", "min"),
    ], "decimal", "kube-state-metrics series for the selected app. KEDA's HPAs are keda-hpa-<app>; cpu-api's is cpu-api."), 12, 8),
])

group("Custom metric: app_api_response_time_seconds", [
    ("percentiles", ts("Response time percentiles", [
        (q(0.5), "p50"), (q(0.95), "p95"), (q(0.99), "p99"), (AVG_ALL, "mean"),
    ], "milliseconds", "Estimated from the timer's SLO histogram buckets (25 ms to 10 s)."), 12, 8),
    ("ratePerPod", ts("Request rate per pod (req/s)", [
        (f"sum by (pod) (rate({API}_count{{{SEL}}}[1m]))", "{{pod}}"),
    ], "decimal", "Watch load spread onto new pods as the HPA scales out."), 12, 8),
    ("rateByEndpoint", ts("Request rate by endpoint and status (req/s)", [
        (f"sum by (method, uri, status) (rate({API}_count{{{SEL}}}[1m]))", "{{method}} {{uri}} {{status}}"),
    ]), 12, 8),
    ("latencyByEndpoint", ts("Avg response time by endpoint", [
        (f"1000 * sum by (method, uri) (rate({API}_sum{{{SEL}}}[1m])) / "
         f"clamp_min(sum by (method, uri) (rate({API}_count{{{SEL}}}[1m])), 0.001)", "{{method}} {{uri}}"),
    ], "milliseconds"), 12, 8),
    ("inflight", ts("In-flight and queued requests per pod", [
        (f"sum by (pod) (app_api_inflight_requests{{{SEL}}})", "in-flight {{pod}}"),
        (f"sum by (pod) (app_simulation_queue_depth{{{SEL}}})", "queued {{pod}}"),
    ]), 8, 8),
    ("simulatedRate", ts("Simulated load per pod (req/s seen by app)", [
        (f"sum by (pod) (app_simulation_request_rate{{{SEL}}})", "{{pod}}"),
    ], "decimal", "The app's own 5 s rate estimate that drives simulated latency."), 8, 8),
    ("builtinVsCustom", ts("Built-in http.server.requests vs custom metric", [
        ('1000 * sum(rate(http_server_requests_seconds_sum{namespace="$namespace", service="$app", pod=~"$pod", uri=~"/api/products.*"}[1m])) / '
         'clamp_min(sum(rate(http_server_requests_seconds_count{namespace="$namespace", service="$app", pod=~"$pod", uri=~"/api/products.*"}[1m])), 0.001)',
         "Spring MVC avg"),
        (AVG_ALL, "custom metric avg"),
    ], "milliseconds"), 8, 8),
])

group("JVM and container", [
    ("containerCpu", ts("Container CPU per pod (cores)", [
        ('sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="$namespace", container="$app", pod=~"$pod"}[1m]))', "{{pod}}"),
    ]), 8, 8),
    ("heap", ts("JVM heap used per pod", [
        (f'sum by (pod) (jvm_memory_used_bytes{{{SEL}, area="heap"}})', "used {{pod}}"),
        (f'sum by (pod) (jvm_memory_max_bytes{{{SEL}, area="heap"}})', "max {{pod}}"),
    ], "bytes"), 8, 8),
    ("gcPause", ts("GC pause time per pod (s/s)", [
        (f"sum by (pod) (rate(jvm_gc_pause_seconds_sum{{{SEL}}}[1m]))", "{{pod}}"),
    ]), 8, 8),
])

variables = [
    {"kind": "ListVariable", "spec": {
        "name": "namespace",
        "display": {"name": "Namespace", "hidden": False},
        "allowAllValue": False,
        "allowMultiple": False,
        "defaultValue": "hpa-demo",
        "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
            "labelName": "namespace",
            "matchers": ['kube_deployment_status_replicas{deployment=~"' + APPS + '"}'],
        }},
    }},
    {"kind": "ListVariable", "spec": {
        "name": "app",
        "display": {"name": "App", "hidden": False},
        "allowAllValue": False,
        "allowMultiple": False,
        "defaultValue": "latency-api",
        "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
            "labelName": "deployment",
            "matchers": ['kube_deployment_status_replicas{namespace="$namespace", deployment=~"' + APPS + '"}'],
        }},
    }},
    {"kind": "ListVariable", "spec": {
        "name": "pod",
        "display": {"name": "Pod", "hidden": False},
        "allowAllValue": True,
        "allowMultiple": True,
        "customAllValue": ".*",
        "defaultValue": "$__all",
        "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
            "labelName": "pod",
            "matchers": ['kube_pod_info{namespace="$namespace", pod=~"$app-.*"}'],
        }},
    }},
    {"kind": "TextVariable", "spec": {
        "name": "target_ms",
        "display": {"name": "Latency target (ms)", "hidden": False},
        "value": "200",
    }},
]

doc = {
    "apiVersion": "perses.dev/v1alpha2",
    "kind": "PersesDashboard",
    "metadata": {"name": "latency-api", "namespace": "hpa-demo",
                 "labels": {"app": "latency-api"}},
    "spec": {"config": {
        "display": {"name": "Latency API - Custom Metric HPA"},
        # Covers all three demo apps; name kept so existing links and docs still match
        "duration": "30m",
        "refreshInterval": "15s",
        "variables": variables,
        "panels": panels,
        "layouts": layouts,
    }},
}

header = """# Perses version of the Grafana dashboard (deploy/03-grafana/.../latency-api-dashboard.json).
# Generated by scripts/dashboards/gen_perses_dashboard.py - the PersesDashboard lives in the app's own namespace, which is its Perses project.
# Panels name no datasource, so Perses uses the default Prometheus datasource
# (the Thanos Querier global datasource; see ../datasource/).
"""
with open(sys.argv[1], "w") as f:
    f.write(header)
    text = yaml.safe_dump(doc, sort_keys=False, width=200, allow_unicode=True)
    # YAML 1.1 parsers (incl. Kubernetes') can read a bare `y` key as boolean true
    import re
    text = re.sub(r"^(\s+)y: ", r'\1"y": ', text, flags=re.M)
    f.write(text)
print(len(panels), "panels,", len(layouts), "groups")
