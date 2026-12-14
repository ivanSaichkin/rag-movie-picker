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
  const second = await submit('фантастика');
  assert.ok(first && second && first !== second);
  await page.locator('.filmstrip-frame').first().hover();
  assert.equal(events.length, 0);
  await open(1, second);
  await page.reload();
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
  // Simulate a pre-ID chat response without changing the two stored snapshots.
  await page.route('**/api/v1/chats/*', async route => {
    const response = await route.fetch();
    const json = await response.json();
    delete json.turns[0].response.recommendation_id;
    await route.fulfill({ response, json });
  });
  await page.reload();
  await open(0, null);

  const saved = await page.request.put('/api/v1/my/movies/603', {
    headers: { Authorization: 'Bearer ' + owner }, data: { status: 'want_to_watch' },
  });
  assert.ok(saved.ok());
  await page.reload();
  await page.click('#my-movies');
  const row = page.locator('.collection-row').first();
  await row.hover();
  await page.waitForSelector('.collection-row[aria-pressed="true"]');
  const sent = page.waitForResponse(baseURL + path);
  await row.click();
  assert.equal((await sent).status(), 204);
  assert.equal(events.at(-1).recommendation_id, null);
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN });
  try { await run(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
