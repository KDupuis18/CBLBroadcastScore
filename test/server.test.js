import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { TokenVerifier } from 'livekit-server-sdk';
import { createApp, readConfig } from '../server.js';

const env = { LIVEKIT_URL: 'ws://lk', LIVEKIT_API_KEY: 'key', LIVEKIT_API_SECRET: 'secret', CREW_PASSCODE: 'gameday' };
let server, base;

before(async () => {
  server = createApp(readConfig({ ...env, TRUST_PROXY: '1' }));
  await new Promise((resolve) => server.listen(0, resolve));
  base = `http://localhost:${server.address().port}`;
});
after(() => server.close());

const join = (body, address = '1.1.1.1') => fetch(`${base}/api/join`, {
  method: 'POST',
  headers: { 'X-Forwarded-For': address },
  body: typeof body === 'string' ? body : JSON.stringify(body),
});

test('refuses to start without a passcode', () => {
  assert.throws(() => readConfig({ ...env, CREW_PASSCODE: ' ' }), /CREW_PASSCODE/);
});

test('right passcode gives a microphone-only token', async () => {
  const response = await join({ name: ' Replay ', passcode: 'gameday' });
  assert.equal(response.status, 200);
  const { url, token } = await response.json();
  assert.equal(url, 'ws://lk');
  const claims = await new TokenVerifier('key', 'secret').verify(token);
  assert.equal(claims.name, 'Replay');
  assert.equal(claims.video.room, 'party-line');
  assert.deepEqual(claims.video.canPublishSources, ['microphone']);
  assert.ok(!claims.video.roomAdmin);
});

test('rejects bad input', async () => {
  assert.equal((await join({ name: 'A', passcode: 'nope' })).status, 401);
  assert.equal((await join({ name: 'A', passcode: ['gameday'] })).status, 401);
  assert.equal((await join('null')).status, 401);
  assert.equal((await join({ name: '  ', passcode: 'gameday' })).status, 400);
  assert.equal((await join('{')).status, 400);
  assert.equal((await join('x'.repeat(5000))).status, 400);
});

test('slows down guessing for that address only', async () => {
  for (let i = 0; i < 20; i++) await join({ name: 'A', passcode: 'nope' }, `9.9.9.${i}, 2.2.2.2`);
  assert.equal((await join({ name: 'A', passcode: 'gameday' }, '2.2.2.2')).status, 429);
  assert.equal((await join({ name: 'A', passcode: 'gameday' }, '3.3.3.3')).status, 200);
});

test('serves the app and nothing else', async () => {
  for (const path of ['/', '/app.js', '/style.css', '/livekit-client.js']) {
    assert.equal((await fetch(base + path)).status, 200, path);
  }
  for (const path of ['/server.js', '/.env', '/package.json', '/constructor']) {
    assert.equal((await fetch(base + path)).status, 404, path);
  }
});
