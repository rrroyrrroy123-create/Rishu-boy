let products = [];
let cart = {};
try { cart = JSON.parse(localStorage.getItem('ottCart') || '{}'); } catch { cart = {}; }
// Purani/kharab cart data se page crash na ho: sirf sahi quantity wale item rakho
if (!cart || typeof cart !== 'object' || Array.isArray(cart)) cart = {};
for (const [id, qty] of Object.entries(cart)) {
  const cleanQty = Math.floor(Number(qty));
  if (!Number.isFinite(cleanQty) || cleanQty <= 0) delete cart[id];
  else cart[id] = Math.min(5, cleanQty);
}
let activeCategory = 'All';
let storeConfig = { telegramPaymentEnabled: false, telegramBotUsername: '', orderBotUsername: 'Ottmarketorderbot' };
// Order relay bot: server config (ORDER_BOT_USERNAME) se aata hai,
// config load na ho to yahi default chalega.
const DEFAULT_ORDER_BOT_USERNAME = 'Ottmarketorderbot';
function orderBotUsername() {
  const name = String(storeConfig.orderBotUsername || '').trim().replace(/^@/, '');
  return /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(name) ? name : DEFAULT_ORDER_BOT_USERNAME;
}
let contactMode = 'mobile'; // 'mobile' ya 'telegram'

const grid = document.getElementById('grid');
const filtersEl = document.getElementById('filters');
const searchEl = document.getElementById('search');

function money(n) { return '₹' + Number(n || 0).toLocaleString('en-IN'); }
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function saveCart() {
  try { localStorage.setItem('ottCart', JSON.stringify(cart)); } catch { /* private mode */ }
  renderCart();
}
function iconHtml(p) {
  const logo = String(p.logo || '');
  const embedded = /^logos\/([a-z0-9-]+\.png)$/.test(logo) && window.OTT_LOGOS ? window.OTT_LOGOS[logo.slice(6)] : '';
  const src = embedded || (/^data:image\/(png|jpeg|webp);base64,/.test(logo) ? logo : '');
  if (src) {
    return `<div class="icon has-logo"><img src="${esc(src)}" alt="${esc(p.name)} logo" loading="lazy"></div>`;
  }
  return `<div class="icon" data-color="${esc(p.color)}">${esc(p.letter)}</div>`;
}
function applyColors(root) {
  root.querySelectorAll('[data-color]').forEach((el) => { el.style.background = el.dataset.color; });
}
// Cart ko asli products/stock ke hisaab se saaf karo: delete ho chuka ya
// out-of-stock product cart mein atka na rahe, quantity stock se zyada na ho
function pruneCart() {
  let changed = false;
  for (const [id, qty] of Object.entries(cart)) {
    const product = products.find((x) => x.id === id);
    const stock = product && Number.isFinite(product.stock) ? product.stock : 0;
    if (!product || stock <= 0) { delete cart[id]; changed = true; continue; }
    const capped = Math.min(5, stock, qty);
    if (capped !== qty) { cart[id] = capped; changed = true; }
  }
  if (changed) {
    try { localStorage.setItem('ottCart', JSON.stringify(cart)); } catch { /* ignore */ }
  }
}

async function loadStore() {
  try {
    const [configRes, productsRes] = await Promise.all([fetch('/api/config'), fetch('/api/products')]);
    if (configRes.ok) storeConfig = await configRes.json();
    if (!productsRes.ok) throw new Error('products load fail');
    const data = await productsRes.json();
    products = Array.isArray(data.products) ? data.products : [];
  } catch {
    grid.innerHTML = '<p class="empty">Products load nahi hue. Page refresh karo.</p>';
    return;
  }
  const paymentSelect = document.getElementById('custPayment');
  if (storeConfig.telegramPaymentEnabled) {
    paymentSelect.innerHTML = '<option>Telegram Payment</option><option>UPI</option><option>Telegram par confirm karunga</option>';
  }
  pruneCart();
  renderBanner();
  renderHero();
  renderFilters();
  renderProducts();
  renderCart();
}

// ---------- Offer banner slider (Flipkart style) ----------
// Discount % hamesha product data (price/mrp) se banta hai, isliye
// admin price badle to banner ka daava bhi apne aap sahi rehta hai.
let bannerIndex = 0;
let bannerTimer = null;
let bannerCount = 0;
function bestDiscount(list) {
  let best = 0;
  for (const p of list) {
    if (p.mrp > p.price && p.price > 0) {
      best = Math.max(best, Math.round((1 - p.price / p.mrp) * 100));
    }
  }
  return best;
}
function bannerSlide({ cls, tag, title, sub, logos, category, search }) {
  const logoHtml = logos.map((p) => iconHtml(p)).join('');
  return `<div class="offer-slide ${cls}" data-banner-category="${esc(category || 'All')}" data-banner-search="${esc(search || '')}" role="button" tabindex="0" aria-label="${esc(title)} — products dekho">
    <div class="offer-text">
      <span class="offer-tag">${esc(tag)}</span>
      <h2>${esc(title)}</h2>
      <p>${esc(sub)}</p>
      <span class="offer-cta">Abhi Dekho →</span>
    </div>
    <div class="offer-logos">${logoHtml}</div>
  </div>`;
}
function renderBanner() {
  const track = document.getElementById('offerTrack');
  const dots = document.getElementById('offerDots');
  if (!track) return;
  const inStock = products.filter((p) => Number.isFinite(p.stock) && p.stock > 0);
  const byCategory = (cat) => inStock.filter((p) => p.category === cat);
  const byId = (id) => inStock.find((p) => p.id === id);
  const slides = [];

  const ott = byCategory('OTT');
  if (ott.length) {
    const off = bestDiscount(ott);
    slides.push(bannerSlide({
      cls: 'slide-ott', tag: '🔥 OTT SALE',
      title: off ? `Netflix, Prime, Hotstar — ${off}% tak OFF` : 'Netflix, Prime, Hotstar Saste Mein',
      sub: 'Premium OTT plans sabse kam price mein, delivery Telegram par.',
      logos: ott.slice(0, 3), category: 'OTT'
    }));
  }
  const music = byCategory('Music');
  if (music.length) {
    const off = bestDiscount(music);
    slides.push(bannerSlide({
      cls: 'slide-music', tag: '🎵 MUSIC DHAMAKA',
      title: off ? `Spotify + YouTube Premium — ${off}% tak OFF` : 'Spotify + YouTube Premium Offer',
      sub: 'Ad-free music aur video, bina ads ke full maza.',
      logos: music.slice(0, 2), category: 'Music'
    }));
  }
  const canva = byId('canva');
  if (canva) {
    slides.push(bannerSlide({
      cls: 'slide-software', tag: '🎨 LIMITED TIME DEAL',
      title: `Canva Pro ${canva.plan} — sirf ${money(canva.price)}`,
      sub: canva.mrp > canva.price
        ? `MRP ${money(canva.mrp)} wala plan, aaj ke best offers mein.`
        : 'Premium templates aur background remover ke saath.',
      logos: [canva], category: 'Software', search: 'Canva'
    }));
  }
  const software = byCategory('Software');
  if (software.length) {
    const off = bestDiscount(software);
    slides.push(bannerSlide({
      cls: 'slide-all', tag: '⭐ AAJ KE BEST OFFERS',
      title: off ? `Software Plans par ${off}% tak OFF` : 'Aaj Ke Best Offers',
      sub: 'ChatGPT Plus, Office 365 aur bhi premium software saste mein.',
      logos: software.slice(0, 3), category: 'Software'
    }));
  }
  if (!slides.length) {
    slides.push(bannerSlide({
      cls: 'slide-all', tag: '⭐ AAJ KE BEST OFFERS',
      title: 'Premium Plans, Sabse Kam Price',
      sub: 'Order karo, Telegram par confirm karo, plan turant pao.',
      logos: [], category: 'All'
    }));
  }
  track.innerHTML = slides.join('');
  applyColors(track);
  bannerCount = slides.length;
  bannerIndex = 0;
  dots.innerHTML = slides.map((_, i) =>
    `<button type="button" data-dot="${i}" class="${i === 0 ? 'active' : ''}" aria-label="Offer ${i + 1}"></button>`).join('');
  updateBanner();
  startBannerAuto();
}
function updateBanner() {
  const track = document.getElementById('offerTrack');
  if (!track || !bannerCount) return;
  bannerIndex = ((bannerIndex % bannerCount) + bannerCount) % bannerCount;
  track.style.transform = `translateX(-${bannerIndex * 100}%)`;
  document.querySelectorAll('#offerDots button').forEach((dot, i) => {
    dot.classList.toggle('active', i === bannerIndex);
  });
}
function startBannerAuto() {
  stopBannerAuto();
  if (bannerCount <= 1) return;
  bannerTimer = setInterval(() => { bannerIndex += 1; updateBanner(); }, 4000);
}
function stopBannerAuto() {
  if (bannerTimer) { clearInterval(bannerTimer); bannerTimer = null; }
}
function goToBannerProducts(category, search) {
  activeCategory = category || 'All';
  searchEl.value = search || '';
  renderFilters();
  renderProducts();
  document.getElementById('products').scrollIntoView({ behavior: 'smooth' });
}
const offerTrack = document.getElementById('offerTrack');
if (offerTrack) {
  let lastSwipeAt = 0;
  offerTrack.addEventListener('click', (e) => {
    if (Date.now() - lastSwipeAt < 350) return; // swipe ke baad wala click ignore karo
    const slide = e.target.closest('[data-banner-category]');
    if (slide) goToBannerProducts(slide.dataset.bannerCategory, slide.dataset.bannerSearch);
  });
  offerTrack.addEventListener('keydown', (e) => {
    const slide = e.target.closest('[data-banner-category]');
    if (slide && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      goToBannerProducts(slide.dataset.bannerCategory, slide.dataset.bannerSearch);
    }
  });
  // Swipe support (mobile)
  let touchStartX = null;
  offerTrack.addEventListener('touchstart', (e) => {
    touchStartX = e.changedTouches[0].clientX;
    stopBannerAuto();
  }, { passive: true });
  offerTrack.addEventListener('touchend', (e) => {
    if (touchStartX === null) return;
    const dx = e.changedTouches[0].clientX - touchStartX;
    if (Math.abs(dx) > 40) {
      lastSwipeAt = Date.now();
      bannerIndex += dx < 0 ? 1 : -1;
      updateBanner();
    }
    touchStartX = null;
    startBannerAuto();
  }, { passive: true });
  document.getElementById('offerPrev').addEventListener('click', () => {
    bannerIndex -= 1; updateBanner(); startBannerAuto();
  });
  document.getElementById('offerNext').addEventListener('click', () => {
    bannerIndex += 1; updateBanner(); startBannerAuto();
  });
  document.getElementById('offerDots').addEventListener('click', (e) => {
    const dot = e.target.closest('button[data-dot]');
    if (!dot) return;
    bannerIndex = Number(dot.dataset.dot);
    updateBanner();
    startBannerAuto();
  });
  const bannerEl = document.querySelector('.offer-banner');
  bannerEl.addEventListener('mouseenter', stopBannerAuto);
  bannerEl.addEventListener('mouseleave', startBannerAuto);
}

function renderHero() {
  const box = document.getElementById('heroCards');
  const featured = products.filter((p) => Number.isFinite(p.stock) && p.stock > 0).slice(0, 4);
  box.innerHTML = (featured.length ? featured : products.slice(0, 4)).map((p) => `
    <div class="mini-card" data-hero-search="${esc(p.name)}" role="button" tabindex="0" aria-label="${esc(p.name)} dekho">
      ${iconHtml(p)}
      <b>${esc(p.name)}</b><span>${money(p.price)}</span>
    </div>`).join('');
  applyColors(box);
}
document.getElementById('heroCards').addEventListener('click', (e) => {
  const card = e.target.closest('[data-hero-search]');
  if (card) goToBannerProducts('All', card.dataset.heroSearch);
});
document.getElementById('heroCards').addEventListener('keydown', (e) => {
  const card = e.target.closest('[data-hero-search]');
  if (card && (e.key === 'Enter' || e.key === ' ')) {
    e.preventDefault();
    goToBannerProducts('All', card.dataset.heroSearch);
  }
});

function renderFilters() {
  const cats = ['All', ...new Set(products.map((p) => p.category))];
  if (!cats.includes(activeCategory)) activeCategory = 'All';
  filtersEl.innerHTML = cats.map((c) =>
    `<button type="button" class="${c === activeCategory ? 'active' : ''}" data-cat="${esc(c)}">${esc(c)}</button>`).join('');
}
filtersEl.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-cat]');
  if (!btn) return;
  activeCategory = btn.dataset.cat;
  renderFilters();
  renderProducts();
});

function renderProducts() {
  const q = searchEl.value.trim().toLowerCase();
  const list = products.filter((p) => {
    if (activeCategory !== 'All' && p.category !== activeCategory) return false;
    if (!q) return true;
    const haystack = `${p.name || ''} ${p.plan || ''} ${p.category || ''} ${p.desc || ''}`.toLowerCase();
    return q.split(/\s+/).every((word) => haystack.includes(word));
  });
  if (!list.length) { grid.innerHTML = '<p class="empty">Koi product nahi mila.</p>'; return; }
  grid.innerHTML = list.map((p) => {
    const off = p.mrp > p.price ? Math.round((1 - p.price / p.mrp) * 100) : 0;
    const stock = Number.isFinite(p.stock) ? p.stock : 0;
    const out = stock <= 0;
    return `<article class="card${out ? ' out-of-stock' : ''}">
      ${out ? '<span class="badge out-badge">OUT OF STOCK</span>' : (p.badge ? `<span class="badge">${esc(p.badge)}</span>` : '')}
      ${iconHtml(p)}
      <h3>${esc(p.name)}</h3>
      <p class="plan">📦 ${esc(p.plan)} · ${esc(p.category)}</p>
      <p class="desc">${esc(p.desc || '')}</p>
      <div class="price-row"><span class="price">${money(p.price)}</span>
      ${p.mrp ? `<span class="mrp">${money(p.mrp)}</span>` : ''}
      ${off ? `<span class="off">${off}% OFF</span>` : ''}</div>
      <p class="stock-line ${out ? 'stock-out' : (stock <= 3 ? 'stock-low' : 'stock-in')}">${out ? '❌ Out of stock — jald wapas aayega' : (stock <= 3 ? `⚠️ Sirf ${stock} bache hain, jaldi karo` : '✅ Stock mein hai')}</p>
      <button type="button" class="add-btn" data-add="${esc(p.id)}" ${out ? 'disabled' : ''}>${out ? 'Out of Stock' : '🛒 Cart Mein Dalo'}</button>
    </article>`;
  }).join('');
  applyColors(grid);
}
searchEl.addEventListener('input', renderProducts);
grid.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-add]');
  if (btn && !btn.disabled) addToCart(btn.dataset.add);
});

function addToCart(id) {
  const product = products.find((x) => x.id === id);
  const stock = product && Number.isFinite(product.stock) ? product.stock : 0;
  if (stock <= 0) { alert('Ye product out of stock hai.'); return; }
  if ((cart[id] || 0) >= Math.min(5, stock)) {
    alert(stock <= 5 ? `Sirf ${stock} hi bache hain.` : 'Ek product zyada se zyada 5 hi order ho sakta hai.');
    openDrawer();
    return;
  }
  cart[id] = Math.min(5, stock, (cart[id] || 0) + 1);
  saveCart();
  openDrawer();
}
function changeQty(id, delta) {
  const product = products.find((x) => x.id === id);
  const stock = product && Number.isFinite(product.stock) ? product.stock : 0;
  const next = (cart[id] || 0) + delta;
  if (delta > 0 && next > Math.min(5, stock)) {
    alert(stock <= 5 ? `Sirf ${stock} hi bache hain.` : 'Ek product zyada se zyada 5 hi order ho sakta hai.');
    return;
  }
  if (next <= 0) delete cart[id];
  else cart[id] = next;
  saveCart();
}

function renderCart() {
  const entries = Object.entries(cart).filter(([id]) => products.some((x) => x.id === id));
  document.getElementById('cartCount').textContent = entries.reduce((s, [, q]) => s + q, 0);
  const box = document.getElementById('cartItems');
  if (!entries.length) {
    box.innerHTML = '<p class="empty">Cart khali hai. Koi product add karo 🙂</p>';
    document.getElementById('cartTotal').textContent = '₹0';
    return;
  }
  let total = 0;
  box.innerHTML = entries.map(([id, qty]) => {
    const p = products.find((x) => x.id === id);
    total += p.price * qty;
    return `<div class="cart-item">
      <div><b>${esc(p.name)}</b><br><small>${esc(p.plan)} · ${money(p.price)}</small></div>
      <div class="qty">
        <button type="button" data-qty="${esc(id)}" data-delta="-1" aria-label="Quantity kam karo">−</button><b>${qty}</b>
        <button type="button" data-qty="${esc(id)}" data-delta="1" aria-label="Quantity badhao">+</button>
      </div>
    </div>`;
  }).join('');
  document.getElementById('cartTotal').textContent = money(total);
}
document.getElementById('cartItems').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-qty]');
  if (btn) changeQty(btn.dataset.qty, Number(btn.dataset.delta));
});

const drawer = document.getElementById('drawer');
const overlay = document.getElementById('overlay');
function openDrawer() { drawer.classList.add('show'); overlay.classList.add('show'); }
function closeDrawer() { drawer.classList.remove('show'); overlay.classList.remove('show'); }
document.getElementById('cartBtn').addEventListener('click', openDrawer);
document.getElementById('closeDrawer').addEventListener('click', closeDrawer);
overlay.addEventListener('click', closeDrawer);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeDrawer();
});

// ---------- Contact: mobile (+91) ya Telegram username ----------
const contactInput = document.getElementById('custContact');
const contactPrefix = document.getElementById('contactPrefix');
const contactHint = document.getElementById('contactHint');
const contactError = document.getElementById('contactError');
function setContactMode(mode) {
  contactMode = mode;
  document.getElementById('contactMobileBtn').classList.toggle('active', mode === 'mobile');
  document.getElementById('contactTelegramBtn').classList.toggle('active', mode === 'telegram');
  contactError.classList.add('hidden');
  contactError.textContent = '';
  if (mode === 'mobile') {
    contactPrefix.textContent = '+91';
    contactInput.type = 'tel';
    contactInput.inputMode = 'numeric';
    contactInput.autocomplete = 'tel-national';
    contactInput.placeholder = '10-digit mobile number *';
    contactInput.maxLength = 15;
    contactHint.textContent = 'Sirf apna 10-digit number dalo, +91 apne aap lag jayega.';
  } else {
    contactPrefix.textContent = '@';
    contactInput.type = 'text';
    contactInput.inputMode = 'text';
    contactInput.autocomplete = 'off';
    contactInput.placeholder = 'Telegram username *';
    contactInput.maxLength = 33;
    contactHint.textContent = 'Apna Telegram username dalo, @ apne aap lag jayega.';
  }
  contactInput.value = '';
}
document.getElementById('contactMobileBtn').addEventListener('click', () => setContactMode('mobile'));
document.getElementById('contactTelegramBtn').addEventListener('click', () => setContactMode('telegram'));
contactInput.addEventListener('input', () => {
  contactError.classList.add('hidden');
  if (contactMode === 'mobile') {
    // Paste kiya hua +91 / 0 prefix yahin hata do, taaki duplicate na ho
    let value = contactInput.value.replace(/[^\d+]/g, '');
    if (value.startsWith('+91')) value = value.slice(3);
    else if (/^91\d{10}$/.test(value)) value = value.slice(2);
    else if (/^0\d{10}$/.test(value)) value = value.slice(1);
    contactInput.value = value.replace(/\D/g, '').slice(0, 10);
  } else {
    contactInput.value = contactInput.value.replace(/^@+/, '').replace(/[^A-Za-z0-9_]/g, '').slice(0, 32);
  }
});
function isFakeMobile(digits) {
  if (/^(\d)\1{9}$/.test(digits)) return true;
  if (/^(\d{2})\1{4}$/.test(digits)) return true;
  if (/^(\d{3})\1{2}\d$/.test(digits) && digits[9] === digits[0]) return true;
  if (/^(\d{5})\1$/.test(digits)) return true; // 1234512345 jaisa pattern
  const freq = {};
  for (const d of digits) freq[d] = (freq[d] || 0) + 1;
  if (Math.max(...Object.values(freq)) >= 9) return true; // 6000000000, 9999999998 jaisa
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
// Sahi contact ko save wale format (+91XXXXXXXXXX / @username) mein do,
// galat ho to null — backend par bhi yahi check dobara hota hai
function validatedContact() {
  const raw = contactInput.value.trim();
  if (contactMode === 'telegram') {
    const username = raw.replace(/^@/, '');
    return /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(username) ? '@' + username : null;
  }
  let digits = raw.replace(/[\s\-()]/g, '');
  if (digits.startsWith('+91')) digits = digits.slice(3);
  else if (/^91\d{10}$/.test(digits)) digits = digits.slice(2);
  else if (/^0\d{10}$/.test(digits)) digits = digits.slice(1);
  if (!/^[6-9]\d{9}$/.test(digits) || isFakeMobile(digits)) return null;
  return '+91' + digits;
}

document.getElementById('checkoutForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const items = Object.entries(cart).map(([id, qty]) => ({ id, qty }));
  const result = document.getElementById('orderResult');
  if (!items.length) { alert('Pehle cart mein product dalo.'); return; }
  const name = document.getElementById('custName').value.trim();
  if (name.length < 2) {
    result.innerHTML = '<p class="empty">❌ Apna sahi naam dalo.</p>';
    document.getElementById('custName').focus();
    return;
  }
  const contact = validatedContact();
  if (!contact) {
    contactError.textContent = contactMode === 'telegram'
      ? 'Sahi Telegram username dalo (letter se shuru, 5-32 character).'
      : 'Sahi 10-digit mobile number dalo — 6-9 se shuru hone wala asli number, jaise 98765 43210.';
    contactError.classList.remove('hidden');
    contactInput.focus();
    return;
  }
  const submitBtn = document.getElementById('orderSubmitBtn');
  if (submitBtn.disabled) return; // double-click par do order na ban jayein
  submitBtn.disabled = true;
  submitBtn.textContent = 'Order bhej rahe hain...';
  result.innerHTML = '<p class="loading">Order bhej rahe hain...</p>';
  try {
    const res = await fetch('/api/orders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        contact,
        payment: document.getElementById('custPayment').value,
        note: document.getElementById('custNote').value,
        website: document.getElementById('custWebsite').value,
        items
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Order fail ho gaya. Dobara try karo.');
    const o = data.order;
    const lines = o.items.map((i) => `• ${i.name} (${i.plan}) x${i.qty} — ${money(i.price * i.qty)}`).join('\n');
    const text = `Namaste OTT MARKET! Mera order:\nOrder ID: ${o.id}\n${lines}\nTotal: ${money(o.total)}\nNaam: ${o.name}\nContact: ${o.contact}\nPayment: ${o.payment || ''}`;
    const payButton = storeConfig.telegramPaymentEnabled
      ? `<a class="btn primary full pay-link" href="https://t.me/${encodeURIComponent(storeConfig.telegramBotUsername)}?start=pay_${encodeURIComponent(o.id)}" target="_blank" rel="noopener">✈️ Telegram Par Payment Karo</a>
         <p class="pay-note">Button dabate hi Telegram bot invoice bhejega. Wahi se UPI/card se payment ho jayega, paisa seedha seller ke account mein jayega.</p>`
      : `<a class="btn ghost full pay-link" href="https://t.me/rishudark" target="_blank" rel="noopener">Telegram Channel Kholo</a>`;
    // Order bot se judne ka button: customer bot par /start order_<ID> bhejega,
    // phir saari baat-cheet bot ke through hogi — kisi ka personal
    // username dusre ko nahi dikhega.
    const confirmButton = `<a class="btn ${storeConfig.telegramPaymentEnabled ? 'ghost' : 'primary'} full pay-link" href="https://t.me/${encodeURIComponent(orderBotUsername())}?start=order_${encodeURIComponent(o.id)}" target="_blank" rel="noopener">✈️ Telegram par Order Confirm Karo</a>
      <p class="pay-note">Is button se hamare order bot se jud jao — order confirm, delivery aur baat-cheet yahin hogi. Apna personal username share karne ki zaroorat nahi hai.</p>`;
    result.innerHTML = `<div class="success">
      <p>✅ <b>Order mil gaya!</b></p>
      <p>Order ID: <b>${esc(o.id)}</b> · Total: <b>${money(o.total)}</b></p>
      <p>Contact: <b>${esc(o.contact)}</b></p>
      ${payButton}
      ${confirmButton}
      <button type="button" class="btn ghost full" id="copyOrder">📋 Order Copy Karo</button>
    </div>`;
    document.getElementById('copyOrder').addEventListener('click', async (event) => {
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
        } else {
          const area = document.createElement('textarea');
          area.value = text;
          document.body.appendChild(area);
          area.select();
          document.execCommand('copy');
          area.remove();
        }
        event.target.textContent = '✅ Copy Ho Gaya';
      } catch {
        event.target.textContent = 'Copy nahi hua — Order ID note kar lo';
      }
    });
    cart = {};
    saveCart();
    e.target.reset();
    setContactMode('mobile');
    // Stock turant refresh karo, warna card par purana stock dikhta rahega
    try {
      const fresh = await (await fetch('/api/products')).json();
      if (Array.isArray(fresh.products)) {
        products = fresh.products;
        renderBanner();
        renderHero();
        renderFilters();
        renderProducts();
        renderCart();
      }
    } catch { /* order ho gaya hai, refresh fail ho to koi baat nahi */ }
  } catch (err) {
    result.innerHTML = `<p class="empty">❌ ${esc(err.message)}</p>`;
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = 'Order Place Karo';
  }
});

loadStore();
