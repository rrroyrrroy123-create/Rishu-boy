#!/usr/bin/env node
// Local test: encrypted backup + auto-restore (redeploy par data na ude).
// Mock relay pinned backup rakhta hai. Pehle meaningful db ke saath store
// chalu karo -> backup mock relay ko jaye. Phir DATA_DIR khali karke
// (redeploy jaisa) dobara chalu karo -> settings/promo/customer/order
// pinned backup se wapas aayein, email OTP config ON dikhe.
const { spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const PORT = 3458;
const RELAY_PORT = 3459;
const BASE = `http://127.0.0.1:${PORT}`;
const SESSION_SECRET = 'test-session-secret-for-backup-restore-123456';
const RELAY_SECRET = 'test-relay-secret-for-backup-restore-123456';
let pass = 0;
let fail = 0;
function check(name, cond, extra = '') {
  if (cond) { pass += 1; console.log('PASS', name); }
  else { fail += 1; console.log('FAIL', name, extra); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Mock relay: POST /store/backup pin rakhta hai, GET latest wahi deta hai
let pinned = null;
let backupPosts = 0;
const relay = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (d) => { raw += d; });
  req.on('end', () => {
    const send = (code, obj) => {
      res.writeHead(code, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(obj));
    };
    if (req.headers['x-otp-relay-secret'] !== RELAY_SECRET) {
      return send(401, { ok: false });
    }
    if (req.method === 'POST' && req.url === '/store/backup') {
      const body = JSON.parse(raw);
      if (!body.meaningful) return send(400, { ok: false });
      pinned = { filename: body.filename, content_b64: body.content_b64 };
      backupPosts += 1;
      return send(200, { ok: true, pinned: true, message_id: backupPosts });
    }
    if (req.method === 'GET' && req.url === '/store/backup/latest') {
      if (!pinned) return send(404, { ok: false });
      return send(200, { ok: true, ...pinned });
    }
    return send(404, { ok: false });
  });
});

// Settings key encryption store jaisa hi (SESSION_SECRET se) taaki
// restored db mein emailApiKeyEnc decrypt ho sake
function encryptSecret(plain) {
  const key = crypto.createHash('sha256').update(`settings:${SESSION_SECRET}`).digest();
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
  const enc = Buffer.concat([cipher.update(plain, 'utf8'), cipher.final()]);
  return ['v1', iv.toString('base64url'), cipher.getAuthTag().toString('base64url'),
    enc.toString('base64url')].join('.');
}

function meaningfulDb() {
  return {
    products: [{
      id: 'netflix', logo: '', stock: 7, name: 'Netflix Premium', plan: '1 Month',
      price: 139, mrp: 649, category: 'OTT', badge: 'HOT', color: '#e50914',
      letter: 'N', desc: 'test', 
    }],
    orders: [{
      id: 'OMTEST123456', name: 'Test Buyer', contact: '9999999999',
      items: [{ id: 'netflix', name: 'Netflix Premium', plan: '1 Month', price: 139, qty: 1 }],
      total: 139, status: 'Pending', paymentStatus: 'unpaid',
      createdAt: new Date().toISOString()
    }],
    customers: [{
      id: 'cust-test-1', email: 'buyer@gmail.com', name: 'Test Buyer',
      createdAt: new Date().toISOString()
    }],
    settings: {
      upiId: 'rishuboy@fam', upiPayeeName: 'Rishu Raj', loginRequired: true,
      googleClientId: '', googleClientSecretEnc: '',
      emailProvider: 'brevo', emailApiKeyEnc: encryptSecret('test-brevo-key-xyz'),
      emailFrom: 'sender@gmail.com', emailFromName: 'OTT MARKET',
      smtpHost: '', smtpPort: 587, smtpUser: '', smtpPassEnc: '', smtpSecure: false
    },
    securityLog: [],
    promos: [
      { code: 'WELCOME10', type: 'percent', value: 10, minOrder: 0, maxDiscount: 0, expiresAt: '', useLimit: 0, usedCount: 0, active: true, createdAt: new Date().toISOString() },
      { code: 'BACKUPTEST10', type: 'percent', value: 10, minOrder: 0, maxDiscount: 0, expiresAt: '', useLimit: 0, usedCount: 0, active: true, createdAt: new Date().toISOString() }
    ]
  };
}

function startStore(dataDir) {
  const child = spawn('node', ['server.js'], {
    cwd: __dirname,
    env: {
      ...process.env,
      PORT: String(PORT),
      DATA_DIR: dataDir,
      ADMIN_PASSWORD: 'test-admin-password-123456',
      SESSION_SECRET,
      ADMIN_OTP_RELAY_SECRET: RELAY_SECRET,
      STORE_BACKUP_RELAY_URL: `http://127.0.0.1:${RELAY_PORT}`,
      STORE_BACKUP_DEBOUNCE_MS: '200',
      STORE_BACKUP_MIN_INTERVAL_MS: '0',
      LOGIN_REQUIRED: '1'
    },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  child.log = '';
  child.stdout.on('data', (d) => { child.log += d; });
  child.stderr.on('data', (d) => { child.log += d; });
  return child;
}
async function waitHealth() {
  for (let i = 0; i < 60; i++) {
    try {
      const res = await fetch(BASE + '/healthz');
      if (res.ok) return true;
    } catch { /* chalu ho raha hai */ }
    await sleep(200);
  }
  return false;
}
async function req(method, urlPath, { body, headers = {} } = {}) {
  const res = await fetch(BASE + urlPath, {
    method,
    headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined
  });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* html */ }
  return { status: res.status, json, text };
}
const relayHeaders = { 'x-otp-relay-secret': RELAY_SECRET };

async function main() {
  await new Promise((r) => relay.listen(RELAY_PORT, '127.0.0.1', r));

  // 1) Meaningful db ke saath boot -> backup mock relay ko pin ho
  const dir1 = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-backup-1-'));
  fs.writeFileSync(path.join(dir1, 'db.json'), JSON.stringify(meaningfulDb(), null, 2));
  let store = startStore(dir1);
  check('store boot (meaningful db)', await waitHealth());
  let config = await req('GET', '/api/config');
  check('config emailOtpEnabled ON (brevo settings)', config.json.emailOtpEnabled === true, JSON.stringify(config.json));
  check('config backupEnabled ON', config.json.backupEnabled === true);
  // Boot backup 20s par schedule hai; turant ke liye backup-now chalao
  const now = await req('POST', '/api/admin/relay/backup-now', { body: {}, headers: relayHeaders });
  check('backup-now pinned', now.status === 200 && now.json.ok === true && !!pinned,
    JSON.stringify(now.json));
  check('pinned backup encrypted hai (plain key/email nahi)',
    pinned && !Buffer.from(pinned.content_b64, 'base64').toString('utf8').includes('test-brevo-key') &&
    !Buffer.from(pinned.content_b64, 'base64').toString('utf8').includes('buyer@gmail.com'));
  store.kill('SIGTERM');
  await sleep(600);

  // 2) Redeploy jaisa: khali DATA_DIR (seed) -> pinned backup se restore
  const dir2 = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-backup-2-'));
  store = startStore(dir2);
  check('store boot (seed db, redeploy jaisa)', await waitHealth());
  let restored = false;
  for (let i = 0; i < 40; i++) {
    config = await req('GET', '/api/config');
    if (config.json.emailOtpEnabled === true && config.json.restoring === false) {
      restored = true;
      break;
    }
    await sleep(300);
  }
  check('redeploy ke baad emailOtpEnabled wapas ON (auto-restore)', restored,
    JSON.stringify(config.json));
  check('loginRequired ON', config.json.loginRequired === true);
  check('upiEnabled ON', config.json.upiEnabled === true);
  const status = await req('GET', '/api/admin/relay/backup-status', { headers: relayHeaders });
  check('backup-status: restored counts (order/customer/promo bache)',
    status.json.backup.restoredCounts &&
    status.json.backup.restoredCounts.orders === 1 &&
    status.json.backup.restoredCounts.customers === 1 &&
    status.json.backup.restoredCounts.promos === 3, // WELCOME10 + BACKUPTEST10 + HAPPYNEWYEAR gift
    JSON.stringify(status.json));
  const promo = await req('POST', '/api/promo/validate', {
    body: { code: 'BACKUPTEST10', items: [{ id: 'netflix', qty: 1 }] }
  });
  check('test promo restore ke baad chalta hai', promo.status === 200 && promo.json.discount > 0,
    JSON.stringify(promo.json));
  const gift = await req('POST', '/api/promo/validate', {
    body: { code: 'HAPPYNEWYEAR', items: [{ id: 'netflix', qty: 1 }] }
  });
  check('HAPPYNEWYEAR gift promo restore ke baad Rs20 discount deta hai',
    gift.status === 200 && gift.json.discount === 20, JSON.stringify(gift.json));
  const products = await req('GET', '/api/products');
  const netflix = (products.json.products || []).find((p) => p.id === 'netflix');
  check('product price/stock restore hue (139/7)',
    !!netflix && netflix.price === 139 && netflix.stock === 7, JSON.stringify(netflix));
  store.kill('SIGTERM');
  await sleep(600);

  // 3) Seed-only store achhe pinned backup ko overwrite na kare
  const before = pinned.content_b64;
  const dir3 = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-backup-3-'));
  // Is baar relay latest band karke seed boot karo: backup nahi jana chahiye
  const savedPinned = pinned;
  pinned = null;
  store = startStore(dir3);
  check('store boot (seed, koi pin nahi)', await waitHealth());
  await sleep(1500);
  config = await req('GET', '/api/config');
  check('seed boot par backup nahi gaya (pin khali raha)', pinned === null);
  check('seed config emailOtp OFF (koi jhootha ON nahi)',
    config.json.emailOtpEnabled === false);
  pinned = savedPinned;
  check('purana pinned backup waisa hi safe', pinned.content_b64 === before);
  store.kill('SIGTERM');
  await sleep(400);

  relay.close();
  console.log(`\n${pass} pass, ${fail} fail`);
  process.exit(fail ? 1 : 0);
}
main().catch((err) => {
  console.error(err);
  process.exit(1);
});
