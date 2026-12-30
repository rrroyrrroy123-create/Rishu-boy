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
  loadOrders();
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
  msg.textContent = '📲 Password sahi hai. Telegram par 6-digit OTP bheja gaya hai — 5 minute ke andar yahan dalo.';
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
  errorEl.textContent = '';
  try {
    const res = await fetch('/api/admin/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: document.getElementById('password').value })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Login fail ho gaya.');
    document.getElementById('password').value = '';
    if (data.otpRequired) {
      showOtpForm(data.challengeId);
      return;
    }
    csrfToken = data.csrfToken;
    showPanel();
  } catch (err) {
    errorEl.textContent = err.message;
  }
});

document.getElementById('otpForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const errorEl = document.getElementById('loginError');
  errorEl.textContent = '';
  try {
    const res = await fetch('/api/admin/login/otp', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ challengeId: otpChallengeId, otp: document.getElementById('otp').value.trim() })
    });
    const data = await res.json();
    if (!res.ok) {
      // OTP expire/band ho gaya to wapas password wale form par le jao
      if (data.challengeExpired) showPasswordForm();
      throw new Error(data.error || 'OTP verify nahi hua. Dobara try karo.');
    }
    csrfToken = data.csrfToken;
    otpChallengeId = '';
    document.getElementById('otp').value = '';
    showPanel();
  } catch (err) {
    errorEl.textContent = err.message;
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
  const data = await (await fetch('/api/products')).json();
  productsCache = data.products || [];
  document.getElementById('productList').innerHTML = productsCache.map((p) => `
    <div class="row">
      <span><b>${esc(p.name)}</b> · ${esc(p.plan)} · ₹${esc(p.price)} · ${p.stock > 0 ? `Stock: ${esc(p.stock)}` : '<span class="danger"><b>OUT OF STOCK</b></span>'} <small>(ID: ${esc(p.id)})</small></span>
      <span>
        <button class="small-btn" data-edit="${esc(p.id)}">Edit</button>
        <button class="small-btn danger" data-delete="${esc(p.id)}">Delete</button>
      </span>
    </div>`).join('') || '<p>Koi product nahi hai.</p>';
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
    document.getElementById('pColor').value = p.color || '#7d2ae8';
    document.getElementById('pDesc').value = p.desc || '';
    document.getElementById('pLogo').value = p.logo || '';
    document.getElementById('pStock').value = Number.isFinite(p.stock) ? p.stock : 0;
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  if (deleteBtn) {
    if (!confirm('Ye product delete kar dun?')) return;
    await fetch('/api/admin/products/' + encodeURIComponent(deleteBtn.dataset.delete), {
      method: 'DELETE', headers: adminHeaders()
    });
    loadProducts();
  }
});

document.getElementById('productForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const body = {
    id: document.getElementById('pId').value.trim(),
    name: document.getElementById('pName').value,
    plan: document.getElementById('pPlan').value,
    category: document.getElementById('pCategory').value,
    price: document.getElementById('pPrice').value,
    mrp: document.getElementById('pMrp').value,
    badge: document.getElementById('pBadge').value,
    color: document.getElementById('pColor').value,
    desc: document.getElementById('pDesc').value,
    logo: document.getElementById('pLogo').value.trim(),
    stock: document.getElementById('pStock').value
  };
  const res = await fetch('/api/admin/products', {
    method: 'POST', headers: adminHeaders(), body: JSON.stringify(body)
  });
  const data = await res.json().catch(() => ({}));
  document.getElementById('productMsg').textContent = res.ok ? '✅ Product save ho gaya.' : '❌ ' + (data.error || 'Save fail ho gaya.');
  if (res.ok) { e.target.reset(); document.getElementById('pColor').value = '#7d2ae8'; loadProducts(); }
});

async function loadOrders() {
  const res = await fetch('/api/admin/orders', { headers: adminHeaders() });
  if (!res.ok) return;
  const data = await res.json();
  document.getElementById('orderList').innerHTML = (data.orders || []).map((o) => `
    <div class="row">
      <span>
        <b>${esc(o.id)}</b> · ${esc(o.name)} · ${esc(o.contact)}
        ${o.paymentStatus === 'paid' ? '<span class="paid">· PAID ✅</span>' : ''}<br>
        <small>${o.items.map((i) => `${esc(i.name)} x${esc(i.qty)}`).join(', ')} · <b>₹${esc(o.total)}</b> · ${esc(o.payment)} · ${esc(new Date(o.createdAt).toLocaleString('en-IN'))}</small>
        ${o.note ? `<br><small>Note: ${esc(o.note)}</small>` : ''}
      </span>
      <select data-order-status="${esc(o.id)}">
        ${['Pending', 'Paid', 'Confirmed', 'Delivered', 'Cancelled'].map((s) =>
          `<option ${s === o.status ? 'selected' : ''}>${s}</option>`).join('')}
      </select>
    </div>`).join('') || '<p>Abhi koi order nahi aaya.</p>';
}
document.getElementById('refreshOrders').addEventListener('click', loadOrders);
document.getElementById('orderList').addEventListener('change', async (e) => {
  const select = e.target.closest('select[data-order-status]');
  if (!select) return;
  await fetch(`/api/admin/orders/${encodeURIComponent(select.dataset.orderStatus)}/status`, {
    method: 'POST', headers: adminHeaders(), body: JSON.stringify({ status: select.value })
  });
});

checkSession();
