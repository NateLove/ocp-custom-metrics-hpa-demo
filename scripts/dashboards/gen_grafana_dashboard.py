"""Generate the Grafana dashboard JSON.

  python3 scripts/dashboards/gen_grafana_dashboard.py deploy/03-grafana/instance/dashboards/latency-api-dashboard.json
"""
import json, sys

DS = {"type": "prometheus", "uid": "${datasource}"}
SEL = 'namespace="$namespace", service="$app", pod=~"$pod"'
APPS = 'latency-api|concurrency-api|cpu-api'
C_SEL = 'namespace="$namespace", service=~"' + APPS + '"'
API = f'app_api_response_time_seconds'

_id = [0]
def nid():
    _id[0] += 1
    return _id[0]

def tgt(expr, legend, ref="A", instant=False):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref, "range": not instant, "instant": instant}
    return t

def stat(title, targets, x, y, w=4, h=4, unit="none", decimals=None, thresholds=None, desc=""):
    p = {
        "id": nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "thresholds"},
            "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "blue", "value": None}]}},
            "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background", "graphMode": "area", "textMode": "auto", "justifyMode": "center",
                    "orientation": "auto"},
    }
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    return p

def ts(title, targets, x, y, w=12, h=8, unit="none", desc="", overrides=None, stack=False, min0=True, thresholds_line=None):
    defaults = {
        "unit": unit,
        "color": {"mode": "palette-classic"},
        "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 10, "showPoints": "never",
                   "spanNulls": True, "stacking": {"mode": "normal" if stack else "none", "group": "A"},
                   "axisSoftMin": 0 if min0 else None},
    }
    if thresholds_line is not None:
        defaults["custom"]["thresholdsStyle"] = {"mode": "line+area"}
        defaults["thresholds"] = {"mode": "absolute", "steps": [{"color": "transparent", "value": None},
                                                                {"color": "red", "value": thresholds_line}]}
    return {
        "id": nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }

def row(title, y):
    return {"id": nid(), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}

def dashed(name, color):
    return {"matcher": {"id": "byName", "options": name}, "properties": [
        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
        {"id": "color", "value": {"mode": "fixed", "fixedColor": color}},
        {"id": "custom.fillOpacity", "value": 0}]}

AVG_ALL = (f'1000 * sum(rate({API}_sum{{{SEL}}}[1m])) / '
           f'clamp_min(sum(rate({API}_count{{{SEL}}}[1m])), 0.001)')
AVG_POD = (f'1000 * sum by (pod) (rate({API}_sum{{{SEL}}}[1m])) / '
           f'clamp_min(sum by (pod) (rate({API}_count{{{SEL}}}[1m])), 0.001)')
RPS_ALL = f'sum(rate({API}_count{{{SEL}}}[1m]))'
def q(p):
    return f'1000 * histogram_quantile({p}, sum by (le) (rate({API}_bucket{{{SEL}}}[1m])))'
HPA_SEL = 'namespace="$namespace", horizontalpodautoscaler=~".*$app"'

panels = []
y = 0
panels.append(row("Compare apps: three autoscaling signals", y)); y += 1
C_READY = 'sum by (deployment) (kube_deployment_status_replicas_ready{namespace="$namespace", deployment=~"' + APPS + '"})'
panels.append(ts("Ready replicas per app",
    [tgt(C_READY, "{{deployment}}", "A")], 0, y, w=8, h=8,
    desc="Same load on all three apps; each scales on a different signal."))
panels[-1]["fieldConfig"]["defaults"]["decimals"] = 0
panels.append(ts("Avg response time per app",
    [tgt(f'1000 * sum by (service) (rate({API}_sum{{{C_SEL}}}[1m])) / clamp_min(sum by (service) (rate({API}_count{{{C_SEL}}}[1m])), 0.001)', "{{service}}", "A"),
     tgt('vector($target_ms)', "latency-api target", "B")],
    8, y, w=8, h=8, unit="ms", overrides=[dashed("latency-api target", "red")],
    desc="latency-api scales on this. concurrency-api stays near 100 ms whatever the load, so a latency HPA would never scale it."))
panels.append(ts("Request rate per app",
    [tgt(f'sum by (service) (rate({API}_count{{{C_SEL}}}[1m]))', "{{service}}", "A")],
    16, y, w=8, h=8, unit="reqps"))
y += 8
panels.append(ts("Requests in progress per pod",
    [tgt(f'sum by (service) (rate({API}_sum{{{C_SEL}}}[1m])) / on (service) group_left() '
         'label_replace(' + C_READY + ', "service", "$1", "deployment", "(.*)")', "{{service}}", "A"),
     tgt('vector(10)', "concurrency-api target", "B")],
    0, y, w=8, h=8, overrides=[dashed("concurrency-api target", "red")],
    desc="Little's law: time spent per second = average requests in progress. concurrency-api scales on the total divided by pods (KEDA AverageValue)."))
panels.append(ts("CPU, % of request",
    [tgt('100 * sum by (container) (rate(container_cpu_usage_seconds_total{namespace="$namespace", container=~"' + APPS + '"}[1m])) / '
         'sum by (container) (kube_pod_container_resource_requests{namespace="$namespace", resource="cpu", container=~"' + APPS + '"})', "{{container}}", "A"),
     tgt('vector(70)', "cpu-api target", "B")],
    8, y, w=8, h=8, unit="percent", overrides=[dashed("cpu-api target", "red")],
    desc="CPU used as a percentage of the pods' CPU requests, the same measure a CPU HPA uses. cpu-api scales on this."))
panels.append(ts("HPA desired replicas",
    [tgt('max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_desired_replicas{namespace="$namespace"})', "{{horizontalpodautoscaler}}", "A")],
    16, y, w=8, h=8))
panels[-1]["fieldConfig"]["defaults"]["decimals"] = 0
y += 8

panels.append(row("Selected app ($app): autoscaling overview", y)); y += 1
panels += [
    stat("Ready replicas", [tgt('sum(kube_deployment_status_replicas_ready{namespace="$namespace", deployment="$app"})', "ready")], 0, y,
         thresholds=[{"color": "blue", "value": None}]),
    stat("HPA desired replicas", [tgt(f'max(kube_horizontalpodautoscaler_status_desired_replicas{{{HPA_SEL}}})', "desired")], 4, y,
         thresholds=[{"color": "purple", "value": None}]),
    stat("Avg response time (HPA metric)", [tgt(AVG_ALL, "avg")], 8, y, unit="ms", decimals=0,
         desc="Custom metric the HPA scales on: request-weighted average of app_api_response_time_seconds over 1m.",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": "${target_ms}"}]),
    stat("p95 response time", [tgt(q(0.95), "p95")], 12, y, unit="ms", decimals=0,
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 300}, {"color": "red", "value": 1000}]),
    stat("Request rate", [tgt(RPS_ALL, "req/s")], 16, y, unit="reqps", decimals=1),
    stat("Error rate (5xx)", [tgt(f'100 * sum(rate({API}_count{{{SEL}, status=~"5.."}}[1m])) / clamp_min({RPS_ALL}, 0.001)', "5xx %")], 20, y,
         unit="percent", decimals=2,
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]),
]
# threshold referencing a variable isn't supported in stat; replace with numeric default
next(p for p in panels if p.get("title") == "Avg response time (HPA metric)")["fieldConfig"]["defaults"]["thresholds"]["steps"][1]["value"] = 200
y += 4

panels.append(ts("Avg response time (custom metric) vs HPA target",
    [tgt(AVG_ALL, "all pods (HPA input)", "A"),
     tgt(AVG_POD, "{{pod}}", "B"),
     tgt('vector($target_ms)', "HPA target", "C")],
    0, y, w=12, h=9, unit="ms",
    desc="Average response time per pod and overall. The HPA aims to keep the overall value at the target.",
    overrides=[dashed("HPA target", "red"),
               {"matcher": {"id": "byName", "options": "all pods (HPA input)"}, "properties": [
                   {"id": "custom.lineWidth", "value": 4}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}]))
panels.append(ts("Replicas: ready vs HPA desired vs max",
    [tgt('sum(kube_deployment_status_replicas_ready{namespace="$namespace", deployment="$app"})', "ready", "A"),
     tgt(f'max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_desired_replicas{{{HPA_SEL}}})', "desired ({{horizontalpodautoscaler}})", "B"),
     tgt(f'max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_max_replicas{{{HPA_SEL}}})', "max", "C"),
     tgt(f'max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_min_replicas{{{HPA_SEL}}})', "min", "D")],
    12, y, w=12, h=9, unit="none",
    desc="kube-state-metrics series for the selected app's Deployment and HPA (KEDA's HPAs are keda-hpa-<app>; cpu-api's is cpu-api).",
    overrides=[dashed("max", "red"), dashed("min", "green"),
               {"matcher": {"id": "byName", "options": "ready"}, "properties": [
                   {"id": "custom.drawStyle", "value": "line"}, {"id": "custom.lineInterpolation", "value": "stepAfter"},
                   {"id": "custom.lineWidth", "value": 3}]}]))
panels[-1]["fieldConfig"]["defaults"]["decimals"] = 0
y += 9

panels.append(row("Custom metric: app_api_response_time_seconds", y)); y += 1
panels.append(ts("Response time percentiles",
    [tgt(q(0.5), "p50", "A"), tgt(q(0.95), "p95", "B"), tgt(q(0.99), "p99", "C"), tgt(AVG_ALL, "mean", "D")],
    0, y, w=12, h=8, unit="ms",
    desc="Estimated from the timer's SLO histogram buckets (25ms..10s)."))
panels.append(ts("Request rate per pod",
    [tgt(f'sum by (pod) (rate({API}_count{{{SEL}}}[1m]))', "{{pod}}", "A")],
    12, y, w=12, h=8, unit="reqps", stack=True,
    desc="Stacked: the total is the incoming request rate. Watch it spread across new pods as the HPA scales out."))
y += 8
panels.append(ts("Request rate by endpoint and status",
    [tgt(f'sum by (method, uri, status) (rate({API}_count{{{SEL}}}[1m]))', "{{method}} {{uri}} {{status}}", "A")],
    0, y, w=12, h=8, unit="reqps"))
panels.append(ts("Avg response time by endpoint",
    [tgt(f'1000 * sum by (method, uri) (rate({API}_sum{{{SEL}}}[1m])) / clamp_min(sum by (method, uri) (rate({API}_count{{{SEL}}}[1m])), 0.001)',
         "{{method}} {{uri}}", "A")],
    12, y, w=12, h=8, unit="ms"))
y += 8
panels.append(ts("In-flight & queued requests per pod",
    [tgt(f'sum by (pod) (app_api_inflight_requests{{{SEL}}})', "in-flight {{pod}}", "A"),
     tgt(f'sum by (pod) (app_simulation_queue_depth{{{SEL}}})', "queued {{pod}}", "B")],
    0, y, w=8, h=8, unit="none"))
panels.append(ts("Simulated load per pod (req/s seen by app)",
    [tgt(f'sum by (pod) (app_simulation_request_rate{{{SEL}}})', "{{pod}}", "A")],
    8, y, w=8, h=8, unit="reqps",
    desc="The app's own 5s rate estimate that drives simulated latency (latency = base + perRps * rate)."))
panels.append(ts("Built-in http.server.requests (for comparison)",
    [tgt('1000 * sum(rate(http_server_requests_seconds_sum{namespace="$namespace", service="$app", pod=~"$pod", uri=~"/api/products.*"}[1m])) / '
         'clamp_min(sum(rate(http_server_requests_seconds_count{namespace="$namespace", service="$app", pod=~"$pod", uri=~"/api/products.*"}[1m])), 0.001)',
         "Spring MVC avg", "A"),
     tgt(AVG_ALL, "custom metric avg", "B")],
    16, y, w=8, h=8, unit="ms",
    desc="Spring Boot's built-in timer vs the custom filter-based timer - they should track closely."))
y += 8

panels.append(row("JVM & container", y)); y += 1
panels.append(ts("Container CPU per pod",
    [tgt('sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="$namespace", container="$app", pod=~"$pod"}[1m]))', "{{pod}}", "A")],
    0, y, w=8, h=8, unit="cores"))
panels.append(ts("JVM heap used per pod",
    [tgt(f'sum by (pod) (jvm_memory_used_bytes{{{SEL}, area="heap"}})', "used {{pod}}", "A"),
     tgt(f'sum by (pod) (jvm_memory_max_bytes{{{SEL}, area="heap"}})', "max {{pod}}", "B")],
    8, y, w=8, h=8, unit="bytes"))
panels.append(ts("GC pause time per pod",
    [tgt(f'sum by (pod) (rate(jvm_gc_pause_seconds_sum{{{SEL}}}[1m]))', "{{pod}}", "A")],
    16, y, w=8, h=8, unit="s", desc="Seconds of GC pause per second."))
y += 8
panels.append(ts("Live threads per pod",
    [tgt(f'sum by (pod) (jvm_threads_live_threads{{{SEL}}})', "{{pod}}", "A")],
    0, y, w=8, h=7))
panels.append(ts("Process CPU usage (JVM view)",
    [tgt(f'max by (pod) (process_cpu_usage{{{SEL}}})', "{{pod}}", "A")],
    8, y, w=8, h=7, unit="percentunit"))
panels.append(ts("Container memory working set",
    [tgt('sum by (pod) (container_memory_working_set_bytes{namespace="$namespace", container="$app", pod=~"$pod"})', "{{pod}}", "A")],
    16, y, w=8, h=7, unit="bytes"))

dash = {
    "uid": "latency-api-hpa",
    "title": "Latency API - Custom Metric HPA",
    "description": "Three Spring Boot apps, three autoscaling signals: latency-api (KEDA, response time), concurrency-api (KEDA, requests in progress), cpu-api (standard HPA, CPU). Top row compares them; the rest follows the App selector.",
    "tags": ["openshift", "hpa", "spring-boot", "custom-metrics"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,
    "refresh": "10s",
    "schemaVersion": 39,
    "time": {"from": "now-30m", "to": "now"},
    "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m", "5m"]},
    "templating": {"list": [
        {"name": "datasource", "label": "Data source", "type": "datasource", "query": "prometheus",
         "current": {}, "hide": 0, "refresh": 1, "regex": ""},
        {"name": "namespace", "label": "Namespace", "type": "query", "datasource": DS,
         "query": {"query": 'label_values(kube_deployment_status_replicas{deployment=~"' + APPS + '"}, namespace)', "refId": "ns"},
         "definition": 'label_values(kube_deployment_status_replicas{deployment=~"' + APPS + '"}, namespace)',
         "current": {"selected": True, "text": "hpa-demo", "value": "hpa-demo"},
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0},
        {"name": "app", "label": "App", "type": "query", "datasource": DS,
         "query": {"query": 'label_values(kube_deployment_status_replicas{namespace="$namespace", deployment=~"' + APPS + '"}, deployment)', "refId": "app"},
         "definition": 'label_values(kube_deployment_status_replicas{namespace="$namespace", deployment=~"' + APPS + '"}, deployment)',
         "current": {"selected": True, "text": "latency-api", "value": "latency-api"},
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0},
        {"name": "pod", "label": "Pod", "type": "query", "datasource": DS,
         "query": {"query": 'label_values(kube_pod_info{namespace="$namespace", pod=~"$app-.*"}, pod)', "refId": "pod"},
         "definition": 'label_values(kube_pod_info{namespace="$namespace", pod=~"$app-.*"}, pod)',
         "current": {"selected": True, "text": "All", "value": "$__all"},
         "refresh": 2, "sort": 1, "multi": True, "includeAll": True, "allValue": ".*", "hide": 0},
        {"name": "target_ms", "label": "Latency target (ms)", "type": "textbox", "query": "200",
         "current": {"text": "200", "value": "200"}, "hide": 0},
    ]},
    "annotations": {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
         "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
        {"name": "Scaling events", "datasource": DS, "enable": True, "iconColor": "purple",
         "expr": 'changes(kube_deployment_status_replicas{namespace="$namespace", deployment="$app"}[1m]) > 0',
         "step": "30s", "titleFormat": "Replica count changed", "textFormat": ""},
    ]},
    "panels": panels,
    "links": [],
}
json.dump(dash, open(sys.argv[1], "w"), indent=2)
print(len(panels), "panels")
