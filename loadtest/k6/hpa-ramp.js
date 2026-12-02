// k6 load profile for the custom-metric HPA demo.
//
// Uses an OPEN model (ramping-arrival-rate): k6 keeps sending the target req/s
// no matter how slow the app gets, the way real users behave. Response time then
// rises with load, the HPA scales out, and the latency comes back down.
//
// Env vars:
//   TARGETS        comma-separated base URLs; each gets its own scenario with the
//                  SAME load profile, so apps compare fairly, e.g.
//                  http://latency-api.hpa-demo.svc:8080,http://concurrency-api.hpa-demo.svc:8080
//   BASE_URL       single target (used when TARGETS is unset)
//   PEAK_RPS       peak arrival rate PER TARGET      (default 600)
//   STEP_DURATION  length of each ramp step          (default 3m)
//   HOLD_DURATION  how long to hold peak             (default 5m)
//   COOLDOWN       low-load tail to watch scale-in   (default 5m)
//   MAX_VUS        VU ceiling PER TARGET             (default 1000 for one target, 500 for several)
//
// Roughly where each app settles at a given peak (default settings):
//   latency-api      (200 ms target)      300 -> ~2 pods, 600 -> ~4, 900 -> ~5-6
//   concurrency-api  (10 in flight/pod)   300 -> ~3 pods, 600 -> ~6, 900 -> ~9
//   cpu-api          (70% of 500m CPU)    600 -> ~5-7 pods (depends on node CPU speed)
import http from 'k6/http';
import { check } from 'k6';

const TARGETS = (__ENV.TARGETS || __ENV.BASE_URL || '')
  .split(',').map((t) => t.trim().replace(/\/$/, '')).filter((t) => t);
if (TARGETS.length === 0) {
  throw new Error('Set TARGETS (comma-separated) or BASE_URL, e.g. -e BASE_URL=https://latency-api-hpa-demo.apps.example.com');
}
// Scenario name from the host: http://concurrency-api.hpa-demo.svc:8080 -> concurrency_api
const appName = (url) => url.replace(/^https?:\/\//, '').split(/[.:/]/)[0].replace(/[^A-Za-z0-9_]/g, '_');
const PEAK = parseInt(__ENV.PEAK_RPS || '600', 10);
const STEP = __ENV.STEP_DURATION || '3m';
const HOLD = __ENV.HOLD_DURATION || '5m';
const COOLDOWN = __ENV.COOLDOWN || '5m';
const BASELINE = Math.max(10, Math.round(PEAK / 12));
const MAX_VUS = parseInt(__ENV.MAX_VUS || (TARGETS.length > 1 ? '500' : '1000'), 10);

export const options = {
  discardResponseBodies: true,
  insecureSkipTLSVerify: true,
  // Keep-alive connections are reused (default). The app closes each connection
  // after server.tomcat.max-keep-alive-requests (application.yaml), so connections churn
  // and traffic re-balances onto NEW pods as the HPA scales out - without k6
  // burning a local port per request. (A new connection per request exhausts
  // ephemeral ports above ~450 req/s: "connect: cannot assign requested address".)
  // NEW_CONNECTION_PER_ITERATION=true forces the old behaviour for low-rate tests.
  noVUConnectionReuse: (__ENV.NEW_CONNECTION_PER_ITERATION || 'false') === 'true',
  scenarios: Object.fromEntries(TARGETS.map((url) => [appName(url), {
      executor: 'ramping-arrival-rate',
      env: { TARGET_URL: url },
      tags: { app: appName(url) },
      startRate: BASELINE,
      timeUnit: '1s',
      preAllocatedVUs: 50,
      maxVUs: MAX_VUS,
      stages: [
        { target: BASELINE, duration: '1m' },               // baseline: 1 pod is plenty
        { target: Math.round(PEAK * 0.33), duration: STEP }, // step 1
        { target: Math.round(PEAK * 0.66), duration: STEP }, // step 2
        { target: PEAK, duration: STEP },                    // step 3
        { target: PEAK, duration: HOLD },                    // hold at peak - replicas settle
        { target: BASELINE, duration: '1m' },                // drop
        { target: BASELINE, duration: COOLDOWN },            // watch scale-in
      ],
  }])),
  thresholds: {
    // The demo "passes" if errors stay low; latency is expected to spike during scale-out.
    http_req_failed: ['rate<0.02'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

const PRODUCT_COUNT = 25;
const CATEGORIES = ['compute', 'storage', 'network', 'security', 'observability'];

export default function () {
  const BASE_URL = __ENV.TARGET_URL;
  const r = Math.random();
  let res;
  if (r < 0.6) {
    const id = 1 + Math.floor(Math.random() * PRODUCT_COUNT);
    res = http.get(`${BASE_URL}/api/products/${id}`, { tags: { name: 'GET /api/products/{id}' } });
  } else if (r < 0.9) {
    const cat = CATEGORIES[Math.floor(Math.random() * CATEGORIES.length)];
    res = http.get(`${BASE_URL}/api/products?q=${cat}&limit=20`, { tags: { name: 'GET /api/products' } });
  } else {
    const body = JSON.stringify({
      name: `k6-item-${__VU}-${__ITER}`,
      category: CATEGORIES[__ITER % CATEGORIES.length],
      price: 19.99,
      stock: 5,
    });
    res = http.post(`${BASE_URL}/api/products`, body, {
      headers: { 'Content-Type': 'application/json' },
      tags: { name: 'POST /api/products' },
    });
  }
  check(res, { 'status is 2xx': (r) => r.status >= 200 && r.status < 300 });
}
