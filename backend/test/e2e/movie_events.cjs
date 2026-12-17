const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { chromium } = require('playwright');

async function run(browser) {
  const baseURL = process.argv[2];
  const page = await browser.newPage({ baseURL });
  page.setDefaultTimeout(8000);
  const path = '/api/v1/movie-events';
  const events = [];
  page.on('request', request => {
    if (request.url() === baseURL + path) events.push(request.postDataJSON());
  });

  async function register(email) {
    const response = await page.request.post('/api/v1/auth/register', { data: { email, password: 'password123' } });
    assert.equal(response.status(), 201);
    return (await response.json()).access_token;
  }

  async function submit(query) {
    await page.fill('#query', query);
    const answer = page.waitForResponse(baseURL + '/api/v1/recommendations');
    await page.press('#query', 'Enter');
    const response = await answer;
    assert.equal(response.status(), 200);
    return (await response.json()).recommendation_id;
  }

  async function open(index, source) {
    const sent = page.waitForResponse(baseURL + path);
    await page.locator('.filmstrip-frame').nth(index).click();
    await page.waitForSelector('#poster-view[open]');
    await page.keyboard.press('Escape');
    assert.equal((await sent).status(), 204);
    const event = events.at(-1);
    assert.equal(event.recommendation_id, source);
    assert.equal(event.movie_id, 603);
    assert.equal(event.action, 'card_open');
  }

  const other = await register('other@example.org');
  const owner = await register('owner@example.org');
  await page.goto('/');
  const first = await submit('космос');
  await page.click('#mode-toggle');
  await page.locator('.mode-option', { hasText: 'С LLM' }).click();
  const second = await submit('фантастика');
  assert.ok(first && second && first !== second);
  async function checkExplanation() {
    const explanation = page.locator('.recommendation .assistant-text');
    assert.equal(await explanation.innerText(), 'Герои обнаруживают, что привычный мир — симуляция.');
    assert.equal(await page.locator('.recommendation-details .movie-explanation').count(), 0);
  }
  await checkExplanation();
  await page.locator('.filmstrip-frame').first().hover();
  assert.equal(events.length, 0);
  await open(1, second);
  await page.reload();
  await checkExplanation();
  await open(0, first);
  await open(0, first);
  assert.equal(events.length, 3);
  assert.equal(new Set(events.map(event => event.event_id)).size, 3);

  async function post(token, data, status) {
    const headers = token ? { Authorization: 'Bearer ' + token } : {};
    const response = await page.request.post(path, { headers, data });
    assert.equal(response.status(), status);
  }
  await post(owner, events[0], 204);
  await post(other, events[0], 404);
  await post(null, events[0], 401);
  await post(owner, { ...events[0], event_id: randomUUID(), movie_id: 604 }, 404);
  await post(owner, { ...events[0], recommendation_id: first }, 404);
  await post(owner, { ...events[0], action: 'visible' }, 422);
  await post(other, { ...events[0], user_id: randomUUID() }, 422);
  const moviePath = '/api/v1/my/movies/603';
  async function change(selector, method = 'PUT') {
    const response = page.waitForResponse(r => r.url() === baseURL + moviePath && r.request().method() === method);
    await page.locator(selector).first().click();
    const result = await response;
    assert.equal(result.status(), method === 'PUT' ? 200 : 204);
    assert.ok(result.request().headers()['idempotency-key']);
    return result.request().headers();
  }
  const bookmark = '[data-action="bookmark"]';
  const original = await change(bookmark);
  assert.equal(original['x-recommendation-id'], first);
  const removed = await change(bookmark, 'DELETE');
  const retryDelete = () => page.request.delete(moviePath, { headers: {
    Authorization: 'Bearer ' + owner, 'Idempotency-Key': removed['idempotency-key'], 'X-Recommendation-ID': first,
  } });
  assert.equal((await retryDelete()).status(), 204);
  await change(bookmark);
  assert.equal((await retryDelete()).status(), 204);
  await change('.recommendation-actions [data-action="mark-watched"]');
  const headers = { Authorization: 'Bearer ' + owner, 'Idempotency-Key': original['idempotency-key'], 'X-Recommendation-ID': first };
  const data = { status: 'want_to_watch' };
  const retried = await page.request.put(moviePath, { headers, data });
  assert.equal(retried.status(), 200);
  assert.equal((await retried.json()).status, 'watched');
  assert.equal((await page.request.put(moviePath, { headers: { ...headers, Authorization: 'Bearer ' + other }, data })).status(), 404);
  assert.equal((await page.request.put(moviePath, { headers: { ...headers, 'Idempotency-Key': 'bad' }, data })).status(), 422);
  assert.equal((await page.request.delete(moviePath, { headers })).status(), 404);
  assert.equal((await page.request.put(moviePath, { headers: { ...headers, 'Idempotency-Key': randomUUID(), 'X-Recommendation-ID': randomUUID() }, data })).status(), 404);
  // Simulate a pre-ID chat response without changing the two stored snapshots.
  await page.route('**/api/v1/chats/*', async route => {
    const response = await route.fetch();
    const json = await response.json();
    delete json.turns[0].response.recommendation_id;
    await route.fulfill({ response, json });
  });
  await page.reload();
  await open(0, null);

  await page.reload();
  await page.click('#my-movies');
  await page.click('#tab-watched');
  const row = page.locator('.collection-row').first();
  await row.hover();
  await page.waitForSelector('.collection-row[aria-pressed="true"]');
  const sent = page.waitForResponse(baseURL + path);
  await row.click();
  assert.equal((await sent).status(), 204);
  assert.equal(events.at(-1).recommendation_id, null);
  await page.keyboard.press('Escape');
  await change('[data-action="like"]');
  await change('[data-action="dislike"]');
  await page.click('summary[aria-label="Другие действия"]');
  await change('[data-action="clear-rating"]');
  await change('[data-action="dislike"]');
  await page.click('summary[aria-label="Другие действия"]');
  await page.click('[data-action="remove"]');
  await change('#remove-confirm', 'DELETE');
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try { await run(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
