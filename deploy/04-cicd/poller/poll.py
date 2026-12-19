"""Starts the hpa-demo pipelines from GitHub, without webhooks (the cluster isn't
reachable from the internet). Runs every few minutes as a CronJob:

  * a new commit on BRANCH  -> PipelineRun of hpa-demo-ci (unless every new
    commit is "[skip ci]", i.e. the release pipeline's own digest commits)
  * a new tag matching TAG_PATTERN -> PipelineRun of hpa-demo-release
    (tags that existed when the poller first ran are not released)

State (last commit seen, tags seen) lives in ConfigMap poller-state. A new run
waits while one of the same pipeline is still running; if several tags arrive
at once, only the newest is released.
Standard library only; GitHub token optional (higher rate limit).
"""
import json, os, re, ssl, sys, time, urllib.error, urllib.request

REPO = os.environ["GITHUB_REPO"]                       # owner/name
BRANCH = os.environ.get("BRANCH", "main")
TAG_RE = re.compile(os.environ.get("TAG_PATTERN", r"^v\d+(\.\d+)*$"))
GIT_URL = f"https://github.com/{REPO}.git"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
NS = open(f"{SA}/namespace").read().strip()
KUBE = "https://kubernetes.default.svc"
KUBE_CTX = ssl.create_default_context(cafile=f"{SA}/ca.crt")
TOKEN_FILE = "/git/token"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def kube(method, path, body=None):
    req = urllib.request.Request(KUBE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "Bearer " + open(f"{SA}/token").read().strip())
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, context=KUBE_CTX, timeout=30) as r:
        return json.load(r)


def gh(path):
    req = urllib.request.Request("https://api.github.com/" + path)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "hpa-demo-poller")
    if os.path.exists(TOKEN_FILE) and open(TOKEN_FILE).read().strip():
        req.add_header("Authorization", "Bearer " + open(TOKEN_FILE).read().strip())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_state():
    path = f"/api/v1/namespaces/{NS}/configmaps/poller-state"
    try:
        return kube("GET", path)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return kube("POST", f"/api/v1/namespaces/{NS}/configmaps",
                    {"metadata": {"name": "poller-state"}, "data": {}})


def active(pipeline):
    runs = kube("GET", f"/apis/tekton.dev/v1/namespaces/{NS}/pipelineruns"
                       f"?labelSelector=tekton.dev/pipeline%3D{pipeline}")["items"]
    return [r["metadata"]["name"] for r in runs if not r.get("status", {}).get("completionTime")]


def start(pipeline, params, labels, timeout):
    body = {
        "apiVersion": "tekton.dev/v1", "kind": "PipelineRun",
        "metadata": {"generateName": pipeline + "-",
                     "labels": {"hpa-demo.cicd/trigger": "poller", **labels}},
        "spec": {
            "pipelineRef": {"name": pipeline},
            "params": [{"name": k, "value": v} for k, v in params.items()],
            "taskRunTemplate": {"serviceAccountName": "pipeline"},
            "timeouts": {"pipeline": timeout},
            "workspaces": [{"name": "source", "volumeClaimTemplate": {"spec": {
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": "2Gi"}}}}}],
        },
    }
    run = kube("POST", f"/apis/tekton.dev/v1/namespaces/{NS}/pipelineruns", body)
    log("started", run["metadata"]["name"], params)


def version_key(tag):
    return [int(n) for n in re.findall(r"\d+", tag)]


def main():
    cm = load_state()
    data = dict(cm.get("data") or {})  # a copy, to compare against at the end

    # --- commits on BRANCH -> CI
    head = gh(f"repos/{REPO}/commits/{BRANCH}")["sha"]
    last = data.get("main", "")
    if head != last:
        busy = active("hpa-demo-ci")
        if busy:
            log(f"new commit {head[:7]}, waiting for {busy[0]}")
        else:
            build = True
            if last:
                try:
                    commits = gh(f"repos/{REPO}/compare/{last}...{head}")["commits"]
                    build = any("[skip ci]" not in c["commit"]["message"] for c in commits)
                except urllib.error.HTTPError:
                    pass  # old commit gone (force push): build
            if build:
                start("hpa-demo-ci", {"GIT_URL": GIT_URL, "GIT_REVISION": head},
                      {"hpa-demo.cicd/commit": head}, "1h")
            else:
                log(f"{head[:7]}: only [skip ci] commits, nothing to build")
            data["main"] = head
    # --- tags -> release
    tags = {t["name"]: t["commit"]["sha"] for t in gh(f"repos/{REPO}/tags?per_page=100")
            if TAG_RE.match(t["name"])}
    if "tags" not in data:
        data["tags"] = json.dumps(sorted(tags))
        log(f"first run: {len(tags)} existing tags won't be released")
    else:
        seen = set(json.loads(data["tags"]))
        new = sorted(set(tags) - seen, key=version_key)
        if new:
            busy = active("hpa-demo-release")
            if busy:
                log(f"new tag {new[-1]}, waiting for {busy[0]}")
            else:
                rel = new[-1]
                if len(new) > 1:
                    log("skipping older new tags:", ", ".join(new[:-1]))
                start("hpa-demo-release",
                      {"GIT_URL": GIT_URL, "RELEASE": rel, "GIT_REVISION": tags[rel]},
                      {"hpa-demo.cicd/release": rel, "hpa-demo.cicd/commit": tags[rel]}, "2h")
                data["tags"] = json.dumps(sorted(seen | set(new)))

    if data != (cm.get("data") or {}):
        cm["data"] = data
        kube("PUT", f"/api/v1/namespaces/{NS}/configmaps/poller-state", cm)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        log("HTTP error:", e.code, e.url.split("?")[0])
        sys.exit(1)
