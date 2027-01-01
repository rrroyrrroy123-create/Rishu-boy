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
let productsLoaded = false; // true once products have loaded at least once
let storeConfig = { telegramPaymentEnabled: false, telegramBotUsername: '', orderBotUsername: 'Ottmarketorderbot', upiEnabled: false, loginRequired: false };
let currentCustomer = null;
// Order relay bot: server config (ORDER_BOT_USERNAME) se aata hai,
// config load na ho to yahi default chalega.
const DEFAULT_ORDER_BOT_USERNAME = 'Ottmarketorderbot';
function orderBotUsername() {
  const name = String(storeConfig.orderBotUsername || '').trim().replace(/^@/, '');
  return /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(name) ? name : DEFAULT_ORDER_BOT_USERNAME;
}
let contactMode = 'mobile'; // 'mobile' ya 'telegram'
// Applied promo: { code, discount, subtotal } — discount hamesha server se
// aata hai, cart badle to server se dobara check hota hai.
let appliedPromo = null;
let promoCheckInFlight = false;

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
    productsLoaded = true;
  } catch {
    grid.innerHTML = '<p class="empty">Could not load products. Please refresh the page.</p>';
    return;
  }
  const paymentSelect = document.getElementById('custPayment');
  if (storeConfig.telegramPaymentEnabled) {
    paymentSelect.innerHTML = '<option>Telegram Payment</option><option>UPI</option><option>Confirm on Telegram</option>';
  }
  loadAccountState();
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
function bannerSlide({ cls, tag, title, sub, logos, category, search, image }) {
  const logoHtml = logos.map((p) => iconHtml(p)).join('');
  const imgHtml = image && /^data:image\//.test(image)
    ? `<img class="offer-poster" src="${image}" alt="${esc(title)}">` : '';
  return `<div class="offer-slide ${esc(cls)}" data-banner-category="${esc(category || 'All')}" data-banner-search="${esc(search || '')}" role="button" tabindex="0" aria-label="${esc(title)} — see products">
    <div class="offer-text">
      <span class="offer-tag">${esc(tag)}</span>
      <h2>${esc(title)}</h2>
      <p>${esc(sub)}</p>
      <span class="offer-cta">See Now →</span>
    </div>
    ${imgHtml || `<div class="offer-logos">${logoHtml}</div>`}
  </div>`;
}
// keepSlide=true keeps the current offer slide (used by auto-refresh,
// so the banner does not jump back to the first slide).
function renderBanner(keepSlide) {
  const track = document.getElementById('offerTrack');
  const dots = document.getElementById('offerDots');
  if (!track) return;
  const inStock = products.filter((p) => Number.isFinite(p.stock) && p.stock > 0);
  const byCategory = (cat) => inStock.filter((p) => p.category === cat);
  const byId = (id) => inStock.find((p) => p.id === id);
  const slides = [];

  // Combo offer slide: Netflix 4K + Prime Video, 6 months, ₹1199 (Roy approved).
  slides.push(bannerSlide({
    cls: 'slide-ott', tag: '🎬 COMBO OFFER',
    title: 'Netflix 4K + Prime Video — 6 Months ₹1199',
    sub: 'Combo plan offer. Order on the website, delivery on Telegram.',
    logos: [], category: 'OTT',
    image: window.COMBO_POSTER || ''
  }));

  const ott = byCategory('OTT');
  // New Year gift slide: sirf 1 January 2027 00:00 IST se 2 January
  // 00:00 IST tak dikhegi (posts raat 12 baje jayenge, usse pehle nahi).
  if (Date.now() >= Date.parse('2026-12-31T18:30:00.000Z') &&
      Date.now() < Date.parse('2027-01-01T18:30:00.000Z')) {
    slides.push(bannerSlide({
      cls: 'slide-all', tag: '🎁 NEW YEAR GIFT',
      title: 'New Year Gift: ₹20 OFF on Every Order',
      sub: 'Use code HAPPYNEWYEAR at checkout. Valid till 1 January.',
      logos: ott.slice(0, 3), category: 'All'
    }));
  }

  if (ott.length) {
    const off = bestDiscount(ott);
    slides.push(bannerSlide({
      cls: 'slide-ott', tag: '🔥 OTT SALE',
      title: off ? `Netflix, Prime, Hotstar — up to ${off}% OFF` : 'Netflix, Prime, Hotstar at Low Prices',
      sub: 'Premium OTT plans at low prices. Delivery on Telegram.',
      logos: ott.slice(0, 3), category: 'OTT'
    }));
  }
  const music = byCategory('Music');
  if (music.length) {
    const off = bestDiscount(music);
    slides.push(bannerSlide({
      cls: 'slide-music', tag: '🎵 MUSIC OFFER',
      title: off ? `Spotify + YouTube Premium — up to ${off}% OFF` : 'Spotify + YouTube Premium Offer',
      sub: 'Enjoy music and videos with no ads.',
      logos: music.slice(0, 2), category: 'Music'
    }));
  }
  const canva = byId('canva');
  if (canva) {
    slides.push(bannerSlide({
      cls: 'slide-software', tag: '🎨 LIMITED TIME DEAL',
      title: `Canva Pro ${canva.plan} — only ${money(canva.price)}`,
      sub: canva.mrp > canva.price
        ? `MRP ${money(canva.mrp)} plan — one of the best offers today.`
        : 'With premium templates and background remover.',
      logos: [canva], category: 'Software', search: 'Canva'
    }));
  }
  const software = byCategory('Software');
  if (software.length) {
    const off = bestDiscount(software);
    slides.push(bannerSlide({
      cls: 'slide-all', tag: '⭐ BEST OFFERS TODAY',
      title: off ? `Up to ${off}% OFF on Software Plans` : 'Best Offers Today',
      sub: 'ChatGPT Plus, Office 365 and more premium software at low prices.',
      logos: software.slice(0, 3), category: 'Software'
    }));
  }
  if (!slides.length) {
    slides.push(bannerSlide({
      cls: 'slide-all', tag: '⭐ BEST OFFERS TODAY',
      title: 'Premium Plans at Low Prices',
      sub: 'Place your order, confirm on Telegram, and get your plan fast.',
      logos: [], category: 'All'
    }));
  }
  track.innerHTML = slides.join('');
  applyColors(track);
  bannerCount = slides.length;
  bannerIndex = keepSlide ? Math.min(bannerIndex, slides.length - 1) : 0;
  dots.innerHTML = slides.map((_, i) =>
    `<button type="button" data-dot="${i}" class="${i === bannerIndex ? 'active' : ''}" aria-label="Offer ${i + 1}"></button>`).join('');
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
    <div class="mini-card" data-hero-search="${esc(p.name)}" role="button" tabindex="0" aria-label="See ${esc(p.name)}">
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
  if (!list.length) { grid.innerHTML = '<p class="empty">No products found.</p>'; return; }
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
      <p class="stock-line ${out ? 'stock-out' : (stock <= 3 ? 'stock-low' : 'stock-in')}">${out ? '❌ Out of stock — will be back soon' : (stock <= 3 ? `⚠️ Only ${stock} left, hurry` : '✅ In stock')}</p>
      <button type="button" class="add-btn" data-add="${esc(p.id)}" ${out ? 'disabled' : ''}>${out ? 'Out of Stock' : '🛒 Add to Cart'}</button>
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
  if (stock <= 0) { alert('This product is out of stock.'); return; }
  if ((cart[id] || 0) >= Math.min(5, stock)) {
    alert(stock <= 5 ? `Only ${stock} left in stock.` : 'You can order up to 5 of one product.');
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
    alert(stock <= 5 ? `Only ${stock} left in stock.` : 'You can order up to 5 of one product.');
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
    box.innerHTML = '<p class="empty">Your cart is empty. Add a product 🙂</p>';
    document.getElementById('cartTotal').textContent = '₹0';
    document.getElementById('cartBreakdown').classList.add('hidden');
    if (appliedPromo) clearPromo('Cart is empty, so the promo code was removed.');
    return;
  }
  let total = 0;
  box.innerHTML = entries.map(([id, qty]) => {
    const p = products.find((x) => x.id === id);
    total += p.price * qty;
    return `<div class="cart-item">
      <div><b>${esc(p.name)}</b><br><small>${esc(p.plan)} · ${money(p.price)}</small></div>
      <div class="qty">
        <button type="button" data-qty="${esc(id)}" data-delta="-1" aria-label="Decrease quantity">−</button><b>${qty}</b>
        <button type="button" data-qty="${esc(id)}" data-delta="1" aria-label="Increase quantity">+</button>
      </div>
    </div>`;
  }).join('');
  const breakdown = document.getElementById('cartBreakdown');
  if (appliedPromo && appliedPromo.subtotal === total) {
    document.getElementById('cartSubtotal').textContent = money(total);
    document.getElementById('cartDiscountLabel').textContent = `Promo ${appliedPromo.code}`;
    document.getElementById('cartDiscount').textContent = '−' + money(appliedPromo.discount);
    breakdown.classList.remove('hidden');
    document.getElementById('cartTotal').textContent = money(total - appliedPromo.discount);
  } else {
    breakdown.classList.add('hidden');
    document.getElementById('cartTotal').textContent = money(total);
    // Cart badal gaya hai: promo discount server se dobara check karo
    if (appliedPromo) refreshPromo();
  }
}
document.getElementById('cartItems').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-qty]');
  if (btn) changeQty(btn.dataset.qty, Number(btn.dataset.delta));
});

// ---------- Promo code ----------
function promoMessage(text, ok) {
  const el = document.getElementById('promoMsg');
  el.textContent = text || '';
  el.className = 'promo-msg' + (text ? (ok ? ' ok' : ' err') : ' hidden');
}
function clearPromo(message) {
  appliedPromo = null;
  document.getElementById('promoCode').value = '';
  document.getElementById('promoCode').disabled = false;
  document.getElementById('promoApplyBtn').classList.remove('hidden');
  document.getElementById('promoRemoveBtn').classList.add('hidden');
  if (message) promoMessage(message, false);
}
async function checkPromoOnServer(code) {
  const items = Object.entries(cart).map(([id, qty]) => ({ id, qty }));
  const res = await fetch('/api/promo/validate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code, items })
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || 'This promo code is not valid.');
  return data; // { code, discount, subtotal, total }
}
async function applyPromo() {
  const input = document.getElementById('promoCode');
  const code = input.value.trim().toUpperCase();
  if (!code) { promoMessage('Please enter a promo code.', false); input.focus(); return; }
  if (!Object.keys(cart).length) { promoMessage('Please add a product to your cart first.', false); return; }
  const btn = document.getElementById('promoApplyBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = 'Checking...';
  try {
    const data = await checkPromoOnServer(code);
    appliedPromo = { code: data.code, discount: data.discount, subtotal: data.subtotal };
    input.value = data.code;
    input.disabled = true;
    btn.classList.add('hidden');
    document.getElementById('promoRemoveBtn').classList.remove('hidden');
    promoMessage(`✅ Promo applied! You saved ${money(data.discount)}.`, true);
    renderCart();
  } catch (err) {
    appliedPromo = null;
    promoMessage('❌ ' + err.message, false);
    renderCart();
  } finally {
    btn.disabled = false;
    btn.textContent = 'Apply';
  }
}
// Cart badalne par applied promo ka discount server se fresh lo.
// Code ab kaam na kare (expiry/limit/min order) to promo hata kar bata do.
async function refreshPromo() {
  if (!appliedPromo || promoCheckInFlight) return;
  promoCheckInFlight = true;
  const code = appliedPromo.code;
  try {
    const data = await checkPromoOnServer(code);
    if (appliedPromo && appliedPromo.code === code) {
      appliedPromo = { code: data.code, discount: data.discount, subtotal: data.subtotal };
      promoMessage(`✅ Promo applied! You saved ${money(data.discount)}.`, true);
      renderCart();
    }
  } catch (err) {
    if (appliedPromo && appliedPromo.code === code) {
      clearPromo('❌ ' + err.message);
      renderCart();
    }
  } finally {
    promoCheckInFlight = false;
  }
}
document.getElementById('promoApplyBtn').addEventListener('click', applyPromo);
document.getElementById('promoCode').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); applyPromo(); }
});
document.getElementById('promoRemoveBtn').addEventListener('click', () => {
  clearPromo('');
  promoMessage('Promo code removed.', true);
  renderCart();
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
    contactHint.textContent = 'Just enter your 10-digit number. We will add +91.';
  } else {
    contactPrefix.textContent = '@';
    contactInput.type = 'text';
    contactInput.inputMode = 'text';
    contactInput.autocomplete = 'off';
    contactInput.placeholder = 'Telegram username *';
    contactInput.maxLength = 33;
    contactHint.textContent = 'Enter your Telegram username. We will add @.';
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
    // Wahi username Telegram ID field mein bhi bhar do, dobara na likhna pade
    const tg = document.getElementById('custTelegramId');
    if (tg) tg.value = contactInput.value ? '@' + contactInput.value : '';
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

// Telegram ID (required): @ ke saath ya bina, save @username format mein.
// Galat ho to null — backend par bhi yahi check dobara hota hai.
const telegramIdInput = document.getElementById('custTelegramId');
const telegramIdError = document.getElementById('telegramIdError');
telegramIdInput.addEventListener('input', () => {
  telegramIdError.classList.add('hidden');
  telegramIdError.textContent = '';
});
function validatedTelegramId() {
  const username = telegramIdInput.value.trim().replace(/^@/, '');
  return /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(username) ? '@' + username : null;
}

// Account state: sign in ho to naam pehle se bhar do aur button badal do.
// Login required ON ho aur sign in na ho to checkout par saaf note dikhao.
async function loadAccountState() {
  const note = document.getElementById('loginNote');
  try {
    const res = await fetch('/api/auth/me');
    if (res.ok) {
      const data = await res.json();
      currentCustomer = data.customer;
      document.getElementById('accountBtn').textContent = '👤 My Account';
      const nameInput = document.getElementById('custName');
      if (!nameInput.value && currentCustomer.name) nameInput.value = currentCustomer.name;
      if (!telegramIdInput.value && currentCustomer.telegramId) telegramIdInput.value = currentCustomer.telegramId;
      note.innerHTML = `✅ Signed in as <b>${esc(currentCustomer.email)}</b>. This order and payment record will be saved in your account.`;
      note.classList.remove('hidden');
      return;
    }
  } catch { /* guest mode */ }
  currentCustomer = null;
  if (storeConfig.loginRequired) {
    note.innerHTML = '🔐 Please <a href="account.html">sign in</a> first. Connect with Google for direct sign-in, or verify the OTP sent to your Gmail. Then you can place your order.';
    note.classList.remove('hidden');
  } else {
    note.innerHTML = '👤 <a href="account.html">Sign in with your Gmail</a> to save your orders and payment record in your account. Guest order is also available.';
    note.classList.remove('hidden');
  }
}
// UPI QR: page par naam/UPI ID plain text mein kabhi nahi, sirf QR + amount.
// Right-click/drag-save roko (basic protection; screenshot puri tarah
// roka nahi ja sakta, scan par UPI app mein payee naam dikhega hi).
function upiQrHtml(orderId, payment, payToken) {
  // QR sirf data:image aur UPI link sirf upi:// ho tabhi page par jaye,
  // taaki galat/javascript: URL innerHTML se kabhi na chale
  const qr = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(payment.qr || '') ? payment.qr : '';
  const upiLink = /^upi:\/\//i.test(payment.upiLink || '') ? payment.upiLink : '';
  return `<div class="qr-box">
    <h3>Pay ${money(payment.amount)} with UPI</h3>
    ${qr ? `<img class="qr-img" src="${esc(qr)}" alt="UPI payment QR code" draggable="false">` : ''}
    <p><b>Scan with any UPI app</b> (Google Pay, PhonePe, Paytm).</p>
    <p class="pay-note">Amount is already filled in the QR. After payment, enter your UTR / transaction ID below. Verification may take some time.</p>
    ${upiLink ? `<a class="btn primary full" href="${esc(upiLink)}">Pay with UPI App</a>` : ''}
    <form data-utr-form="${esc(orderId)}" data-pay-token="${esc(payToken || '')}">
      <input placeholder="Enter UTR / transaction ID *" maxlength="30" required aria-label="UTR or transaction ID">
      <button class="btn primary full" type="submit">Submit Payment Details</button>
    </form>
    <p class="msg utr-msg"></p>
  </div>`;
}
function protectQr(root) {
  root.querySelectorAll('.qr-img').forEach((img) => {
    img.addEventListener('contextmenu', (e) => e.preventDefault());
    img.addEventListener('dragstart', (e) => e.preventDefault());
  });
}
document.getElementById('orderResult').addEventListener('submit', async (e) => {
  const form = e.target.closest('form[data-utr-form]');
  if (!form) return;
  e.preventDefault();
  const msg = form.parentElement.querySelector('.utr-msg');
  const btn = form.querySelector('button');
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const res = await fetch(`/api/orders/${encodeURIComponent(form.dataset.utrForm)}/utr`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        utr: form.querySelector('input').value.trim(),
        payToken: form.dataset.payToken || ''
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not submit. Please try again.');
    msg.textContent = '✅ ' + data.message;
  } catch (err) {
    msg.textContent = '❌ ' + err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById('checkoutForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const items = Object.entries(cart).map(([id, qty]) => ({ id, qty }));
  const result = document.getElementById('orderResult');
  if (!items.length) { alert('Please add a product to your cart first.'); return; }
  const name = document.getElementById('custName').value.trim();
  if (name.length < 2) {
    result.innerHTML = '<p class="empty">❌ Please enter your correct name.</p>';
    document.getElementById('custName').focus();
    return;
  }
  const contact = validatedContact();
  if (!contact) {
    contactError.textContent = contactMode === 'telegram'
      ? 'Please enter a correct Telegram username (starts with a letter, 5-32 characters).'
      : 'Please enter a correct 10-digit mobile number — a real number starting with 6-9, like 98765 43210.';
    contactError.classList.remove('hidden');
    contactInput.focus();
    return;
  }
  const telegramId = validatedTelegramId();
  if (!telegramId) {
    telegramIdError.textContent = 'Please enter your correct Telegram ID (example: @username). It should start with a letter and be 5-32 characters.';
    telegramIdError.classList.remove('hidden');
    telegramIdInput.focus();
    return;
  }
  const submitBtn = document.getElementById('orderSubmitBtn');
  if (submitBtn.disabled) return; // double-click par do order na ban jayein
  submitBtn.disabled = true;
  submitBtn.textContent = 'Placing your order...';
  result.innerHTML = '<p class="loading">Placing your order...</p>';
  try {
    const res = await fetch('/api/orders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        contact,
        telegramId,
        payment: document.getElementById('custPayment').value,
        note: document.getElementById('custNote').value,
        website: document.getElementById('custWebsite').value,
        promoCode: appliedPromo ? appliedPromo.code : '',
        items
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (data.loginRequired) {
        result.innerHTML = `<p class="empty">🔐 ${esc(data.error)}<br><a class="btn primary full pay-link" href="account.html">Sign In with Gmail</a></p>`;
        return;
      }
      throw new Error(data.error || 'Order failed. Please try again.');
    }
    const o = data.order;
    const lines = o.items.map((i) => `• ${i.name} (${i.plan}) x${i.qty} — ${money(i.price * i.qty)}`).join('\n');
    const promoLine = o.promoCode && o.promoDiscount > 0
      ? `\nSubtotal: ${money(o.subtotal)}\nPromo ${o.promoCode}: -${money(o.promoDiscount)}` : '';
    const text = `Hello OTT MARKET! My order:\nOrder ID: ${o.id}\n${lines}${promoLine}\nTotal: ${money(o.total)}\nName: ${o.name}\nContact: ${o.contact}\nPayment: ${o.payment || ''}`;
    const payButton = storeConfig.telegramPaymentEnabled
      ? `<a class="btn primary full pay-link" href="https://t.me/${encodeURIComponent(storeConfig.telegramBotUsername)}?start=pay_${encodeURIComponent(o.id)}" target="_blank" rel="noopener">✈️ Pay on Telegram</a>
         <p class="pay-note">Tap the button and the Telegram bot will send you an invoice. Pay there with UPI or card. The money goes directly to the seller.</p>`
      : `<a class="btn ghost full pay-link" href="https://t.me/rishudark" target="_blank" rel="noopener">Open Telegram Channel</a>`;
    // Order bot se judne ka button: customer bot par /start order_<ID> bhejega,
    // phir saari baat-cheet bot ke through hogi — kisi ka personal
    // username dusre ko nahi dikhega.
    const confirmButton = `<a class="btn primary full order-bot-btn" href="https://t.me/${encodeURIComponent(orderBotUsername())}?start=order_${encodeURIComponent(o.id)}" target="_blank" rel="noopener">✈️ Start Order Bot — Delivery Will Be Here</a>
      <p class="pay-note"><b>Important:</b> Tap this button and press Start in Telegram. Your order confirmation, delivery and chat will happen in the order bot.</p>`;
    result.innerHTML = `<div class="success">
      <p>✅ <b>Order received!</b></p>
      <p>Order ID: <b>${esc(o.id)}</b> · Total: <b>${money(o.total)}</b></p>
      ${o.promoCode && o.promoDiscount > 0 ? `<p>🎟️ Promo <b>${esc(o.promoCode)}</b> applied — you saved <b>${money(o.promoDiscount)}</b> (Subtotal ${money(o.subtotal)}).</p>` : ''}
      <p>Contact: <b>${esc(o.contact)}</b></p>
      ${data.upi ? upiQrHtml(o.id, data.upi, data.payToken) : payButton}
      ${confirmButton}
      <button type="button" class="btn ghost full" id="copyOrder">📋 Copy Order</button>
    </div>`;
    protectQr(result);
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
        event.target.textContent = '✅ Copied';
      } catch {
        event.target.textContent = 'Could not copy — please note your Order ID';
      }
    });
    cart = {};
    clearPromo('');
    saveCart();
    e.target.reset();
    setContactMode('mobile');
    // Refresh stock right away, or the cards will keep showing old stock.
    try {
      const fresh = await (await fetch('/api/products')).json();
      if (Array.isArray(fresh.products)) applyFreshProducts(fresh.products);
    } catch { /* order is done, a failed refresh is not a problem */ }
  } catch (err) {
    result.innerHTML = `<p class="empty">❌ ${esc(err.message)}</p>`;
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = 'Place Order';
  }
});

// ---------- Auto-refresh product data ----------
// Every 15 seconds, check /api/products again. If price or stock changed
// (for example from the admin bot or admin panel), update the page in
// place — no manual refresh, no full page reload.
// Only the banner, hero cards, filters, product grid and cart items are
// re-rendered. The search box, checkout form inputs, cart drawer and
// scroll position are never touched, and the selected category and
// search text stay as they are (renderProducts reads them again).
// Cart prices always come from the latest product data, and pruneCart()
// removes out-of-stock or deleted items and caps quantity to stock.
const PRODUCT_POLL_MS = 15000;
let productPollTimer = null;
let productRefreshInFlight = false;

// A short fingerprint of everything the page shows for a product.
// If the fingerprint is the same, nothing on the page needs to change.
function productsFingerprint(list) {
  return JSON.stringify(list.map((p) => [
    p.id, p.name, p.plan, p.category, p.desc, p.price, p.mrp,
    p.stock, p.badge, p.logo, p.color, p.letter
  ]));
}

// Use new product data if it is different from what is on the page.
// Returns true if the page was updated.
function applyFreshProducts(freshProducts) {
  if (productsLoaded && productsFingerprint(freshProducts) === productsFingerprint(products)) {
    return false; // nothing changed, leave the page exactly as it is
  }
  products = freshProducts;
  productsLoaded = true;
  pruneCart();
  renderBanner(true); // keep the current offer slide
  renderHero();
  renderFilters(); // keeps the selected category, unless it no longer exists
  renderProducts(); // keeps the search text and category filter
  renderCart(); // new prices; out-of-stock items already pruned above
  return true;
}

async function refreshProducts() {
  if (productRefreshInFlight || document.visibilityState !== 'visible') return;
  productRefreshInFlight = true;
  try {
    const res = await fetch('/api/products');
    if (!res.ok) return; // keep showing current data, try again next poll
    const data = await res.json();
    if (Array.isArray(data.products)) applyFreshProducts(data.products);
  } catch { /* network problem: keep current data, retry on next poll */ }
  finally { productRefreshInFlight = false; }
}

function startProductPolling() {
  stopProductPolling();
  if (document.visibilityState !== 'visible') return; // paused while tab is hidden
  productPollTimer = setInterval(refreshProducts, PRODUCT_POLL_MS);
}
function stopProductPolling() {
  if (productPollTimer) { clearInterval(productPollTimer); productPollTimer = null; }
}
// Pause polling while the tab is hidden. When the user comes back,
// fetch right away so prices/stock are fresh, then restart the timer.
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    refreshProducts();
    startProductPolling();
  } else {
    stopProductPolling();
  }
});

loadStore();
startProductPolling();
