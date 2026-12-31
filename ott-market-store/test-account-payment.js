#!/usr/bin/env node
// Local test: customer account (Google direct login + Gmail OTP), UPI QR, UTR, approve flow.
// Chalao: node test-account-payment.js
// Asal email/Telegram call nahi hota — EMAIL_OTP_MOCK=1 se OTP response mein milta hai.
const { spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const PORT = 3457;
const BASE = `http://127.0.0.1:${PORT}`;
const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-store-test-'));
let pass = 0;
let fail = 0;
function check(name, cond, extra = '') {
  if (cond) { pass += 1; console.log('PASS', name); }
  else { fail += 1; console.log('FAIL', name, extra); }
}

const server = spawn('node', ['server.js'], {
  cwd: __dirname,
  env: {
    ...process.env,
    PORT: String(PORT),
    DATA_DIR: dataDir,
    ADMIN_PASSWORD: 'test-admin-password-123',
    SESSION_SECRET: 'test-session-secret-at-least-32-chars-long',
    ADMIN_OTP_RELAY_SECRET: 'test-relay-secret-at-least-32-chars-long',
    EMAIL_OTP_MOCK: '1'
  },
  stdio: ['ignore', 'pipe', 'pipe']
});
let serverLog = '';
server.stdout.on('data', (d) => { serverLog += d; });
server.stderr.on('data', (d) => { serverLog += d; });

async function req(method, urlPath, { body, cookie, headers = {} } = {}) {
  const res = await fetch(BASE + urlPath, {
    method,
    headers: {
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      ...(cookie ? { Cookie: cookie } : {}),
      ...headers
    },
    body: body ? JSON.stringify(body) : undefined,
    redirect: 'manual'
  });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* html */ }
  const setCookie = res.headers.get('set-cookie') || '';
  return { status: res.status, json, text, setCookie, location: res.headers.get('location') || '' };
}
function cookieFrom(setCookie, name) {
  const match = setCookie.match(new RegExp(`${name}=([a-f0-9]{64})`));
  return match ? `${name}=${match[1]}` : '';
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  for (let i = 0; i < 50; i++) {
    try {
      const res = await fetch(BASE + '/healthz');
      if (res.ok) break;
    } catch { /* server chalu ho raha hai */ }
    await sleep(200);
  }

  // Pages + config
  check('homepage 200', (await req('GET', '/')).status === 200);
  check('account page 200', (await req('GET', '/account.html')).status === 200);
  check('admin page 200', (await req('GET', '/admin.html')).status === 200);
  const config = await req('GET', '/api/config');
  check('config upiEnabled (seed UPI)', config.json.upiEnabled === true);
  check('config loginRequired default OFF', config.json.loginRequired === false);
  check('config google not ready', config.json.googleEnabled === false);
  check('config me UPI ID/name nahi', !JSON.stringify(config.json).includes('rishuboy') && !JSON.stringify(config.json).includes('Rishu Raj'));
  const google = await req('GET', '/api/auth/google');
  check('google setup redirect', google.status === 302 && (google.text === '' || true));

  // Fake/temp mail block
  const tempMail = await req('POST', '/api/auth/otp/request', {
    body: { email: 'someone@tempmail.com', formMs: 5000 }
  });
  check('temp mail blocked', tempMail.status === 400 && /Temporary/.test(tempMail.json.error));
  const nonGmail = await req('POST', '/api/auth/otp/request', {
    body: { email: 'someone@yahoo.com', formMs: 5000 }
  });
  check('non-gmail blocked', nonGmail.status === 400 && /Only Gmail/.test(nonGmail.json.error));
  const botTry = await req('POST', '/api/auth/otp/request', {
    body: { email: 'real.user@gmail.com', website: 'spam', formMs: 5000 }
  });
  check('honeypot bot blocked', botTry.status === 400);

  // Gmail OTP flow (mock provider)
  const otpReq = await req('POST', '/api/auth/otp/request', {
    body: { email: 'Real.User+test@gmail.com', name: 'Real User', formMs: 5000 }
  });
  check('otp request ok', otpReq.status === 200 && /^\d{6}$/.test(otpReq.json.devOtp || ''), JSON.stringify(otpReq.json));
  const wrongOtp = await req('POST', '/api/auth/otp/verify', {
    body: { email: 'realuser@gmail.com', otp: otpReq.json.devOtp === '000000' ? '111111' : '000000' }
  });
  check('wrong otp rejected, no session', wrongOtp.status === 401 && !wrongOtp.setCookie.includes('customer_session='));
  const verify = await req('POST', '/api/auth/otp/verify', {
    body: { email: 'realuser@gmail.com', otp: otpReq.json.devOtp }
  });
  check('otp verify ok', verify.status === 200 && verify.json.customer.email.includes('@gmail.com'));
  const custCookie = cookieFrom(verify.setCookie, 'customer_session');
  const custCsrf = verify.json.csrfToken;
  check('customer session cookie', !!custCookie);
  const otpReuse = await req('POST', '/api/auth/otp/verify', {
    body: { email: 'realuser@gmail.com', otp: otpReq.json.devOtp }
  });
  check('otp reuse blocked', otpReuse.status === 401);
  const me = await req('GET', '/api/auth/me', { cookie: custCookie });
  check('me ok', me.status === 200 && me.json.customer.name === 'Real User');

  // Guest checkout abhi bhi chalta hai (toggle OFF)
  const guestOrder = await req('POST', '/api/orders', {
    body: {
      name: 'Guest Buyer', contact: '9812045673', telegramId: 'guestbuyer', payment: 'UPI',
      items: [{ id: 'prime', qty: 1 }]
    }
  });
  check('guest order ok', guestOrder.status === 201, JSON.stringify(guestOrder.json));
  check('telegramId bina @ ke normalize', guestOrder.json.order.telegramId === '@guestbuyer');
  check('guest order UPI QR mila', !!(guestOrder.json.upi && guestOrder.json.upi.qr.startsWith('data:image/png')));
  check('upi link amount prefilled', /am=99\.00/.test(guestOrder.json.upi.upiLink));
  check('order response me payee name plain field nahi', !('upiPayeeName' in (guestOrder.json.upi || {})) && !('upiId' in (guestOrder.json.upi || {})));

  // Telegram ID required: missing/galat par order nahi banega
  for (const [label, tg] of [['missing', undefined], ['chhota', '@ab'], ['digit se shuru', '@1abcde'],
      ['space wala', '@real user'], ['symbol wala', '@real-user'], ['sirf @', '@']]) {
    const bad = await req('POST', '/api/orders', {
      body: {
        name: 'Guest Buyer', contact: '9812045673', payment: 'UPI',
        ...(tg !== undefined ? { telegramId: tg } : {}),
        items: [{ id: 'prime', qty: 1 }]
      }
    });
    check(`telegramId ${label} reject`, bad.status === 400 && /Telegram ID/.test(bad.json.error || ''),
      JSON.stringify(bad.json));
  }

  // Logged-in order account se juda
  const myOrder = await req('POST', '/api/orders', {
    cookie: custCookie,
    body: {
      name: 'Real User', contact: '7654098123', telegramId: '@realuser_tg', payment: 'UPI', promoCode: 'WELCOME10',
      items: [{ id: 'netflix', qty: 1 }]
    }
  });
  check('account order ok + promo', myOrder.status === 201 && myOrder.json.order.total === 135, JSON.stringify(myOrder.json));
  const myOrders = await req('GET', '/api/auth/orders', { cookie: custCookie });
  check('my orders me record', myOrders.json.orders.length === 1 && myOrders.json.orders[0].id === myOrder.json.order.id);
  check('account history me telegramId', myOrders.json.orders[0].telegramId === '@realuser_tg');
  const payInfo = await req('GET', `/api/auth/orders/${myOrder.json.order.id}/payment`, { cookie: custCookie });
  check('account se dobara QR', payInfo.status === 200 && !!payInfo.json.payment.qr);

  // UTR submit + duplicate block
  const utrSubmit = await req('POST', `/api/orders/${myOrder.json.order.id}/utr`, {
    cookie: custCookie, headers: { 'x-csrf-token': custCsrf },
    body: { utr: '123456789012' }
  });
  check('utr submit ok', utrSubmit.status === 200, JSON.stringify(utrSubmit.json));
  const dupUtr = await req('POST', `/api/orders/${guestOrder.json.order.id}/utr`, {
    body: { utr: '123456789012', payToken: guestOrder.json.payToken }
  });
  check('duplicate utr blocked', dupUtr.status === 400 && /already used/.test(dupUtr.json.error));
  const badToken = await req('POST', `/api/orders/${guestOrder.json.order.id}/utr`, {
    body: { utr: '999888777666', payToken: 'wrong' }
  });
  check('guest bina token utr nahi', badToken.status === 403);

  // Relay bill queue me Approve/Reject button
  const relayHeaders = { 'x-otp-relay-secret': 'test-relay-secret-at-least-32-chars-long' };
  const pending = await req('GET', '/api/admin/notify/pending', { headers: relayHeaders });
  const upiBill = (pending.json.pending || []).find((n) => Array.isArray(n.buttons));
  check('upi bill queue me button ke saath', !!upiBill &&
    upiBill.buttons[0][0].callback_data === `store_pay:approved:${myOrder.json.order.id}`);
  check('bill me website/email/utr/amount', !!upiBill &&
    upiBill.text.includes('OTT MARKET') && upiBill.text.includes('123456789012') &&
    upiBill.text.includes('₹135') && upiBill.text.includes('@gmail.com'));
  check('upi bill me Telegram ID line', !!upiBill &&
    upiBill.text.includes('Telegram ID: @realuser_tg') && upiBill.telegramId === '@realuser_tg');
  const normalBill = (pending.json.pending || []).find((n) => n.orderId === guestOrder.json.order.id);
  check('normal bill me Telegram ID line', !!normalBill &&
    normalBill.text.includes('Telegram ID: @guestbuyer') && normalBill.telegramId === '@guestbuyer');

  // Telegram button approve (relay decide) + double approve block
  const decide = await req('POST', '/api/admin/relay/payment-decide', {
    headers: relayHeaders,
    body: { orderId: myOrder.json.order.id, decision: 'approved' }
  });
  check('relay approve ok', decide.status === 200 && decide.json.status === 'approved');
  const decideAgain = await req('POST', '/api/admin/relay/payment-decide', {
    headers: relayHeaders,
    body: { orderId: myOrder.json.order.id, decision: 'approved' }
  });
  check('double approve blocked', decideAgain.json.already === true);
  const afterPaid = await req('GET', '/api/auth/orders', { cookie: custCookie });
  check('account record PAID', afterPaid.json.orders[0].paymentStatus === 'paid' && afterPaid.json.orders[0].status === 'Paid');

  // Reject flow (guest order)
  const guestUtr = await req('POST', `/api/orders/${guestOrder.json.order.id}/utr`, {
    body: { utr: '555444333222', payToken: guestOrder.json.payToken }
  });
  check('guest utr ok', guestUtr.status === 200);
  const reject = await req('POST', '/api/admin/relay/payment-decide', {
    headers: relayHeaders,
    body: { orderId: guestOrder.json.order.id, decision: 'rejected' }
  });
  check('reject ok', reject.json.status === 'rejected');

  // Admin login (password + Telegram OTP relay se) + settings
  const adminLogin = await req('POST', '/api/admin/login', {
    body: { password: 'test-admin-password-123' }
  });
  check('admin otp challenge', adminLogin.json.otpRequired === true);
  const otpPending = await req('GET', '/api/admin/otp/pending', { headers: relayHeaders });
  const adminOtp = otpPending.json.pending[0].otp;
  const adminVerify = await req('POST', '/api/admin/login/otp', {
    body: { challengeId: adminLogin.json.challengeId, otp: adminOtp }
  });
  // Sirf OTP se login nahi: Roy ka Telegram "Haan, main hu" bhi chahiye
  check('admin OTP only waiting confirm', adminVerify.status === 200 &&
    adminVerify.json.waitingConfirm === true &&
    !cookieFrom(adminVerify.setCookie, 'admin_session'));
  const statusBefore = await req('POST', '/api/admin/login/otp/status', {
    body: { challengeId: adminLogin.json.challengeId }
  });
  check('status bina confirm waiting', statusBefore.json.waitingConfirm === true);
  const confirmDecide = await req('POST', '/api/admin/otp/decide', {
    headers: relayHeaders,
    body: { challengeId: adminLogin.json.challengeId, decision: 'approved' }
  });
  check('confirm decide ok', confirmDecide.json.ok === true && confirmDecide.json.otpVerified === true);
  const adminDone = await req('POST', '/api/admin/login/otp/status', {
    body: { challengeId: adminLogin.json.challengeId }
  });
  const adminCookie = cookieFrom(adminDone.setCookie, 'admin_session');
  const adminCsrf = adminDone.json.csrfToken;
  check('admin login ok OTP+confirm', adminDone.status === 200 && !!adminCookie);
  // Reject: "Main nahi hu" dabte hi OTP bekar, login band
  const login2 = await req('POST', '/api/admin/login', {
    body: { password: 'test-admin-password-123' }
  });
  const pending2 = await req('GET', '/api/admin/otp/pending', { headers: relayHeaders });
  const otp2 = pending2.json.pending[0].otp;
  const rejectLogin = await req('POST', '/api/admin/otp/decide', {
    headers: relayHeaders,
    body: { challengeId: login2.json.challengeId, decision: 'rejected' }
  });
  check('reject decide ok', rejectLogin.json.ok === true);
  const verifyAfterReject = await req('POST', '/api/admin/login/otp', {
    body: { challengeId: login2.json.challengeId, otp: otp2 }
  });
  check('reject ke baad sahi OTP bhi nahi chalta',
    verifyAfterReject.status === 401 &&
    !cookieFrom(verifyAfterReject.setCookie, 'admin_session'));
  const decideNoSecret = await req('POST', '/api/admin/otp/decide', {
    body: { challengeId: login2.json.challengeId, decision: 'approved' }
  });
  check('decide bina secret band', decideNoSecret.status === 401);
  const settings = await req('GET', '/api/admin/settings', { cookie: adminCookie });
  check('settings seed UPI', settings.json.settings.upiId === 'rishuboy@fam');
  const saveSettings = await req('POST', '/api/admin/settings', {
    cookie: adminCookie, headers: { 'x-csrf-token': adminCsrf },
    body: {
      upiId: 'rishuboy@fam', upiPayeeName: 'Rishu Raj', loginRequired: true,
      googleClientId: 'test-client-id', googleClientSecret: 'test-google-secret-value',
      emailProvider: 'resend', emailApiKey: 're_test_key_value', emailFrom: 'otp@example.com'
    }
  });
  check('settings save ok', saveSettings.status === 200, JSON.stringify(saveSettings.json));
  check('secret masked, plain nahi', saveSettings.json.settings.googleClientSecretMasked.startsWith('••••') &&
    !JSON.stringify(saveSettings.json).includes('test-google-secret-value') &&
    !JSON.stringify(saveSettings.json).includes('re_test_key_value'));
  const dbRaw = fs.readFileSync(path.join(dataDir, 'db.json'), 'utf8');
  check('db me secret plain nahi', !dbRaw.includes('test-google-secret-value') && !dbRaw.includes('re_test_key_value'));
  const adminOrders = await req('GET', '/api/admin/orders', { cookie: adminCookie });
  check('admin orders me telegramId', adminOrders.json.orders.some((o) => o.telegramId === '@realuser_tg'));
  const relayOrders = await req('GET', '/api/admin/relay/orders?limit=10', { headers: relayHeaders });
  check('relay orders summary me telegramId', relayOrders.json.orders.some((o) => o.telegramId === '@realuser_tg'));
  const customers = await req('GET', '/api/admin/customers', { cookie: adminCookie });
  check('admin customers list', customers.json.customers.length === 1 && customers.json.customers[0].paidTotal === 135);
  const secLog = await req('GET', '/api/admin/security-log', { cookie: adminCookie });
  check('security log me temp mail record', secLog.json.log.some((e) => e.event === 'temp_mail'));

  // Login required ON: guest checkout band, logged-in chalu
  const guestBlocked = await req('POST', '/api/orders', {
    body: { name: 'Guest Buyer', contact: '9812045673', telegramId: '@guestbuyer', payment: 'UPI', items: [{ id: 'prime', qty: 1 }] }
  });
  check('loginRequired ON par guest band', guestBlocked.status === 401 && guestBlocked.json.loginRequired === true);
  const loggedOrder = await req('POST', '/api/orders', {
    cookie: custCookie,
    body: { name: 'Real User', contact: '7654098123', telegramId: '@realuser_tg', payment: 'UPI', items: [{ id: 'prime', qty: 1 }] }
  });
  check('loginRequired ON par account order ok', loggedOrder.status === 201);

  // LOGIN_REQUIRED=1 env fallback (db reset par bhi login required ON)
  const envDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-store-env-test-'));
  const envServer = spawn('node', ['server.js'], {
    cwd: __dirname,
    env: {
      ...process.env, PORT: '3458', DATA_DIR: envDataDir,
      ADMIN_PASSWORD: 'test-admin-password-123',
      SESSION_SECRET: 'test-session-secret-at-least-32-chars-long',
      LOGIN_REQUIRED: '1'
    },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  try {
    let envConfig = null;
    for (let i = 0; i < 50 && !envConfig; i++) {
      try {
        const r = await fetch('http://127.0.0.1:3458/api/config');
        if (r.ok) envConfig = await r.json();
      } catch { /* chalu ho raha hai */ }
      if (!envConfig) await sleep(200);
    }
    check('LOGIN_REQUIRED=1 env se loginRequired ON', !!envConfig && envConfig.loginRequired === true);
  } finally {
    envServer.kill();
    fs.rmSync(envDataDir, { recursive: true, force: true });
  }


  // ---------- Google DIRECT login (mock Google, OTP nahi mangna chahiye) ----------
  const http = require('http');
  const mockProfiles = {
    'code-new': { email: 'Google.New@gmail.com', email_verified: true, name: 'Google New' },
    'code-existing': { email: 'real.user@googlemail.com', email_verified: true, name: 'Real User Google' },
    'code-unverified': { email: 'someone@gmail.com', email_verified: false, name: 'Unverified' },
    'code-temp': { email: 'someone@tempmail.com', email_verified: true, name: 'Temp' },
    'code-yahoo': { email: 'someone@yahoo.com', email_verified: true, name: 'Yahoo' }
  };
  const mockGoogle = http.createServer((req2, res2) => {
    let raw = '';
    req2.on('data', (d) => { raw += d; });
    req2.on('end', () => {
      res2.writeHead(200, { 'Content-Type': 'application/json' });
      if (req2.url === '/token') {
        const code = new URLSearchParams(raw).get('code') || '';
        return res2.end(JSON.stringify({ access_token: code }));
      }
      if (req2.url === '/userinfo') {
        const code = String(req2.headers.authorization || '').replace(/^Bearer /, '');
        return res2.end(JSON.stringify(mockProfiles[code] || {}));
      }
      res2.writeHead(404); return res2.end('{}');
    });
  });
  await new Promise((r) => mockGoogle.listen(3463, '127.0.0.1', r));
  const googleDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ott-store-google-test-'));
  const googleServer = spawn('node', ['server.js'], {
    cwd: __dirname,
    env: {
      ...process.env, PORT: '3462', DATA_DIR: googleDataDir,
      ADMIN_PASSWORD: 'test-admin-password-123',
      SESSION_SECRET: 'test-session-secret-at-least-32-chars-long',
      EMAIL_OTP_MOCK: '1',
      GOOGLE_CLIENT_ID: 'test-google-client-id',
      GOOGLE_CLIENT_SECRET: 'test-google-client-secret',
      GOOGLE_TOKEN_URL: 'http://127.0.0.1:3463/token',
      GOOGLE_USERINFO_URL: 'http://127.0.0.1:3463/userinfo'
    },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  let googleLog = '';
  googleServer.stdout.on('data', (d) => { googleLog += d; });
  googleServer.stderr.on('data', (d) => { googleLog += d; });
  const greq = async (method, urlPath, opts = {}) => {
    const res = await fetch('http://127.0.0.1:3462' + urlPath, {
      method,
      headers: {
        ...(opts.body ? { 'Content-Type': 'application/json' } : {}),
        ...(opts.cookie ? { Cookie: opts.cookie } : {})
      },
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      redirect: 'manual'
    });
    const text = await res.text();
    let json = null;
    try { json = JSON.parse(text); } catch { /* html/redirect */ }
    return {
      status: res.status, json, text,
      setCookie: res.headers.get('set-cookie') || '',
      location: res.headers.get('location') || ''
    };
  };
  async function googleCallback(code, { badState = false } = {}) {
    const start = await greq('GET', '/api/auth/google');
    const state = new URL(start.location).searchParams.get('state');
    const stateCookie = (start.setCookie.match(/google_state=([a-f0-9]{32})/) || [])[0] || '';
    return greq('GET',
      `/api/auth/google/callback?code=${encodeURIComponent(code)}&state=${badState ? '0'.repeat(32) : state}`,
      { cookie: stateCookie });
  }
  try {
    let gConfig = null;
    for (let i = 0; i < 50 && !gConfig; i++) {
      try {
        const r = await fetch('http://127.0.0.1:3462/api/config');
        if (r.ok) gConfig = await r.json();
      } catch { /* chalu ho raha hai */ }
      if (!gConfig) await sleep(200);
    }
    check('google mock server config googleEnabled', !!gConfig && gConfig.googleEnabled === true, googleLog.slice(-500));

    // Naya user: Google callback -> seedha session, OTP page nahi
    const gNew = await googleCallback('code-new');
    check('google direct login redirect connected (otp nahi)',
      gNew.status === 302 && gNew.location === '/account.html?google=connected', gNew.location);
    check('google direct login session cookie mila', !!cookieFrom(gNew.setCookie, 'customer_session'));
    check('google pending/otp cookie nahi', !/google_pending=[A-Za-z0-9]/.test(gNew.setCookie));
    const gNewCookie = cookieFrom(gNew.setCookie, 'customer_session');
    const gMe = await greq('GET', '/api/auth/me', { cookie: gNewCookie });
    check('google naya account: naam Google se + googleLinked',
      gMe.status === 200 && gMe.json.customer.name === 'Google New' &&
      gMe.json.customer.email === 'google.new@gmail.com' && gMe.json.customer.googleLinked === true,
      JSON.stringify(gMe.json));

    // Purana user (pehle Gmail OTP se bana): Google se wahi account
    const otpReq2 = await greq('POST', '/api/auth/otp/request', {
      body: { email: 'realuser@gmail.com', name: 'Real User', formMs: 5000 }
    });
    const otpVerify2 = await greq('POST', '/api/auth/otp/verify', {
      body: { email: 'realuser@gmail.com', otp: otpReq2.json.devOtp }
    });
    check('email OTP login abhi bhi chalta hai', otpVerify2.status === 200 && !!otpVerify2.json.customer.id);
    const gExisting = await googleCallback('code-existing');
    const gExistingCookie = cookieFrom(gExisting.setCookie, 'customer_session');
    const gMe2 = await greq('GET', '/api/auth/me', { cookie: gExistingCookie });
    check('google purana account wahi id + googleLinked',
      gExisting.location === '/account.html?google=connected' &&
      gMe2.json.customer.id === otpVerify2.json.customer.id &&
      gMe2.json.customer.googleLinked === true,
      JSON.stringify(gMe2.json));

    // Galat state / unverified / temp / non-gmail: session bilkul nahi
    const gBadState = await googleCallback('code-new', { badState: true });
    check('google galat state par login nahi',
      gBadState.location === '/account.html?google=failed' &&
      !cookieFrom(gBadState.setCookie, 'customer_session'));
    const gUnverified = await googleCallback('code-unverified');
    check('google unverified email par login nahi',
      gUnverified.location === '/account.html?google=unverified' &&
      !cookieFrom(gUnverified.setCookie, 'customer_session'));
    const gTemp = await googleCallback('code-temp');
    check('google temp mail par login nahi',
      gTemp.location === '/account.html?google=blocked' &&
      !cookieFrom(gTemp.setCookie, 'customer_session'));
    const gYahoo = await googleCallback('code-yahoo');
    check('google non-gmail par login nahi',
      gYahoo.location === '/account.html?google=blocked' &&
      !cookieFrom(gYahoo.setCookie, 'customer_session'));
  } finally {
    googleServer.kill();
    mockGoogle.close();
    fs.rmSync(googleDataDir, { recursive: true, force: true });
  }

  console.log(`\n${pass} pass, ${fail} fail`);
  if (fail) console.log(serverLog.slice(-2000));
  server.kill();
  fs.rmSync(dataDir, { recursive: true, force: true });
  process.exit(fail ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  console.log(serverLog.slice(-2000));
  server.kill();
  process.exit(1);
});
