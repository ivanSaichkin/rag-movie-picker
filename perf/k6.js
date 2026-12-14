import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate, Trend } from 'k6/metrics';

const baseURL = (__ENV.API_URL || 'http://127.0.0.1:8080').replace(/\/$/, '');
const email = __ENV.TEST_EMAIL;
const password = __ENV.TEST_PASSWORD;

const recommendationErrors = new Rate('recommendation_errors');
const recommendationLatency = new Trend('recommendation_latency_ms', true);

export const options = {
  scenarios: {
    recommendations: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: [
        { duration: '30s', target: 5 },
        { duration: '1m', target: 10 },
        { duration: '1m', target: 20 },
        { duration: '30s', target: 0 },
      ],
    },
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    recommendation_errors: ['rate<0.01'],
    http_req_duration: ['p(95)<5000'],
  },
};

export function setup() {
  if (!email || !password) {
    throw new Error('TEST_EMAIL and TEST_PASSWORD are required');
  }

  const response = http.post(
    `${baseURL}/api/v1/auth/login`,
    JSON.stringify({ email, password }),
    { headers: { 'Content-Type': 'application/json' }, tags: { endpoint: 'login' } },
  );
  if (response.status !== 200) {
    throw new Error(`login failed: ${response.status} ${response.body}`);
  }

  const token = response.json('access_token');
  if (!token) {
    throw new Error('login response does not contain access_token');
  }
  return { token };
}

export default function (data) {
  const response = http.post(
    `${baseURL}/api/v1/recommendations`,
    JSON.stringify({
      query: 'космос',
      limit: 3,
      filters: { genre_ids: [] },
      disable_llm: true,
      generate_explanations: false,
    }),
    {
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${data.token}`,
      },
      tags: { endpoint: 'recommendations' },
    },
  );

  const ok = check(response, {
    'recommendations: status is 200': (result) => result.status === 200,
    'recommendations: has mode': (result) => {
      try {
        return Boolean(result.json('mode'));
      } catch {
        return false;
      }
    },
  });

  recommendationErrors.add(!ok);
  recommendationLatency.add(response.timings.duration);
  sleep(0.5);
}
