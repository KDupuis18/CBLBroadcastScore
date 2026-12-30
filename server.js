import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { createHash, randomUUID, timingSafeEqual } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { AccessToken, TrackSource } from 'livekit-server-sdk';

const ROOM = 'party-line';
const MAX_BODY = 2048;
const MAX_FAILURES = 20; // wrong passcodes per address per minute
const WINDOW_MS = 60_000;

// Only these files are ever served.
const FILES = {
  '/': ['public/index.html', 'text/html; charset=utf-8'],
  '/app.js': ['public/app.js', 'text/javascript; charset=utf-8'],
  '/style.css': ['public/style.css', 'text/css; charset=utf-8'],
  '/livekit-client.js': [
    'node_modules/livekit-client/dist/livekit-client.umd.js',
    'text/javascript; charset=utf-8',
  ],
};

export function readConfig(env) {
  const required = ['LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET', 'CREW_PASSCODE'];
  const missing = required.filter((key) => !env[key]?.trim());
  if (missing.length) throw new Error(`Missing settings: ${missing.join(', ')} (see .env.example)`);
  return {
    livekitUrl: env.LIVEKIT_URL.trim(),
    apiKey: env.LIVEKIT_API_KEY.trim(),
    apiSecret: env.LIVEKIT_API_SECRET.trim(),
    passcode: env.CREW_PASSCODE.trim(),
    trustProxy: env.TRUST_PROXY === '1',
  };
}

const digest = (text) => createHash('sha256').update(text).digest();

async function readJson(req) {
  let body = '';
  for await (const chunk of req) {
    body += chunk;
    if (body.length > MAX_BODY) throw new Error('Body too large');
  }
  return JSON.parse(body);
}

export function createApp(config) {
  const passcodeDigest = digest(config.passcode);
  let failures = new Map();
  let windowStart = Date.now();

  function failureCount(address) {
    if (Date.now() - windowStart > WINDOW_MS) {
      failures = new Map();
      windowStart = Date.now();
    }
    return failures.get(address) ?? 0;
  }

  function clientAddress(req) {
    const forwarded = config.trustProxy && req.headers['x-forwarded-for'];
    // The last entry is the one our own proxy added; earlier ones can be faked.
    return forwarded ? forwarded.split(',').at(-1).trim() : req.socket.remoteAddress;
  }

  async function join(req) {
    const address = clientAddress(req);
    if (failureCount(address) >= MAX_FAILURES) {
      return [429, { error: 'Too many wrong passcodes. Wait a minute and try again.' }];
    }

    let body;
    try {
      body = await readJson(req);
    } catch {
      return [400, { error: 'Bad request.' }];
    }

    const passcode = typeof body?.passcode === 'string' ? body.passcode.trim() : '';
    if (!timingSafeEqual(digest(passcode), passcodeDigest)) {
      failures.set(address, failureCount(address) + 1);
      return [401, { error: 'Wrong passcode.' }];
    }

    const name = typeof body.name === 'string' ? body.name.trim().slice(0, 30) : '';
    if (!name) return [400, { error: 'Enter your name or position.' }];

    const token = new AccessToken(config.apiKey, config.apiSecret, {
      identity: randomUUID(),
      name,
      ttl: '10m', // only needs to last long enough to connect
    });
    token.addGrant({
      room: ROOM,
      roomJoin: true,
      canSubscribe: true,
      canPublish: true,
      canPublishSources: [TrackSource.MICROPHONE],
      canPublishData: false,
    });
    return [200, { url: config.livekitUrl, token: await token.toJwt() }];
  }

  return createServer(async (req, res) => {
    try {
      const path = req.url.split('?')[0];
      if (path === '/api/join' && req.method === 'POST') {
        const [status, body] = await join(req);
        res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        return res.end(JSON.stringify(body));
      }
      if (path === '/healthz') return res.end('ok');

      const file = Object.hasOwn(FILES, path) && FILES[path];
      if (!file || req.method !== 'GET') {
        res.writeHead(404);
        return res.end('Not found');
      }
      const content = await readFile(new URL(file[0], import.meta.url));
      res.writeHead(200, {
        'Content-Type': file[1],
        'Cache-Control': 'no-cache',
        'X-Content-Type-Options': 'nosniff',
        'X-Frame-Options': 'DENY',
      });
      res.end(content);
    } catch (error) {
      console.error(error);
      if (!res.headersSent) res.writeHead(500);
      res.end();
    }
  });
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  let config;
  try {
    config = readConfig(process.env);
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
  const port = Number(process.env.PORT) || 3000;
  createApp(config).listen(port, () => console.log(`Crew comms on http://localhost:${port}`));
}
