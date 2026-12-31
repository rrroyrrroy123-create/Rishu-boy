let csrfToken = '';
let productsCache = [];
let otpChallengeId = '';

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function adminHeaders() {
  return { 'Content-Type': 'application/json', 'x-csrf-token': csrfToken };
}
function showPanel() {
  document.getElementById('loginBox').classList.add('hidden');
  document.getElementById('panel').classList.remove('hidden');
  loadProducts();
  loadPromos();
  loadOrders();
}
// Session khatm ho gaya ho to chup-chaap fail hone ki jagah login par wapas bhejo
function sessionExpired() {
  alert('Your login session has ended. Please log in again.');
  location.reload();
}

async function checkSession() {
  try {
    const res = await fetch('/api/admin/session');
    if (!res.ok) return;
    const data = await res.json();
    csrfToken = data.csrfToken;
    showPanel();
  } catch { /* login box dikhta rahega */ }
}

function showOtpForm(challengeId) {
  otpChallengeId = challengeId;
  document.getElementById('loginForm').classList.add('hidden');
  document.getElementById('otpForm').classList.remove('hidden');
  const msg = document.getElementById('otpMsg');
  msg.textContent = '📲 Password is correct. A 6-digit OTP has been sent on Telegram — enter it here within 5 minutes. If you do not get the OTP, tap "Enter Password Again" to get a new OTP.';
  msg.classList.remove('hidden');
  document.getElementById('otp').value = '';
  document.getElementById('otp').focus();
}
function showPasswordForm() {
  otpChallengeId = '';
  document.getElementById('otpForm').classList.add('hidden');
  document.getElementById('otpMsg').classList.add('hidden');
  document.getElementById('loginForm').classList.remove('hidden');
  document.getElementById('password').focus();
}

document.getElementById('loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const errorEl = document.getElementById('loginError');
  const btn = document.getElementById('loginBtn');
  if (btn.disabled) return; // double-click par login try do baar na gini jaye
  btn.disabled = true;
  errorEl.textContent = '';
  try {
    const res = await fetch('/api/admin/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: document.getElementById('password').value })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Login failed.');
    document.getElementById('password').value = '';
    if (data.otpRequired) {
      showOtpForm(data.challengeId);
      return;
    }
    csrfToken = data.csrfToken;
    showPanel();
  } catch (err) {
    errorEl.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById('otpForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const errorEl = document.getElementById('loginError');
  const btn = document.getElementById('otpBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  errorEl.textContent = '';
  try {
    const res = await fetch('/api/admin/login/otp', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ challengeId: otpChallengeId, otp: document.getElementById('otp').value.trim() })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      // OTP expire/band ho gaya to wapas password wale form par le jao
      if (data.challengeExpired) showPasswordForm();
      throw new Error(data.error || 'Could not verify the OTP. Please try again.');
    }
    csrfToken = data.csrfToken;
    otpChallengeId = '';
    document.getElementById('otp').value = '';
    showPanel();
  } catch (err) {
    errorEl.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById('otpBackBtn').addEventListener('click', () => {
  document.getElementById('loginError').textContent = '';
  showPasswordForm();
});

document.getElementById('logoutBtn').addEventListener('click', async () => {
  await fetch('/api/admin/logout', { method: 'POST', headers: adminHeaders() }).catch(() => {});
  csrfToken = '';
  location.reload();
});

async function loadProducts() {
  const listEl = document.getElementById('productList');
  try {
    const res = await fetch('/api/products');
    if (!res.ok) throw new Error('load fail');
    const data = await res.json();
    productsCache = Array.isArray(data.products) ? data.products : [];
  } catch {
    listEl.innerHTML = '<p class="danger">Could not load products. Please refresh the page.</p>';
    return;
  }
  listEl.innerHTML = productsCache.map((p) => `
    <div class="row">
      <span><b>${esc(p.name)}</b> · ${esc(p.plan)} · ₹${esc(p.price)} · ${p.stock > 0 ? `Stock: ${esc(p.stock)}` : '<span class="danger"><b>OUT OF STOCK</b></span>'} <small>(ID: ${esc(p.id)})</small></span>
      <span>
        <button type="button" class="small-btn" data-edit="${esc(p.id)}">Edit</button>
        <button type="button" class="small-btn danger" data-delete="${esc(p.id)}">Delete</button>
      </span>
    </div>`).join('') || '<p>No products yet.</p>';
}

document.getElementById('productList').addEventListener('click', async (e) => {
  const editBtn = e.target.closest('button[data-edit]');
  const deleteBtn = e.target.closest('button[data-delete]');
  if (editBtn) {
    const p = productsCache.find((x) => x.id === editBtn.dataset.edit);
    if (!p) return;
    document.getElementById('pId').value = p.id;
    document.getElementById('pName').value = p.name;
    document.getElementById('pPlan').value = p.plan;
    document.getElementById('pCategory').value = p.category;
    document.getElementById('pPrice').value = p.price;
    document.getElementById('pMrp').value = p.mrp || '';
    document.getElementById('pBadge').value = p.badge || '';
    document.getElementById('pLetter').value = p.letter || '';
    document.getElementById('pColor').value = /^#[0-9a-fA-F]{6}$/.test(p.color || '') ? p.color : '#7d2ae8';
    document.getElementById('pDesc').value = p.desc || '';
    document.getElementById('pLogo').value = p.logo || '';
    document.getElementById('pStock').value = Number.isFinite(p.stock) ? p.stock : 0;
    document.getElementById('productMsg').textContent = `✏️ You are editing "${p.name}" — if you change the ID, a new product will be created and the old one will stay.`;
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  if (deleteBtn) {
    const p = productsCache.find((x) => x.id === deleteBtn.dataset.delete);
    if (!confirm(`Delete "${p ? p.name : deleteBtn.dataset.delete}"? This cannot be undone.`)) return;
    try {
      const res = await fetch('/api/admin/products/' + encodeURIComponent(deleteBtn.dataset.delete), {
        method: 'DELETE', headers: adminHeaders()
      });
      if (res.status === 401 || res.status === 403) return sessionExpired();
      const data = await res.json().catch(() => ({}));
      if (!res.ok) alert('❌ ' + (data.error || 'Delete failed.'));
    } catch {
      alert('❌ Delete failed. Please check your internet and try again.');
    }
    loadProducts();
  }
});

function clearProductForm() {
  document.getElementById('productForm').reset();
  document.getElementById('pColor').value = '#7d2ae8';
  document.getElementById('productMsg').textContent = '';
}
document.getElementById('productClearBtn').addEventListener('click', clearProductForm);

document.getElementById('productForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const btn = document.getElementById('productSaveBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  const body = {
    id: document.getElementById('pId').value.trim(),
    name: document.getElementById('pName').value,
    plan: document.getElementById('pPlan').value,
    category: document.getElementById('pCategory').value,
    price: document.getElementById('pPrice').value,
    mrp: document.getElementById('pMrp').value,
    badge: document.getElementById('pBadge').value,
    letter: document.getElementById('pLetter').value.trim(),
    color: document.getElementById('pColor').value,
    desc: document.getElementById('pDesc').value,
    logo: document.getElementById('pLogo').value.trim(),
    stock: document.getElementById('pStock').value
  };
  try {
    const res = await fetch('/api/admin/products', {
      method: 'POST', headers: adminHeaders(), body: JSON.stringify(body)
    });
    if (res.status === 401 || res.status === 403) return sessionExpired();
    const data = await res.json().catch(() => ({}));
    document.getElementById('productMsg').textContent = res.ok ? '✅ Product saved.' : '❌ ' + (data.error || 'Save failed.');
    if (res.ok) { clearProductForm(); document.getElementById('productMsg').textContent = '✅ Product saved.'; loadProducts(); }
  } catch {
    document.getElementById('productMsg').textContent = '❌ Save failed. Please check your internet and try again.';
  } finally {
    btn.disabled = false;
  }
});

// Contact par click karke seedha WhatsApp/Telegram kholo
function contactHtml(contact) {
  const value = String(contact || '');
  if (/^\+91[6-9]\d{9}$/.test(value)) {
    return `<a class="contact-link" href="https://wa.me/${esc(value.slice(1))}" target="_blank" rel="noopener">${esc(value)}</a>`;
  }
  if (/^@[A-Za-z][A-Za-z0-9_]{4,31}$/.test(value)) {
    return `<a class="contact-link" href="https://t.me/${esc(value.slice(1))}" target="_blank" rel="noopener">${esc(value)}</a>`;
  }
  return esc(value);
}

async function loadOrders() {
  const listEl = document.getElementById('orderList');
  let data;
  try {
    const res = await fetch('/api/admin/orders', { headers: adminHeaders() });
    if (res.status === 401 || res.status === 403) return sessionExpired();
    if (!res.ok) throw new Error('load fail');
    data = await res.json();
  } catch {
    listEl.innerHTML = '<p class="danger">Could not load orders. Please tap Refresh.</p>';
    return;
  }
  listEl.innerHTML = (data.orders || []).map((o) => `
    <div class="row">
      <span>
        <b>${esc(o.id)}</b> · ${esc(o.name)} · ${contactHtml(o.contact)}
        ${o.paymentStatus === 'paid' ? '<span class="paid">· PAID ✅</span>' : ''}<br>
        <small>${(o.items || []).map((i) => `${esc(i.name)} x${esc(i.qty)}`).join(', ')} · <b>₹${esc(o.total)}</b>${o.promoCode && o.promoDiscount > 0 ? ` · 🎟️ ${esc(o.promoCode)} −₹${esc(o.promoDiscount)} (Subtotal ₹${esc(o.subtotal || o.total + o.promoDiscount)})` : ''} · ${esc(o.payment)} · ${esc(new Date(o.createdAt).toLocaleString('en-IN'))}</small>
        ${o.note ? `<br><small>Note: ${esc(o.note)}</small>` : ''}
      </span>
      <select data-order-status="${esc(o.id)}" aria-label="Order status">
        ${['Pending', 'Paid', 'Confirmed', 'Delivered', 'Cancelled'].map((s) =>
          `<option ${s === o.status ? 'selected' : ''}>${s}</option>`).join('')}
      </select>
    </div>`).join('') || '<p>No orders yet.</p>';
}
document.getElementById('refreshOrders').addEventListener('click', loadOrders);
document.getElementById('orderList').addEventListener('change', async (e) => {
  const select = e.target.closest('select[data-order-status]');
  if (!select) return;
  select.disabled = true;
  try {
    const res = await fetch(`/api/admin/orders/${encodeURIComponent(select.dataset.orderStatus)}/status`, {
      method: 'POST', headers: adminHeaders(), body: JSON.stringify({ status: select.value })
    });
    if (res.status === 401 || res.status === 403) return sessionExpired();
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      alert('❌ ' + (data.error || 'Could not change the status.'));
    }
  } catch {
    alert('❌ Could not change the status. Please check your internet and try again.');
  } finally {
    select.disabled = false;
  }
  // Stock bhi badla hoga (cancel/uncancel), dono list refresh karo —
  // fail hone par select purane status par wapas aa jayega
  loadOrders();
  loadProducts();
});

// ---------- Promo codes ----------
let promosCache = [];
function promoText(x) {
  const off = x.type === 'percent' ? `${x.value}% OFF` : `₹${x.value} OFF`;
  const parts = [off];
  if (x.minOrder > 0) parts.push(`on orders ₹${x.minOrder}+`);
  if (x.maxDiscount > 0) parts.push(`max ₹${x.maxDiscount}`);
  parts.push(`used ${x.usedCount || 0}${x.useLimit > 0 ? `/${x.useLimit}` : ''} times`);
  if (x.expiresAt) parts.push(`expires ${new Date(x.expiresAt).toLocaleDateString('en-IN')}`);
  if (x.active === false) parts.push('OFF');
  return parts.join(' · ');
}
async function loadPromos() {
  const listEl = document.getElementById('promoList');
  try {
    const res = await fetch('/api/admin/promos', { headers: adminHeaders() });
    if (res.status === 401 || res.status === 403) return sessionExpired();
    if (!res.ok) throw new Error('load fail');
    const data = await res.json();
    promosCache = Array.isArray(data.promos) ? data.promos : [];
  } catch {
    listEl.innerHTML = '<p class="danger">Could not load promo codes. Please refresh the page.</p>';
    return;
  }
  listEl.innerHTML = promosCache.map((x) => `
    <div class="row">
      <span><b>🎟️ ${esc(x.code)}</b> · ${esc(promoText(x))}</span>
      <span>
        <button type="button" class="small-btn" data-promo-edit="${esc(x.code)}">Edit</button>
        <button type="button" class="small-btn danger" data-promo-delete="${esc(x.code)}">Delete</button>
      </span>
    </div>`).join('') || '<p>No promo codes yet. Make your first code above.</p>';
}
function clearPromoForm() {
  document.getElementById('promoForm').reset();
  document.getElementById('promoMsg').textContent = '';
}
document.getElementById('promoClearBtn').addEventListener('click', clearPromoForm);
document.getElementById('promoList').addEventListener('click', async (e) => {
  const editBtn = e.target.closest('button[data-promo-edit]');
  const deleteBtn = e.target.closest('button[data-promo-delete]');
  if (editBtn) {
    const x = promosCache.find((item) => item.code === editBtn.dataset.promoEdit);
    if (!x) return;
    document.getElementById('promoCodeInput').value = x.code;
    document.getElementById('promoType').value = x.type;
    document.getElementById('promoValue').value = x.value;
    document.getElementById('promoMinOrder').value = x.minOrder || '';
    document.getElementById('promoMaxDiscount').value = x.maxDiscount || '';
    document.getElementById('promoUseLimit').value = x.useLimit || '';
    document.getElementById('promoExpiry').value = x.expiresAt ? x.expiresAt.slice(0, 10) : '';
    document.getElementById('promoActive').value = x.active === false ? '0' : '1';
    document.getElementById('promoMsg').textContent = `✏️ You are editing "${x.code}" — save to update it.`;
    document.getElementById('promoForm').scrollIntoView({ behavior: 'smooth' });
  }
  if (deleteBtn) {
    if (!confirm(`Delete promo code "${deleteBtn.dataset.promoDelete}"? Customers will not be able to use it.`)) return;
    try {
      const res = await fetch('/api/admin/promos/' + encodeURIComponent(deleteBtn.dataset.promoDelete), {
        method: 'DELETE', headers: adminHeaders()
      });
      if (res.status === 401 || res.status === 403) return sessionExpired();
      const data = await res.json().catch(() => ({}));
      if (!res.ok) alert('❌ ' + (data.error || 'Delete failed.'));
    } catch {
      alert('❌ Delete failed. Please check your internet and try again.');
    }
    loadPromos();
  }
});
document.getElementById('promoForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const btn = document.getElementById('promoSaveBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  const expiry = document.getElementById('promoExpiry').value;
  const body = {
    code: document.getElementById('promoCodeInput').value.trim().toUpperCase(),
    type: document.getElementById('promoType').value,
    value: Number(document.getElementById('promoValue').value),
    minOrder: Number(document.getElementById('promoMinOrder').value) || 0,
    maxDiscount: Number(document.getElementById('promoMaxDiscount').value) || 0,
    useLimit: Number(document.getElementById('promoUseLimit').value) || 0,
    // Expiry date ke din ke aakhir tak code chalega
    expiresAt: expiry ? new Date(expiry + 'T23:59:59+05:30').toISOString() : '',
    active: document.getElementById('promoActive').value === '1'
  };
  try {
    const res = await fetch('/api/admin/promos', {
      method: 'POST', headers: adminHeaders(), body: JSON.stringify(body)
    });
    if (res.status === 401 || res.status === 403) return sessionExpired();
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      document.getElementById('promoMsg').textContent = '❌ ' + (data.error || 'Save failed.');
    } else {
      clearPromoForm();
      document.getElementById('promoMsg').textContent = `✅ Promo code ${data.promo.code} saved. Customers can use it at checkout.`;
      loadPromos();
    }
  } catch {
    document.getElementById('promoMsg').textContent = '❌ Save failed. Please check your internet and try again.';
  } finally {
    btn.disabled = false;
  }
});

checkSession();
