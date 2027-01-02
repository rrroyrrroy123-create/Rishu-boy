const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const os = require('os');
const net = require('net');
const tls = require('tls');
let QRCode = null;
try { QRCode = require('qrcode'); } catch { /* QR na bane to UPI link phir bhi chalega */ }

const PORT = process.env.PORT || 3000;
const IS_PROD = process.env.NODE_ENV === 'production' || !!process.env.RENDER;
const ROOT = __dirname;
const PUBLIC = path.join(ROOT, 'public');
// DATA_DIR sirf local test ke liye hai; live par data/ folder hi chalega
const DB_FILE = path.join(process.env.DATA_DIR || path.join(ROOT, 'data'), 'db.json');

// ---------- Secrets (sirf environment se, code mein kabhi nahi) ----------
const ADMIN_PASSWORD = process.env.ADMIN_PASSWORD || '';
const ADMIN_PASSWORD_HASH = process.env.ADMIN_PASSWORD_HASH || '';
const TELEGRAM_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN || '';
const TELEGRAM_BOT_USERNAME = (process.env.TELEGRAM_BOT_USERNAME || '').trim().replace(/^@/, '');
const TELEGRAM_PROVIDER_TOKEN = process.env.TELEGRAM_PAYMENT_PROVIDER_TOKEN || '';
const TELEGRAM_WEBHOOK_SECRET = process.env.TELEGRAM_WEBHOOK_SECRET || '';
const ADMIN_TELEGRAM_CHAT_ID = process.env.ADMIN_TELEGRAM_CHAT_ID || '';
// Order relay bot: checkout ke baad customer is bot se judta hai
// (t.me/<bot>?start=order_<ORDERID>), phir Roy bill par reply karke
// bot ke through customer se baat karta hai — personal username kabhi nahi dikhta.
const ORDER_BOT_USERNAME = /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test((process.env.ORDER_BOT_USERNAME || '').trim().replace(/^@/, ''))
  ? (process.env.ORDER_BOT_USERNAME || '').trim().replace(/^@/, '')
  : 'Ottmarketorderbot';
// Admin login OTP: alag bot token de sakte ho, warna payment wala bot hi OTP bhejega
const ADMIN_OTP_BOT_TOKEN = process.env.ADMIN_OTP_BOT_TOKEN || TELEGRAM_BOT_TOKEN;
// Relay mode: bot token server par nahi hai, to bahari poller (Muse) secret se
// pending OTP lekar khud Telegram par bhejta hai. Is mode mein chat ID nahi chahiye.
const ADMIN_OTP_RELAY_SECRET = process.env.ADMIN_OTP_RELAY_SECRET || '';
const OTP_DIRECT = !!(ADMIN_OTP_BOT_TOKEN && ADMIN_TELEGRAM_CHAT_ID);
// Dono mode set hon to direct mode pehle chalega, relay queue khali rahegi
const OTP_RELAY = !OTP_DIRECT && !!ADMIN_OTP_RELAY_SECRET;
const OTP_REQUIRED = OTP_DIRECT || OTP_RELAY;
// "Haan, main hu" button relay mode mein jata hai. Direct mode mein button
// nahi ja sakta, isliye wahan login pura nahi hoga (fail-closed) —
// relay mode (ADMIN_OTP_RELAY_SECRET) hi istemal karo.
// SESSION_SECRET se backup/settings encryption key banti hai. Random fallback
// NAHI hai: secret badla/gaya to purana encrypted data kabhi decrypt nahi hoga.
// Production mein SESSION_SECRET na ho to server start hi nahi hoga.
// Local dev/test mein fixed dev-only key chalegi (live data ke liye kabhi nahi).
const SESSION_SECRET_ENV = (process.env.SESSION_SECRET || '').trim();
if (IS_PROD && !SESSION_SECRET_ENV) {
  console.error('SECURITY: SESSION_SECRET set nahi hai. Production server band ho raha hai. Render par SESSION_SECRET set karo (purani value hi rakho, badlo mat).');
  process.exit(1);
}
if (!SESSION_SECRET_ENV) {
  console.warn('Local mode: SESSION_SECRET set nahi hai, dev-only fixed key chal rahi hai. Live par SESSION_SECRET zaroor set karna.');
}
const SIGNING_SECRET = SESSION_SECRET_ENV || 'local-dev-only-not-for-production';

// --- Fix 2: in-memory Map/Set ki max limit (fake request se RAM na bhare) ---
const MEMORY_MAP_MAX = 5000;
function capMap(map, max = MEMORY_MAP_MAX) {
  // Nayi entry se pehle bulao: limit paar ho to sabse purani entry hatao
  while (map.size >= max) {
    const oldest = map.keys().next().value;
    if (oldest === undefined) break;
    map.delete(oldest);
  }
}
function pruneExpiredEntries(map, now) {
  for (const [key, entry] of map) {
    if (entry && entry.expires && entry.expires < now) map.delete(key);
  }
}
const PAYMENT_ENABLED = !!(TELEGRAM_BOT_TOKEN && TELEGRAM_BOT_USERNAME && TELEGRAM_PROVIDER_TOKEN && TELEGRAM_WEBHOOK_SECRET);

function adminConfigured() {
  if (ADMIN_PASSWORD_HASH) return true;
  if (ADMIN_PASSWORD) return !IS_PROD || (ADMIN_PASSWORD.length >= 16 && ADMIN_PASSWORD !== 'admin123');
  return !IS_PROD; // local preview mein default password, production mein kabhi nahi
}
if (IS_PROD && !adminConfigured()) {
  console.error('SECURITY: Production mein ADMIN_PASSWORD (kam se kam 16 character) ya ADMIN_PASSWORD_HASH set karo. Admin panel band rahega.');
}
if (!IS_PROD && !ADMIN_PASSWORD && !ADMIN_PASSWORD_HASH) {
  console.warn('Local mode: admin password "admin123" hai. Live karne se pehle strong password set karna.');
}
if (!OTP_REQUIRED && (ADMIN_OTP_BOT_TOKEN || ADMIN_TELEGRAM_CHAT_ID)) {
  console.warn('SECURITY: Admin OTP aadha configured hai (bot token ya ADMIN_TELEGRAM_CHAT_ID missing) — OTP band hai, sirf password chalega. Dono set karo, ya relay mode ke liye ADMIN_OTP_RELAY_SECRET set karo.');
}
if (ADMIN_OTP_RELAY_SECRET && ADMIN_OTP_RELAY_SECRET.length < 32) {
  console.warn('SECURITY: ADMIN_OTP_RELAY_SECRET chhota hai — kam se kam 32 character ka random secret rakho, isi se pending OTP milta hai.');
}
if (OTP_DIRECT && ADMIN_OTP_RELAY_SECRET) {
  console.warn('Admin OTP: direct mode aur relay secret dono set hain — direct mode chalega, relay pending list khali rahegi.');
}
if (ADMIN_PASSWORD_HASH && !/^scrypt\$[0-9a-fA-F]+\$[0-9a-fA-F]+$/.test(ADMIN_PASSWORD_HASH)) {
  console.error('SECURITY: ADMIN_PASSWORD_HASH ka format galat hai (scrypt$salt$hash hona chahiye) — isse login kabhi nahi hoga. npm run hash-password se naya hash banao.');
}

// ---------- Store settings (admin panel se badalte hain) ----------
// UPI ID Roy ke scanner se seed hai, admin panel se kabhi bhi badli ja sakti hai.
// Customer ko checkout par naam/UPI ID plain text mein NAHI dikhta, sirf QR dikhta hai.
// Google/email keys admin panel se aati hain, encrypted save hoti hain (neeche dekho).
function defaultSettings() {
  return {
    upiId: 'rishuboy@fam',
    upiPayeeName: 'Rishu Raj',
    loginRequired: false,
    googleClientId: '',
    googleClientSecretEnc: '',
    emailProvider: '', // resend | brevo | sendgrid | smtp
    emailApiKeyEnc: '',
    emailFrom: '',
    emailFromName: 'OTT MARKET',
    smtpHost: '',
    smtpPort: 587,
    smtpUser: '',
    smtpPassEnc: '',
    smtpSecure: false,
    happyNewYearPromoSeeded: false // HAPPYNEWYEAR gift promo ek hi baar judta hai
  };
}

// ---------- Seed data ----------
const seed = {
  products: [
    { id: 'netflix', logo: 'logos/netflix.png', stock: 5, name: 'Netflix Premium', plan: '1 Month', price: 149, mrp: 649, category: 'OTT', badge: 'HOT', color: '#e50914', letter: 'N', desc: '4K plan. Works on TV and mobile. Delivery on Telegram.' },
    { id: 'prime', logo: 'logos/prime.png', stock: 8, name: 'Prime Video', plan: '1 Month', price: 99, mrp: 299, category: 'OTT', badge: '', color: '#00a8e1', letter: 'P', desc: 'Movies, web series and live cricket in one plan.' },
    { id: 'hotstar', logo: 'logos/hotstar.png', stock: 12, name: 'JioHotstar Premium', plan: '1 Month', price: 79, mrp: 299, category: 'OTT', badge: 'NEW', color: '#1f80e0', letter: 'H', desc: 'Best deal for IPL, movies and premium shows.' },
    { id: 'spotify', logo: 'logos/spotify.png', stock: 3, name: 'Spotify Premium', plan: '1 Month', price: 89, mrp: 179, category: 'Music', badge: '', color: '#1db954', letter: 'S', desc: 'Ad-free music with offline download.' },
    { id: 'youtube', logo: 'logos/youtube.png', stock: 10, name: 'YouTube Premium', plan: '1 Month', price: 99, mrp: 149, category: 'Music', badge: '', color: '#ff0033', letter: 'Y', desc: 'Videos with no ads, background play and YouTube Music.' },
    { id: 'apple-music', logo: 'logos/apple-music.png', stock: 5, name: 'Apple Music Premium', plan: '6 Months', price: 399, mrp: 699, category: 'Music', badge: 'NEW', color: '#fa2d55', letter: '♪', desc: 'Ad-free music, offline download and lossless audio for 6 months.' },
    { id: 'canva', logo: 'logos/canva.png', stock: 15, name: 'Canva Pro', plan: '1 Year', price: 199, mrp: 3999, category: 'Software', badge: 'BEST', color: '#7d2ae8', letter: 'C', desc: 'Premium templates, background remover and brand kit.' },
    { id: 'chatgpt', logo: 'logos/chatgpt.png', stock: 4, name: 'ChatGPT Plus', plan: '1 Month', price: 499, mrp: 1950, category: 'Software', badge: '', color: '#10a37f', letter: 'AI', desc: 'Latest AI model, fast replies and image generation.' },
    { id: 'office', logo: 'logos/office.png', stock: 0, name: 'Office 365', plan: '1 Year', price: 1299, mrp: 4899, category: 'Software', badge: '', color: '#d83b01', letter: 'O', desc: 'Word, Excel, PowerPoint and 1TB OneDrive storage.' },
    { id: 'photoshop', logo: 'logos/photoshop.png', stock: 0, name: 'Photoshop 2024', plan: 'Lifetime', price: 299, mrp: 1675, category: 'Software', badge: '', color: '#31a8ff', letter: 'Ps', desc: 'Full version for photo editing, with a setup guide.' }
  ],
  orders: [],
  customers: [],
  settings: defaultSettings(),
  securityLog: [],
  promos: [
    { code: 'WELCOME10', type: 'percent', value: 10, minOrder: 0, maxDiscount: 0, expiresAt: '', useLimit: 0, usedCount: 0, active: true, createdAt: new Date().toISOString() },
    { code: 'HAPPYNEWYEAR', type: 'flat', value: 20, minOrder: 0, maxDiscount: 0, expiresAt: '2027-01-01T18:30:00.000Z', useLimit: 0, usedCount: 0, active: true, createdAt: new Date().toISOString() }
  ]
};

// ---------- Promo codes ----------
// Code hamesha bade aksharon mein save hota hai (WELCOME10), customer
// chhote aksharon mein likhe to bhi chalega. Discount hamesha server par
// asli product price se banta hai — customer price cheat nahi kar sakta.
function normalizePromoCode(raw) {
  return cleanText(raw, 30).toUpperCase().replace(/[^A-Z0-9_-]/g, '');
}
function normalizePromo(x) {
  const code = normalizePromoCode(x && x.code);
  const type = x && x.type === 'flat' ? 'flat' : 'percent';
  const value = Math.round(Number(x && x.value));
  if (!code || code.length < 3 || !Number.isFinite(value) || value < 1) return null;
  if (type === 'percent' && value > 90) return null;
  if (type === 'flat' && value > 100000) return null;
  const num = (v, max) => {
    const n = Math.round(Number(v));
    return Number.isFinite(n) && n > 0 ? Math.min(n, max) : 0;
  };
  let expiresAt = '';
  if (x && typeof x.expiresAt === 'string' && x.expiresAt) {
    const d = new Date(x.expiresAt);
    if (!Number.isNaN(d.getTime())) expiresAt = d.toISOString();
  }
  return {
    code, type, value,
    minOrder: num(x && x.minOrder, 1000000),
    maxDiscount: num(x && x.maxDiscount, 1000000),
    expiresAt,
    useLimit: num(x && x.useLimit, 1000000),
    usedCount: num(x && x.usedCount, 1000000),
    active: !(x && x.active === false),
    createdAt: (x && typeof x.createdAt === 'string' && x.createdAt) || new Date().toISOString()
  };
}
// Promo check karo: sahi ho to { promo, discount }, galat ho to { error }.
// subtotal server par product price se bana hua hona chahiye.
function checkPromo(rawCode, subtotal) {
  const code = normalizePromoCode(rawCode);
  if (!code) return { error: 'Please enter a promo code.' };
  const promo = (db.promos || []).find((x) => x.code === code);
  if (!promo || !promo.active) return { error: 'This promo code is not valid. Please check the code and try again.' };
  if (promo.expiresAt && Date.now() > new Date(promo.expiresAt).getTime()) {
    return { error: 'This promo code has expired.' };
  }
  if (promo.useLimit > 0 && promo.usedCount >= promo.useLimit) {
    return { error: 'This promo code has reached its use limit.' };
  }
  if (promo.minOrder > 0 && subtotal < promo.minOrder) {
    return { error: `This promo code works on orders of ₹${promo.minOrder} or more.` };
  }
  let discount = promo.type === 'percent'
    ? Math.floor(subtotal * promo.value / 100)
    : promo.value;
  if (promo.maxDiscount > 0) discount = Math.min(discount, promo.maxDiscount);
  // Total kam se kam ₹1 rahe, discount subtotal se zyada kabhi nahi
  discount = Math.max(0, Math.min(discount, subtotal > 1 ? subtotal - 1 : 0));
  if (discount < 1) return { error: 'This promo code does not give a discount on this order.' };
  return { promo, discount };
}
function promoSummary(x) {
  return {
    code: x.code, type: x.type, value: x.value, minOrder: x.minOrder || 0,
    maxDiscount: x.maxDiscount || 0, expiresAt: x.expiresAt || '',
    useLimit: x.useLimit || 0, usedCount: x.usedCount || 0,
    active: x.active !== false, createdAt: x.createdAt || null
  };
}
// Admin se promo banao/badlo. Wapas { promo, created } ya { error }.
function savePromo(body) {
  const code = normalizePromoCode(body && body.code);
  if (code.length < 3) return { error: 'Promo code must be at least 3 characters (letters, numbers, - or _).' };
  const existing = (db.promos || []).find((x) => x.code === code);
  const promo = normalizePromo({
    ...(body || {}), code,
    usedCount: existing ? existing.usedCount : 0,
    createdAt: existing ? existing.createdAt : undefined
  });
  if (!promo) {
    return { error: 'Please enter a correct discount: 1-90 for percent, or a rupee amount for flat discount.' };
  }
  if (!Array.isArray(db.promos)) db.promos = [];
  const i = db.promos.findIndex((x) => x.code === code);
  if (i >= 0) db.promos[i] = promo; else db.promos.push(promo);
  saveDB();
  return { promo, created: i < 0 };
}
function deletePromo(rawCode) {
  const code = normalizePromoCode(rawCode);
  const i = (db.promos || []).findIndex((x) => x.code === code);
  if (i < 0) return null;
  const [removed] = db.promos.splice(i, 1);
  saveDB();
  return removed;
}

// Db ka safe roop: file se aaye ya encrypted backup se restore ho,
// dono par yahi safai chalti hai taaki kharab field site crash na kare.
function normalizeDb(parsed) {
    if (!parsed || typeof parsed !== 'object' ||
        !Array.isArray(parsed.products) || !Array.isArray(parsed.orders)) {
      throw new Error('bad db');
    }
    // Haath se edit ki hui db mein koi field missing ho to site crash na ho:
    // har product ko safe default values de do
    parsed.products = parsed.products.filter((p) => p && typeof p === 'object' && p.id).map((p) => ({
      ...p,
      name: typeof p.name === 'string' && p.name ? p.name : String(p.id),
      plan: typeof p.plan === 'string' ? p.plan : '',
      price: Number.isFinite(Number(p.price)) ? Number(p.price) : 0,
      mrp: Number.isFinite(Number(p.mrp)) ? Number(p.mrp) : 0,
      stock: Number.isFinite(Number(p.stock)) ? Math.max(0, Math.floor(Number(p.stock))) : 0,
      category: typeof p.category === 'string' && p.category ? p.category : 'Other',
      badge: typeof p.badge === 'string' ? p.badge : '',
      color: typeof p.color === 'string' ? p.color : '#7d2ae8',
      letter: typeof p.letter === 'string' && p.letter ? p.letter : String(p.id).slice(0, 1).toUpperCase(),
      desc: typeof p.desc === 'string' ? p.desc : '',
      logo: typeof p.logo === 'string' ? p.logo : ''
    }));
    parsed.orders = parsed.orders.filter((o) => o && typeof o === 'object' && o.id && Array.isArray(o.items));
    // Purani db mein promos na hon to sample WELCOME10 ke saath shuru karo.
    // Array maujud ho (chahe khali) to waisa hi rakho — Roy code delete kare
    // to restart par woh khud wapas nahi aana chahiye.
    if (!Array.isArray(parsed.promos)) {
      parsed.promos = JSON.parse(JSON.stringify(seed.promos));
    } else {
      parsed.promos = parsed.promos
        .filter((x) => x && typeof x === 'object' && typeof x.code === 'string' && x.code)
        .map((x) => normalizePromo(x))
        .filter(Boolean);
    }
    // Customer account + settings: purani db mein na hon to default se shuru karo,
    // maujud hon to waisa hi rakho (Roy ki set ki hui UPI ID/keys restart par na udein)
    parsed.customers = Array.isArray(parsed.customers)
      ? parsed.customers.filter((c) => c && typeof c === 'object' && c.id && typeof c.email === 'string')
      : [];
    parsed.settings = { ...defaultSettings(), ...(parsed.settings && typeof parsed.settings === 'object' ? parsed.settings : {}) };
    // New Year gift promo (flat Rs20, 1 Jan 2027 tak): live db backup se
    // restore hoti hai, isliye yahan ek hi baar jodo. Flag settings mein
    // save hota hai — Roy admin se delete kare to wapas nahi aayega,
    // aur expiry ke baad bhi nahi judega.
    if (!parsed.settings.happyNewYearPromoSeeded) {
      parsed.settings.happyNewYearPromoSeeded = true;
      if (Date.now() < Date.parse('2027-01-01T18:30:00.000Z') &&
          !parsed.promos.some((x) => x.code === 'HAPPYNEWYEAR')) {
        parsed.promos.push(normalizePromo({
          code: 'HAPPYNEWYEAR', type: 'flat', value: 20, minOrder: 0,
          maxDiscount: 0, expiresAt: '2027-01-01T18:30:00.000Z',
          useLimit: 0, usedCount: 0, active: true
        }));
      }
    }
    // Apple Music product (Roy, 2027-01-02): live db backup se restore
    // hoti hai, isliye ek hi baar yahan jodo. Flag settings mein save
    // hota hai — Roy admin se delete kare to wapas nahi aayega.
    if (!parsed.settings.appleMusicSeeded) {
      parsed.settings.appleMusicSeeded = true;
      if (!parsed.products.some((x) => x.id === 'apple-music')) {
        parsed.products.push({ id: 'apple-music', logo: 'logos/apple-music.png', stock: 5, name: 'Apple Music Premium', plan: '6 Months', price: 399, mrp: 699, category: 'Music', badge: 'NEW', color: '#fa2d55', letter: '♪', desc: 'Ad-free music, offline download and lossless audio for 6 months.' });
      }
    }
    parsed.securityLog = Array.isArray(parsed.securityLog) ? parsed.securityLog.slice(0, 200) : [];
    return parsed;
}
function loadDB() {
  let raw = null;
  try {
    raw = fs.readFileSync(DB_FILE, 'utf8');
    return normalizeDb(JSON.parse(raw));
  } catch {
    // db file hai lekin kharab hai to use seed se overwrite karne se pehle
    // backup rakho, warna purane orders hamesha ke liye kho jayenge
    if (raw) {
      try {
        const backup = `${DB_FILE}.corrupt-${new Date().toISOString().replace(/[:.]/g, '-')}`;
        fs.writeFileSync(backup, raw, { mode: 0o600 });
        console.error(`SECURITY: data/db.json kharab mila, backup rakha hai: ${backup} — seed data se shuru kar rahe hain.`);
      } catch { /* backup fail ho to bhi seed se chalo */ }
    }
    fs.mkdirSync(path.dirname(DB_FILE), { recursive: true });
    fs.writeFileSync(DB_FILE, JSON.stringify(seed, null, 2), { mode: 0o600 });
    return JSON.parse(JSON.stringify(seed));
  }
}
let db = loadDB();
function saveDBFile() {
  fs.mkdirSync(path.dirname(DB_FILE), { recursive: true });
  const tmp = DB_FILE + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(db, null, 2), { mode: 0o600 });
  fs.renameSync(tmp, DB_FILE); // atomic write, aadha data kabhi save nahi hoga
}
function saveDB() {
  saveDBFile();
  scheduleStoreBackup(); // har badlav ke kuch second baad encrypted backup
}

// ---------- Permanent data safety: encrypted backup + auto-restore ----------
// Render free par db.json ephemeral hai: redeploy par seed par reset ho
// jata hai (settings ki Brevo key, orders, customers sab ud sakte hain).
// Isliye har badlav ke baad poora db AES-256-GCM encrypted karke relay ko
// bheja jata hai; relay use Roy ke private storage channel mein PIN
// karke index update karta hai (purana DM pin fallback hai). Boot par
// db seed/khali mile to pinned backup relay se wapas
// lekar auto-restore ho jata hai — Roy ko kuch manual nahi karna.
// Encryption key SESSION_SECRET se banti hai (env mein rehta hai,
// redeploy par nahi udta); relay sirf encrypted file rakhta hai,
// decrypt sirf yahin hota hai. Seed-only db ka backup kabhi nahi bheja
// jata, warna achha pinned backup khali seed se dab jayega.
const STORE_BACKUP_RELAY_URL = (process.env.STORE_BACKUP_RELAY_URL ||
  (IS_PROD ? 'https://ott-relay.onrender.com' : '')).trim().replace(/\/$/, '');
const STORE_BACKUP_ENABLED = !!(ADMIN_OTP_RELAY_SECRET && STORE_BACKUP_RELAY_URL);
const BACKUP_DEBOUNCE_MS = Math.max(0, parseInt(process.env.STORE_BACKUP_DEBOUNCE_MS, 10) || 10000);
const BACKUP_MIN_INTERVAL_MS = Math.max(0, parseInt(process.env.STORE_BACKUP_MIN_INTERVAL_MS, 10) || 20000);
const BACKUP_KEY = crypto.createHash('sha256').update(`store-backup-v1:${SIGNING_SECRET}`).digest();
const backupState = {
  armed: false, // meaningful data dekha/backup kiya hai, ab har badlav backup hoga
  dirty: false,
  restoring: false,
  timer: null,
  inFlight: false,
  lastBackupAt: null,
  lastBackupOk: null,
  lastError: '',
  restoredAt: null,
  restoredCounts: null
};
function dbCounts(source = db) {
  return {
    products: Array.isArray(source.products) ? source.products.length : 0,
    orders: Array.isArray(source.orders) ? source.orders.length : 0,
    customers: Array.isArray(source.customers) ? source.customers.length : 0,
    promos: Array.isArray(source.promos) ? source.promos.length : 0
  };
}
// Seed se alag asli data hai kya? Orders/customers/promo/settings key ya
// product price-stock badla ho to haan. Sirf seed ho to backup nahi jayega.
function dbMeaningful(source = db) {
  const counts = dbCounts(source);
  const ownPromos = (source.promos || []).filter((x) => x && x.code !== 'HAPPYNEWYEAR').length;
  if (counts.orders > 0 || counts.customers > 0 || ownPromos > 1) return true;
  const s = source.settings || {};
  if (s.emailApiKeyEnc || s.googleClientSecretEnc || s.smtpPassEnc) return true;
  if (s.loginRequired === true) return true;
  const dflt = defaultSettings();
  if ((s.upiId && s.upiId !== dflt.upiId) || (s.emailProvider && s.emailProvider !== dflt.emailProvider) ||
      (s.emailFrom && s.emailFrom !== dflt.emailFrom)) return true;
  const seedById = new Map(seed.products.map((p) => [p.id, p]));
  if (counts.products !== seed.products.length) return true;
  return (source.products || []).some((p) => {
    const base = seedById.get(p.id);
    return !base || p.price !== base.price || p.stock !== base.stock ||
      p.mrp !== base.mrp || p.name !== base.name || p.plan !== base.plan;
  });
}
function backupFilename(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }).formatToParts(now).reduce((acc, x) => ({ ...acc, [x.type]: x.value }), {});
  return `ott-market-backup-${parts.year}${parts.month}${parts.day}-${parts.hour}${parts.minute}-IST.enc.json`;
}
function encryptBackup() {
  const createdAt = new Date().toISOString();
  const payload = JSON.stringify({
    v: 1, app: 'ott-market-store', createdAt, counts: dbCounts(), db
  });
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', BACKUP_KEY, iv);
  const data = Buffer.concat([cipher.update(payload, 'utf8'), cipher.final()]);
  const envelope = {
    v: 1, app: 'ott-market-store', createdAt, counts: dbCounts(),
    iv: iv.toString('base64url'), tag: cipher.getAuthTag().toString('base64url'),
    data: data.toString('base64url')
  };
  return { filename: backupFilename(), content: Buffer.from(JSON.stringify(envelope), 'utf8') };
}
function decryptBackup(content) {
  const envelope = JSON.parse(Buffer.from(content).toString('utf8'));
  if (!envelope || envelope.v !== 1 || envelope.app !== 'ott-market-store') {
    throw new Error('bad backup envelope');
  }
  const decipher = crypto.createDecipheriv('aes-256-gcm', BACKUP_KEY, Buffer.from(envelope.iv, 'base64url'));
  decipher.setAuthTag(Buffer.from(envelope.tag, 'base64url'));
  const plain = Buffer.concat([
    decipher.update(Buffer.from(envelope.data, 'base64url')), decipher.final()
  ]).toString('utf8');
  const payload = JSON.parse(plain);
  if (!payload || payload.app !== 'ott-market-store' || !payload.db) {
    throw new Error('bad backup payload');
  }
  return payload;
}
async function relayBackupFetch(pathname, options = {}, timeoutMs = 60000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(STORE_BACKUP_RELAY_URL + pathname, {
      ...options,
      signal: controller.signal,
      headers: { 'x-otp-relay-secret': ADMIN_OTP_RELAY_SECRET, ...(options.headers || {}) }
    });
  } finally {
    clearTimeout(timer);
  }
}
async function sendStoreBackup() {
  if (!STORE_BACKUP_ENABLED || backupState.inFlight) return false;
  if (!backupState.armed && !dbMeaningful()) return false; // seed backup kabhi nahi
  backupState.armed = true;
  backupState.inFlight = true;
  try {
    const { filename, content } = encryptBackup();
    const res = await relayBackupFetch('/store/backup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filename,
        content_b64: content.toString('base64'),
        counts: dbCounts(),
        meaningful: true
      })
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok || body.ok !== true || body.pinned !== true) {
      throw new Error(`relay backup HTTP ${res.status} pinned=${body.pinned === true}`);
    }
    backupState.dirty = false;
    backupState.lastBackupAt = new Date().toISOString();
    backupState.lastBackupOk = true;
    backupState.lastError = '';
    console.log(`Store backup pinned (${body.destination || 'dm'}): orders=${dbCounts().orders} customers=${dbCounts().customers} promos=${dbCounts().promos}`);
    return true;
  } catch (err) {
    backupState.lastBackupOk = false;
    backupState.lastError = String(err && err.message || err).slice(0, 160);
    console.error(`Store backup failed: ${backupState.lastError}`);
    scheduleStoreBackup(60000); // ek minute baad dobara try, data dirty rahega
    return false;
  } finally {
    backupState.inFlight = false;
  }
}
function scheduleStoreBackup(delayMs) {
  if (!STORE_BACKUP_ENABLED) return;
  if (!backupState.armed && !dbMeaningful()) return;
  backupState.armed = true;
  backupState.dirty = true;
  if (backupState.timer) clearTimeout(backupState.timer);
  let wait = delayMs === undefined ? BACKUP_DEBOUNCE_MS : delayMs;
  if (backupState.lastBackupAt) {
    const since = Date.now() - new Date(backupState.lastBackupAt).getTime();
    wait = Math.max(wait, BACKUP_MIN_INTERVAL_MS - since);
  }
  backupState.timer = setTimeout(() => {
    backupState.timer = null;
    sendStoreBackup().catch(() => {});
  }, Math.max(0, wait));
  if (backupState.timer.unref) backupState.timer.unref();
}
// Boot par seed/khali db mile (redeploy ke baad) to pinned backup se
// auto-restore. Restore chalte waqt badlav wali request 503 se rukti
// hai taaki seed par naya order/customer ban kar restore se na dabe.
async function restoreStoreBackupIfSeed() {
  if (!STORE_BACKUP_ENABLED) return;
  if (dbMeaningful()) {
    backupState.armed = true;
    scheduleStoreBackup(20000); // pin missing/stale ho to taaza backup bhej do
    return;
  }
  backupState.restoring = true;
  try {
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      try {
        const res = await relayBackupFetch('/store/backup/latest');
        if (res.status === 404) {
          console.log('Store backup: koi pinned backup nahi mila, seed se shuru.');
          return;
        }
        const body = await res.json().catch(() => ({}));
        if (!res.ok || body.ok !== true || !body.content_b64) {
          throw new Error(`relay latest HTTP ${res.status}`);
        }
        const payload = decryptBackup(Buffer.from(body.content_b64, 'base64'));
        const restored = normalizeDb(payload.db);
        if (!dbMeaningful(restored)) {
          console.log('Store backup: pinned backup bhi seed jaisa hai, restore skip.');
          return;
        }
        db = restored;
        saveDBFile();
        backupState.armed = true;
        backupState.restoredAt = new Date().toISOString();
        backupState.restoredCounts = dbCounts();
        console.log(`Store backup restored: orders=${dbCounts().orders} customers=${dbCounts().customers} promos=${dbCounts().promos} products=${dbCounts().products}`);
        // Restore ke baad taaza backup bhej do: agar restore purane DM
        // fallback se aaya hai to storage channel par bhi current data
        // pin ho jayega, agli baar restore wahi se hoga.
        scheduleStoreBackup(20000);
        return;
      } catch (err) {
        console.error(`Store backup restore attempt ${attempt} failed: ${String(err && err.message || err).slice(0, 160)}`);
        if (attempt < 3) await new Promise((r) => setTimeout(r, 5000));
      }
    }
  } finally {
    backupState.restoring = false;
  }
}
function backupStatus() {
  return {
    enabled: STORE_BACKUP_ENABLED,
    armed: backupState.armed,
    dirty: backupState.dirty,
    restoring: backupState.restoring,
    lastBackupAt: backupState.lastBackupAt,
    lastBackupOk: backupState.lastBackupOk,
    lastError: backupState.lastError,
    restoredAt: backupState.restoredAt,
    restoredCounts: backupState.restoredCounts,
    counts: dbCounts(),
    meaningful: dbMeaningful()
  };
}

// ---------- Settings, secrets, customer account, UPI ----------
// Admin panel mein dali gayi keys (Google secret, email API key, SMTP password)
// db.json mein encrypted save hoti hain — plain kabhi nahi, aur admin panel/API
// mein wapas sirf masked (••••1234) dikhti hain. Encryption key SESSION_SECRET
// se banti hai, isliye Render par SESSION_SECRET pakka set rehna chahiye.
const SETTINGS_KEY = crypto.createHash('sha256').update(`settings:${SIGNING_SECRET}`).digest();
function encryptSecret(plain) {
  if (!plain) return '';
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', SETTINGS_KEY, iv);
  const enc = Buffer.concat([cipher.update(String(plain), 'utf8'), cipher.final()]);
  return ['v1', iv.toString('base64url'), cipher.getAuthTag().toString('base64url'), enc.toString('base64url')].join('.');
}
function decryptSecret(stored) {
  if (!stored || typeof stored !== 'string') return '';
  const parts = stored.split('.');
  if (parts.length !== 4 || parts[0] !== 'v1') return '';
  try {
    const decipher = crypto.createDecipheriv('aes-256-gcm', SETTINGS_KEY, Buffer.from(parts[1], 'base64url'));
    decipher.setAuthTag(Buffer.from(parts[2], 'base64url'));
    return Buffer.concat([decipher.update(Buffer.from(parts[3], 'base64url')), decipher.final()]).toString('utf8');
  } catch { return ''; } // secret badal gaya ho to key dobara dalni padegi, crash nahi hoga
}
function maskSecret(plain) {
  if (!plain) return '';
  return '••••' + String(plain).slice(-4);
}
// Settings ka asal roop: db wali value pehle, khali ho to env var fallback.
// Env fallback isliye hai ki Render redeploy par db reset ho jaye to bhi
// UPI/Google/email setup env se wapas aa jaye (report mein limitation likhi hai).
function getSettings() {
  const s = { ...defaultSettings(), ...(db.settings || {}) };
  const env = process.env;
  return {
    upiId: cleanText(s.upiId, 80) || cleanText(env.UPI_ID, 80),
    upiPayeeName: cleanText(s.upiPayeeName, 60) || cleanText(env.UPI_PAYEE_NAME, 60) || 'OTT MARKET',
    // LOGIN_REQUIRED=1 env fallback: Render redeploy par db reset ho jaye
    // to bhi customer login required ON rahega (env hai to panel se OFF
    // nahi hoga, pehle Render env hatana padega).
    loginRequired: s.loginRequired === true || env.LOGIN_REQUIRED === '1' || env.LOGIN_REQUIRED === 'true',
    googleClientId: cleanText(s.googleClientId, 200) || cleanText(env.GOOGLE_CLIENT_ID, 200),
    googleClientSecret: decryptSecret(s.googleClientSecretEnc) || env.GOOGLE_CLIENT_SECRET || '',
    emailProvider: cleanText(s.emailProvider, 20).toLowerCase() || cleanText(env.EMAIL_PROVIDER, 20).toLowerCase(),
    emailApiKey: decryptSecret(s.emailApiKeyEnc) || env.EMAIL_API_KEY || '',
    emailFrom: cleanText(s.emailFrom, 120) || cleanText(env.EMAIL_FROM, 120),
    emailFromName: cleanText(s.emailFromName, 60) || 'OTT MARKET',
    smtpHost: cleanText(s.smtpHost, 120) || cleanText(env.SMTP_HOST, 120),
    smtpPort: Math.min(65535, Math.max(1, parseInt(s.smtpPort, 10) || parseInt(env.SMTP_PORT, 10) || 587)),
    smtpUser: cleanText(s.smtpUser, 120) || cleanText(env.SMTP_USER, 120),
    smtpPass: decryptSecret(s.smtpPassEnc) || env.SMTP_PASS || '',
    smtpSecure: s.smtpSecure === true || env.SMTP_SECURE === '1'
  };
}
const EMAIL_OTP_MOCK = !IS_PROD && process.env.EMAIL_OTP_MOCK === '1'; // sirf local test
function emailOtpReady(s = getSettings()) {
  if (EMAIL_OTP_MOCK) return true;
  if (!s.emailFrom) return false;
  if (['resend', 'brevo', 'sendgrid'].includes(s.emailProvider)) return !!s.emailApiKey;
  if (s.emailProvider === 'smtp') return !!(s.smtpHost && s.smtpUser && s.smtpPass);
  return false;
}
function googleReady(s = getSettings()) {
  return !!(s.googleClientId && s.googleClientSecret);
}
// Google endpoints: live par hamesha asli Google. Sirf local test
// (production nahi + localhost URL) mein mock server chal sakta hai,
// taaki callback ka direct-login path test ho sake.
function googleEndpoint(envValue, fallback) {
  if (!IS_PROD && envValue) {
    try {
      const u = new URL(envValue);
      if (u.hostname === '127.0.0.1' || u.hostname === 'localhost') return envValue;
    } catch { /* galat URL: asli Google hi chalega */ }
  }
  return fallback;
}
const GOOGLE_TOKEN_URL = googleEndpoint(process.env.GOOGLE_TOKEN_URL, 'https://oauth2.googleapis.com/token');
const GOOGLE_USERINFO_URL = googleEndpoint(process.env.GOOGLE_USERINFO_URL, 'https://openidconnect.googleapis.com/v1/userinfo');
function upiReady(s = getSettings()) {
  return /^[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9]{1,}$/.test(s.upiId || '');
}
// Admin panel ko settings ka safe roop: keys masked, plain kabhi nahi
function adminSettingsView() {
  const s = getSettings();
  return {
    upiId: s.upiId,
    upiPayeeName: s.upiPayeeName,
    loginRequired: s.loginRequired,
    googleClientId: s.googleClientId,
    googleClientSecretMasked: maskSecret(s.googleClientSecret),
    googleReady: googleReady(s),
    emailProvider: s.emailProvider,
    emailApiKeyMasked: maskSecret(s.emailApiKey),
    emailFrom: s.emailFrom,
    emailFromName: s.emailFromName,
    smtpHost: s.smtpHost,
    smtpPort: s.smtpPort,
    smtpUser: s.smtpUser,
    smtpPassMasked: maskSecret(s.smtpPass),
    smtpSecure: s.smtpSecure,
    emailOtpReady: emailOtpReady(s),
    upiReady: upiReady(s)
  };
}

// Fake/temp mail rok: sirf asli Gmail chalega. Temp-mail domain aaye to
// alag se record hota hai taaki admin panel mein dikhe.
const DISPOSABLE_DOMAINS = new Set([
  'tempmail.com', 'temp-mail.org', 'temp-mail.io', '10minutemail.com', '10minutemail.net',
  'guerrillamail.com', 'guerrillamail.net', 'guerrillamail.org', 'sharklasers.com',
  'mailinator.com', 'mailinator.net', 'yopmail.com', 'yopmail.net', 'throwawaymail.com',
  'fakeinbox.com', 'getnada.com', 'nada.email', 'maildrop.cc', 'dispostable.com',
  'mintemail.com', 'mytemp.email', 'tempmailo.com', 'tempinbox.com', 'burnermail.io',
  'mailnesia.com', 'trashmail.com', 'trashmail.net', 'wegwerfmail.de', 'emailondeck.com',
  'moakt.com', 'mohmal.com', 'anonbox.net', 'spamgourmet.com', 'mailcatch.com',
  'inboxbear.com', 'fakemail.net', 'generator.email', 'tempmailaddress.com',
  'disposablemail.com', 'mailtemp.net', 'tmpmail.org', 'tmpmail.net', 'tmail.ws',
  'luxusmail.org', 'mailforspam.com', 'spambox.us', 'tempmail.plus', 'fexpost.com',
  'mailbox.in.ua', 'dropmail.me', 'harakirimail.com', 'inboxkitten.com', 'getairmail.com'
]);
function normalizeEmail(raw) {
  const email = cleanText(raw, 120).toLowerCase();
  if (!/^[a-z0-9][a-z0-9._%+-]*@[a-z0-9.-]+\.[a-z]{2,}$/.test(email)) return null;
  return email;
}
// Gmail ki pehchan: dots aur +tag hata kar ek hi account banta hai,
// taaki ek hi Gmail se kai account na ban sakein (ek email = ek account).
function canonicalEmail(email) {
  const [local, domain] = String(email).split('@');
  if (domain === 'gmail.com' || domain === 'googlemail.com') {
    return local.split('+')[0].replace(/\./g, '') + '@gmail.com';
  }
  return email;
}
function emailLoginCheck(email) {
  // Wapas { ok } ya { error, reason } — reason admin security log ke liye hai
  if (!email) return { error: 'Please enter a correct email address.', reason: 'bad_email' };
  const domain = email.split('@')[1];
  if (DISPOSABLE_DOMAINS.has(domain)) {
    return { error: 'Temporary email addresses are not allowed. Please use your real Gmail address.', reason: 'temp_mail' };
  }
  if (domain !== 'gmail.com' && domain !== 'googlemail.com') {
    return { error: 'Only Gmail addresses can sign in. Please use your Gmail address (like yourname@gmail.com).', reason: 'not_gmail' };
  }
  return { ok: true };
}
// Blocked/fake attempts ka record admin panel ke liye (OTP/secret kabhi nahi)
function securityLog(event, email, ip, detail) {
  if (!Array.isArray(db.securityLog)) db.securityLog = [];
  db.securityLog.unshift({
    time: new Date().toISOString(), event,
    email: cleanText(email, 120), ip: cleanText(ip, 60), detail: cleanText(detail, 160)
  });
  db.securityLog = db.securityLog.slice(0, 200);
  saveDB();
  audit('security_' + event, { ip });
}

// Customer sessions: admin jaisa hi, cookie mein random token, server par hash
const customerSessions = new Map(); // tokenHash -> { customerId, csrf, expires }
const CUSTOMER_SESSION_MS = 7 * 24 * 60 * 60 * 1000;
function createCustomerSession(customerId) {
  const now = Date.now();
  for (const [key, session] of customerSessions) {
    if (session.expires < now) customerSessions.delete(key);
  }
  capMap(customerSessions);
  const token = crypto.randomBytes(32).toString('hex');
  const csrf = crypto.randomBytes(32).toString('hex');
  customerSessions.set(sha256(token).toString('hex'), {
    customerId, csrf, expires: now + CUSTOMER_SESSION_MS
  });
  return { token, csrf };
}
function getCustomerSession(req) {
  const cookie = req.headers.cookie || '';
  const match = cookie.match(/(?:^|;\s*)customer_session=([a-f0-9]{64})/);
  if (!match) return null;
  const key = sha256(match[1]).toString('hex');
  const session = customerSessions.get(key);
  if (!session) return null;
  if (session.expires < Date.now()) { customerSessions.delete(key); return null; }
  const customer = (db.customers || []).find((c) => c.id === session.customerId);
  if (!customer) { customerSessions.delete(key); return null; }
  return { key, csrf: session.csrf, customer };
}
function customerCookie(req, token, maxAgeSeconds) {
  const https = IS_PROD || req.headers['x-forwarded-proto'] === 'https';
  return `customer_session=${token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=${maxAgeSeconds}${https ? '; Secure' : ''}`;
}
function customerSummary(c) {
  return {
    id: c.id, name: c.name || '', email: c.email, contact: c.contact || '',
    telegramId: normalizeTelegramId(c.telegramId) || '',
    googleLinked: !!c.googleLinked, createdAt: c.createdAt || null, lastLoginAt: c.lastLoginAt || null
  };
}
function findCustomerByEmail(email) {
  const canon = canonicalEmail(email);
  return (db.customers || []).find((c) => canonicalEmail(c.email) === canon) || null;
}
// Ek Gmail = ek account: purana customer mile to wahi, naya ho to banao.
// Google direct login aur Gmail OTP login dono yahi istemal karte hain.
function loginOrCreateCustomer({ email, name, googleLinked }) {
  let customer = findCustomerByEmail(email);
  if (!customer) {
    customer = {
      id: 'C' + crypto.randomBytes(6).toString('hex').toUpperCase(),
      name: cleanText(name, 60) || email.split('@')[0],
      email, contact: '', googleLinked: !!googleLinked,
      createdAt: new Date().toISOString(), lastLoginAt: new Date().toISOString()
    };
    if (!Array.isArray(db.customers)) db.customers = [];
    db.customers.push(customer);
  } else {
    if (!customer.name && name) customer.name = cleanText(name, 60);
    if (googleLinked) customer.googleLinked = true;
    customer.lastLoginAt = new Date().toISOString();
  }
  saveDB();
  return customer;
}

// Email OTP challenges: email ke hisaab se, server par sirf HMAC hash.
// Email dal kar sign in karne par Gmail OTP verify karna padega.
// Google connect par direct login hota hai (Google khud verified
// Gmail deta hai), uske baad OTP nahi manga jata.
const emailOtpChallenges = new Map(); // canonicalEmail -> { otpHash, expires, attempts, lastSentAt, name }
const EMAIL_OTP_TTL_MS = 5 * 60 * 1000;
const EMAIL_OTP_MAX_ATTEMPTS = 5;
const EMAIL_OTP_RESEND_MS = 60 * 1000;
function emailOtpHash(canon, otp) {
  return crypto.createHmac('sha256', SIGNING_SECRET).update(`email-otp:${canon}:${otp}`).digest('hex');
}

// OTP email bhejna: provider admin panel se set hota hai (plug-in system).
// Resend / Brevo / SendGrid API key se, ya apna SMTP. Key kabhi log nahi hoti.
async function sendOtpEmail(toEmail, otp) {
  const s = getSettings();
  const subject = `${otp} is your OTT MARKET sign-in code`;
  const text = `Hello,\n\nYour OTT MARKET sign-in code is: ${otp}\n\nThis code will expire in 5 minutes. If you did not ask for this code, please ignore this email and do not share the code with anyone.\n\n- OTT MARKET`;
  if (EMAIL_OTP_MOCK) return true; // local test: asal email nahi jata
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    if (s.emailProvider === 'resend') {
      const res = await fetch('https://api.resend.com/emails', {
        method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${s.emailApiKey}` },
        body: JSON.stringify({ from: `${s.emailFromName} <${s.emailFrom}>`, to: [toEmail], subject, text })
      });
      return res.ok;
    }
    if (s.emailProvider === 'brevo') {
      const res = await fetch('https://api.brevo.com/v3/smtp/email', {
        method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json', 'api-key': s.emailApiKey },
        body: JSON.stringify({
          sender: { name: s.emailFromName, email: s.emailFrom },
          to: [{ email: toEmail }], subject, textContent: text
        })
      });
      return res.ok;
    }
    if (s.emailProvider === 'sendgrid') {
      const res = await fetch('https://api.sendgrid.com/v3/mail/send', {
        method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${s.emailApiKey}` },
        body: JSON.stringify({
          personalizations: [{ to: [{ email: toEmail }] }],
          from: { email: s.emailFrom, name: s.emailFromName },
          subject, content: [{ type: 'text/plain', value: text }]
        })
      });
      return res.status >= 200 && res.status < 300;
    }
    if (s.emailProvider === 'smtp') {
      return await sendSmtpEmail(s, toEmail, subject, text);
    }
    return false;
  } catch (err) {
    audit('otp_email_send_fail', { provider: s.emailProvider, error: String(err && err.name) });
    return false;
  } finally { clearTimeout(timer); }
}
// Chhota SMTP client (bina extra package ke): 465 par seedha TLS,
// 587 par STARTTLS, AUTH LOGIN. Password sirf server se SMTP server ko jata hai.
function sendSmtpEmail(s, toEmail, subject, text) {
  return new Promise((resolve) => {
    let socket = null;
    let buffer = '';
    let step = 0;
    let settled = false;
    const done = (ok) => {
      if (settled) return;
      settled = true;
      try { if (socket) socket.destroy(); } catch { /* band ho chuka */ }
      resolve(ok);
    };
    const timer = setTimeout(() => done(false), 12000);
    timer.unref();
    const send = (line) => socket.write(line + '\r\n');
    const b64 = (v) => Buffer.from(String(v), 'utf8').toString('base64');
    const steps = [
      () => send(`EHLO ott-market-store`),
      () => {
        if (!s.smtpSecure && s.smtpPort === 587) { send('STARTTLS'); return 'starttls'; }
        send('AUTH LOGIN'); return 'auth';
      },
      () => send(b64(s.smtpUser)),
      () => send(b64(s.smtpPass)),
      () => send(`MAIL FROM:<${s.emailFrom}>`),
      () => send(`RCPT TO:<${toEmail}>`),
      () => send('DATA'),
      () => {
        send(`From: ${s.emailFromName} <${s.emailFrom}>\r\nTo: <${toEmail}>\r\nSubject: ${subject}\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n${text.replace(/\n/g, '\r\n')}\r\n.`);
      },
      () => send('QUIT')
    ];
    let awaitingStartTls = false;
    function onData(chunk) {
      buffer += chunk.toString('utf8');
      const lines = buffer.split('\r\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!/^\d{3}[ -]/.test(line)) continue;
        if (line[3] === '-') continue; // multi-line jawab, aakhri line ka wait karo
        const code = parseInt(line.slice(0, 3), 10);
        if (code >= 400) return done(false);
        if (awaitingStartTls) {
          awaitingStartTls = false;
          const plain = socket;
          plain.removeListener('data', onData);
          socket = tls.connect({ socket: plain, servername: s.smtpHost }, () => {
            socket.on('data', onData);
            socket.on('error', () => done(false));
            send('EHLO ott-market-store');
            step = 2; // agla step AUTH LOGIN hoga (steps[2] se pehle wala haath se)
            // AUTH LOGIN yahin bhej do, phir steps username se chalenge
            send('AUTH LOGIN');
          });
          socket.on('error', () => done(false));
          return;
        }
        if (step >= steps.length) return done(true);
        const action = steps[step]();
        step += 1;
        if (action === 'starttls') awaitingStartTls = true;
        if (step > steps.length) return done(true);
      }
    }
    const connectOpts = { host: s.smtpHost, port: s.smtpPort, servername: s.smtpHost };
    socket = s.smtpSecure || s.smtpPort === 465
      ? tls.connect(connectOpts, () => {})
      : net.connect(connectOpts, () => {});
    socket.setTimeout(12000, () => done(false));
    socket.on('data', onData);
    socket.on('error', () => done(false));
  });
}

function baseUrl(req) {
  const env = process.env.BASE_URL || process.env.RENDER_EXTERNAL_URL;
  if (env) return env.replace(/\/$/, '');
  const proto = req.headers['x-forwarded-proto'] || (IS_PROD ? 'https' : 'http');
  return `${proto}://${req.headers.host || 'localhost'}`;
}

// UPI scanner payment: dynamic QR mein amount pehle se bhara hota hai.
// Checkout page par naam/UPI ID plain text mein kabhi nahi dikhta —
// sirf QR image, amount aur "Scan with any UPI app" dikhta hai.
// (QR scan karne par customer ke UPI app mein payee naam dikhega hi,
// ye UPI ka rule hai, website se chhupaya nahi ja sakta.)
function upiPayLink(order) {
  const s = getSettings();
  const params = new URLSearchParams({
    pa: s.upiId, pn: s.upiPayeeName,
    am: Number(order.total).toFixed(2), cu: 'INR',
    tn: `OTT MARKET ${order.id}`
  });
  return `upi://pay?${params.toString()}`;
}
async function upiPaymentInfo(order) {
  const s = getSettings();
  if (!upiReady(s) || order.paymentStatus === 'paid' || order.status === 'Cancelled') return null;
  const link = upiPayLink(order);
  let qr = '';
  if (QRCode) {
    try {
      qr = await QRCode.toDataURL(link, { width: 360, margin: 2, errorCorrectionLevel: 'M' });
    } catch { qr = ''; }
  }
  // Naam/UPI ID alag field mein mat bhejo, page par sirf QR + amount dikhega
  return { amount: order.total, upiLink: link, qr };
}
function orderPayToken(order) {
  return crypto.createHmac('sha256', SIGNING_SECRET)
    .update(`pay:${order.id}:${order.createdAt}`).digest('hex').slice(0, 40);
}
function normalizeUtr(raw) {
  const utr = cleanText(raw, 30).toUpperCase().replace(/[\s-]/g, '');
  return /^[A-Z0-9]{6,22}$/.test(utr) ? utr : null;
}
// Stock sirf payment confirm hone par ghatta hai (2027-01-01 Roy: fake
// orders stock out kar dete the). Naye order par stockDeducted=false rehta
// hai; purane orders (flag nahi hai) ka stock order bante hi ghat chuka tha,
// isliye unhe deducted maano jab tak cancel par wapas na mila ho.
function orderStockDeducted(order) {
  if (typeof order.stockDeducted === 'boolean') return order.stockDeducted;
  return !order.stockRestored;
}
function orderPromoCounted(order) {
  if (typeof order.promoCounted === 'boolean') return order.promoCounted;
  return !order.promoRestored;
}
// Paid hone par stock ghatao (ek hi baar). Stock kam ho to error, payment
// approve nahi hoga — pehle Roy stock badhaye. force=true (Telegram payment
// aa chuka hai) par jitna hai utna ghata do, payment wapas nahi ja sakta.
function deductStockForPaidOrder(order, force = false) {
  if (orderStockDeducted(order)) { order.stockDeducted = true; return null; }
  if (!force) {
    for (const item of order.items) {
      const product = db.products.find((x) => x.id === item.id);
      if (product && (product.stock || 0) < item.qty) {
        return `${product.name} has low stock (only ${product.stock || 0} left). Please add more stock first, then approve the payment.`;
      }
    }
  }
  for (const item of order.items) {
    const product = db.products.find((x) => x.id === item.id);
    if (product) product.stock = Math.max(0, (product.stock || 0) - item.qty);
  }
  order.stockDeducted = true;
  order.stockRestored = false;
  if (order.promoCode && !orderPromoCounted(order)) {
    const promo = (db.promos || []).find((x) => x.code === order.promoCode);
    if (promo) promo.usedCount = (promo.usedCount || 0) + 1;
    order.promoCounted = true;
    order.promoRestored = false;
  }
  return null;
}
// Cancel par stock/promo wapas — sirf tab jab paid par ghata/gina tha.
function restoreStockForCancelledOrder(order) {
  if (orderStockDeducted(order)) {
    for (const item of order.items) {
      const product = db.products.find((x) => x.id === item.id);
      if (product) product.stock = (product.stock || 0) + item.qty;
    }
  }
  order.stockDeducted = false;
  order.stockRestored = true;
  if (order.promoCode && orderPromoCounted(order)) {
    const promo = (db.promos || []).find((x) => x.code === order.promoCode);
    if (promo) promo.usedCount = Math.max(0, (promo.usedCount || 0) - 1);
  }
  if (order.promoCode) { order.promoCounted = false; order.promoRestored = true; }
}
// UPI payment approve/reject: admin panel aur Telegram button dono yahi chalate hain.
// Double-approve block hai: ek baar decide ho jaye to dobara kuch nahi badlega.
function decideUpiPayment(order, decision, via) {
  if (order.paymentStatus === 'paid') {
    return { already: true, status: 'approved', order };
  }
  if (order.paymentStatus !== 'verification_pending') {
    if (order.paymentStatus === 'rejected' && decision === 'rejected') {
      return { already: true, status: 'rejected', order };
    }
    return { error: 'This order has no payment waiting for verification.' };
  }
  if (decision === 'approved') {
    // Stock abhi ghatega, payment confirm par hi. Stock kam ho to approve
    // roko, order verification_pending hi rahega.
    const stockError = deductStockForPaidOrder(order);
    if (stockError) return { error: stockError };
    order.paymentStatus = 'paid';
    order.paidAt = new Date().toISOString();
    order.paymentVerifiedVia = via;
    if (order.status === 'Pending' || order.status === 'Cancelled') order.status = 'Paid';
  } else {
    order.paymentStatus = 'rejected';
    order.paymentRejectedAt = new Date().toISOString();
    order.paymentVerifiedVia = via;
  }
  saveDB();
  audit('upi_payment_decided', { orderId: order.id, decision, via });
  return { status: decision, order };
}
function upiBillMessage(order) {
  const lines = [
    '🧾 UPI Payment Bill — OTT MARKET',
    '━━━━━━━━━━━━━━',
    'Website: OTT MARKET',
    `Order ID: ${order.id}`,
    `Naam: ${order.name}`,
    `Email: ${order.customerEmail || '-'}`,
    `Contact: ${order.contact}`,
    `Telegram ID: ${orderTelegramId(order) || '-'}`,
    '━━━━━━━━━━━━━━'
  ];
  order.items.forEach((item, i) => {
    lines.push(`${i + 1}. ${item.name}${item.plan ? ` (${item.plan})` : ''}`);
    lines.push(`   ₹${item.price} × ${item.qty} = ₹${item.price * item.qty}`);
  });
  lines.push('━━━━━━━━━━━━━━');
  if (order.promoCode && order.promoDiscount > 0) {
    lines.push(`🎟️ Promo ${order.promoCode}: -₹${order.promoDiscount}`);
  }
  lines.push(`Amount: ₹${order.total}`);
  lines.push(`UTR: ${order.utr}`);
  lines.push('Payment: UPI scanner (UTR submit hua hai, verify karo)');
  lines.push(`Time: ${formatIST(order.utrSubmittedAt || Date.now())} IST`);
  lines.push('━━━━━━━━━━━━━━');
  lines.push('UPI app/bank mein UTR check karke neeche Approve ya Reject dabao. Approve par order PAID mark ho jayega aur customer ke account mein record update ho jayega.');
  return lines.join('\n');
}

// ---------- Security helpers ----------
function audit(event, details = {}) {
  console.log(JSON.stringify({ time: new Date().toISOString(), event, ...details }));
}
function sha256(text) { return crypto.createHash('sha256').update(String(text)).digest(); }
function safeEqual(a, b) { return crypto.timingSafeEqual(sha256(a), sha256(b)); }

function verifyAdminPassword(password) {
  if (!adminConfigured() || typeof password !== 'string' || password.length > 500) return false;
  if (ADMIN_PASSWORD_HASH) {
    const [scheme, saltHex, hashHex] = ADMIN_PASSWORD_HASH.split('$');
    if (scheme !== 'scrypt' || !saltHex || !hashHex) return false;
    try {
      const expected = Buffer.from(hashHex, 'hex');
      const actual = crypto.scryptSync(password, Buffer.from(saltHex, 'hex'), expected.length, { N: 16384, r: 8, p: 1 });
      return crypto.timingSafeEqual(actual, expected);
    } catch { return false; }
  }
  const expected = ADMIN_PASSWORD || 'admin123';
  return safeEqual(password, expected);
}

// Rate limit: IP ke hisaab se, brute-force aur spam rokne ke liye
const rateBuckets = new Map();
function pruneRateBuckets(now) {
  // Sirf purani entries saaf karo — poora map clear karne se attacker
  // apna login/order limit bhi reset kar sakta tha
  if (rateBuckets.size <= MEMORY_MAP_MAX) return;
  for (const [key, bucket] of rateBuckets) {
    const fresh = bucket.filter((t) => now - t < 60 * 60 * 1000);
    if (fresh.length) rateBuckets.set(key, fresh); else rateBuckets.delete(key);
  }
}
function rateLimitCheck(key, max, windowMs) {
  // Sirf dekho ki limit paar hui hai ya nahi, count mat badhao.
  // Login/order mein count sirf galat try / successful order par badhta hai,
  // taaki sahi login ya form ki chhoti galti se user lock na ho jaye.
  const now = Date.now();
  const bucket = (rateBuckets.get(key) || []).filter((t) => now - t < windowMs);
  if (!rateBuckets.has(key)) capMap(rateBuckets);
  rateBuckets.set(key, bucket);
  return bucket.length < max;
}
function rateLimitHit(key) {
  const now = Date.now();
  const bucket = rateBuckets.get(key) || [];
  bucket.push(now);
  if (!rateBuckets.has(key)) capMap(rateBuckets);
  rateBuckets.set(key, bucket);
  pruneRateBuckets(now);
}
function rateLimit(key, max, windowMs) {
  if (!rateLimitCheck(key, max, windowMs)) return false;
  rateLimitHit(key);
  return true;
}
function clientIP(req) {
  if (process.env.TRUST_PROXY === '1' && req.headers['x-forwarded-for']) {
    return String(req.headers['x-forwarded-for']).split(',')[0].trim();
  }
  return req.socket.remoteAddress || 'unknown';
}

// Admin sessions: cookie mein random token, server par sirf uska hash.
// Har login ka device record bhi yahin rehta hai (id, time IST, IP,
// device/browser naam) taaki admin panel se kisi bhi device ko logout
// kiya ja sake. Session delete = us device ka panel turant band.
const sessions = new Map(); // tokenHash -> { id, csrf, expires, createdAt, ip, device }
const SESSION_MS = 8 * 60 * 60 * 1000;
function deviceName(ua) {
  const s = String(ua || '');
  const browser = /Edg\//.test(s) ? 'Edge' : /OPR\/|Opera/.test(s) ? 'Opera'
    : /Brave/.test(s) ? 'Brave' : /Firefox\//.test(s) ? 'Firefox'
    : /Chrome\//.test(s) ? 'Chrome' : /Safari\//.test(s) ? 'Safari' : 'Browser';
  const os = /Android/.test(s) ? 'Android phone' : /iPhone/.test(s) ? 'iPhone'
    : /iPad/.test(s) ? 'iPad' : /Windows/.test(s) ? 'Windows PC'
    : /Macintosh|Mac OS/.test(s) ? 'Mac' : /Linux/.test(s) ? 'Linux' : 'Device';
  return `${os} · ${browser}`;
}
function istTime(ts) {
  return new Date(ts).toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', hour12: true
  }) + ' IST';
}
function createSession(req, ip) {
  const now = Date.now();
  for (const [key, session] of sessions) {
    if (session.expires < now) sessions.delete(key);
  }
  capMap(sessions);
  const token = crypto.randomBytes(32).toString('hex');
  const csrf = crypto.randomBytes(32).toString('hex');
  sessions.set(sha256(token).toString('hex'), {
    id: crypto.randomBytes(8).toString('hex'), csrf,
    expires: now + SESSION_MS, createdAt: now,
    ip: String(ip || 'unknown').slice(0, 64),
    device: deviceName(req && req.headers['user-agent'])
  });
  return { token, csrf };
}
function getSession(req) {
  const cookie = req.headers.cookie || '';
  const match = cookie.match(/(?:^|;\s*)admin_session=([a-f0-9]{64})/);
  if (!match) return null;
  const key = sha256(match[1]).toString('hex');
  const session = sessions.get(key);
  if (!session) return null;
  if (session.expires < Date.now()) { sessions.delete(key); return null; }
  return { key, ...session };
}
function sessionCookie(req, token, maxAgeSeconds) {
  const https = IS_PROD || req.headers['x-forwarded-proto'] === 'https';
  return `admin_session=${token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=${maxAgeSeconds}${https ? '; Secure' : ''}`;
}

// Admin login OTP challenges: verification ke liye server par OTP ka sirf HMAC hash rehta hai
const otpChallenges = new Map(); // sha256(challengeId) -> { otpHash, expires, attempts }
// Relay mode mein poller ko bhejne ke liye OTP plaintext sirf memory mein rehta hai
// (kabhi disk/db/log mein nahi), expiry ya challenge khatm hote hi delete ho jata hai.
// Fetch par entry delete NAHI hoti: poller OTP bhej kar ack kare tabhi plaintext
// saaf hota hai. Response raste mein toot jaye (IncompleteRead) to OTP kho nahi
// jayega, agli poll mein dobara milega; duplicate message poller dedupe se rokta hai.
const pendingOtpRelays = new Map(); // sha256(challengeId) -> { challengeId, otp, ip, createdAt, expires, fetchedAt, attempts }
const OTP_TTL_MS = 5 * 60 * 1000;
const OTP_MAX_ATTEMPTS = 5;
function otpHash(challengeId, otp) {
  return crypto.createHmac('sha256', SIGNING_SECRET).update(`${challengeId}:${otp}`).digest('hex');
}
function deleteOtpChallenge(key) {
  otpChallenges.delete(key);
  pendingOtpRelays.delete(key); // plaintext relay copy bhi saath mein saaf
}
function createOtpChallenge(ip) {
  // Ek samay par sirf sabse naya OTP valid rakho, purane challenge khatm
  otpChallenges.clear();
  pendingOtpRelays.clear();
  const challengeId = crypto.randomBytes(32).toString('hex');
  const otp = String(crypto.randomInt(0, 1000000)).padStart(6, '0');
  const now = Date.now();
  const expires = now + OTP_TTL_MS;
  const key = sha256(challengeId).toString('hex');
  capMap(otpChallenges);
  otpChallenges.set(key, {
    otpHash: otpHash(challengeId, otp),
    expires,
    attempts: 0,
    // Login tabhi pura hoga jab sahi OTP AUR Telegram par Roy ka
    // "Haan, main hu" button dono ho jayein (order koi bhi ho)
    approved: false,
    otpVerified: false
  });
  if (OTP_RELAY) {
    capMap(pendingOtpRelays);
    pendingOtpRelays.set(key, {
      challengeId,
      otp,
      ip: ip || 'unknown',
      createdAt: new Date(now).toISOString(),
      expires,
      fetchedAt: null,
      attempts: 0
    });
  }
  return { challengeId, otp };
}

// Input validation
function cleanText(value, max) {
  if (typeof value !== 'string') return '';
  return value.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, max);
}
const CATEGORIES = ['OTT', 'Music', 'Software', 'Other'];
const ORDER_STATUSES = ['Pending', 'Paid', 'Confirmed', 'Delivered', 'Cancelled'];
const PAYMENT_METHODS = ['Telegram Payment', 'UPI', 'Confirm on Telegram'];

// Contact validation: ya to sahi Indian mobile number, ya Telegram username.
// Mobile: exactly 10 digit, pehla digit 6-9, obvious fake pattern reject.
// Customer +91 / 91 / 0 khud laga de to bhi duplicate nahi hoga —
// save hamesha +91XXXXXXXXXX format mein hoga. Username @ ke saath save hoga.
function isFakeMobile(digits) {
  if (/^(\d)\1{9}$/.test(digits)) return true; // 0000000000, 1111111111, 9999999999...
  if (/^(\d{2})\1{4}$/.test(digits)) return true; // 1212121212 jaisa dohra pattern
  if (/^(\d{3})\1{2}\d$/.test(digits) && digits[9] === digits[0]) return true;
  if (/^(\d{5})\1$/.test(digits)) return true; // 1234512345 jaisa pattern
  const freq = {};
  for (const d of digits) freq[d] = (freq[d] || 0) + 1;
  if (Math.max(...Object.values(freq)) >= 9) return true; // 6000000000, 9999999998 jaisa // 1231231231 jaisa pattern
  // Seedha chadhta/utarta sequence: 1234567890, 9876543210, 6789012345...
  let ascending = true;
  let descending = true;
  for (let i = 1; i < digits.length; i++) {
    const prev = Number(digits[i - 1]);
    const cur = Number(digits[i]);
    if (cur !== (prev + 1) % 10) ascending = false;
    if (cur !== (prev + 9) % 10) descending = false;
  }
  return ascending || descending;
}
function normalizeContact(raw) {
  const value = cleanText(raw, 60);
  if (!value) return null;
  // Telegram username: @username ya sirf username (letter se shuru, 5-32 character)
  const username = value.replace(/^@/, '');
  if (/^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(username) && !/^\d+$/.test(username)) {
    return '@' + username;
  }
  if (value.startsWith('@')) return null; // @ lagaya hai lekin username galat hai
  // Mobile number: space, dash, bracket hatao, phir +91 / 91 / 0 prefix hatao
  let digits = value.replace(/[\s\-()]/g, '');
  if (digits.startsWith('+91')) digits = digits.slice(3);
  else if (digits.startsWith('+')) return null; // dusre desh ka number nahi chalega
  else if (/^91\d{10}$/.test(digits)) digits = digits.slice(2);
  else if (/^0\d{10}$/.test(digits)) digits = digits.slice(1);
  if (!/^[6-9]\d{9}$/.test(digits)) return null;
  if (isFakeMobile(digits)) return null;
  return '+91' + digits;
}
const CONTACT_ERROR = 'Please enter a correct 10-digit mobile number (starting with 6-9, like 98765 43210) or your Telegram username.';

// Customer ki Telegram ID: checkout par required hai taaki har bill mein
// aaye. @ ke saath ya bina, dono chalega; save hamesha @username format mein.
// Telegram username rule: letter se shuru, 5-32 character, sirf
// letters/numbers/underscore. Galat ho to null (order nahi banega).
function normalizeTelegramId(raw) {
  const value = cleanText(raw, 40).replace(/^@/, '');
  return /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(value) ? '@' + value : null;
}
const TELEGRAM_ID_ERROR = 'Please enter your correct Telegram ID (example: @username). It should start with a letter and be 5-32 characters (letters, numbers or underscore).';
// Purane order (Telegram ID field se pehle ke) mein contact hi username ho
// to wahi bill/account mein dikhao, warna khali.
function orderTelegramId(order) {
  return normalizeTelegramId(order && order.telegramId) ||
    (order && typeof order.contact === 'string' && order.contact.startsWith('@')
      ? normalizeTelegramId(order.contact) : null);
}

// ---------- HTTP helpers ----------
const SECURITY_HEADERS = {
  'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'no-referrer',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), payment=()',
  'Cross-Origin-Opener-Policy': 'same-origin',
  'Cross-Origin-Resource-Policy': 'same-origin',
  ...(IS_PROD ? { 'Strict-Transport-Security': 'max-age=31536000; includeSubDomains' } : {})
};
function sendJSON(res, code, obj, extraHeaders = {}) {
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    ...SECURITY_HEADERS, ...extraHeaders
  });
  res.end(JSON.stringify(obj));
}
function readBody(req) {
  return new Promise((resolve, reject) => {
    if (!String(req.headers['content-type'] || '').includes('application/json')) {
      return reject(Object.assign(new Error('JSON is required'), { status: 415 }));
    }
    let size = 0;
    let tooLarge = false;
    const chunks = [];
    req.on('data', (chunk) => {
      size += chunk.length;
      // Limit se bada data memory mein mat rakho, lekin connection bhi mat todo —
      // warna user ko sahi 413 error ki jagah tooti hui request dikhti hai
      if (size > 16384) { tooLarge = true; chunks.length = 0; return; }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (tooLarge) return reject(Object.assign(new Error('Data is too large'), { status: 413 }));
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); }
      catch { reject(Object.assign(new Error('Wrong data'), { status: 400 })); }
    });
    req.on('error', reject);
  });
}

// ---------- Telegram ----------
// token parameter: OTP ke liye alag bot use ho sakta hai, payment flow default token par hi rahega
async function telegramAPI(method, payload, token = TELEGRAM_BOT_TOKEN) {
  if (!token) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    const data = await res.json().catch(() => null);
    if (!data || !data.ok) audit('telegram_api_error', { method, description: data && data.description });
    return data;
  } catch (err) {
    audit('telegram_api_fail', { method, error: String(err && err.name) });
    return null;
  } finally { clearTimeout(timer); }
}
function signPayload(orderId) {
  const sig = crypto.createHmac('sha256', SIGNING_SECRET).update(orderId).digest('hex').slice(0, 32);
  return `${orderId}.${sig}`;
}
function verifyPayload(payload) {
  if (typeof payload !== 'string') return null;
  const [orderId, sig] = payload.split('.');
  if (!orderId || !sig) return null;
  return safeEqual(signPayload(orderId), payload) ? orderId : null;
}
// Order notification relay queue: bot token server par na ho (jaise token Muse ke
// Secure Vault mein hai) to notification yahan memory mein rehti hai aur bahari
// poller secret se lekar Roy ke DM mein bhejta hai — channel par kabhi nahi.
// Queue bounded hai: 100 se zyada ho to sabse purani gir jayegi, nayi nahi.
// Fetch par entry queue se NAHI hatti: poller bill bhej kar ack kare tabhi
// hatti hai. Response raste mein toot jaye (IncompleteRead) to bill kho nahi
// jayega, agli poll mein dobara milega; duplicate bill poller dedupe se rokta hai.
const pendingNotifications = []; // { id, text, time, orderId?, contact?, telegramId?, fetchedAt, attempts }
const NOTIFY_QUEUE_MAX = 100;
const NOTIFY_DIRECT = !!(ADMIN_TELEGRAM_CHAT_ID && (TELEGRAM_BOT_TOKEN || ADMIN_OTP_BOT_TOKEN));
const NOTIFY_RELAY = !NOTIFY_DIRECT && !!ADMIN_OTP_RELAY_SECRET;

async function notifyAdmin(text, meta = {}) {
  // Payment bot na ho to OTP wale bot se hi notification bhej do,
  // warna sirf OTP bot set hone par order ki khabar kabhi nahi milti thi
  const token = TELEGRAM_BOT_TOKEN || ADMIN_OTP_BOT_TOKEN;
  if (ADMIN_TELEGRAM_CHAT_ID && token) {
    await telegramAPI('sendMessage', {
      chat_id: ADMIN_TELEGRAM_CHAT_ID, text,
      ...(meta.buttons ? { reply_markup: { inline_keyboard: meta.buttons } } : {})
    }, token);
    return;
  }
  if (ADMIN_OTP_RELAY_SECRET) {
    // Direct bot nahi hai lekin relay secret hai: poller ke liye queue mein daalo.
    // Text mein customer ka contact hota hai, isliye log/audit mein kabhi mat dalo.
    // orderId/contact bhi rakho taaki poller bill message_id -> customer
    // mapping bana sake (anonymous relay chat ke liye). Purana poller
    // in extra field ko ignore kar dega, isliye response backward compatible hai.
    pendingNotifications.push({
      id: crypto.randomBytes(8).toString('hex'),
      text,
      time: new Date().toISOString(),
      fetchedAt: null,
      attempts: 0,
      ...(meta.orderId ? { orderId: String(meta.orderId) } : {}),
      ...(meta.contact ? { contact: String(meta.contact) } : {}),
      ...(meta.telegramId ? { telegramId: String(meta.telegramId) } : {}),
      // Approve/Reject button (UPI bill): poller inhe bill ke neeche lagata hai,
      // button dabne par decision relay secret se wapas server par aata hai
      ...(Array.isArray(meta.buttons) ? { buttons: meta.buttons } : {})
    });
    while (pendingNotifications.length > NOTIFY_QUEUE_MAX) {
      pendingNotifications.shift(); // sabse purani hatao
      audit('admin_notify_queue_dropped_oldest', { queueSize: pendingNotifications.length });
    }
    audit('admin_notify_queued', { queueSize: pendingNotifications.length });
  }
}

// Bill jaisa order message: Order ID, customer, har item (plan, qty, price,
// line total), kul total, payment method/status aur IST time.
function formatIST(date) {
  return new Date(date).toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', hour12: true
  });
}
function orderBillMessage(order, heading, paymentLine, when) {
  const lines = [
    heading,
    '━━━━━━━━━━━━━━',
    `Order ID: ${order.id}`,
    `Naam: ${order.name}`,
    ...(order.customerEmail ? [`Email: ${order.customerEmail}`] : []),
    `Contact: ${order.contact}`,
    `Telegram ID: ${orderTelegramId(order) || '-'}`,
    '━━━━━━━━━━━━━━'
  ];
  order.items.forEach((item, i) => {
    lines.push(`${i + 1}. ${item.name}${item.plan ? ` (${item.plan})` : ''}`);
    lines.push(`   ₹${item.price} × ${item.qty} = ₹${item.price * item.qty}`);
  });
  lines.push('━━━━━━━━━━━━━━');
  if (order.promoCode && order.promoDiscount > 0) {
    lines.push(`Subtotal: ₹${order.subtotal || (order.total + order.promoDiscount)}`);
    lines.push(`🎟️ Promo ${order.promoCode}: -₹${order.promoDiscount}`);
  }
  lines.push(`Kul Total: ₹${order.total}`);
  lines.push(`Payment: ${paymentLine}`);
  if (order.note) lines.push(`Note: ${order.note}`);
  lines.push(`Time: ${formatIST(when || order.createdAt || Date.now())} IST`);
  lines.push('━━━━━━━━━━━━━━');
  lines.push('💬 Customer se baat karne ke liye is message par reply karo. Jawab bot ki taraf se jayega, tumhara personal username customer ko nahi dikhega.');
  return lines.join('\n');
}
async function sendAdminOtp(otp, ip) {
  const time = new Date().toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true
  });
  const text = `🔐 OTT MARKET Admin Login OTP\n\nTumhara OTP hai: ${otp}\nYe OTP 5 minute mein expire ho jayega.\n\nIP: ${ip}\nTime: ${time} IST\n\nAgar ye login tumne nahi kiya, to password turant badlo aur ye OTP kisi ko mat do.`;
  const result = await telegramAPI('sendMessage', { chat_id: ADMIN_TELEGRAM_CHAT_ID, text }, ADMIN_OTP_BOT_TOKEN);
  return !!(result && result.ok);
}
async function sendInvoice(chatId, order) {
  return telegramAPI('sendInvoice', {
    chat_id: chatId,
    title: `OTT MARKET — Order ${order.id}`,
    description: order.items.map((i) => `${i.name} (${i.plan}) x${i.qty}`).join(', ').slice(0, 255),
    payload: signPayload(order.id),
    provider_token: TELEGRAM_PROVIDER_TOKEN,
    currency: 'INR',
    prices: [{ label: 'Total', amount: order.total * 100 }],
    start_parameter: order.id
  });
}
async function setupWebhook() {
  const base = process.env.BASE_URL || process.env.RENDER_EXTERNAL_URL;
  if (!TELEGRAM_BOT_TOKEN || !TELEGRAM_WEBHOOK_SECRET || !base) return;
  const result = await telegramAPI('setWebhook', {
    url: `${base.replace(/\/$/, '')}/api/telegram/webhook`,
    secret_token: TELEGRAM_WEBHOOK_SECRET,
    allowed_updates: ['message', 'pre_checkout_query'],
    drop_pending_updates: false
  });
  audit('telegram_webhook_setup', { ok: !!(result && result.ok) });
}

async function handleTelegramWebhook(req, res) {
  // Sirf Telegram hi is raaste se aa sakta hai: secret token check
  const secret = req.headers['x-telegram-bot-api-secret-token'] || '';
  if (!TELEGRAM_WEBHOOK_SECRET || !safeEqual(secret, TELEGRAM_WEBHOOK_SECRET)) {
    audit('telegram_webhook_rejected', { ip: clientIP(req) });
    return sendJSON(res, 401, { ok: false });
  }
  if (!rateLimit(`webhook:${clientIP(req)}`, 300, 15 * 60 * 1000)) return sendJSON(res, 429, { ok: false });

  let update;
  try { update = await readBody(req); }
  catch (err) { return sendJSON(res, err.status || 400, { ok: false }); }

  try {
    // 1) Customer bot par aaya: /start pay_ORDERID -> invoice bhejo
    const message = update.message;
    if (message && typeof message.text === 'string') {
      const match = message.text.trim().match(/^\/start\s+pay_([A-Za-z0-9_-]{4,32})$/);
      if (match) {
        const order = db.orders.find((o) => o.id === match[1]);
        if (!order) {
          await telegramAPI('sendMessage', { chat_id: message.chat.id, text: 'We could not find this order. Please order again from the website.' });
        } else if (order.paymentStatus === 'paid') {
          await telegramAPI('sendMessage', { chat_id: message.chat.id, text: `Payment for order ${order.id} is already done ✅` });
        } else if (order.status === 'Cancelled') {
          await telegramAPI('sendMessage', { chat_id: message.chat.id, text: `Order ${order.id} is cancelled. Please do not pay for it. Please place a new order on the website.` });
        } else if (!PAYMENT_ENABLED) {
          await telegramAPI('sendMessage', { chat_id: message.chat.id, text: 'Payment is being set up. Please try again after some time.' });
        } else {
          order.telegramChatId = message.chat.id;
          order.paymentStatus = 'invoice_sent';
          saveDB();
          await sendInvoice(message.chat.id, order);
          audit('invoice_sent', { orderId: order.id });
        }
        return sendJSON(res, 200, { ok: true });
      }
      if (/^\/start/.test(message.text)) {
        await telegramAPI('sendMessage', { chat_id: message.chat.id, text: 'Hello! After you order from OTT MARKET, your payment invoice will come here.' });
        return sendJSON(res, 200, { ok: true });
      }
    }

    // 2) Payment se pehle Telegram poochta hai: sab sahi hai?
    if (update.pre_checkout_query) {
      const query = update.pre_checkout_query;
      const orderId = verifyPayload(query.invoice_payload);
      const order = orderId && db.orders.find((o) => o.id === orderId);
      const valid = !!(order && order.paymentStatus !== 'paid' && order.status !== 'Cancelled' &&
        query.currency === 'INR' && query.total_amount === order.total * 100);
      await telegramAPI('answerPreCheckoutQuery', {
        pre_checkout_query_id: query.id,
        ok: valid,
        ...(valid ? {} : { error_message: 'We could not verify your order. Please order again from the website.' })
      });
      audit('pre_checkout', { orderId: orderId || null, valid });
      return sendJSON(res, 200, { ok: true });
    }

    // 3) Payment ho gaya: signature + amount dobara check karke hi Paid mark karo
    const payment = message && message.successful_payment;
    if (payment) {
      const orderId = verifyPayload(payment.invoice_payload);
      const order = orderId && db.orders.find((o) => o.id === orderId);
      if (!order || payment.currency !== 'INR' || payment.total_amount !== order.total * 100) {
        audit('payment_rejected', { orderId: orderId || null });
        return sendJSON(res, 200, { ok: true });
      }
      if (order.paymentStatus === 'paid' && order.telegramChargeId === payment.telegram_payment_charge_id) {
        return sendJSON(res, 200, { ok: true }); // duplicate webhook, dobara kuch mat karo
      }
      if (order.paymentStatus === 'paid') {
        // Wahi duplicate charge ka webhook dobara aaya hai to alert repeat mat karo
        const chargeId = cleanText(payment.telegram_payment_charge_id, 128);
        if (Array.isArray(order.duplicateChargeIds) && order.duplicateChargeIds.includes(chargeId)) {
          return sendJSON(res, 200, { ok: true });
        }
        // Dusri baar payment aa gaya (alag charge) — purani entry mat badlo,
        // admin ko turant batao taaki refund ho sake
        order.duplicateChargeIds = [...(order.duplicateChargeIds || []), chargeId].slice(-20);
        saveDB();
        audit('payment_duplicate', { orderId: order.id, total: order.total });
        await notifyAdmin(orderBillMessage(order,
          '⚠️ Duplicate Payment Alert — OTT MARKET\nIs order par dusra payment aa gaya hai, customer ko refund check karo!',
          'Telegram Payment — dusra payment aa gaya ⚠️', Date.now()),
          { orderId: order.id, contact: order.contact, telegramId: orderTelegramId(order) || '' });
        return sendJSON(res, 200, { ok: true });
      }
      const wasCancelled = order.status === 'Cancelled';
      deductStockForPaidOrder(order, true); // payment aa chuka, stock ab ghatega
      order.paymentStatus = 'paid';
      order.status = 'Paid';
      order.telegramChargeId = cleanText(payment.telegram_payment_charge_id, 128);
      order.providerChargeId = cleanText(payment.provider_payment_charge_id, 128);
      order.paidAt = new Date().toISOString();
      order.telegramChatId = message.chat.id;
      saveDB();
      audit('payment_paid', { orderId: order.id, total: order.total, wasCancelled });
      await telegramAPI('sendMessage', {
        chat_id: message.chat.id,
        text: `Payment received ✅\nOrder ID: ${order.id}\nTotal: ₹${order.total}\nYour plan details will be sent in this chat soon.`
      });
      await notifyAdmin(orderBillMessage(order,
        '💰 PAID Order — OTT MARKET\nPayment mil gaya hai, ab delivery karo.',
        'Telegram Payment — PAID ✅', order.paidAt),
        { orderId: order.id, contact: order.contact, telegramId: orderTelegramId(order) || '' });
      return sendJSON(res, 200, { ok: true });
    }
  } catch (err) {
    audit('telegram_webhook_error', { error: String(err && err.message) });
  }
  return sendJSON(res, 200, { ok: true });
}

// Relay poller ki pehchan: sahi secret timing-safe compare se (safeEqual
// dono taraf hash karke timingSafeEqual chalata hai)
function relaySecretOk(req) {
  const relaySecret = req.headers['x-otp-relay-secret'] || '';
  return !!ADMIN_OTP_RELAY_SECRET && safeEqual(relaySecret, ADMIN_OTP_RELAY_SECRET);
}
// Ack body { ids: [...] } se saaf id list: sirf string, bounded count/length
function parseAckIds(body) {
  if (!body || !Array.isArray(body.ids)) return null;
  if (body.ids.length > 200) return null;
  const ids = [];
  for (const id of body.ids) {
    if (typeof id !== 'string' || !id || id.length > 128) return null;
    ids.push(id);
  }
  return ids;
}

// ---------- Admin product/order logic (panel + Telegram admin bot dono yahi use karte hain) ----------
// Product save: naya jodo ya purana badlo. Validation admin panel wali hi hai.
// Wapas { product } ya { error } milta hai, response bhejna caller ka kaam hai.
function saveProduct(body) {
  const id = cleanText(body.id, 40).toLowerCase().replace(/[^a-z0-9-]/g, '') || crypto.randomBytes(4).toString('hex');
  const i = db.products.findIndex((x) => x.id === id);
  const existing = i >= 0 ? db.products[i] : null;
  const stockGiven = body.stock !== '' && body.stock !== undefined && body.stock !== null;
  const product = {
    id,
    name: cleanText(body.name, 80),
    plan: cleanText(body.plan, 40),
    price: Math.round(Number(body.price)),
    mrp: Math.round(Number(body.mrp)) || 0,
    category: CATEGORIES.includes(body.category) ? body.category : 'Other',
    badge: cleanText(body.badge, 10).replace(/[^A-Za-z0-9 ]/g, ''),
    color: /^#[0-9a-fA-F]{6}$/.test(body.color || '') ? body.color : (existing && existing.color) || '#7d2ae8',
    // Edit par letter khali chhodo to purana letter hi rahe —
    // pehle ChatGPT ka "AI" edit karte hi "C" ban jata tha
    letter: cleanText(body.letter, 2).replace(/[^A-Za-z0-9]/g, '') ||
      (existing && existing.letter) || cleanText(body.name, 1).toUpperCase() || 'O',
    desc: cleanText(body.desc, 300),
    logo: /^logos\/[a-z0-9-]+\.png$/.test(body.logo || '') ? body.logo : '',
    // Edit par stock khali chhodne se product galti se out-of-stock
    // nahi hona chahiye; naya product ho to stock 0 se shuru hoga
    stock: stockGiven
      ? Math.max(0, Math.min(100000, Math.round(Number(body.stock)) || 0))
      : (existing && Number.isFinite(existing.stock) ? existing.stock : 0)
  };
  if (!product.name || !(product.price >= 1 && product.price <= 100000) || product.mrp < 0 || product.mrp > 1000000) {
    return { error: 'Please enter a name and a correct price.' };
  }
  if (product.mrp && product.mrp < product.price) {
    return { error: 'MRP cannot be less than the price. Please enter a correct MRP or leave it empty.' };
  }
  if (existing && !product.logo) product.logo = existing.logo || '';
  if (i >= 0) db.products[i] = product; else db.products.push(product);
  saveDB();
  return { product, created: i < 0 };
}

function deleteProduct(id) {
  const i = db.products.findIndex((x) => x.id === id);
  if (i < 0) return null;
  const [removed] = db.products.splice(i, 1);
  saveDB();
  return removed;
}

// Order status badlo, stock ka hisaab saath mein:
// - Cancel karne par stock wapas milta hai (ek hi baar, stockRestored flag se)
// - Cancel ke baad phir chalu karne par stock dobara ghatta hai; stock kam ho
//   to status badalne se roko, pehle stock badhana padega
// Wapas { previousStatus } ya { error } milta hai.
function changeOrderStatus(order, newStatus) {
  const previousStatus = order.status;
  const wasCancelled = previousStatus === 'Cancelled';
  // Paid/Confirmed/Delivered matlab payment mil gaya: stock tabhi ghatega.
  // Pending par wapas lane se stock nahi ghatega (unpaid hai).
  if (newStatus !== 'Cancelled' && ['Paid', 'Confirmed', 'Delivered'].includes(newStatus)) {
    const stockError = deductStockForPaidOrder(order);
    if (stockError) return { error: stockError };
  }
  order.status = newStatus;
  if (newStatus === 'Cancelled' && !wasCancelled) {
    restoreStockForCancelledOrder(order);
  }
  saveDB();
  return { previousStatus };
}

// Telegram admin bot (relay) ko sirf kaam ke field bhejo, poora db nahi
function relayProductSummary(p) {
  return { id: p.id, name: p.name, plan: p.plan || '', price: p.price, mrp: p.mrp || 0, category: p.category || 'Other', stock: Number.isFinite(p.stock) ? p.stock : 0 };
}
function relayOrderSummary(o) {
  return {
    id: o.id, name: o.name, contact: o.contact, telegramId: orderTelegramId(o) || '',
    items: (o.items || []).map((i) => ({ id: i.id, name: i.name, plan: i.plan || '', price: i.price, qty: i.qty })),
    total: o.total, subtotal: o.subtotal || o.total,
    promoCode: o.promoCode || '', promoDiscount: o.promoDiscount || 0,
    status: o.status, payment: o.payment || '',
    paymentStatus: o.paymentStatus || 'unpaid', createdAt: o.createdAt || null
  };
}
// IST (Asia/Kolkata) ke hisaab se din ki pehchan, "aaj ke orders" ke liye
function istDayKey(date) {
  const d = new Date(date);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' }); // YYYY-MM-DD
}
function isPaidOrder(o) {
  // Payment mil chuka mana jayega agar status Paid/Confirmed/Delivered hai
  // (bot/panel se Paid mark hua) ya Telegram payment sach mein aa chuka hai.
  // Cancelled kabhi kamai mein nahi gina jayega.
  return o.status !== 'Cancelled' &&
    (o.paymentStatus === 'paid' || ['Paid', 'Confirmed', 'Delivered'].includes(o.status));
}

// ---------- Traffic ginati (sirf memory mein, /server command ke liye) ----------
// Halki ginati hai: har request par sirf kuch counter badhte hain, disk par
// kuch nahi likha jata, website slow nahi hogi. Server restart par ginati
// zero se shuru hogi (uptime ke saath samajh aa jayega).
// Privacy: visitor ki asli IP kabhi store/log nahi hoti — sirf uska HMAC hash
// (din ke saath) ek Set mein rehta hai, din badalte hi Set saaf ho jata hai.
// Poller har ~10 second mein relay/healthz check karta hai; wo "system check"
// alag gina jata hai, asli visitor traffic mein kabhi nahi milta.
const SERVER_STARTED_AT = Date.now();
const TRAFFIC_VISITOR_MAX = 5000; // Set bounded: isse zyada naye visitor nahi judenge
const traffic = {
  totalRequests: 0,      // server start se asli (non-system) requests
  totalPageViews: 0,     // server start se page khulne ki ginati
  totalSystemChecks: 0,  // server start se relay/healthz/webhook checks
  day: '',               // IST din (YYYY-MM-DD) jiske liye neeche wale counter hain
  todayRequests: 0,
  todayPageViews: 0,
  todaySystemChecks: 0,
  visitors: new Set(),   // aaj ke alag visitors ke hash (asli IP nahi)
  minutes: new Map()     // minuteEpoch -> { requests, pageViews, system } (pichhla 1 ghanta)
};
function isSystemRequest(p) {
  return p === '/healthz' ||
    p.startsWith('/api/admin/otp/') ||
    p.startsWith('/api/admin/notify/') ||
    p.startsWith('/api/admin/relay/') ||
    p === '/api/telegram/webhook';
}
function recordTraffic(req, p, ip) {
  const now = Date.now();
  const day = istDayKey(now);
  if (traffic.day !== day) {
    // Naya IST din: aaj wale counter aur visitor hash saaf (purana data gaya)
    traffic.day = day;
    traffic.todayRequests = 0;
    traffic.todayPageViews = 0;
    traffic.todaySystemChecks = 0;
    traffic.visitors.clear();
  }
  // Pichhle 1 ghante ke liye minute-wise bucket; 61 minute se purane saaf
  const minute = Math.floor(now / 60000);
  for (const key of traffic.minutes.keys()) {
    if (minute - key >= 60) traffic.minutes.delete(key);
  }
  let bucket = traffic.minutes.get(minute);
  if (!bucket) { bucket = { requests: 0, pageViews: 0, system: 0 }; capMap(traffic.minutes, 120); traffic.minutes.set(minute, bucket); }

  if (isSystemRequest(p)) {
    traffic.totalSystemChecks += 1;
    traffic.todaySystemChecks += 1;
    bucket.system += 1;
    return;
  }
  traffic.totalRequests += 1;
  traffic.todayRequests += 1;
  bucket.requests += 1;
  // Page khulna alag gino: sirf HTML page (home/admin), css/js/logo/api nahi —
  // warna ek visitor ke page khulne par 10+ "page" dikhenge
  if ((req.method === 'GET' || req.method === 'HEAD') &&
      (p === '/' || p.endsWith('.html'))) {
    traffic.totalPageViews += 1;
    traffic.todayPageViews += 1;
    bucket.pageViews += 1;
  }
  if (traffic.visitors.size < TRAFFIC_VISITOR_MAX) {
    // IP ka HMAC hash hi rakho, asli IP kabhi nahi (privacy)
    const hash = crypto.createHmac('sha256', SIGNING_SECRET)
      .update(`visitor:${day}:${ip}`).digest('hex').slice(0, 16);
    traffic.visitors.add(hash);
  }
}
function trafficSummary() {
  const now = Date.now();
  const day = istDayKey(now);
  const fresh = traffic.day === day; // aadhi raat ke baad pehli request se pehle purana din na dikhe
  const minute = Math.floor(now / 60000);
  let lastHourRequests = 0;
  let lastHourPageViews = 0;
  let lastHourSystem = 0;
  for (const [key, bucket] of traffic.minutes) {
    if (minute - key < 60) {
      lastHourRequests += bucket.requests;
      lastHourPageViews += bucket.pageViews;
      lastHourSystem += bucket.system;
    }
  }
  return {
    totalRequests: traffic.totalRequests,
    totalPageViews: traffic.totalPageViews,
    todayRequests: fresh ? traffic.todayRequests : 0,
    todayPageViews: fresh ? traffic.todayPageViews : 0,
    todayVisitors: fresh ? traffic.visitors.size : 0,
    lastHourRequests,
    lastHourPageViews,
    systemChecks: {
      total: traffic.totalSystemChecks,
      today: fresh ? traffic.todaySystemChecks : 0,
      lastHour: lastHourSystem
    }
  };
}

// ---------- Server ----------
const mime = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg', '.svg': 'image/svg+xml', '.ico': 'image/x-icon' };

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
    const p = url.pathname;
    const ip = clientIP(req);
    recordTraffic(req, p, ip); // /server ke liye halki ginati (system check alag)

    // Health check rate limit se bahar rakho — Render baar-baar ping karta hai,
    // 429 milne par woh service ko band samajh kar restart kar sakta hai
    if (p === '/healthz') return sendJSON(res, 200, { ok: true });

    if (!rateLimit(`all:${ip}`, 600, 15 * 60 * 1000)) return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });

    if (p === '/api/config' && req.method === 'GET') {
      const s = getSettings();
      return sendJSON(res, 200, {
        telegramPaymentEnabled: PAYMENT_ENABLED,
        telegramBotUsername: PAYMENT_ENABLED ? TELEGRAM_BOT_USERNAME : '',
        // Checkout success par "Telegram par Order Confirm Karo" button ke liye
        orderBotUsername: ORDER_BOT_USERNAME,
        // Customer account + UPI scanner: naam/UPI ID yahan kabhi mat bhejo
        upiEnabled: upiReady(s),
        loginRequired: s.loginRequired,
        googleEnabled: googleReady(s),
        emailOtpEnabled: emailOtpReady(s),
        // Redeploy ke baad pinned backup se data wapas aa raha ho to
        // frontend/user ko pata chale ki kuch second rukna hai
        backupEnabled: STORE_BACKUP_ENABLED,
        restoring: backupState.restoring
      });
    }

    // Auto-restore chalte waqt badlav wali request roko (ack chhod kar),
    // warna seed db par bana naya data restore se dab jayega.
    if (backupState.restoring && req.method !== 'GET' && req.method !== 'HEAD' &&
        p.startsWith('/api/') && !p.endsWith('/ack')) {
      return sendJSON(res, 503, {
        error: 'Store is starting and restoring its data. Please try again in a few seconds.',
        restoring: true
      });
    }

    // ---------- Customer account ----------
    // Do raste: (1) Connect with Google = direct login, OTP nahi.
    // (2) Email dalo to Gmail par gaya OTP verify karna padega.
    // Fake/temp mail dono par block hai, sirf asli Gmail chalega.
    if (p === '/api/auth/otp/request' && req.method === 'POST') {
      const body = await readBody(req);
      // Bot protection: honeypot bhara ho ya form palak jhapakte bhar diya
      // gaya ho (2 second se kam) to chup-chaap rok do, OTP mat bhejo
      const formMs = Number(body.formMs);
      if (body.website || (Number.isFinite(formMs) && formMs > 0 && formMs < 2000)) {
        securityLog('bot_blocked', body.email, ip, 'OTP form bot check failed');
        return sendJSON(res, 400, { error: 'Your request could not be completed. Please refresh the page and try again.' });
      }
      const email = normalizeEmail(body.email);
      const check = emailLoginCheck(email);
      if (!check.ok) {
        securityLog(check.reason, body.email, ip, 'OTP request blocked');
        return sendJSON(res, 400, { error: check.error });
      }
      if (!emailOtpReady()) {
        return sendJSON(res, 503, { error: 'Email sign-in is being set up. Please try again after some time, or place your order as a guest for now.' });
      }
      const canon = canonicalEmail(email);
      if (!rateLimitCheck(`email-otp-req:${ip}`, 10, 60 * 60 * 1000) ||
          !rateLimitCheck(`email-otp-req:${canon}`, 5, 60 * 60 * 1000)) {
        securityLog('otp_rate_limited', email, ip, 'Too many OTP requests');
        return sendJSON(res, 429, { error: 'Too many OTP requests. Please try again after one hour.' });
      }
      const existing = emailOtpChallenges.get(canon);
      if (existing && Date.now() - existing.lastSentAt < EMAIL_OTP_RESEND_MS) {
        return sendJSON(res, 429, { error: 'OTP already sent. Please wait 1 minute before asking for a new OTP.' });
      }
      const otp = String(crypto.randomInt(0, 1000000)).padStart(6, '0');
      if (!emailOtpChallenges.has(canon)) {
        pruneExpiredEntries(emailOtpChallenges, Date.now());
        capMap(emailOtpChallenges);
      }
      emailOtpChallenges.set(canon, {
        otpHash: emailOtpHash(canon, otp),
        expires: Date.now() + EMAIL_OTP_TTL_MS,
        attempts: 0,
        lastSentAt: Date.now(),
        name: cleanText(body.name, 60)
      });
      const sent = await sendOtpEmail(email, otp);
      if (!sent) {
        emailOtpChallenges.delete(canon);
        audit('customer_otp_send_failed', { ip });
        return sendJSON(res, 503, { error: 'We could not send the OTP email right now. Please try again after some time.' });
      }
      rateLimitHit(`email-otp-req:${ip}`);
      rateLimitHit(`email-otp-req:${canon}`);
      audit('customer_otp_sent', { ip });
      return sendJSON(res, 200, {
        ok: true, expiresInSeconds: EMAIL_OTP_TTL_MS / 1000,
        // Sirf local test mode mein (live par kabhi nahi)
        ...(EMAIL_OTP_MOCK ? { devOtp: otp } : {})
      });
    }

    if (p === '/api/auth/otp/verify' && req.method === 'POST') {
      const body = await readBody(req);
      const email = normalizeEmail(body.email);
      const check = emailLoginCheck(email);
      if (!check.ok) {
        securityLog(check.reason, body.email, ip, 'OTP verify blocked');
        return sendJSON(res, 400, { error: check.error });
      }
      if (!rateLimitCheck(`email-otp-verify:${ip}`, 20, 15 * 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many wrong OTP tries. Please try again after 15 minutes.' });
      }
      const canon = canonicalEmail(email);
      const challenge = emailOtpChallenges.get(canon);
      const otp = typeof body.otp === 'string' ? body.otp.trim() : '';
      if (!challenge || challenge.expires < Date.now()) {
        emailOtpChallenges.delete(canon);
        return sendJSON(res, 401, { error: 'The OTP has expired. Please ask for a new OTP.', otpExpired: true });
      }
      const valid = /^\d{6}$/.test(otp) &&
        crypto.timingSafeEqual(Buffer.from(emailOtpHash(canon, otp), 'hex'), Buffer.from(challenge.otpHash, 'hex'));
      if (!valid) {
        rateLimitHit(`email-otp-verify:${ip}`);
        challenge.attempts += 1;
        if (challenge.attempts >= EMAIL_OTP_MAX_ATTEMPTS) {
          emailOtpChallenges.delete(canon);
          securityLog('otp_locked', email, ip, 'Too many wrong OTP tries, OTP closed');
          return sendJSON(res, 401, { error: 'Too many wrong OTP tries. This OTP is now closed. Please ask for a new OTP.', otpExpired: true });
        }
        await new Promise((r) => setTimeout(r, 400));
        return sendJSON(res, 401, { error: `Wrong OTP. Tries left: ${EMAIL_OTP_MAX_ATTEMPTS - challenge.attempts}.` });
      }
      emailOtpChallenges.delete(canon); // OTP ek hi baar chalega
      const customer = loginOrCreateCustomer({
        email, name: challenge.name || cleanText(body.name, 60), googleLinked: false
      });
      const { token, csrf } = createCustomerSession(customer.id);
      audit('customer_login_ok', { ip, viaGoogle: false });
      return sendJSON(res, 200, { ok: true, customer: customerSummary(customer), csrfToken: csrf },
        { 'Set-Cookie': customerCookie(req, token, CUSTOMER_SESSION_MS / 1000) });
    }

    // Google connect (plug-in): admin panel mein Client ID/secret dalte hi chalu.
    // DIRECT login: Google verified Gmail de to seedha session banta hai,
    // uske baad Gmail OTP bilkul nahi manga jata.
    if (p === '/api/auth/google' && req.method === 'GET') {
      const s = getSettings();
      if (!googleReady(s)) {
        res.writeHead(302, { Location: '/account.html?google=setup', ...SECURITY_HEADERS });
        return res.end();
      }
      const state = crypto.randomBytes(16).toString('hex');
      const params = new URLSearchParams({
        client_id: s.googleClientId,
        redirect_uri: `${baseUrl(req)}/api/auth/google/callback`,
        response_type: 'code', scope: 'openid email profile',
        state, prompt: 'select_account'
      });
      const https = IS_PROD || req.headers['x-forwarded-proto'] === 'https';
      res.writeHead(302, {
        Location: `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`,
        'Set-Cookie': `google_state=${state}; HttpOnly; SameSite=Lax; Path=/; Max-Age=600${https ? '; Secure' : ''}`,
        ...SECURITY_HEADERS
      });
      return res.end();
    }
    if (p === '/api/auth/google/callback' && req.method === 'GET') {
      const s = getSettings();
      const fail = (reason) => {
        res.writeHead(302, { Location: `/account.html?google=${reason}`, ...SECURITY_HEADERS });
        return res.end();
      };
      if (!googleReady(s)) return fail('setup');
      const cookie = req.headers.cookie || '';
      const stateMatch = cookie.match(/(?:^|;\s*)google_state=([a-f0-9]{32})/);
      if (!stateMatch || !safeEqual(url.searchParams.get('state') || '', stateMatch[1])) {
        securityLog('google_state_mismatch', '', ip, 'Google login state check failed');
        return fail('failed');
      }
      const code = url.searchParams.get('code') || '';
      if (!code) return fail('failed');
      try {
        const tokenRes = await fetch(GOOGLE_TOKEN_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: new URLSearchParams({
            code, client_id: s.googleClientId, client_secret: s.googleClientSecret,
            redirect_uri: `${baseUrl(req)}/api/auth/google/callback`,
            grant_type: 'authorization_code'
          })
        });
        const tokenData = await tokenRes.json().catch(() => null);
        if (!tokenRes.ok || !tokenData || !tokenData.access_token) return fail('failed');
        const infoRes = await fetch(GOOGLE_USERINFO_URL, {
          headers: { Authorization: `Bearer ${tokenData.access_token}` }
        });
        const info = await infoRes.json().catch(() => null);
        if (!infoRes.ok || !info || !info.email) return fail('failed');
        // Sirf verified Gmail accept hoga, fake/temp kabhi nahi
        const email = normalizeEmail(info.email);
        if (info.email_verified !== true && info.email_verified !== 'true') {
          securityLog('google_unverified', info.email, ip, 'Google email not verified');
          return fail('unverified');
        }
        const check = emailLoginCheck(email);
        if (!check.ok) {
          securityLog(check.reason, info.email, ip, 'Google login blocked');
          return fail('blocked');
        }
        // Verified Gmail mil gaya: seedha login, koi OTP nahi.
        // Purana customer mile to wahi account, naya ho to account banta hai.
        const customer = loginOrCreateCustomer({
          email, name: cleanText(info.name, 60), googleLinked: true
        });
        const { token } = createCustomerSession(customer.id);
        audit('customer_login_ok', { ip, viaGoogle: true });
        const https = IS_PROD || req.headers['x-forwarded-proto'] === 'https';
        const clearCookie = (name) =>
          `${name}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0${https ? '; Secure' : ''}`;
        res.writeHead(302, {
          Location: '/account.html?google=connected',
          'Set-Cookie': [
            customerCookie(req, token, CUSTOMER_SESSION_MS / 1000),
            clearCookie('google_state'),
            clearCookie('google_pending') // purana OTP-step cookie saaf
          ],
          ...SECURITY_HEADERS
        });
        return res.end();
      } catch (err) {
        audit('google_login_fail', { ip, error: String(err && err.name) });
        return fail('failed');
      }
    }

    if (p === '/api/auth/me' && req.method === 'GET') {
      const session = getCustomerSession(req);
      if (!session) return sendJSON(res, 401, { error: 'Please sign in first.' });
      return sendJSON(res, 200, { ok: true, customer: customerSummary(session.customer), csrfToken: session.csrf });
    }
    if (p === '/api/auth/logout' && req.method === 'POST') {
      const session = getCustomerSession(req);
      if (session) {
        if (!safeEqual(req.headers['x-csrf-token'] || '', session.csrf)) {
          return sendJSON(res, 403, { error: 'Wrong security token. Please refresh the page.' });
        }
        customerSessions.delete(session.key);
      }
      return sendJSON(res, 200, { ok: true }, { 'Set-Cookie': customerCookie(req, '', 0) });
    }
    if (p === '/api/auth/profile' && req.method === 'POST') {
      const session = getCustomerSession(req);
      if (!session) return sendJSON(res, 401, { error: 'Please sign in first.' });
      if (!safeEqual(req.headers['x-csrf-token'] || '', session.csrf)) {
        return sendJSON(res, 403, { error: 'Wrong security token. Please refresh the page.' });
      }
      const body = await readBody(req);
      const name = cleanText(body.name, 60);
      if (name.length >= 2) session.customer.name = name;
      if (body.contact !== undefined && cleanText(body.contact, 60)) {
        const contact = normalizeContact(body.contact);
        if (!contact) return sendJSON(res, 400, { error: CONTACT_ERROR });
        session.customer.contact = contact;
      }
      if (body.telegramId !== undefined && cleanText(body.telegramId, 40)) {
        const telegramId = normalizeTelegramId(body.telegramId);
        if (!telegramId) return sendJSON(res, 400, { error: TELEGRAM_ID_ERROR });
        session.customer.telegramId = telegramId;
      }
      saveDB();
      return sendJSON(res, 200, { ok: true, customer: customerSummary(session.customer) });
    }
    // Mere orders + payment record (account dashboard)
    if (p === '/api/auth/orders' && req.method === 'GET') {
      const session = getCustomerSession(req);
      if (!session) return sendJSON(res, 401, { error: 'Please sign in first.' });
      const mine = db.orders
        .filter((o) => o.customerId === session.customer.id)
        .map((o) => ({
          id: o.id, items: o.items, subtotal: o.subtotal || o.total,
          promoCode: o.promoCode || '', promoDiscount: o.promoDiscount || 0,
          total: o.total, status: o.status, payment: o.payment,
          telegramId: orderTelegramId(o) || '',
          paymentStatus: o.paymentStatus || 'unpaid',
          utr: o.utr || '', createdAt: o.createdAt,
          paidAt: o.paidAt || null, utrSubmittedAt: o.utrSubmittedAt || null
        }));
      return sendJSON(res, 200, { ok: true, orders: mine });
    }
    // Apne order ke liye dobara QR (account se pay karna ho to)
    const myPayMatch = p.match(/^\/api\/auth\/orders\/([A-Za-z0-9-]+)\/payment$/);
    if (myPayMatch && req.method === 'GET') {
      const session = getCustomerSession(req);
      if (!session) return sendJSON(res, 401, { error: 'Please sign in first.' });
      const order = db.orders.find((o) => o.id === myPayMatch[1] && o.customerId === session.customer.id);
      if (!order) return sendJSON(res, 404, { error: 'Order not found.' });
      const info = await upiPaymentInfo(order);
      if (!info) return sendJSON(res, 400, { error: 'UPI payment is not available for this order right now.' });
      return sendJSON(res, 200, { ok: true, orderId: order.id, payment: info });
    }
    // UTR submit: account wala apne order par, guest order ke pay token se.
    // Duplicate UTR block hai, bill Approve/Reject button ke saath Roy ko jata hai.
    const utrMatch = p.match(/^\/api\/orders\/([A-Za-z0-9-]+)\/utr$/);
    if (utrMatch && req.method === 'POST') {
      if (!rateLimit(`utr:${ip}`, 20, 60 * 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many tries. Please try again after one hour.' });
      }
      const body = await readBody(req);
      const order = db.orders.find((o) => o.id === utrMatch[1]);
      if (!order) return sendJSON(res, 404, { error: 'Order not found.' });
      const session = getCustomerSession(req);
      const ownsOrder = session && order.customerId === session.customer.id;
      const tokenOk = typeof body.payToken === 'string' && safeEqual(body.payToken, orderPayToken(order));
      if (!ownsOrder && !tokenOk) {
        return sendJSON(res, 403, { error: 'Please sign in with the account used for this order.' });
      }
      if (ownsOrder && !tokenOk && !safeEqual(req.headers['x-csrf-token'] || '', session.csrf)) {
        return sendJSON(res, 403, { error: 'Wrong security token. Please refresh the page.' });
      }
      if (order.status === 'Cancelled') {
        return sendJSON(res, 400, { error: 'This order is cancelled. Please do not pay for it.' });
      }
      if (order.paymentStatus === 'paid') {
        return sendJSON(res, 400, { error: 'Payment for this order is already done.' });
      }
      const utr = normalizeUtr(body.utr);
      if (!utr) {
        return sendJSON(res, 400, { error: 'Please enter a correct UTR / transaction ID from your UPI app (6-22 letters or numbers).' });
      }
      if (order.utr === utr && order.paymentStatus === 'verification_pending') {
        return sendJSON(res, 200, { ok: true, already: true, message: 'Your payment details are already received. Verification may take some time.' });
      }
      const duplicate = db.orders.find((o) => o.id !== order.id && o.utr === utr &&
        ['verification_pending', 'paid'].includes(o.paymentStatus));
      if (duplicate) {
        securityLog('duplicate_utr', order.customerEmail || '', ip, `Duplicate UTR tried on order ${order.id}`);
        return sendJSON(res, 400, { error: 'This UTR / transaction ID is already used for another order. Please check your UPI app and enter the correct UTR.' });
      }
      order.utr = utr;
      order.payment = 'UPI';
      order.paymentStatus = 'verification_pending';
      order.utrSubmittedAt = new Date().toISOString();
      saveDB();
      audit('utr_submitted', { orderId: order.id, total: order.total });
      notifyAdmin(upiBillMessage(order), {
        orderId: order.id, contact: order.contact,
        telegramId: orderTelegramId(order) || '',
        buttons: [[
          { text: '✅ Approve', callback_data: `store_pay:approved:${order.id}` },
          { text: '❌ Reject', callback_data: `store_pay:rejected:${order.id}` }
        ]]
      }).catch(() => {});
      return sendJSON(res, 200, {
        ok: true,
        message: 'Payment details received. Verification may take some time. Your order will be marked PAID after we check the UTR.'
      });
    }

    if (p === '/api/products' && req.method === 'GET') {
      return sendJSON(res, 200, { products: db.products });
    }

    if (p === '/api/telegram/webhook' && req.method === 'POST') {
      return handleTelegramWebhook(req, res);
    }

    // Promo code check: discount server par asli product price se banta hai.
    // Galat code baar-baar try karne par rate limit lagega (code guess rokne ke liye).
    if (p === '/api/promo/validate' && req.method === 'POST') {
      if (!rateLimitCheck(`promo:${ip}`, 20, 15 * 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many promo code tries. Please try again after 15 minutes.' });
      }
      const body = await readBody(req);
      const items = Array.isArray(body.items) ? body.items.slice(0, 20) : [];
      const qtyById = new Map();
      for (const item of items) {
        const id = cleanText(item && item.id, 40);
        if (!id) continue;
        const qty = Math.max(1, Math.min(5, parseInt(item.qty) || 1));
        qtyById.set(id, Math.min(5, (qtyById.get(id) || 0) + qty));
      }
      let subtotal = 0;
      for (const [id, qty] of qtyById) {
        const product = db.products.find((x) => x.id === id);
        if (product) subtotal += product.price * qty;
      }
      if (!subtotal) return sendJSON(res, 400, { error: 'Please add a product to your cart first.' });
      const result = checkPromo(body.code, subtotal);
      if (result.error) {
        rateLimitHit(`promo:${ip}`); // sirf galat try gino
        return sendJSON(res, 400, { error: result.error });
      }
      return sendJSON(res, 200, {
        ok: true, code: result.promo.code, discount: result.discount,
        subtotal, total: subtotal - result.discount
      });
    }

    if (p === '/api/orders' && req.method === 'POST') {
      const body = await readBody(req);
      if (body.website) return sendJSON(res, 400, { error: 'Your order could not be placed.' }); // honeypot: bot pakda gaya
      // Customer login required toggle (admin panel, default OFF):
      // ON ho to bina Gmail OTP verified login ke checkout band.
      // OFF ho to guest checkout chalta rahega, sale nahi rukegi.
      const customerSession = getCustomerSession(req);
      if (getSettings().loginRequired && !customerSession) {
        return sendJSON(res, 401, {
          error: 'Please sign in with your Gmail first. We will send an OTP to your Gmail, and after you verify it you can place your order.',
          loginRequired: true
        });
      }
      const name = cleanText(body.name, 60) || (customerSession ? customerSession.customer.name : '');
      const contact = normalizeContact(body.contact) ||
        (customerSession ? normalizeContact(customerSession.customer.contact) : null);
      // Telegram ID required hai: har bill mein customer ki Telegram ID
      // aani chahiye. @ ke saath ya bina dono chalega, galat par order
      // nahi banega. Account mein pehle se save ho to wahi chal jayega.
      const telegramId = normalizeTelegramId(body.telegramId ?? body.telegram_id ?? body.telegramUsername) ||
        (cleanText(body.telegramId ?? body.telegram_id ?? body.telegramUsername, 40)
          ? null
          : (customerSession ? normalizeTelegramId(customerSession.customer.telegramId) : null));
      const note = cleanText(body.note, 200);
      let payment = PAYMENT_METHODS.includes(body.payment) ? body.payment : 'Confirm on Telegram';
      // Telegram payment setup hi nahi hai to customer ko invoice ka jhootha
      // bharosa mat do — order normal confirm wale flow mein chala jayega
      if (payment === 'Telegram Payment' && !PAYMENT_ENABLED) payment = 'Confirm on Telegram';
      const items = Array.isArray(body.items) ? body.items.slice(0, 20) : [];
      if (name.length < 2 || !items.length) {
        return sendJSON(res, 400, { error: 'Please enter your name and add at least one product.' });
      }
      if (!contact) return sendJSON(res, 400, { error: CONTACT_ERROR });
      if (!telegramId) return sendJSON(res, 400, { error: TELEGRAM_ID_ERROR });
      // Ek hi product baar-baar bhejne par quantity pehle jodo, warna
      // stock check har line par alag hota tha aur stock se zyada bik jata tha
      const qtyById = new Map();
      for (const item of items) {
        const id = cleanText(item && item.id, 40);
        if (!id) continue;
        const qty = Math.max(1, Math.min(5, parseInt(item.qty) || 1));
        qtyById.set(id, (qtyById.get(id) || 0) + qty);
      }
      const orderItems = [];
      let total = 0;
      for (const [id, rawQty] of qtyById) {
        const product = db.products.find((x) => x.id === id);
        if (!product) continue;
        const qty = Math.min(5, rawQty); // ek product zyada se zyada 5
        const stock = Number.isFinite(product.stock) ? product.stock : 0;
        if (stock <= 0) return sendJSON(res, 400, { error: `${product.name} is out of stock right now.` });
        if (qty > stock) return sendJSON(res, 400, { error: `Only ${stock} of ${product.name} are left. Please order that many or less.` });
        orderItems.push({ id: product.id, name: product.name, plan: product.plan, price: product.price, qty });
        total += product.price * qty;
      }
      if (!orderItems.length) return sendJSON(res, 400, { error: 'Product not found. Please refresh the page and try again.' });
      // Promo code: discount server par hi check hota hai, customer bheji
      // hui price/discount par kabhi bharosa nahi. Galat code par order
      // nahi banega, saaf error milega taaki customer code theek kar sake.
      const subtotal = total;
      let promoCode = '';
      let promoDiscount = 0;
      let appliedPromo = null;
      if (cleanText(body.promoCode, 30)) {
        if (!rateLimitCheck(`promo:${ip}`, 20, 15 * 60 * 1000)) {
          return sendJSON(res, 429, { error: 'Too many promo code tries. Please try again after 15 minutes.' });
        }
        const result = checkPromo(body.promoCode, subtotal);
        if (result.error) {
          rateLimitHit(`promo:${ip}`);
          return sendJSON(res, 400, { error: result.error });
        }
        appliedPromo = result.promo;
        promoCode = result.promo.code;
        promoDiscount = result.discount;
        total = subtotal - promoDiscount;
      }
      // Order limit sirf successful order par gino — galat number/form ki
      // galti par customer ek ghante ke liye lock nahi hona chahiye
      if (!rateLimitCheck(`orders:${ip}`, 10, 60 * 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many orders. Please try again after one hour.' });
      }
      rateLimitHit(`orders:${ip}`);
      // Stock/promo yahan NAHI ghatega: fake order stock out kar dete the.
      // Payment confirm (approve/auto-verify) par hi deductStockForPaidOrder
      // chalega. Stock check upar sirf ye batata hai ki plan bikne layak hai.
      const order = {
        // 12 hex character — purana 8 wala ID guess karna aasaan tha,
        // aur usi ID se Telegram invoice bhi mil jata tha
        id: 'OM' + crypto.randomBytes(6).toString('hex').toUpperCase(),
        name, contact, telegramId, payment, note,
        // Order customer account se juda rehta hai, saara record wahi dikhta hai
        customerId: customerSession ? customerSession.customer.id : '',
        customerEmail: customerSession ? customerSession.customer.email : '',
        items: orderItems, subtotal, promoCode, promoDiscount, total,
        status: 'Pending', paymentStatus: 'unpaid', stockDeducted: false, promoCounted: false,
        createdAt: new Date().toISOString()
      };
      db.orders.unshift(order);
      // Agli baar checkout par pehle se bhara mile, isliye account mein bhi rakho
      if (customerSession) customerSession.customer.telegramId = telegramId;
      if (db.orders.length > 5000) db.orders.length = 5000;
      saveDB();
      audit('order_created', { orderId: order.id, total, promoCode: promoCode || null, promoDiscount });
      notifyAdmin(orderBillMessage(order,
        '🧾 Naya Order — OTT MARKET',
        `${payment} — payment baki hai (Pending)`, order.createdAt),
        { orderId: order.id, contact: order.contact, telegramId }).catch(() => {});
      // UPI chuna ho aur scanner set ho to dynamic QR (amount bhara hua) bhejo.
      // Page par naam/UPI ID plain text mein nahi dikhega, sirf QR + amount.
      const upiInfo = payment === 'UPI' ? await upiPaymentInfo(order) : null;
      return sendJSON(res, 201, {
        order: {
          id: order.id, name, contact, telegramId, payment, items: orderItems,
          subtotal, promoCode, promoDiscount, total,
          customerEmail: order.customerEmail
        },
        payToken: orderPayToken(order),
        upi: upiInfo
      });
    }

    // ---------- Admin ----------
    // Relay poller ke liye: pending OTP sirf sahi relay secret par milta hai.
    // Fetch par entry delete NAHI hoti — poller OTP bhej kar ack kare tabhi
    // plaintext saaf hota hai, warna response tootne par OTP kho jata tha.
    // Ack na mile to expiry (5 min) tak OTP dobara milega; duplicate message
    // poller challengeId dedupe se rokta hai.
    if (p === '/api/admin/otp/pending' && req.method === 'GET') {
      // Poller har ~10 second mein aata hai (6/min), 60/min limit use block nahi karegi
      if (!rateLimit(`otp-relay:${ip}`, 60, 60 * 1000)) {
        audit('admin_otp_relay_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_otp_relay_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }
      const now = Date.now();
      const pending = [];
      for (const [key, entry] of pendingOtpRelays) {
        if (entry.expires <= now) { pendingOtpRelays.delete(key); continue; }
        entry.fetchedAt = new Date(now).toISOString();
        entry.attempts += 1;
        pending.push({
          challengeId: entry.challengeId,
          otp: entry.otp,
          ip: entry.ip,
          createdAt: entry.createdAt,
          expiresAt: new Date(entry.expires).toISOString(),
          fetchedAt: entry.fetchedAt,
          attempts: entry.attempts
        });
      }
      if (pending.length) audit('admin_otp_relay_served', { ip, count: pending.length });
      return sendJSON(res, 200, { ok: true, pending });
    }

    // Relay poller OTP bhej de to ack: sirf plaintext relay copy saaf hoti hai,
    // verification challenge (hash) waise hi rehta hai taaki login ho sake.
    // Body: { ids: [challengeId, ...] }
    if (p === '/api/admin/otp/ack' && req.method === 'POST') {
      if (!rateLimit(`otp-relay:${ip}`, 60, 60 * 1000)) {
        audit('admin_otp_relay_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_otp_relay_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }
      const ids = parseAckIds(await readBody(req));
      if (!ids) return sendJSON(res, 400, { error: 'Wrong data.' });
      let acked = 0;
      for (const challengeId of ids) {
        if (!/^[a-f0-9]{64}$/.test(challengeId)) continue;
        if (pendingOtpRelays.delete(sha256(challengeId).toString('hex'))) acked += 1;
      }
      if (acked) audit('admin_otp_relay_acked', { ip, count: acked });
      return sendJSON(res, 200, { ok: true, acked });
    }

    // Relay ke liye: Roy ne Telegram par "Haan, main hu" / "Main nahi hu"
    // dabaya. Sirf sahi relay secret par chalta hai. Reject par challenge
    // turant khatam (OTP bekar), approve par sirf nishan lagta hai —
    // session tabhi banta hai jab sahi OTP bhi dala gaya ho.
    if (p === '/api/admin/otp/decide' && req.method === 'POST') {
      if (!rateLimit(`otp-relay:${ip}`, 60, 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_otp_decide_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }
      const body = await readBody(req);
      const challengeId = typeof body.challengeId === 'string' ? body.challengeId : '';
      const decision = body.decision;
      if (!/^[a-f0-9]{64}$/.test(challengeId) || !['approved', 'rejected'].includes(decision)) {
        return sendJSON(res, 400, { error: 'Wrong data.' });
      }
      const key = sha256(challengeId).toString('hex');
      const challenge = otpChallenges.get(key);
      if (!challenge || challenge.expires < Date.now()) {
        if (key) deleteOtpChallenge(key);
        return sendJSON(res, 200, { ok: false, error: 'challenge expired' });
      }
      if (decision === 'rejected') {
        deleteOtpChallenge(key);
        audit('admin_login_blocked_by_roy', { ip });
        return sendJSON(res, 200, { ok: true, status: 'rejected' });
      }
      challenge.approved = true;
      audit('admin_login_confirmed_by_roy', { ip, otpVerified: !!challenge.otpVerified });
      return sendJSON(res, 200, { ok: true, status: 'approved', otpVerified: !!challenge.otpVerified });
    }

    // Relay poller ke liye: pending order notifications sirf sahi relay secret par.
    // Fetch par queue khali NAHI hoti — poller bill bhej kar ack kare tabhi entry
    // hatti hai, warna response tootne (IncompleteRead) par bill kho jata tha.
    // Ack na mile to entry agli poll mein dobara milegi; duplicate bill poller
    // notification id dedupe se rokta hai.
    if (p === '/api/admin/notify/pending' && req.method === 'GET') {
      // OTP relay jaisi hi rate limit — poller har ~10 second mein aata hai
      if (!rateLimit(`notify-relay:${ip}`, 60, 60 * 1000)) {
        audit('admin_notify_relay_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_notify_relay_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }
      const now = new Date().toISOString();
      const pending = pendingNotifications.map((entry) => {
        entry.fetchedAt = now;
        entry.attempts += 1;
        return { ...entry };
      });
      if (pending.length) audit('admin_notify_relay_served', { ip, count: pending.length });
      return sendJSON(res, 200, { ok: true, pending });
    }

    // Relay poller bill bhej de to ack: ack ki gayi entries hi queue se hatti hain.
    // Body: { ids: [notificationId, ...] }
    if (p === '/api/admin/notify/ack' && req.method === 'POST') {
      if (!rateLimit(`notify-relay:${ip}`, 60, 60 * 1000)) {
        audit('admin_notify_relay_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_notify_relay_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }
      const ids = parseAckIds(await readBody(req));
      if (!ids) return sendJSON(res, 400, { error: 'Wrong data.' });
      const idSet = new Set(ids);
      let acked = 0;
      for (let i = pendingNotifications.length - 1; i >= 0; i--) {
        if (idSet.has(pendingNotifications[i].id)) {
          pendingNotifications.splice(i, 1);
          acked += 1;
        }
      }
      if (acked) audit('admin_notify_relay_acked', { ip, count: acked });
      return sendJSON(res, 200, { ok: true, acked });
    }

    // ---------- Telegram admin bot (relay) ----------
    // Poller ke paas admin password nahi hai, sirf relay secret hai. Isi secret
    // (timing-safe check) + rate limit se ye endpoints khulte hain. Poller khud
    // sirf Roy ke chat id ke command chalata hai, isliye dohari suraksha hai.
    // Audit log mein secret/contact kabhi nahi likha jata.
    if (p.startsWith('/api/admin/relay/')) {
      if (!rateLimit(`admin-relay:${ip}`, 60, 60 * 1000)) {
        audit('admin_relay_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many requests. Please try again after some time.' });
      }
      if (!relaySecretOk(req)) {
        audit('admin_relay_rejected', { ip });
        return sendJSON(res, 401, { error: 'Wrong relay secret.' });
      }

      if (p === '/api/admin/relay/overview' && req.method === 'GET') {
        const today = istDayKey(Date.now());
        const todayOrders = db.orders.filter((o) => istDayKey(o.createdAt) === today);
        const paidOrders = db.orders.filter(isPaidOrder);
        const lowStock = db.products
          .filter((prod) => (Number.isFinite(prod.stock) ? prod.stock : 0) <= 3)
          .sort((a, b) => (a.stock || 0) - (b.stock || 0))
          .map(relayProductSummary);
        return sendJSON(res, 200, {
          ok: true,
          today: {
            orders: todayOrders.length,
            paidOrders: todayOrders.filter(isPaidOrder).length,
            paidTotal: todayOrders.filter(isPaidOrder).reduce((sum, o) => sum + (o.total || 0), 0),
            total: todayOrders.filter((o) => o.status !== 'Cancelled').reduce((sum, o) => sum + (o.total || 0), 0)
          },
          totalOrders: db.orders.length,
          pendingCount: db.orders.filter((o) => o.status === 'Pending').length,
          paidCount: paidOrders.length,
          paidTotal: paidOrders.reduce((sum, o) => sum + (o.total || 0), 0),
          cancelledCount: db.orders.filter((o) => o.status === 'Cancelled').length,
          deliveredCount: db.orders.filter((o) => o.status === 'Delivered').length,
          lowStock,
          outOfStock: lowStock.filter((prod) => prod.stock <= 0),
          // /aaj mein ek line traffic ki bhi dikhe, isliye halki summary saath bhejo
          traffic: trafficSummary()
        });
      }

      // Server load + traffic: /server command ke liye. Relay secret + rate
      // limit upar wale hisse se hi lagta hai. Ye request khud system check
      // mein gini gayi hai, visitor traffic mein nahi.
      if (p === '/api/admin/relay/server' && req.method === 'GET') {
        const mem = process.memoryUsage();
        const mb = (bytes) => Math.round((bytes / 1048576) * 10) / 10;
        const load = os.loadavg();
        const round2 = (n) => Math.round(n * 100) / 100;
        const today = istDayKey(Date.now());
        return sendJSON(res, 200, {
          ok: true,
          uptimeSeconds: Math.floor(process.uptime()),
          startedAt: new Date(SERVER_STARTED_AT).toISOString(),
          nodeVersion: process.version,
          memory: {
            rssMB: mb(mem.rss),
            heapUsedMB: mb(mem.heapUsed),
            heapTotalMB: mb(mem.heapTotal)
          },
          cpu: {
            loadAvg1m: round2(load[0]),
            loadAvg5m: round2(load[1]),
            loadAvg15m: round2(load[2]),
            cores: os.cpus().length
          },
          traffic: trafficSummary(),
          todayOrders: db.orders.filter((o) => istDayKey(o.createdAt) === today).length
        });
      }

      if (p === '/api/admin/relay/orders' && req.method === 'GET') {
        const rawLimit = parseInt(url.searchParams.get('limit'), 10);
        const limit = Number.isFinite(rawLimit) ? Math.max(1, Math.min(50, rawLimit)) : 10;
        return sendJSON(res, 200, { ok: true, orders: db.orders.slice(0, limit).map(relayOrderSummary) });
      }

      if (p === '/api/admin/relay/products' && req.method === 'GET') {
        return sendJSON(res, 200, { ok: true, products: db.products.map(relayProductSummary) });
      }

      // Product ke kuch field badlo: { id, price?, stock?, mrp?, name?, plan?, category? }
      // Validation admin panel wali hi hai (saveProduct reuse hota hai), bas
      // price/stock/mrp yahan pakke integer hone chahiye, aadha number nahi chalega.
      if (p === '/api/admin/relay/product' && req.method === 'POST') {
        const body = await readBody(req);
        const id = cleanText(body.id, 40);
        const existing = db.products.find((x) => x.id === id);
        if (!existing) return sendJSON(res, 404, { error: 'Product not found.' });
        const fields = ['price', 'stock', 'mrp', 'name', 'plan', 'category']
          .filter((f) => body[f] !== undefined && body[f] !== null);
        if (!fields.length) return sendJSON(res, 400, { error: 'Nothing was given to change.' });
        for (const f of ['price', 'stock', 'mrp']) {
          if (fields.includes(f) && !Number.isInteger(body[f])) {
            return sendJSON(res, 400, { error: `${f} must be a whole number.` });
          }
        }
        if (fields.includes('price') && !(body.price >= 1 && body.price <= 100000)) {
          return sendJSON(res, 400, { error: 'Price must be between ₹1 and ₹100000.' });
        }
        if (fields.includes('stock') && !(body.stock >= 0 && body.stock <= 100000)) {
          return sendJSON(res, 400, { error: 'Stock must be 0 or more.' });
        }
        if (fields.includes('mrp') && !(body.mrp >= 0 && body.mrp <= 1000000)) {
          return sendJSON(res, 400, { error: 'Please enter a correct MRP.' });
        }
        if (fields.includes('category') && !CATEGORIES.includes(body.category)) {
          return sendJSON(res, 400, { error: `Category must be one of these: ${CATEGORIES.join(', ')}.` });
        }
        const previous = relayProductSummary(existing);
        const result = saveProduct({
          ...existing,
          ...(fields.includes('name') ? { name: body.name } : {}),
          ...(fields.includes('plan') ? { plan: body.plan } : {}),
          ...(fields.includes('price') ? { price: body.price } : {}),
          ...(fields.includes('mrp') ? { mrp: body.mrp } : {}),
          ...(fields.includes('category') ? { category: body.category } : {}),
          ...(fields.includes('stock') ? { stock: body.stock } : {})
        });
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_relay_product_updated', { id: result.product.id, fields });
        return sendJSON(res, 200, { ok: true, previous, product: relayProductSummary(result.product) });
      }

      // Naya product jodo: { name, plan, price, mrp, category, stock }
      // Id naam se banti hai aur unique rehti hai; logo khali rahega,
      // website par letter wala icon chalega (admin panel se logo baad mein lag sakta hai).
      if (p === '/api/admin/relay/product-create' && req.method === 'POST') {
        const body = await readBody(req);
        const name = cleanText(body.name, 80);
        if (!name) return sendJSON(res, 400, { error: 'Product name is required.' });
        if (!Number.isInteger(body.price) || !(body.price >= 1 && body.price <= 100000)) {
          return sendJSON(res, 400, { error: 'Price must be a whole number between ₹1 and ₹100000.' });
        }
        const mrp = body.mrp === undefined || body.mrp === null ? 0 : body.mrp;
        const stock = body.stock === undefined || body.stock === null ? 0 : body.stock;
        if (!Number.isInteger(mrp) || mrp < 0 || mrp > 1000000) {
          return sendJSON(res, 400, { error: 'Please enter a correct MRP.' });
        }
        if (!Number.isInteger(stock) || stock < 0 || stock > 100000) {
          return sendJSON(res, 400, { error: 'Stock must be a whole number, 0 or more.' });
        }
        const category = body.category === undefined || body.category === null || body.category === ''
          ? 'Other' : body.category;
        if (!CATEGORIES.includes(category)) {
          return sendJSON(res, 400, { error: `Category must be one of these: ${CATEGORIES.join(', ')}.` });
        }
        let baseId = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'product';
        let id = baseId;
        for (let n = 2; db.products.some((x) => x.id === id); n++) id = `${baseId}-${n}`;
        const result = saveProduct({
          id, name, plan: cleanText(body.plan, 40), price: body.price, mrp,
          category, stock, badge: '', color: '#7d2ae8', letter: '', desc: '', logo: ''
        });
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_relay_product_created', { id: result.product.id });
        return sendJSON(res, 201, { ok: true, product: relayProductSummary(result.product) });
      }

      // Product hatao: { id } — confirmation bot pehle Roy se maangta hai
      if (p === '/api/admin/relay/product-delete' && req.method === 'POST') {
        const body = await readBody(req);
        const id = cleanText(body.id, 40);
        const removed = deleteProduct(id);
        if (!removed) return sendJSON(res, 404, { error: 'Product not found.' });
        audit('admin_relay_product_deleted', { id });
        return sendJSON(res, 200, { ok: true, product: relayProductSummary(removed) });
      }

      // Order status badlo: { orderId, status } — wahi allowlist + stock logic
      // jo admin panel use karta hai (changeOrderStatus reuse).
      if (p === '/api/admin/relay/order-status' && req.method === 'POST') {
        const body = await readBody(req);
        if (!ORDER_STATUSES.includes(body.status)) return sendJSON(res, 400, { error: 'Wrong status.' });
        const orderId = cleanText(body.orderId, 40).toUpperCase();
        const order = db.orders.find((x) => x.id.toUpperCase() === orderId);
        if (!order) return sendJSON(res, 404, { error: 'Order not found.' });
        const result = changeOrderStatus(order, body.status);
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_relay_order_status', { orderId: order.id, status: order.status });
        return sendJSON(res, 200, {
          ok: true, previousStatus: result.previousStatus, order: relayOrderSummary(order)
        });
      }

      // UPI bill ke Approve/Reject button ka decision (order bot se relay hokar).
      // Double-approve block hai, pehle decide ho chuka ho to already:true milega.
      if (p === '/api/admin/relay/payment-decide' && req.method === 'POST') {
        const body = await readBody(req);
        if (!['approved', 'rejected'].includes(body.decision)) {
          return sendJSON(res, 400, { error: 'Wrong decision.' });
        }
        const orderId = cleanText(body.orderId, 40).toUpperCase();
        const order = db.orders.find((x) => x.id.toUpperCase() === orderId);
        if (!order) return sendJSON(res, 404, { ok: false, not_found: true, error: 'Order not found.' });
        const result = decideUpiPayment(order, body.decision, 'telegram_button');
        if (result.error) return sendJSON(res, 400, { ok: false, error: result.error });
        return sendJSON(res, 200, {
          ok: true, already: !!result.already, status: result.status,
          orderId: order.id, amount: order.total,
          customer: order.customerEmail || order.name
        });
      }

      // Gmail UTR auto-verify ke liye pending payments ki list (relay secret
      // ke peeche): watcher sirf in UTR ko Gmail mein dhundhega.
      if (p === '/api/admin/relay/pending-payments' && req.method === 'GET') {
        const pending = db.orders
          .filter((o) => o.paymentStatus === 'verification_pending' && o.utr)
          .slice(0, 50)
          .map((o) => ({ orderId: o.id, utr: o.utr, amount: o.total, utrSubmittedAt: o.utrSubmittedAt || null }));
        return sendJSON(res, 200, { ok: true, pending });
      }

      // Gmail payment email se UTR+amount match ho to auto-approve.
      // Sirf relay secret wala caller (Muse watcher) chala sakta hai;
      // amount order total se exact match hona chahiye, UTR ek hi baar
      // use hoga (paid order dobara approve nahi hota).
      if (p === '/api/admin/relay/payment-auto-verify' && req.method === 'POST') {
        const body = await readBody(req);
        const utr = normalizeUtr(body.utr);
        const amount = Number(body.amount);
        if (!utr || !Number.isFinite(amount) || amount <= 0) {
          return sendJSON(res, 400, { ok: false, error: 'Wrong UTR or amount.' });
        }
        const order = db.orders.find((o) => o.utr === utr &&
          o.paymentStatus === 'verification_pending');
        if (!order) return sendJSON(res, 404, { ok: false, not_found: true, error: 'No pending order with this UTR.' });
        if (Math.round(amount) !== order.total) {
          audit('payment_auto_verify_amount_mismatch', { orderId: order.id });
          return sendJSON(res, 400, { ok: false, error: 'Amount does not match the order total.' });
        }
        const result = decideUpiPayment(order, 'approved', 'gmail_utr_auto');
        if (result.error) return sendJSON(res, 400, { ok: false, error: result.error });
        audit('payment_auto_verified', { orderId: order.id, amount: order.total });
        notifyAdmin(orderBillMessage(order,
          '💰 PAID Order — OTT MARKET\nGmail UTR match se payment auto-verify ho gaya, ab delivery karo.',
          'UPI Payment — PAID (Gmail auto-verify) ✅', order.paidAt),
          { orderId: order.id, contact: order.contact, telegramId: orderTelegramId(order) || '' }).catch(() => {});
        return sendJSON(res, 200, { ok: true, status: 'approved', orderId: order.id, amount: order.total });
      }

      // Promo codes (admin bot): list / banao-badlo / hatao
      if (p === '/api/admin/relay/promos' && req.method === 'GET') {
        return sendJSON(res, 200, { ok: true, promos: (db.promos || []).map(promoSummary) });
      }
      if (p === '/api/admin/relay/promo-create' && req.method === 'POST') {
        const body = await readBody(req);
        const result = savePromo(body);
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_relay_promo_saved', { code: result.promo.code });
        return sendJSON(res, result.created ? 201 : 200, { ok: true, created: result.created, promo: promoSummary(result.promo) });
      }
      if (p === '/api/admin/relay/promo-delete' && req.method === 'POST') {
        const body = await readBody(req);
        const removed = deletePromo(body.code);
        if (!removed) return sendJSON(res, 404, { error: 'Promo code not found.' });
        audit('admin_relay_promo_deleted', { code: removed.code });
        return sendJSON(res, 200, { ok: true, promo: promoSummary(removed) });
      }

      // Encrypted backup ki haalat / turant backup (admin bot + jaanch ke liye)
      if (p === '/api/admin/relay/backup-status' && req.method === 'GET') {
        return sendJSON(res, 200, { ok: true, backup: backupStatus() });
      }
      if (p === '/api/admin/relay/backup-now' && req.method === 'POST') {
        const sent = await sendStoreBackup();
        audit('admin_relay_backup_now', { sent });
        return sendJSON(res, sent ? 200 : 502, { ok: sent, backup: backupStatus() });
      }

      return sendJSON(res, 404, { error: 'Not found' });
    }

    if (p === '/api/admin/login' && req.method === 'POST') {
      // Limit sirf galat password par gino — sahi login baar-baar karne par
      // admin khud lock ho jata tha
      if (!rateLimitCheck(`login:${ip}`, 5, 15 * 60 * 1000)) {
        audit('admin_login_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many wrong password tries. Please try again after 15 minutes.' });
      }
      const body = await readBody(req);
      if (!verifyAdminPassword(body.password)) {
        rateLimitHit(`login:${ip}`);
        audit('admin_login_failed', { ip });
        await new Promise((r) => setTimeout(r, 500)); // brute-force slow karo
        return sendJSON(res, 401, { error: 'Wrong password.' });
      }
      if (OTP_REQUIRED) {
        // Password sahi hai, lekin session abhi nahi — pehle Telegram OTP verify hoga
        const { challengeId, otp } = createOtpChallenge(ip);
        if (OTP_DIRECT) {
          const sent = await sendAdminOtp(otp, ip);
          if (!sent) {
            // Fail-closed: OTP nahi gaya to login band, session bilkul nahi milega
            deleteOtpChallenge(sha256(challengeId).toString('hex'));
            audit('admin_otp_send_failed', { ip });
            return sendJSON(res, 503, { error: 'Could not send the OTP on Telegram, so login is closed. Please try again after some time.' });
          }
          audit('admin_otp_sent', { ip });
        } else {
          // Relay mode: OTP memory queue mein hai, poller secret se lekar Telegram par bhejega
          audit('admin_otp_relay_queued', { ip });
        }
        return sendJSON(res, 200, { ok: true, otpRequired: true, challengeId, expiresInSeconds: OTP_TTL_MS / 1000 });
      }
      const { token, csrf } = createSession(req, ip);
      audit('admin_login_ok', { ip });
      return sendJSON(res, 200, { ok: true, otpRequired: false, csrfToken: csrf }, { 'Set-Cookie': sessionCookie(req, token, SESSION_MS / 1000) });
    }

    if (p === '/api/admin/login/otp' && req.method === 'POST') {
      if (!rateLimitCheck(`otp:${ip}`, 10, 15 * 60 * 1000)) {
        audit('admin_otp_rate_limited', { ip });
        return sendJSON(res, 429, { error: 'Too many OTP tries. Please log in again after 15 minutes.' });
      }
      const body = await readBody(req);
      const challengeId = typeof body.challengeId === 'string' ? body.challengeId : '';
      const otp = typeof body.otp === 'string' ? body.otp.trim() : '';
      const key = /^[a-f0-9]{64}$/.test(challengeId) ? sha256(challengeId).toString('hex') : '';
      const challenge = key ? otpChallenges.get(key) : null;
      if (!challenge || challenge.expires < Date.now()) {
        if (key) deleteOtpChallenge(key);
        audit('admin_otp_expired_or_missing', { ip });
        return sendJSON(res, 401, { error: 'The OTP has expired or is wrong. Please enter your password and log in again.', challengeExpired: true });
      }
      const valid = /^\d{6}$/.test(otp) &&
        crypto.timingSafeEqual(Buffer.from(otpHash(challengeId, otp), 'hex'), Buffer.from(challenge.otpHash, 'hex'));
      if (!valid) {
        rateLimitHit(`otp:${ip}`);
        challenge.attempts += 1;
        audit('admin_otp_failed', { ip, attempts: challenge.attempts });
        await new Promise((r) => setTimeout(r, 500)); // brute-force slow karo
        if (challenge.attempts >= OTP_MAX_ATTEMPTS) {
          deleteOtpChallenge(key);
          return sendJSON(res, 401, { error: 'Too many wrong OTP tries. This OTP is now closed. Please enter your password and log in again.', challengeExpired: true });
        }
        return sendJSON(res, 401, { error: `Wrong OTP. Tries left: ${OTP_MAX_ATTEMPTS - challenge.attempts}.` });
      }
      challenge.otpVerified = true;
      if (!challenge.approved) {
        // OTP sahi hai lekin Roy ne Telegram par "Haan, main hu" nahi
        // dabaya — session abhi nahi. Page status poll karega; button
        // dabte hi login pura, "Main nahi hu" dabte hi challenge khatam.
        audit('admin_otp_waiting_confirm', { ip });
        return sendJSON(res, 200, { ok: true, waitingConfirm: true });
      }
      deleteOtpChallenge(key); // OTP ek hi baar chalega
      const { token, csrf } = createSession(req, ip);
      audit('admin_login_ok', { ip, via: 'otp+confirm' });
      return sendJSON(res, 200, { ok: true, csrfToken: csrf }, { 'Set-Cookie': sessionCookie(req, token, SESSION_MS / 1000) });
    }

    // OTP sahi dalne ke baad page yahan poll karta hai: Roy ka "Haan, main
    // hu" aate hi session banta hai. Challenge gayab (reject/expire) ho
    // to login band. Bina sahi OTP ke yahan se session kabhi nahi banta.
    if (p === '/api/admin/login/otp/status' && req.method === 'POST') {
      if (!rateLimit(`otp-status:${ip}`, 120, 5 * 60 * 1000)) {
        return sendJSON(res, 429, { error: 'Too many tries. Please log in again.' });
      }
      const body = await readBody(req);
      const challengeId = typeof body.challengeId === 'string' ? body.challengeId : '';
      const key = /^[a-f0-9]{64}$/.test(challengeId) ? sha256(challengeId).toString('hex') : '';
      const challenge = key ? otpChallenges.get(key) : null;
      if (!challenge || challenge.expires < Date.now()) {
        if (key) deleteOtpChallenge(key);
        return sendJSON(res, 401, { error: 'This login was stopped or has expired. Please enter your password and log in again.', challengeExpired: true });
      }
      if (!challenge.otpVerified) {
        return sendJSON(res, 401, { error: 'Please enter the OTP first.' });
      }
      if (!challenge.approved) {
        return sendJSON(res, 200, { ok: true, waitingConfirm: true });
      }
      deleteOtpChallenge(key);
      const { token, csrf } = createSession(req, ip);
      audit('admin_login_ok', { ip, via: 'otp+confirm' });
      return sendJSON(res, 200, { ok: true, csrfToken: csrf }, { 'Set-Cookie': sessionCookie(req, token, SESSION_MS / 1000) });
    }

    if (p.startsWith('/api/admin/')) {
      const session = getSession(req);
      if (!session) return sendJSON(res, 401, { error: 'Please log in first.' });
      // Har badlav wali request par CSRF token zaroori
      if (req.method !== 'GET') {
        const csrf = req.headers['x-csrf-token'] || '';
        if (!safeEqual(csrf, session.csrf)) {
          audit('admin_csrf_rejected', { ip, path: p });
          return sendJSON(res, 403, { error: 'Wrong security token. Please refresh the page and log in again.' });
        }
      }

      if (p === '/api/admin/session' && req.method === 'GET') {
        return sendJSON(res, 200, { ok: true, csrfToken: session.csrf });
      }
      if (p === '/api/admin/logout' && req.method === 'POST') {
        sessions.delete(session.key);
        return sendJSON(res, 200, { ok: true }, { 'Set-Cookie': sessionCookie(req, '', 0) });
      }
      // Logged in devices: list + ek device logout + sab devices logout
      if (p === '/api/admin/devices' && req.method === 'GET') {
        const now = Date.now();
        for (const [key, s] of sessions) if (s.expires < now) sessions.delete(key);
        const devices = [...sessions.entries()].map(([key, s]) => ({
          id: s.id, device: s.device || 'Device', ip: s.ip || 'unknown',
          loginTimeIst: istTime(s.createdAt || now), current: key === session.key
        })).sort((a, b) => (b.current - a.current));
        return sendJSON(res, 200, { ok: true, devices });
      }
      if (p === '/api/admin/devices/logout' && req.method === 'POST') {
        const body = await readBody(req);
        const id = typeof body.id === 'string' ? body.id : '';
        let self = false, found = false;
        for (const [key, s] of sessions) {
          if (s.id === id) { found = true; self = key === session.key; sessions.delete(key); }
        }
        if (!found) return sendJSON(res, 404, { error: 'This device is already logged out. Please refresh the list.' });
        audit('admin_device_logout', { ip, self });
        return sendJSON(res, 200, { ok: true, loggedOutSelf: self },
          self ? { 'Set-Cookie': sessionCookie(req, '', 0) } : {});
      }
      if (p === '/api/admin/devices/logout-all' && req.method === 'POST') {
        const count = sessions.size;
        sessions.clear();
        audit('admin_devices_logout_all', { ip, count });
        return sendJSON(res, 200, { ok: true, loggedOutSelf: true, count },
          { 'Set-Cookie': sessionCookie(req, '', 0) });
      }
      if (p === '/api/admin/orders' && req.method === 'GET') {
        return sendJSON(res, 200, { orders: db.orders });
      }
      // Customer login + UPI scanner + Google/email plug-in settings.
      // Keys encrypted save hoti hain, wapas sirf masked dikhti hain.
      // Khali key field = purani key waise hi rahegi; clear flag = key hatao.
      if (p === '/api/admin/settings' && req.method === 'GET') {
        return sendJSON(res, 200, { settings: adminSettingsView() });
      }
      if (p === '/api/admin/settings' && req.method === 'POST') {
        const body = await readBody(req);
        const current = { ...defaultSettings(), ...(db.settings || {}) };
        const upiId = cleanText(body.upiId, 80);
        if (upiId && !/^[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9]{1,}$/.test(upiId)) {
          return sendJSON(res, 400, { error: 'Please enter a correct UPI ID (like yourname@bank).' });
        }
        const emailFrom = cleanText(body.emailFrom, 120).toLowerCase();
        if (emailFrom && !normalizeEmail(emailFrom)) {
          return sendJSON(res, 400, { error: 'Please enter a correct sender email address.' });
        }
        const provider = cleanText(body.emailProvider, 20).toLowerCase();
        if (provider && !['resend', 'brevo', 'sendgrid', 'smtp'].includes(provider)) {
          return sendJSON(res, 400, { error: 'Please choose a correct email provider.' });
        }
        const next = {
          ...current,
          upiId,
          upiPayeeName: cleanText(body.upiPayeeName, 60),
          loginRequired: body.loginRequired === true,
          googleClientId: cleanText(body.googleClientId, 200),
          emailProvider: provider,
          emailFrom,
          emailFromName: cleanText(body.emailFromName, 60) || 'OTT MARKET',
          smtpHost: cleanText(body.smtpHost, 120),
          smtpPort: Math.min(65535, Math.max(1, parseInt(body.smtpPort, 10) || 587)),
          smtpUser: cleanText(body.smtpUser, 120),
          smtpSecure: body.smtpSecure === true
        };
        const secretField = (value, clearFlag, encKey) => {
          if (clearFlag === true) next[encKey] = '';
          else if (typeof value === 'string' && value.trim()) next[encKey] = encryptSecret(value.trim());
        };
        secretField(body.googleClientSecret, body.clearGoogleClientSecret, 'googleClientSecretEnc');
        secretField(body.emailApiKey, body.clearEmailApiKey, 'emailApiKeyEnc');
        secretField(body.smtpPass, body.clearSmtpPass, 'smtpPassEnc');
        db.settings = next;
        saveDB();
        audit('admin_settings_saved', {
          loginRequired: next.loginRequired,
          googleReady: googleReady(), emailOtpReady: emailOtpReady(), upiReady: upiReady()
        });
        return sendJSON(res, 200, { ok: true, settings: adminSettingsView() });
      }
      // Customers aur unke orders ka record
      if (p === '/api/admin/customers' && req.method === 'GET') {
        const customers = (db.customers || []).map((c) => {
          const orders = db.orders.filter((o) => o.customerId === c.id);
          return {
            ...customerSummary(c),
            ordersCount: orders.length,
            paidTotal: orders.filter(isPaidOrder).reduce((sum, o) => sum + (o.total || 0), 0),
            lastOrderAt: orders.length ? orders[0].createdAt : null
          };
        }).sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
        return sendJSON(res, 200, { customers });
      }
      // Fake/temp mail aur blocked attempts ka record
      if (p === '/api/admin/security-log' && req.method === 'GET') {
        return sendJSON(res, 200, { log: (db.securityLog || []).slice(0, 100) });
      }
      // Admin panel se UPI payment approve/reject (Telegram button jaisa hi)
      const payDecideMatch = p.match(/^\/api\/admin\/orders\/([A-Za-z0-9-]+)\/payment-decide$/);
      if (payDecideMatch && req.method === 'POST') {
        const body = await readBody(req);
        if (!['approved', 'rejected'].includes(body.decision)) {
          return sendJSON(res, 400, { error: 'Wrong decision.' });
        }
        const order = db.orders.find((x) => x.id === payDecideMatch[1]);
        if (!order) return sendJSON(res, 404, { error: 'Order not found.' });
        const result = decideUpiPayment(order, body.decision, 'admin_panel');
        if (result.error) return sendJSON(res, 400, { error: result.error });
        return sendJSON(res, 200, { ok: true, already: !!result.already, status: result.status, order });
      }
      if (p === '/api/admin/products' && req.method === 'POST') {
        const body = await readBody(req);
        const result = saveProduct(body);
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_product_saved', { id: result.product.id });
        return sendJSON(res, 200, { product: result.product });
      }
      const delMatch = p.match(/^\/api\/admin\/products\/([A-Za-z0-9-]+)$/);
      if (delMatch && req.method === 'DELETE') {
        if (!deleteProduct(delMatch[1])) {
          return sendJSON(res, 404, { error: 'Product not found. Please refresh the page.' });
        }
        audit('admin_product_deleted', { id: delMatch[1] });
        return sendJSON(res, 200, { ok: true });
      }
      const statusMatch = p.match(/^\/api\/admin\/orders\/([A-Za-z0-9-]+)\/status$/);
      if (statusMatch && req.method === 'POST') {
        const body = await readBody(req);
        if (!ORDER_STATUSES.includes(body.status)) return sendJSON(res, 400, { error: 'Wrong status.' });
        const order = db.orders.find((x) => x.id === statusMatch[1]);
        if (!order) return sendJSON(res, 404, { error: 'Order not found.' });
        const result = changeOrderStatus(order, body.status);
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_order_status', { orderId: order.id, status: order.status });
        return sendJSON(res, 200, { order });
      }
      if (p === '/api/admin/promos' && req.method === 'GET') {
        return sendJSON(res, 200, { promos: (db.promos || []).map(promoSummary) });
      }
      if (p === '/api/admin/promos' && req.method === 'POST') {
        const body = await readBody(req);
        const result = savePromo(body);
        if (result.error) return sendJSON(res, 400, { error: result.error });
        audit('admin_promo_saved', { code: result.promo.code });
        return sendJSON(res, 200, { ok: true, created: result.created, promo: promoSummary(result.promo) });
      }
      const promoDelMatch = p.match(/^\/api\/admin\/promos\/([A-Za-z0-9_-]+)$/);
      if (promoDelMatch && req.method === 'DELETE') {
        if (!deletePromo(promoDelMatch[1])) {
          return sendJSON(res, 404, { error: 'Promo code not found. Please refresh the page.' });
        }
        audit('admin_promo_deleted', { code: normalizePromoCode(promoDelMatch[1]) });
        return sendJSON(res, 200, { ok: true });
      }
      return sendJSON(res, 404, { error: 'Not found' });
    }

    if (p.startsWith('/api/')) return sendJSON(res, 404, { error: 'Not found' });
    if (req.method !== 'GET' && req.method !== 'HEAD') return sendJSON(res, 405, { error: 'Method not allowed' });

    // ---------- Static files (sirf public folder, uske bahar kuch nahi) ----------
    let file = p === '/' ? '/index.html' : p;
    try { file = decodeURIComponent(file); } catch { return sendJSON(res, 400, { error: 'Bad request' }); }
    const filePath = path.normalize(path.join(PUBLIC, file));
    if (!(filePath === PUBLIC || filePath.startsWith(PUBLIC + path.sep)) ||
        !mime[path.extname(filePath)] ||
        !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404, { 'Content-Type': 'text/html; charset=utf-8', ...SECURITY_HEADERS });
      return res.end('<h1>404 - Page not found</h1><a href="/">Go to Home</a>');
    }
    res.writeHead(200, {
      'Content-Type': mime[path.extname(filePath)],
      'Cache-Control': filePath.endsWith('.html') ? 'no-cache' : 'public, max-age=3600',
      ...SECURITY_HEADERS
    });
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(filePath).pipe(res);
  } catch (err) {
    if (!res.headersSent) sendJSON(res, err.status || 500, { error: err.status ? err.message : 'Server error. Please try again.' });
    else res.end();
    if (!err.status) audit('server_error', { error: String(err && err.message) });
  }
});

server.headersTimeout = 10000;
server.requestTimeout = 30000;
// Render redeploy/restart par band hone ka signal bhejta hai —
// chal rahi request poori karke saaf band ho jao
for (const signal of ['SIGTERM', 'SIGINT']) {
  process.on(signal, () => {
    // Redeploy par band hone se pehle pending backup bhej do, taaki
    // aakhri badlav bhi pinned backup mein chala jaye (max ~4 second).
    const flush = (STORE_BACKUP_ENABLED && backupState.armed && backupState.dirty)
      ? Promise.race([
          sendStoreBackup().catch(() => false),
          new Promise((r) => setTimeout(() => r(false), 4000))
        ])
      : Promise.resolve(false);
    flush.finally(() => {
      server.close(() => process.exit(0));
      setTimeout(() => process.exit(0), 5000).unref();
    });
  });
}
server.listen(PORT, () => {
  // Seed db ho to pinned backup se auto-restore, meaningful db ho to
  // taaza backup schedule. Har 6 ghante bina badlav ke bhi backup jaye.
  restoreStoreBackupIfSeed().catch(() => {});
  const periodic = setInterval(() => {
    if (backupState.armed) scheduleStoreBackup(0);
  }, 6 * 60 * 60 * 1000);
  if (periodic.unref) periodic.unref();
  console.log(`Store backup: ${STORE_BACKUP_ENABLED ? 'ON (encrypted, relay se private storage channel mein pin, DM fallback, boot par auto-restore)' : 'OFF (ADMIN_OTP_RELAY_SECRET/relay URL set karo)'}`);
  console.log(`OTT MARKET store chal raha hai: http://localhost:${PORT}`);
  console.log(`Telegram payment: ${PAYMENT_ENABLED ? 'ON (@' + TELEGRAM_BOT_USERNAME + ')' : 'OFF (env vars set karne par on hoga)'}`);
  console.log(`Admin login OTP: ${OTP_DIRECT ? 'ON (direct mode, server Telegram par OTP bhejega)' : OTP_RELAY ? 'ON (relay mode, poller pending OTP lekar bhejega)' : 'OFF (sirf password chalega)'}`);
  console.log(`Order notifications: ${NOTIFY_DIRECT ? 'ON (direct mode, server Roy ko Telegram par bill bhejega)' : NOTIFY_RELAY ? 'ON (relay mode, poller pending bill lekar Roy ke DM mein bhejega)' : 'OFF (direct bot ya ADMIN_OTP_RELAY_SECRET set karo)'}`);
  setupWebhook().catch(() => {});
});
