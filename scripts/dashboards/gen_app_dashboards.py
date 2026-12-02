"""Generate one dashboard per demo app, built around how that app scales, as Grafana
dashboards (JSON) and PersesDashboards (YAML).

  python3 scripts/dashboards/gen_app_dashboards.py \
      deploy/03-grafana/instance/dashboards deploy/03-perses/dashboard

Writes app-<name>-dashboard.json and persesdashboard-app-<name>.yaml for each app.
Every dashboard has the same layout; only the "scaling signal" section differs.
"""
import json
import os
import re
import sys

import yaml

GRAFANA_DIR, PERSES_DIR = sys.argv[1], sys.argv[2]
API = "app_api_response_time_seconds"
BEHAVIOUR = ("Scale-up: up to +100% or +2 pods every 15 s, no stabilization window. "
             "Scale-down: 120 s stabilization window, then at most -50% every 30 s. Min 1, max 10.")


def queries(app):
    sel = f'namespace="$namespace", service="{app}", pod=~"$pod"'
    dep = f'namespace="$namespace", deployment="{app}"'
    ctr = f'namespace="$namespace", container="{app}", pod=~"$pod"'
    return {
        "sel": sel, "dep": dep, "ctr": ctr,
        "ready": f"sum(kube_deployment_status_replicas_ready{{{dep}}})",
        "rps": f"sum(rate({API}_count{{{sel}}}[1m]))",
        "avg": f"1000 * sum(rate({API}_sum{{{sel}}}[1m])) / clamp_min(sum(rate({API}_count{{{sel}}}[1m])), 0.001)",
        "avg_pod": (f"1000 * sum by (pod) (rate({API}_sum{{{sel}}}[1m])) "
                    f"/ clamp_min(sum by (pod) (rate({API}_count{{{sel}}}[1m])), 0.001)"),
        "err": (f'100 * sum(rate({API}_count{{{sel}, status=~"5.."}}[1m])) '
                f"/ clamp_min(sum(rate({API}_count{{{sel}}}[1m])), 0.001)"),
        "q": lambda p: f"1000 * histogram_quantile({p}, sum by (le) (rate({API}_bucket{{{sel}}}[1m])))",
    }


def hpa_sel(hpa):
    return f'namespace="$namespace", horizontalpodautoscaler="{hpa}"'


# Per-app scaling signal: overall query, per-pod query, unit, target, extra panels
def app_specs():
    specs = {}
    q = queries("latency-api")
    specs["latency-api"] = dict(
        title="latency-api · Response-time HPA", hpa="keda-hpa-latency-api",
        how=("Scales on **average response time** across all pods, target **200 ms**. "
             "KEDA ScaledObject, `metricType: Value`: desired = ceil(pods × avg ms ÷ 200). "
             "Simulation: 20 ms + 1 ms per req/s each pod receives, so latency falls as pods are added."),
        signal_name="Average response time", unit_g="ms", unit_p="milliseconds", target=200,
        overall=q["avg"], per_pod=q["avg_pod"],
        extra=[("Latency vs load per pod", [(f'sum by (pod) (app_simulation_request_rate{{{q["sel"]}}})', "req/s {{pod}}")],
                "reqps", "decimal", "The app's own req/s estimate per pod, which drives its simulated latency.")],
    )
    q = queries("concurrency-api")
    total = f"sum(rate({API}_sum{{{q['sel']}}}[1m]))"
    specs["concurrency-api"] = dict(
        title="concurrency-api · Concurrency HPA", hpa="keda-hpa-concurrency-api",
        how=("Scales on **requests in progress**, target **10 per pod**. "
             "By Little's law, `sum(rate(..._sum[1m]))` (time spent serving per second) is the average number "
             "of requests in progress. KEDA ScaledObject, `metricType: AverageValue`: desired = ceil(total ÷ 10). "
             "Simulation: constant ~100 ms per request, so latency stays flat while concurrency tracks load."),
        signal_name="Requests in progress per pod", unit_g="none", unit_p="decimal", target=10,
        overall=f"{total} / clamp_min({q['ready']}, 1)",
        per_pod=f"sum by (pod) (rate({API}_sum{{{q['sel']}}}[1m]))",
        extra=[("Total requests in progress (what KEDA queries)", [(total, "total (Little's law)"),
                ("vector(10) * " + q["ready"], "target × ready pods")], "none", "decimal",
                "KEDA's query returns the total; the HPA divides it by the pod count. The dashed line is the target times ready pods."),
               ("Computed vs sampled concurrency per pod", [
                   (f"sum by (pod) (rate({API}_sum{{{q['sel']}}}[1m]))", "Little's law {{pod}}"),
                   (f"sum by (pod) (app_api_inflight_requests{{{q['sel']}}})", "in-flight gauge {{pod}}")],
                "none", "decimal",
                "The gauge is sampled at each scrape; the Little's law value is an average over the minute. They should agree on average.")],
    )
    q = queries("cpu-api")
    ctr = q["ctr"]
    used = f"sum(rate(container_cpu_usage_seconds_total{{{ctr}}}[1m]))"
    req = f'sum(kube_pod_container_resource_requests{{{ctr}, resource="cpu"}})'
    specs["cpu-api"] = dict(
        title="cpu-api · CPU HPA", hpa="cpu-api",
        how=("Scales on **CPU utilisation**, target **70% of the 500m CPU request** (350m per pod). "
             "Standard `autoscaling/v2` HPA reading pod CPU from the resource metrics API, no custom metrics: "
             "desired = ceil(pods × utilisation ÷ 70). Simulation: ~3 ms of real CPU work per request."),
        signal_name="CPU, % of request", unit_g="percent", unit_p="percent", target=70,
        overall=f"100 * {used} / {req}",
        per_pod=(f"100 * sum by (pod) (rate(container_cpu_usage_seconds_total{{{ctr}}}[1m])) "
                 f'/ sum by (pod) (kube_pod_container_resource_requests{{{ctr}, resource="cpu"}})'),
        extra=[("CPU used vs requested (cores)", [(used, "used"), (req, "requested")], "none", "decimal",
                "Total across pods. The HPA keeps used at about 70% of requested."),
               ("CPU throttling per pod", [(
                   f"100 * sum by (pod) (rate(container_cpu_cfs_throttled_periods_total{{{ctr}}}[1m])) "
                   f"/ clamp_min(sum by (pod) (rate(container_cpu_cfs_periods_total{{{ctr}}}[1m])), 0.001)", "{{pod}}")],
                "percent", "percent",
                "Share of CPU scheduling periods in which the pod hit its 1-CPU limit. Sustained throttling adds latency.")],
    )
    return specs


# ------------------------------------------------------------------ Grafana
DS = {"type": "prometheus", "uid": "${datasource}"}


class G:
    def __init__(self):
        self.n = 0

    def id(self):
        self.n += 1
        return self.n


def gt(expr, legend, ref="A"):
    return {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref, "range": True, "instant": False}


def dashed(name, color):
    return {"matcher": {"id": "byName", "options": name}, "properties": [
        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
        {"id": "color", "value": {"mode": "fixed", "fixedColor": color}},
        {"id": "custom.fillOpacity", "value": 0}]}


def grafana_dashboard(app, s):
    g = G()
    q = queries(app)
    hs = hpa_sel(s["hpa"])

    def stat(title, expr, x, y, unit="none", decimals=0, steps=None, desc=""):
        return {"id": g.id(), "type": "stat", "title": title, "description": desc, "datasource": DS,
                "gridPos": {"x": x, "y": y, "w": 4, "h": 4}, "targets": [gt(expr, title)],
                "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": {"mode": "thresholds"},
                                             "thresholds": {"mode": "absolute", "steps": steps or [{"color": "blue", "value": None}]}},
                                "overrides": []},
                "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                            "colorMode": "background", "graphMode": "area", "textMode": "auto", "justifyMode": "center"}}

    def ts(title, targets, x, y, w=12, h=8, unit="none", desc="", overrides=None, decimals=None, step=False):
        d = {"unit": unit, "color": {"mode": "palette-classic"},
             "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 8, "showPoints": "never", "spanNulls": True,
                        "axisSoftMin": 0, "lineInterpolation": "stepAfter" if step else "linear"}}
        if decimals is not None:
            d["decimals"] = decimals
        return {"id": g.id(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
                "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
                "fieldConfig": {"defaults": d, "overrides": overrides or []},
                "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                            "tooltip": {"mode": "multi", "sort": "desc"}}}

    def row(title, y):
        return {"id": g.id(), "type": "row", "title": title, "collapsed": False,
                "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}

    target = s["target"]
    p, y = [], 0
    p.append({"id": g.id(), "type": "text", "title": "", "gridPos": {"x": 0, "y": y, "w": 24, "h": 3},
              "options": {"mode": "markdown", "content": f"### {s['title']}\n{s['how']} {BEHAVIOUR}"}})
    y += 3
    p.append(row("Overview", y)); y += 1
    p += [
        stat("Ready replicas", q["ready"], 0, y),
        stat("HPA desired replicas", f"max(kube_horizontalpodautoscaler_status_desired_replicas{{{hs}}})", 4, y,
             steps=[{"color": "purple", "value": None}]),
        stat(f"{s['signal_name']} (target {target})", s["overall"], 8, y, unit=s["unit_g"],
             decimals=1 if s["unit_g"] == "none" else 0,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": target}],
             desc="The value this app's HPA scales on."),
        stat("Requests/s", q["rps"], 12, y, unit="reqps", decimals=1),
        stat("Avg response time", q["avg"], 16, y, unit="ms"),
        stat("5xx errors", q["err"], 20, y, unit="percent", decimals=2,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]),
    ]
    y += 4
    p.append(row(f"Scaling signal: {s['signal_name']}", y)); y += 1
    p.append(ts(f"{s['signal_name']} vs target", [gt(s["overall"], "all pods (HPA input)", "A"),
                                                 gt(f"vector({target})", "target", "B")],
                0, y, unit=s["unit_g"], overrides=[dashed("target", "red")]))
    p.append(ts(f"{s['signal_name']} by pod", [gt(s["per_pod"], "{{pod}}")], 12, y, unit=s["unit_g"]))
    y += 8
    for i, (title, tq, unit_g, _unit_p, desc) in enumerate(s["extra"]):
        x = 0 if len(s["extra"]) == 1 else (i % 2) * 12
        w = 24 if len(s["extra"]) == 1 else 12
        ov = [dashed("target × ready pods", "red")] if any(l == "target × ready pods" for _, l in tq) else None
        p.append(ts(title, [gt(e, l, chr(65 + j)) for j, (e, l) in enumerate(tq)], x, y, w=w, unit=unit_g, desc=desc, overrides=ov))
        if i % 2 == 1 or i == len(s["extra"]) - 1:
            y += 8
    p.append(row("Replicas", y)); y += 1
    p.append(ts("Replicas: ready vs desired vs min/max", [
        gt(q["ready"], "ready", "A"),
        gt(f"max(kube_horizontalpodautoscaler_status_desired_replicas{{{hs}}})", "desired", "B"),
        gt(f"max(kube_horizontalpodautoscaler_spec_max_replicas{{{hs}}})", "max", "C"),
        gt(f"max(kube_horizontalpodautoscaler_spec_min_replicas{{{hs}}})", "min", "D")],
        0, y, unit="none", decimals=0, step=True,
        overrides=[dashed("max", "red"), dashed("min", "green")], desc=f"HPA {s['hpa']}. {BEHAVIOUR}"))
    p.append(ts("Requests/s per pod", [gt(f"sum by (pod) (rate({API}_count{{{q['sel']}}}[1m]))", "{{pod}}")],
                12, y, unit="reqps", desc="Watch load spread onto new pods as the HPA scales out."))
    y += 8
    p.append(row("Requests", y)); y += 1
    p += [
        ts("Response time percentiles", [gt(q["q"](0.5), "p50", "A"), gt(q["q"](0.95), "p95", "B"),
                                         gt(q["q"](0.99), "p99", "C"), gt(q["avg"], "mean", "D")], 0, y, w=8, unit="ms"),
        ts("Requests/s by endpoint and status", [gt(f"sum by (method, uri, status) (rate({API}_count{{{q['sel']}}}[1m]))",
                                                    "{{method}} {{uri}} {{status}}")], 8, y, w=8, unit="reqps"),
        ts("Avg response time by pod", [gt(q["avg_pod"], "{{pod}}")], 16, y, w=8, unit="ms"),
    ]
    y += 8
    p.append(row("JVM and container", y)); y += 1
    p += [
        ts("Container CPU per pod (cores)", [gt(f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{q['ctr']}}}[1m]))", "{{pod}}")],
           0, y, w=8),
        ts("JVM heap used per pod", [gt(f'sum by (pod) (jvm_memory_used_bytes{{{q["sel"]}, area="heap"}})', "{{pod}}")],
           8, y, w=8, unit="bytes"),
        ts("GC pause time per pod (s/s)", [gt(f"sum by (pod) (rate(jvm_gc_pause_seconds_sum{{{q['sel']}}}[1m]))", "{{pod}}")],
           16, y, w=8),
    ]
    return {
        "uid": f"hpa-demo-app-{app}", "title": s["title"],
        "description": f"{app}: {re.sub(r'[*`]', '', s['how'])}",
        "tags": ["openshift", "hpa", "spring-boot", app],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "10s", "schemaVersion": 39,
        "time": {"from": "now-30m", "to": "now"},
        "templating": {"list": [
            {"name": "datasource", "label": "Data source", "type": "datasource", "query": "prometheus",
             "current": {}, "hide": 0, "refresh": 1, "regex": ""},
            {"name": "namespace", "label": "Namespace", "type": "query", "datasource": DS,
             "query": {"query": f'label_values(kube_deployment_status_replicas{{deployment="{app}"}}, namespace)', "refId": "ns"},
             "definition": f'label_values(kube_deployment_status_replicas{{deployment="{app}"}}, namespace)',
             "current": {"selected": True, "text": "hpa-demo", "value": "hpa-demo"},
             "refresh": 2, "sort": 1, "multi": False, "includeAll": False, "hide": 0},
            {"name": "pod", "label": "Pod", "type": "query", "datasource": DS,
             "query": {"query": f'label_values(kube_pod_info{{namespace="$namespace", pod=~"{app}-.*"}}, pod)', "refId": "pod"},
             "definition": f'label_values(kube_pod_info{{namespace="$namespace", pod=~"{app}-.*"}}, pod)',
             "current": {"selected": True, "text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1, "multi": True, "includeAll": True, "allValue": ".*", "hide": 0},
        ]},
        "annotations": {"list": [
            {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
             "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
            {"name": "Scaling events", "datasource": DS, "enable": True, "iconColor": "purple",
             "expr": f"changes(kube_deployment_spec_replicas{{{q['dep']}}}[1m]) > 0",
             "step": "30s", "titleFormat": "Replica count changed", "textFormat": ""},
        ]},
        "panels": p, "links": [],
    }


# ------------------------------------------------------------------ Perses
def pq(expr, legend=None):
    spec = {"query": expr}
    if legend:
        spec["seriesNameFormat"] = legend
    return {"kind": "TimeSeriesQuery", "spec": {"plugin": {"kind": "PrometheusTimeSeriesQuery", "spec": spec}}}


def p_stat(name, expr, unit="decimal", desc=None):
    d = {"name": name}
    if desc:
        d["description"] = desc
    return {"kind": "Panel", "spec": {"display": d, "queries": [pq(expr)],
            "plugin": {"kind": "StatChart", "spec": {"calculation": "last-number", "format": {"unit": unit}}}}}


def p_ts(name, qs, unit="decimal", desc=None):
    d = {"name": name}
    if desc:
        d["description"] = desc
    return {"kind": "Panel", "spec": {"display": d, "queries": [pq(e, l) for e, l in qs],
            "plugin": {"kind": "TimeSeriesChart", "spec": {"legend": {"position": "bottom"},
                                                           "yAxis": {"format": {"unit": unit}, "min": 0}}}}}


def perses_dashboard(app, s):
    q = queries(app)
    hs = hpa_sel(s["hpa"])
    panels, layouts = {}, []

    def group(title, items):
        x = gy = row_h = 0
        grid = []
        for pid, panel, w, h in items:
            if x + w > 24:
                x, gy, row_h = 0, gy + row_h, 0
            panels[pid] = panel
            grid.append({"x": x, "y": gy, "width": w, "height": h, "content": {"$ref": f"#/spec/panels/{pid}"}})
            x += w
            row_h = max(row_h, h)
        layouts.append({"kind": "Grid", "spec": {"display": {"title": title, "collapse": {"open": True}}, "items": grid}})

    t = s["target"]
    group("Overview", [
        ("ready", p_stat("Ready replicas", q["ready"]), 4, 4),
        ("desired", p_stat("HPA desired replicas", f"max(kube_horizontalpodautoscaler_status_desired_replicas{{{hs}}})"), 4, 4),
        ("signal", p_stat(f"{s['signal_name']} (target {t})", s["overall"], s["unit_p"],
                          "The value this app's HPA scales on."), 4, 4),
        ("rps", p_stat("Requests/s", q["rps"]), 4, 4),
        ("avg", p_stat("Avg response time", q["avg"], "milliseconds"), 4, 4),
        ("err", p_stat("5xx errors", q["err"], "percent"), 4, 4),
    ])
    items = [
        ("signalVsTarget", p_ts(f"{s['signal_name']} vs target", [(s["overall"], "all pods (HPA input)"),
                                                                  (f"vector({t})", "target")], s["unit_p"]), 12, 8),
        ("signalByPod", p_ts(f"{s['signal_name']} by pod", [(s["per_pod"], "{{pod}}")], s["unit_p"]), 12, 8),
    ]
    for i, (title, tq, _ug, unit_p, desc) in enumerate(s["extra"]):
        items.append((f"extra{i}", p_ts(title, tq, unit_p, desc), 24 if len(s["extra"]) == 1 else 12, 8))
    group(f"Scaling signal: {s['signal_name']}", items)
    group("Replicas", [
        ("replicas", p_ts("Replicas: ready vs desired vs min/max", [
            (q["ready"], "ready"),
            (f"max(kube_horizontalpodautoscaler_status_desired_replicas{{{hs}}})", "desired"),
            (f"max(kube_horizontalpodautoscaler_spec_max_replicas{{{hs}}})", "max"),
            (f"max(kube_horizontalpodautoscaler_spec_min_replicas{{{hs}}})", "min")], "decimal", f"HPA {s['hpa']}. {BEHAVIOUR}"), 12, 8),
        ("rpsByPod", p_ts("Requests/s per pod", [(f"sum by (pod) (rate({API}_count{{{q['sel']}}}[1m]))", "{{pod}}")]), 12, 8),
    ])
    group("Requests", [
        ("percentiles", p_ts("Response time percentiles", [(q["q"](0.5), "p50"), (q["q"](0.95), "p95"),
                                                           (q["q"](0.99), "p99"), (q["avg"], "mean")], "milliseconds"), 8, 8),
        ("byEndpoint", p_ts("Requests/s by endpoint and status",
                            [(f"sum by (method, uri, status) (rate({API}_count{{{q['sel']}}}[1m]))", "{{method}} {{uri}} {{status}}")]), 8, 8),
        ("avgByPod", p_ts("Avg response time by pod", [(q["avg_pod"], "{{pod}}")], "milliseconds"), 8, 8),
    ])
    group("JVM and container", [
        ("cpu", p_ts("Container CPU per pod (cores)", [(f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{q['ctr']}}}[1m]))", "{{pod}}")]), 8, 8),
        ("heap", p_ts("JVM heap used per pod", [(f'sum by (pod) (jvm_memory_used_bytes{{{q["sel"]}, area="heap"}})', "{{pod}}")], "bytes"), 8, 8),
        ("gc", p_ts("GC pause time per pod (s/s)", [(f"sum by (pod) (rate(jvm_gc_pause_seconds_sum{{{q['sel']}}}[1m]))", "{{pod}}")]), 8, 8),
    ])
    return {
        "apiVersion": "perses.dev/v1alpha2", "kind": "PersesDashboard",
        "metadata": {"name": f"app-{app}", "namespace": "hpa-demo", "labels": {"app": app}},
        "spec": {"config": {
            "display": {"name": s["title"], "description": re.sub(r"[*`]", "", s["how"])},
            "duration": "30m", "refreshInterval": "15s",
            "variables": [
                {"kind": "ListVariable", "spec": {
                    "name": "namespace", "display": {"name": "Namespace", "hidden": False},
                    "allowAllValue": False, "allowMultiple": False, "defaultValue": "hpa-demo",
                    "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
                        "labelName": "namespace", "matchers": [f'kube_deployment_status_replicas{{deployment="{app}"}}']}}}},
                {"kind": "ListVariable", "spec": {
                    "name": "pod", "display": {"name": "Pod", "hidden": False},
                    "allowAllValue": True, "allowMultiple": True, "customAllValue": ".*", "defaultValue": "$__all",
                    "plugin": {"kind": "PrometheusLabelValuesVariable", "spec": {
                        "labelName": "pod", "matchers": [f'kube_pod_info{{namespace="$namespace", pod=~"{app}-.*"}}']}}}},
            ],
            "panels": panels, "layouts": layouts,
        }},
    }


for app, spec in app_specs().items():
    g = grafana_dashboard(app, spec)
    with open(os.path.join(GRAFANA_DIR, f"app-{app}-dashboard.json"), "w") as f:
        json.dump(g, f, indent=2)
    text = yaml.safe_dump(perses_dashboard(app, spec), sort_keys=False, width=200, allow_unicode=True)
    text = re.sub(r"^(\s+)y: ", r'\1"y": ', text, flags=re.M)  # bare `y` reads as boolean in YAML 1.1
    with open(os.path.join(PERSES_DIR, f"persesdashboard-app-{app}.yaml"), "w") as f:
        f.write(f"# {spec['title']}. Generated by scripts/dashboards/gen_app_dashboards.py.\n")
        f.write(text)
    print(f"{app}: grafana {len(g['panels'])} panels")
