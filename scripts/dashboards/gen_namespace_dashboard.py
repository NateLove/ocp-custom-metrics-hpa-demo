"""Generate the "HPA Demo - Namespace Overview" dashboard for every app in a namespace,
as both a Grafana dashboard (JSON) and a PersesDashboard (YAML).

  python3 scripts/dashboards/gen_namespace_dashboard.py \
      deploy/03-grafana/instance/dashboards/namespace-overview-dashboard.json \
      deploy/03-perses/dashboard/persesdashboard-namespace.yaml

Nothing here is specific to the demo apps:
- workloads come from kube-state-metrics (any Deployment, any HPA);
- traffic comes from Spring Boot's built-in http.server.requests timer, so every Spring
  Boot app scraped by a ServiceMonitor shows up (series labelled by Service);
- CPU and memory come from cAdvisor, mapped from pod to Deployment by the pod name
  (<deployment>-<replicaset hash>-<suffix>).
Every query labels its series `app` so all panels line up by app name.
"""
import json
import re
import sys

import yaml

GRAFANA_OUT, PERSES_OUT = sys.argv[1], sys.argv[2]

NS = 'namespace="$namespace"'
DEP = f'{NS}, deployment=~"$app"'
# Spring Boot's built-in request timer, minus actuator traffic (scrapes, probes)
HTTP = f'{NS}, service=~"$app", uri!~"/actuator.*"'
POD = f'{NS}, pod=~"($app)-.*"'
# Deployment pods are named <deployment>-<replicaset hash>-<5 chars>
POD_TO_APP = '"app", "$1", "pod", "^(.*)-[a-z0-9]{6,10}-[a-z0-9]{5}$"'


def by_app(expr, src):
    """Copy label `src` into `app`."""
    return f'label_replace({expr}, "app", "$1", "{src}", "(.*)")'


def pods_by_app(expr):
    return f"sum by (app) (label_replace({expr}, {POD_TO_APP}))"


Q = {
    # at a glance
    "apps": f'count(kube_deployment_spec_replicas{{{DEP}}})',
    "pods_ready": f'sum(kube_deployment_status_replicas_ready{{{DEP}}})',
    "hpas": f'count(kube_horizontalpodautoscaler_spec_max_replicas{{{NS}}})',
    "hpas_at_max": (f'count(kube_horizontalpodautoscaler_status_current_replicas{{{NS}}} '
                    f'>= on (horizontalpodautoscaler) kube_horizontalpodautoscaler_spec_max_replicas{{{NS}}}) or vector(0)'),
    "rps_total": f'sum(rate(http_server_requests_seconds_count{{{HTTP}}}[1m]))',
    "err_total": (f'100 * sum(rate(http_server_requests_seconds_count{{{HTTP}, status=~"5.."}}[1m])) '
                  f'/ clamp_min(sum(rate(http_server_requests_seconds_count{{{HTTP}}}[1m])), 0.001)'),
    # per app
    "ready": by_app(f'sum by (deployment) (kube_deployment_status_replicas_ready{{{DEP}}})', "deployment"),
    "spec": by_app(f'sum by (deployment) (kube_deployment_spec_replicas{{{DEP}}})', "deployment"),
    "hpa_desired": f'max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_desired_replicas{{{NS}}})',
    "hpa_max": f'max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_max_replicas{{{NS}}})',
    "hpa_used": (f'100 * max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_current_replicas{{{NS}}}) '
                 f'/ max by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_max_replicas{{{NS}}})'),
    "rps": by_app(f'sum by (service) (rate(http_server_requests_seconds_count{{{HTTP}}}[1m]))', "service"),
    "latency": by_app(f'1000 * sum by (service) (rate(http_server_requests_seconds_sum{{{HTTP}}}[1m])) '
                      f'/ clamp_min(sum by (service) (rate(http_server_requests_seconds_count{{{HTTP}}}[1m])), 0.001)', "service"),
    "p95": by_app(f'1000 * histogram_quantile(0.95, sum by (service, le) (rate(http_server_requests_seconds_bucket{{{HTTP}}}[1m])))', "service"),
    "errors": by_app(f'100 * sum by (service) (rate(http_server_requests_seconds_count{{{HTTP}, status=~"5.."}}[1m])) '
                     f'/ clamp_min(sum by (service) (rate(http_server_requests_seconds_count{{{HTTP}}}[1m])), 0.001)', "service"),
    "cpu": pods_by_app(f'rate(container_cpu_usage_seconds_total{{{POD}, container!="", container!="POD"}}[1m])'),
    "cpu_pct": (f'100 * {pods_by_app(f"rate(container_cpu_usage_seconds_total{{{POD}, container!=\"\", container!=\"POD\"}}[1m])")} '
                f'/ {pods_by_app(f"kube_pod_container_resource_requests{{{POD}, resource=\"cpu\"}}")}'),
    "mem": pods_by_app(f'container_memory_working_set_bytes{{{POD}, container!="", container!="POD"}}'),
    "restarts": pods_by_app(f'increase(kube_pod_container_status_restarts_total{{{POD}}}[1h])'),
}

# ------------------------------------------------------------------ Grafana
DS = {"type": "prometheus", "uid": "${datasource}"}
_id = [0]


def gid():
    _id[0] += 1
    return _id[0]


def gt(expr, legend, ref="A", instant=False, fmt=None):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref,
         "range": not instant, "instant": instant}
    if fmt:
        t["format"] = fmt
    return t


def g_stat(title, expr, x, y, unit="none", decimals=0, steps=None, desc=""):
    return {"id": gid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": 4, "h": 4}, "targets": [gt(expr, title)],
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": {"mode": "thresholds"},
                                         "thresholds": {"mode": "absolute", "steps": steps or [{"color": "blue", "value": None}]}},
                            "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "background", "graphMode": "area", "textMode": "auto", "justifyMode": "center"}}


def g_ts(title, targets, x, y, w=8, h=8, unit="none", desc="", decimals=None, step=False):
    d = {"unit": unit, "color": {"mode": "palette-classic"},
         "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 8, "showPoints": "never",
                    "spanNulls": True, "axisSoftMin": 0, "lineInterpolation": "stepAfter" if step else "linear"}}
    if decimals is not None:
        d["decimals"] = decimals
    return {"id": gid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}


def g_row(title, y):
    return {"id": gid(), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def g_table(y):
    """One row per app: instant queries joined on the `app` label."""
    cols = [("ready", "Ready", "none", 0), ("spec", "Desired", "none", 0), ("rps", "Req/s", "reqps", 1),
            ("latency", "Avg ms", "ms", 0), ("p95", "p95 ms", "ms", 0), ("errors", "5xx %", "percent", 2),
            ("cpu", "CPU cores", "none", 2), ("cpu_pct", "CPU % of req", "percent", 0),
            ("mem", "Memory", "bytes", 0), ("restarts", "Restarts 1h", "none", 0)]
    targets, overrides, rename = [], [], {}
    for i, (key, label, unit, dec) in enumerate(cols):
        ref = chr(ord("A") + i)
        targets.append(gt(f"sum by (app) ({Q[key]})", label, ref, instant=True, fmt="table"))
        rename[f"Value #{ref}"] = label
        overrides.append({"matcher": {"id": "byName", "options": label},
                          "properties": [{"id": "unit", "value": unit}, {"id": "decimals", "value": dec}]})
    overrides.append({"matcher": {"id": "byName", "options": "5xx %"}, "properties": [
        {"id": "custom.cellOptions", "value": {"type": "color-text"}},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": [
            {"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]}}]})
    return {"id": gid(), "type": "table", "title": "Apps at a glance",
            "description": "One row per app. Traffic columns need Spring Boot's http.server.requests "
                           "timer; CPU and memory come from the container metrics. Empty cells mean "
                           "the app doesn't publish that metric or has had no traffic.",
            "datasource": DS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 9}, "targets": targets,
            "transformations": [
                {"id": "merge", "options": {}},
                {"id": "organize", "options": {"excludeByName": {"Time": True}, "renameByName": rename,
                                               "indexByName": {"app": 0}}},
                {"id": "sortBy", "options": {"sort": [{"field": "Req/s", "desc": True}]}},
            ],
            "fieldConfig": {"defaults": {"custom": {"align": "auto"}}, "overrides": overrides},
            "options": {"showHeader": True, "cellHeight": "sm"}}


panels, y = [], 0
panels.append(g_row("At a glance", y)); y += 1
panels += [
    g_stat("Apps (Deployments)", Q["apps"], 0, y),
    g_stat("Pods ready", Q["pods_ready"], 4, y),
    g_stat("HPAs", Q["hpas"], 8, y, steps=[{"color": "purple", "value": None}]),
    g_stat("HPAs at max replicas", Q["hpas_at_max"], 12, y,
           steps=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
           desc="An HPA at its maximum can't add capacity: if load keeps rising, latency will too."),
    g_stat("Requests/s (all apps)", Q["rps_total"], 16, y, unit="reqps", decimals=1),
    g_stat("5xx errors", Q["err_total"], 20, y, unit="percent", decimals=2,
           steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]),
]
y += 4
panels.append(g_table(y)); y += 9

panels.append(g_row("Scaling", y)); y += 1
panels += [
    g_ts("Ready replicas per app", [gt(Q["ready"], "{{app}}")], 0, y, decimals=0, step=True),
    g_ts("HPA desired vs max", [gt(Q["hpa_desired"], "{{horizontalpodautoscaler}} desired", "A"),
                                 gt(Q["hpa_max"], "{{horizontalpodautoscaler}} max", "B")], 8, y, decimals=0, step=True),
    g_ts("HPA headroom used (current ÷ max)", [gt(Q["hpa_used"], "{{horizontalpodautoscaler}}")], 16, y, unit="percent",
         desc="100% means the HPA is at maxReplicas."),
]
y += 8
panels.append(g_row("Traffic (Spring Boot http.server.requests, actuator excluded)", y)); y += 1
panels += [
    g_ts("Requests/s per app", [gt(Q["rps"], "{{app}}")], 0, y, w=6, unit="reqps"),
    g_ts("Avg response time per app", [gt(Q["latency"], "{{app}}")], 6, y, w=6, unit="ms"),
    g_ts("p95 response time per app", [gt(Q["p95"], "{{app}}")], 12, y, w=6, unit="ms",
         desc="Needs histogram buckets on http.server.requests (management.metrics.distribution.slo or percentiles-histogram)."),
    g_ts("5xx error rate per app", [gt(Q["errors"], "{{app}}")], 18, y, w=6, unit="percent"),
]
y += 8
panels.append(g_row("Resources", y)); y += 1
panels += [
    g_ts("CPU per app (cores)", [gt(Q["cpu"], "{{app}}")], 0, y, w=6),
    g_ts("CPU, % of request", [gt(Q["cpu_pct"], "{{app}}")], 6, y, w=6, unit="percent",
         desc="The measure a CPU-based HPA uses."),
    g_ts("Memory working set per app", [gt(Q["mem"], "{{app}}")], 12, y, w=6, unit="bytes"),
    g_ts("Container restarts (last hour)", [gt(Q["restarts"], "{{app}}")], 18, y, w=6, decimals=0),
]

grafana = {
    "uid": "hpa-demo-namespace-overview",
    "title": "HPA Demo - Namespace Overview",
    "description": "Every app in the namespace: replicas and HPAs, traffic from Spring Boot's built-in request timer, and CPU, memory and restarts.",
    "tags": ["openshift", "hpa", "spring-boot", "namespace"],
    "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "15s", "schemaVersion": 39,
    "time": {"from": "now-1h", "to": "now"},
    "templating": {"list": [
        {"name": "datasource", "label": "Data source", "type": "datasource", "query": "prometheus",
         "current": {}, "hide": 0, "refresh": 1, "regex": ""},
        {"name": "namespace", "label": "Namespace", "type": "query", "datasource": DS,
         "query": {"query": "label_values(kube_deployment_spec_replicas, namespace)", "refId": "ns"},
         "definition": "label_values(kube_deployment_spec_replicas, namespace)",
         "current": {"selected": True, "text": "hpa-demo", "value": "hpa-demo"},
         "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0},
        {"name": "app", "label": "Apps", "type": "query", "datasource": DS,
         "query": {"query": 'label_values(kube_deployment_spec_replicas{namespace="$namespace"}, deployment)', "refId": "app"},
         "definition": 'label_values(kube_deployment_spec_replicas{namespace="$namespace"}, deployment)',
         "current": {"selected": True, "text": "All", "value": "$__all"},
         "refresh": 2, "sort": 1, "multi": True, "includeAll": True, "allValue": ".*", "hide": 0},
    ]},
    "annotations": {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
         "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
        {"name": "Scaling events", "datasource": DS, "enable": True, "iconColor": "purple",
         "expr": f'changes(kube_deployment_spec_replicas{{{DEP}}}[1m]) > 0',
         "step": "30s", "titleFormat": "{{deployment}} replicas changed", "textFormat": ""},
    ]},
    "panels": panels, "links": [],
}
json.dump(grafana, open(GRAFANA_OUT, "w"), indent=2)

# ------------------------------------------------------------------ Perses
def p_query(expr, legend=None):
    spec = {"query": expr}
    if legend:
        spec["seriesNameFormat"] = legend
    return {"kind": "TimeSeriesQuery", "spec": {"plugin": {"kind": "PrometheusTimeSeriesQuery", "spec": spec}}}


def p_stat(name, expr, unit="decimal", desc=None):
    d = {"name": name}
    if desc:
        d["description"] = desc
    return {"kind": "Panel", "spec": {"display": d,
            "plugin": {"kind": "StatChart", "spec": {"calculation": "last-number", "format": {"unit": unit}}},
            "queries": [p_query(expr)]}}


def p_ts(name, queries, unit="decimal", desc=None):
    d = {"name": name}
    if desc:
        d["description"] = desc
    return {"kind": "Panel", "spec": {"display": d,
            "plugin": {"kind": "TimeSeriesChart", "spec": {"legend": {"position": "bottom"},
                                                           "yAxis": {"format": {"unit": unit}, "min": 0}}},
            "queries": [p_query(e, l) for e, l in queries]}}


p_panels, p_layouts = {}, []


def p_group(title, items):
    x = gy = row_h = 0
    grid = []
    for pid, panel, w, h in items:
        if x + w > 24:
            x, gy, row_h = 0, gy + row_h, 0
        p_panels[pid] = panel
        grid.append({"x": x, "y": gy, "width": w, "height": h, "content": {"$ref": f"#/spec/panels/{pid}"}})
        x += w
        row_h = max(row_h, h)
    p_layouts.append({"kind": "Grid", "spec": {"display": {"title": title, "collapse": {"open": True}}, "items": grid}})


p_group("At a glance", [
    ("apps", p_stat("Apps (Deployments)", Q["apps"]), 4, 4),
    ("podsReady", p_stat("Pods ready", Q["pods_ready"]), 4, 4),
    ("hpas", p_stat("HPAs", Q["hpas"]), 4, 4),
    ("hpasAtMax", p_stat("HPAs at max replicas", Q["hpas_at_max"], desc="An HPA at its maximum can't add capacity."), 4, 4),
    ("rpsTotal", p_stat("Requests/s (all apps)", Q["rps_total"]), 4, 4),
    ("errTotal", p_stat("5xx errors", Q["err_total"], "percent"), 4, 4),
])
p_group("Scaling", [
    ("ready", p_ts("Ready replicas per app", [(Q["ready"], "{{app}}")]), 8, 8),
    ("hpaDesiredMax", p_ts("HPA desired vs max", [(Q["hpa_desired"], "{{horizontalpodautoscaler}} desired"),
                                                  (Q["hpa_max"], "{{horizontalpodautoscaler}} max")]), 8, 8),
    ("hpaUsed", p_ts("HPA headroom used (current ÷ max)", [(Q["hpa_used"], "{{horizontalpodautoscaler}}")], "percent",
                     "100% means the HPA is at maxReplicas."), 8, 8),
])
p_group("Traffic (Spring Boot http.server.requests, actuator excluded)", [
    ("rps", p_ts("Requests/s per app", [(Q["rps"], "{{app}}")]), 6, 8),
    ("latency", p_ts("Avg response time per app", [(Q["latency"], "{{app}}")], "milliseconds"), 6, 8),
    ("p95", p_ts("p95 response time per app", [(Q["p95"], "{{app}}")], "milliseconds",
                 "Needs histogram buckets on http.server.requests."), 6, 8),
    ("errors", p_ts("5xx error rate per app", [(Q["errors"], "{{app}}")], "percent"), 6, 8),
])
p_group("Resources", [
    ("cpu", p_ts("CPU per app (cores)", [(Q["cpu"], "{{app}}")]), 6, 8),
    ("cpuPct", p_ts("CPU, % of request", [(Q["cpu_pct"], "{{app}}")], "percent", "The measure a CPU-based HPA uses."), 6, 8),
    ("mem", p_ts("Memory working set per app", [(Q["mem"], "{{app}}")], "bytes"), 6, 8),
    ("restarts", p_ts("Container restarts (last hour)", [(Q["restarts"], "{{app}}")]), 6, 8),
])

perses = {
    "apiVersion": "perses.dev/v1alpha2",
    "kind": "PersesDashboard",
    "metadata": {"name": "namespace-overview", "namespace": "hpa-demo", "labels": {"app.kubernetes.io/part-of": "hpa-demo"}},
    "spec": {"config": {
        "display": {"name": "HPA Demo - Namespace Overview"},
        "duration": "1h",
        "refreshInterval": "15s",
        "variables": [
            {"kind": "ListVariable", "spec": {
                "name": "namespace", "display": {"name": "Namespace", "hidden": False},
                "allowAllValue": False, "allowMultiple": False, "defaultValue": "hpa-demo",
                "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
                    "labelName": "namespace", "matchers": ["kube_deployment_spec_replicas"]}}}},
            {"kind": "ListVariable", "spec": {
                "name": "app", "display": {"name": "Apps", "hidden": False},
                "allowAllValue": True, "allowMultiple": True, "customAllValue": ".*", "defaultValue": "$__all",
                "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
                    "labelName": "deployment", "matchers": ['kube_deployment_spec_replicas{namespace="$namespace"}']}}}},
        ],
        "panels": p_panels,
        "layouts": p_layouts,
    }},
}
text = yaml.safe_dump(perses, sort_keys=False, width=200, allow_unicode=True)
text = re.sub(r"^(\s+)y: ", r'\1"y": ', text, flags=re.M)  # bare `y` reads as boolean in YAML 1.1
with open(PERSES_OUT, "w") as f:
    f.write("# Namespace overview: every app in the namespace. Generated by\n"
            "# scripts/dashboards/gen_namespace_dashboard.py (the Grafana version is generated alongside).\n")
    f.write(text)
print(f"grafana: {len(panels)} panels, perses: {len(p_panels)} panels")
