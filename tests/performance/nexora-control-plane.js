import http from 'k6';
import { check, sleep } from 'k6';
import { Rate } from 'k6/metrics';

const errors = new Rate('nexora_request_errors');
const base = (__ENV.NEXORA_BASE_URL || '').replace(/\/$/, '');
const token = __ENV.NEXORA_ACCESS_TOKEN || '';

export const options = {
  scenarios: {
    control_plane_ramp: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: [
        { duration: '1m', target: 25 },
        { duration: '2m', target: 100 },
        { duration: '2m', target: 250 },
        { duration: '1m', target: 0 },
      ],
      gracefulRampDown: '30s',
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.005'],
    http_req_duration: ['p(95)<500'],
    nexora_request_errors: ['rate<0.005'],
  },
};

export default function () {
  if (!base) throw new Error('Set NEXORA_BASE_URL to a staging NEXORA API URL.');
  const headers = token
    ? { Authorization: 'Bearer ' + token, Accept: 'application/json' }
    : { Accept: 'application/json' };

  const health = http.get(base + '/health', { headers, tags: { endpoint: 'health' } });
  const healthOk = check(health, { 'health returns 200': (r) => r.status === 200 });
  errors.add(!healthOk);

  const capabilities = http.get(base + '/api/capabilities', {
    headers, tags: { endpoint: 'capabilities' },
  });
  const capabilitiesOk = check(capabilities, {
    'capabilities returns 200': (r) => r.status === 200,
    'hosted API keeps local compute disabled': (r) => {
      if (r.status !== 200) return false;
      try { return r.json().cloud_compute_enabled === false; } catch (_) { return false; }
    },
  });
  errors.add(!capabilitiesOk);

  if (token) {
    const account = http.get(base + '/api/v1/auth/me', {
      headers, tags: { endpoint: 'account_me' },
    });
    const accountOk = check(account, {
      'authenticated account endpoint returns 200': (r) => r.status === 200,
    });
    errors.add(!accountOk);
  }
  sleep(1);
}
