let products = [];
let cart = {};
try { cart = JSON.parse(localStorage.getItem('ottCart') || '{}'); } catch { cart = {}; }
let activeCategory = 'All';
let storeConfig = { telegramPaymentEnabled: false, telegramBotUsername: '' };

const grid = document.getElementById('grid');
const filtersEl = document.getElementById('filters');
const searchEl = document.getElementById('search');

function money(n) { return '₹' + Number(n).toLocaleString('en-IN'); }
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function saveCart() { localStorage.setItem('ottCart', JSON.stringify(cart)); renderCart(); }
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

async function loadStore() {
  try {
    const [configRes, productsRes] = await Promise.all([fetch('/api/config'), fetch('/api/products')]);
    if (configRes.ok) storeConfig = await configRes.json();
    const data = await productsRes.json();
    products = data.products || [];
  } catch {
    grid.innerHTML = '<p class="empty">Products load nahi hue. Page refresh karo.</p>';
    return;
  }
  const paymentSelect = document.getElementById('custPayment');
  if (storeConfig.telegramPaymentEnabled) {
    paymentSelect.innerHTML = '<option>Telegram Payment</option><option>UPI</option>';
  }
  renderHero();
  renderFilters();
  renderProducts();
  renderCart();
}

function renderHero() {
  const box = document.getElementById('heroCards');
  box.innerHTML = products.slice(0, 4).map((p) => `
    <div class="mini-card">
      ${iconHtml(p)}
      <b>${esc(p.name)}</b><span>${money(p.price)}</span>
    </div>`).join('');
  applyColors(box);
}

function renderFilters() {
  const cats = ['All', ...new Set(products.map((p) => p.category))];
  filtersEl.innerHTML = cats.map((c) =>
    `<button class="${c === activeCategory ? 'active' : ''}" data-cat="${esc(c)}">${esc(c)}</button>`).join('');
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
  const list = products.filter((p) =>
    (activeCategory === 'All' || p.category === activeCategory) &&
    p.name.toLowerCase().includes(q));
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
      <button class="add-btn" data-add="${esc(p.id)}" ${out ? 'disabled' : ''}>${out ? 'Out of Stock' : '🛒 Cart Mein Dalo'}</button>
    </article>`;
  }).join('');
  applyColors(grid);
}
searchEl.addEventListener('input', renderProducts);
grid.addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-add]');
  if (btn) addToCart(btn.dataset.add);
});

function addToCart(id) {
  const product = products.find((x) => x.id === id);
  const stock = product && Number.isFinite(product.stock) ? product.stock : 0;
  if (stock <= 0) { alert('Ye product out of stock hai.'); return; }
  if ((cart[id] || 0) >= stock) { alert(`Sirf ${stock} hi bache hain.`); return; }
  cart[id] = Math.min(5, stock, (cart[id] || 0) + 1);
  saveCart();
  openDrawer();
}
function changeQty(id, delta) {
  cart[id] = (cart[id] || 0) + delta;
  if (cart[id] <= 0) delete cart[id];
  saveCart();
}

function renderCart() {
  const entries = Object.entries(cart);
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
    if (!p) return '';
    total += p.price * qty;
    return `<div class="cart-item">
      <div><b>${esc(p.name)}</b><br><small>${esc(p.plan)} · ${money(p.price)}</small></div>
      <div class="qty">
        <button data-qty="${esc(id)}" data-delta="-1">−</button><b>${qty}</b>
        <button data-qty="${esc(id)}" data-delta="1">+</button>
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

document.getElementById('checkoutForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const items = Object.entries(cart).map(([id, qty]) => ({ id, qty }));
  if (!items.length) { alert('Pehle cart mein product dalo.'); return; }
  const result = document.getElementById('orderResult');
  result.innerHTML = '<p class="loading">Order bhej rahe hain...</p>';
  try {
    const res = await fetch('/api/orders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: document.getElementById('custName').value,
        contact: document.getElementById('custContact').value,
        payment: document.getElementById('custPayment').value,
        note: document.getElementById('custNote').value,
        website: document.getElementById('custWebsite').value,
        items
      })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Order fail ho gaya.');
    const o = data.order;
    const lines = o.items.map((i) => `• ${i.name} (${i.plan}) x${i.qty} — ${money(i.price * i.qty)}`).join('\n');
    const text = `Namaste OTT MARKET! Mera order:\nOrder ID: ${o.id}\n${lines}\nTotal: ${money(o.total)}\nNaam: ${o.name}\nContact: ${o.contact}`;
    const payButton = storeConfig.telegramPaymentEnabled
      ? `<a class="btn primary full pay-link" href="https://t.me/${encodeURIComponent(storeConfig.telegramBotUsername)}?start=pay_${encodeURIComponent(o.id)}" target="_blank" rel="noopener">✈️ Telegram Par Payment Karo</a>
         <p class="pay-note">Button dabate hi Telegram bot invoice bhejega. Wahi se UPI/card se payment ho jayega, paisa seedha seller ke account mein jayega.</p>`
      : `<a class="btn ghost full pay-link" href="https://t.me/rishudark" target="_blank" rel="noopener">Telegram Channel Kholo</a>`;
    result.innerHTML = `<div class="success">
      <p>✅ <b>Order mil gaya!</b></p>
      <p>Order ID: <b>${esc(o.id)}</b> · Total: <b>${money(o.total)}</b></p>
      ${payButton}
      <button class="btn ghost full" id="copyOrder">📋 Order Copy Karo</button>
    </div>`;
    document.getElementById('copyOrder').addEventListener('click', async (event) => {
      await navigator.clipboard.writeText(text);
      event.target.textContent = '✅ Copy Ho Gaya';
    });
    cart = {};
    saveCart();
    e.target.reset();
  } catch (err) {
    result.innerHTML = `<p class="empty">❌ ${esc(err.message)} Dobara try karo.</p>`;
  }
});

loadStore();
