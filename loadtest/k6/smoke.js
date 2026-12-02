// Quick sanity check: 30s at a low rate. Confirms routing works and the
// custom metric starts flowing before you run the full ramp.
//   k6 run -e BASE_URL=https://... loadtest/k6/smoke.js
//   k6 run -e TARGETS=https://a...,https://b... loadtest/k6/smoke.js
import http from 'k6/http';
import { check } from 'k6';

// TARGETS (comma-separated) or BASE_URL; every target gets each iteration's request
const TARGETS = (__ENV.TARGETS || __ENV.BASE_URL || '')
  .split(',').map((t) => t.trim().replace(/\/$/, '')).filter((t) => t);
if (TARGETS.length === 0) {
  throw new Error('Set TARGETS or BASE_URL');
}

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    smoke: { executor: 'constant-arrival-rate', rate: 10, timeUnit: '1s', duration: '30s', preAllocatedVUs: 5, maxVUs: 20 },
  },
  thresholds: { http_req_failed: ['rate<0.01'], http_req_duration: ['p(95)<500'] },
};

export default function () {
  for (const base of TARGETS) {
    const res = http.get(`${base}/api/products/${1 + Math.floor(Math.random() * 25)}`);
    check(res, { 'status 200': (r) => r.status === 200 });
  }
}
