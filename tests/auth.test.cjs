const assert = require('node:assert/strict');
const { createHash, webcrypto } = require('node:crypto');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const CONFIG = { url: 'https://login.example.com', clientId: 'client-1', scope: 'openid' };
const API = 'https://api.example.com/jobs';
const json = (status, body = {}) => ({ ok: status < 400, status, json: async () => body });
const tokens = (name) => json(200, { access_token: name, expires_in: 900 });
const session = (overrides) => ({ accessToken: 'old', refreshToken: 'refresh-1', expiresAt: Date.now() + 600000, ...overrides });

function browser({ search = '', stored = {}, respond }) {
  const storage = new Map(Object.entries(stored).map(([key, value]) => [key, JSON.stringify(value)]));
  const page = { calls: [], visited: [], signedOut: [], storage };
  const location = { origin: 'https://dashboard.example.com', pathname: '/', search, assign: (url) => page.visited.push(new URL(url)) };
  const context = vm.createContext({
    Date, URLSearchParams, TextEncoder, Uint8Array, btoa, crypto: webcrypto, location,
    history: { replaceState: (_state, _title, path) => { location.search = ''; page.cleaned = path; } },
    sessionStorage: { getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: (key) => storage.delete(key) },
    fetch: async (url, options) => {
      const call = { url: String(url), options, form: new URLSearchParams(options.body), token: options.headers.Authorization };
      page.calls.push(call);
      return respond(call);
    },
  });
  vm.runInContext(readFileSync(resolve(__dirname, '../frontend/auth.js'), 'utf8'), context);
  page.auth = context.createAuth(CONFIG, { onSignedOut: (message) => page.signedOut.push(message) });
  page.renewals = () => page.calls.filter((call) => call.form.get('grant_type') === 'refresh_token').length;
  return page;
}

test('sign-in sends a one-time challenge and keeps the matching secret in this tab', async () => {
  const page = browser({});
  await page.auth.signIn();
  const query = page.visited[0].searchParams;
  const pending = JSON.parse(page.storage.get('job-finder-sign-in'));
  assert.equal(query.get('response_type'), 'code');
  assert.equal(query.get('redirect_uri'), 'https://dashboard.example.com/');
  assert.equal(query.get('state'), pending.state);
  assert.equal(query.get('code_challenge_method'), 'S256');
  assert.equal(query.get('code_challenge'), createHash('sha256').update(pending.verifier).digest('base64url'));
  assert.ok(pending.verifier.length >= 43);
  assert.ok(!page.visited[0].href.includes(pending.verifier));
});

test('returning from sign-in exchanges the code and removes it from the address bar', async () => {
  const page = browser({ search: '?code=abc&state=s1', stored: { 'job-finder-sign-in': { state: 's1', verifier: 'v1' } }, respond: () => json(200, { access_token: 'a', refresh_token: 'r', expires_in: 900 }) });
  await page.auth.completeSignIn();
  assert.equal(page.calls[0].url, 'https://login.example.com/oauth2/token');
  assert.equal(page.calls[0].form.get('code_verifier'), 'v1');
  assert.equal(page.calls[0].form.get('code'), 'abc');
  assert.equal(page.cleaned, '/');
  assert.equal(page.auth.signedIn(), true);
  assert.equal(page.storage.has('job-finder-sign-in'), false);
});

test('a sign-in this tab did not start is refused before the code is used', async () => {
  for (const stored of [{}, { 'job-finder-sign-in': { state: 'expected', verifier: 'v' } }]) {
    const page = browser({ search: '?code=abc&state=forged', stored, respond: () => assert.fail('no request expected') });
    await assert.rejects(page.auth.completeSignIn(), /sign in again/);
    assert.equal(page.auth.signedIn(), false);
    assert.equal(page.cleaned, '/');
  }
});

test('requests carry the token and keep their own headers', async () => {
  const page = browser({ stored: { 'job-finder-session': session() }, respond: () => json(200) });
  await page.auth.fetch(API, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert.equal(page.calls[0].token, 'Bearer old');
  assert.equal(page.calls[0].options.headers['Content-Type'], 'application/json');
  assert.equal(page.calls[0].options.method, 'PATCH');
});

test('parallel requests share one renewal of an expiring token', async () => {
  const page = browser({ stored: { 'job-finder-session': session({ expiresAt: Date.now() + 1000 }) }, respond: (call) => call.url === API ? json(200) : tokens('new') });
  await Promise.all([1, 2, 3, 4].map(() => page.auth.fetch(API)));
  assert.equal(page.renewals(), 1);
  assert.deepEqual(page.calls.filter((call) => call.url === API).map((call) => call.token), Array(4).fill('Bearer new'));
  assert.equal(JSON.parse(page.storage.get('job-finder-session')).refreshToken, 'refresh-1');
});

test('a rejected token is renewed and retried once, never in a loop', async () => {
  const page = browser({ stored: { 'job-finder-session': session() }, respond: (call) => call.url === API ? json(401) : tokens('new') });
  assert.equal((await page.auth.fetch(API)).status, 401);
  assert.equal(page.renewals(), 1);
  assert.equal(page.calls.filter((call) => call.url === API).length, 2);
});

test('a refused renewal ends the session, but an outage does not', async () => {
  const expired = { 'job-finder-session': session({ expiresAt: 0 }) };
  const refused = browser({ stored: expired, respond: () => json(400) });
  await assert.rejects(refused.auth.fetch(API), /Sign in/);
  assert.equal(refused.auth.signedIn(), false);
  assert.equal(refused.signedOut.length, 1);
  const outage = browser({ stored: expired, respond: () => json(503) });
  await assert.rejects(outage.auth.fetch(API), /503/);
  assert.equal(outage.auth.signedIn(), true);
  assert.equal(outage.signedOut.length, 0);
});

test('signing out during a renewal does not bring the session back', async () => {
  let finish;
  const page = browser({ stored: { 'job-finder-session': session({ expiresAt: 0 }) }, respond: (call) => call.url.endsWith('/token') ? new Promise((done) => { finish = () => done(tokens('new')); }) : json(200) });
  const pending = page.auth.fetch(API);
  await page.auth.signOut();
  finish();
  await assert.rejects(pending, /Sign in/);
  assert.equal(page.storage.has('job-finder-session'), false);
});

test('sign-out revokes the session and leaves even when revoking fails', async () => {
  const page = browser({ stored: { 'job-finder-session': session() }, respond: () => { throw new Error('offline'); } });
  await page.auth.signOut();
  assert.equal(page.calls[0].url, 'https://login.example.com/oauth2/revoke');
  assert.equal(page.calls[0].form.get('token'), 'refresh-1');
  assert.equal(page.visited[0].pathname, '/logout');
  assert.equal(page.visited[0].searchParams.get('logout_uri'), 'https://dashboard.example.com/');
  assert.equal(page.storage.size, 0);
});
