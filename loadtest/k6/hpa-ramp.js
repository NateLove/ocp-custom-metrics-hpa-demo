// k6 load profile for the custom-metric HPA demo.
//
// Uses an OPEN model (ramping-arrival-rate): k6 keeps sending the target req/s
// no matter how slow the app gets, the way real users behave. Response time then
// rises with load, the HPA scales out, and the latency comes back down.
//
// Env vars:
//   BASE_URL       target, e.g. https://latency-api-hpa-demo.apps.example.com
//                  or http://latency-api.hpa-demo.svc:8080 in-cluster  (required)
//   PEAK_RPS       peak arrival rate                 (default 600 -> ~4 pods)
//   STEP_DURATION  length of each ramp step          (default 3m)
//   HOLD_DURATION  how long to hold peak             (default 5m)
//   COOLDOWN       low-load tail to watch scale-in   (default 5m)
//   MAX_VUS        VU ceiling                        (default 1000)
//
// With the default simulation (20ms + 1ms per req/s per pod) and a 200ms target,
// each pod comfortably handles ~150-180 req/s, so:
//   PEAK_RPS=300 -> ~2 pods, 600 -> ~4 pods, 900 -> ~5-6 pods, 1500 -> ~9-10 pods
import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = (__ENV.BASE_URL || '').replace(/\/$/, '');
if (!BASE_URL) {
  throw new Error('BASE_URL is required, e.g. -e BASE_URL=https://latency-api-hpa-demo.apps.example.com');
}
const PEAK = parseInt(__ENV.PEAK_RPS || '600', 10);
const STEP = __ENV.STEP_DURATION || '3m';
const HOLD = __ENV.HOLD_DURATION || '5m';
const COOLDOWN = __ENV.COOLDOWN || '5m';
const BASELINE = Math.max(10, Math.round(PEAK / 12));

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
  scenarios: {
    hpa_ramp: {
      executor: 'ramping-arrival-rate',
      startRate: BASELINE,
      timeUnit: '1s',
      preAllocatedVUs: 50,
      maxVUs: parseInt(__ENV.MAX_VUS || '1000', 10),
      stages: [
        { target: BASELINE, duration: '1m' },               // baseline: 1 pod is plenty
        { target: Math.round(PEAK * 0.33), duration: STEP }, // step 1
        { target: Math.round(PEAK * 0.66), duration: STEP }, // step 2
        { target: PEAK, duration: STEP },                    // step 3
        { target: PEAK, duration: HOLD },                    // hold at peak - replicas settle
        { target: BASELINE, duration: '1m' },                // drop
        { target: BASELINE, duration: COOLDOWN },            // watch scale-in
      ],
    },
  },
  thresholds: {
    // The demo "passes" if errors stay low; latency is expected to spike during scale-out.
    http_req_failed: ['rate<0.02'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

const PRODUCT_COUNT = 25;
const CATEGORIES = ['compute', 'storage', 'network', 'security', 'observability'];

export default function () {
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
