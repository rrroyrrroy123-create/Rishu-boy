// My Account: Google direct sign-in ya Gmail OTP sign-in, profile,
// mere orders aur payment record. UPI QR par naam/UPI ID plain text
// mein kabhi nahi dikhta, sirf QR + amount dikhta hai.
let csrfToken = '';
let otpEmail = '';
const formStartedAt = Date.now();

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function money(n) { return '₹' + Number(n || 0).toLocaleString('en-IN'); }
function setError(text) { document.getElementById('loginError').textContent = text || ''; }

// QR protection: right-click / drag-save roko (basic protection).
// Screenshot puri tarah roka nahi ja sakta, aur scan karne par UPI app
// mein payee naam dikhega hi — ye UPI ka rule hai.
function protectQr(root) {
  root.querySelectorAll('.qr-img').forEach((img) => {
    img.addEventListener('contextmenu', (e) => e.preventDefault());
    img.addEventListener('dragstart', (e) => e.preventDefault());
  });
}
function qrHtml(orderId, payment) {
  // QR sirf data:image aur UPI link sirf upi:// ho tabhi page par jaye
  const qr = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(payment.qr || '') ? payment.qr : '';
  const upiLink = /^upi:\/\//i.test(payment.upiLink || '') ? payment.upiLink : '';
  return `<div class="qr-box">
    <h3>Pay ${money(payment.amount)} with UPI</h3>
    ${qr ? `<img class="qr-img" src="${esc(qr)}" alt="UPI payment QR code" draggable="false">` : ''}
    <p><b>Scan with any UPI app</b> (Google Pay, PhonePe, Paytm).</p>
    <p class="pay-note">Amount is already filled in the QR. After payment, enter your UTR / transaction ID below. Verification may take some time.</p>
    ${upiLink ? `<a class="btn primary full" href="${esc(upiLink)}">Pay with UPI App</a>` : ''}
    <form class="utr-form" data-utr-form="${esc(orderId)}">
      <input placeholder="Enter UTR / transaction ID *" maxlength="30" required aria-label="UTR or transaction ID">
      <button class="btn primary full" type="submit">Submit Payment Details</button>
    </form>
    <p class="msg utr-msg"></p>
  </div>`;
}
async function submitUtr(form, orderId, payToken) {
  const input = form.querySelector('input');
  const msg = form.parentElement.querySelector('.utr-msg');
  const btn = form.querySelector('button');
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const res = await fetch(`/api/orders/${encodeURIComponent(orderId)}/utr`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-csrf-token': csrfToken },
      body: JSON.stringify({ utr: input.value.trim(), payToken: payToken || '' })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not submit. Please try again.');
    msg.textContent = '✅ ' + data.message;
    loadMyOrders();
  } catch (err) {
    msg.textContent = '❌ ' + err.message;
  } finally {
    btn.disabled = false;
  }
}

function showDashboard(customer) {
  document.getElementById('loginBox').classList.add('hidden');
  document.getElementById('dashboard').classList.remove('hidden');
  document.getElementById('profileInfo').innerHTML =
    `<b>${esc(customer.name)}</b><br>${esc(customer.email)}${customer.googleLinked ? ' · Google connected' : ''}` +
    (customer.contact ? `<br>${esc(customer.contact)}` : '');
  document.getElementById('profileName').value = customer.name || '';
  document.getElementById('profileContact').value = customer.contact || '';
  loadMyOrders();
}

async function checkSession() {
  try {
    const res = await fetch('/api/auth/me');
    if (!res.ok) return;
    const data = await res.json();
    csrfToken = data.csrfToken;
    showDashboard(data.customer);
  } catch { /* login box dikhta rahega */ }
}

function paymentStatusText(o) {
  if (o.paymentStatus === 'paid') return '<span class="paid">PAID ✅</span>';
  if (o.paymentStatus === 'verification_pending') return '<span class="pending-pay">Payment checking… (UTR received)</span>';
  if (o.paymentStatus === 'rejected') return '<span class="danger">Payment not accepted — please pay again and submit the new UTR</span>';
  return '<span class="pending-pay">Payment pending</span>';
}

async function loadMyOrders() {
  const listEl = document.getElementById('myOrders');
  try {
    const res = await fetch('/api/auth/orders');
    if (!res.ok) throw new Error('load fail');
    const data = await res.json();
    const orders = data.orders || [];
    // Order Bot button sabse naye order se jodo; order na ho to sirf bot link
    const latest = orders.find((o) => o.status !== 'Cancelled') || orders[0];
    const botBtn = document.getElementById('orderBotBtn');
    if (botBtn) {
      botBtn.href = latest && /^[A-Za-z0-9_-]{4,32}$/.test(latest.id)
        ? `https://t.me/Ottmarketorderbot?start=order_${encodeURIComponent(latest.id)}`
        : 'https://t.me/Ottmarketorderbot';
    }
    listEl.innerHTML = orders.map((o) => `
      <div class="row">
        <span>
          <b>${esc(o.id)}</b> · ${paymentStatusText(o)}<br>
          <small>${(o.items || []).map((i) => `${esc(i.name)} (${esc(i.plan)}) x${esc(i.qty)}`).join(', ')}
          · <b>${money(o.total)}</b>${o.promoCode && o.promoDiscount > 0 ? ` · Promo ${esc(o.promoCode)} −${money(o.promoDiscount)}` : ''}
          · Status: ${esc(o.status)} · ${esc(new Date(o.createdAt).toLocaleString('en-IN'))}
          ${o.telegramId ? `<br>Telegram ID: ${esc(o.telegramId)}` : ''}${o.utr ? `<br>UTR: ${esc(o.utr)}` : ''}${o.paidAt ? `<br>Paid on: ${esc(new Date(o.paidAt).toLocaleString('en-IN'))}` : ''}</small>
        </span>
        ${o.paymentStatus !== 'paid' && o.status !== 'Cancelled' && o.paymentStatus !== 'verification_pending'
          ? `<button type="button" class="small-btn" data-pay="${esc(o.id)}">Pay with UPI</button>` : ''}
      </div>`).join('') || '<p>No orders yet. <a href="index.html#products">Shop now</a></p>';
  } catch {
    listEl.innerHTML = '<p class="danger">Could not load your orders. Please tap Refresh.</p>';
  }
}
document.getElementById('refreshOrders').addEventListener('click', loadMyOrders);
document.getElementById('myOrders').addEventListener('click', async (e) => {
  const btn = e.target.closest('button[data-pay]');
  if (!btn) return;
  const payBox = document.getElementById('payBox');
  payBox.innerHTML = '<p class="loading">Loading payment QR...</p>';
  try {
    const res = await fetch(`/api/auth/orders/${encodeURIComponent(btn.dataset.pay)}/payment`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Payment is not available right now.');
    payBox.innerHTML = qrHtml(data.orderId, data.payment);
    protectQr(payBox);
    payBox.scrollIntoView({ behavior: 'smooth' });
  } catch (err) {
    payBox.innerHTML = `<p class="danger">❌ ${esc(err.message)}</p>`;
  }
});
document.getElementById('payBox').addEventListener('submit', (e) => {
  const form = e.target.closest('form[data-utr-form]');
  if (!form) return;
  e.preventDefault();
  submitUtr(form, form.dataset.utrForm, '');
});

// Google se wapas aane par: direct login ho chuka hota hai, dashboard
// checkSession() dikha deta hai. Galti ho to saaf message dikhao.
function handleGoogleReturn() {
  const params = new URLSearchParams(location.search);
  const google = params.get('google');
  if (!google) return;
  if (google === 'connected') {
    document.getElementById('profileMsg').textContent = '✅ Signed in with Google.';
    document.getElementById('otpRequestMsg').textContent = '✅ Signed in with Google.';
  } else if (google === 'setup') {
    setError('Google sign-in is being set up. Please sign in with your Gmail OTP for now.');
  } else if (google === 'unverified') {
    setError('Your Google email is not verified, so sign-in was stopped. Please use a verified Gmail.');
  } else if (google === 'blocked') {
    setError('Only a real Gmail address can sign in. Temporary email addresses are not allowed.');
  } else {
    setError('Google sign-in could not be completed. Please try again, or sign in with your Gmail OTP.');
  }
}

document.getElementById('otpRequestForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setError('');
  const email = document.getElementById('custEmailInput').value.trim();
  if (!email) { setError('Please enter your Gmail address.'); return; }
  const btn = document.getElementById('otpRequestBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = 'Sending OTP...';
  try {
    const res = await fetch('/api/auth/otp/request', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        email,
        name: document.getElementById('custNameInput').value.trim(),
        website: document.getElementById('custWebsiteInput').value,
        formMs: Date.now() - formStartedAt
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not send the OTP. Please try again.');
    otpEmail = email;
    document.getElementById('otpRequestMsg').textContent =
      `📩 OTP sent to ${email}. Enter it below within 5 minutes. Check your Spam folder if you do not see it.`;
    document.getElementById('otpVerifyForm').classList.remove('hidden');
    document.getElementById('otpInput').focus();
  } catch (err) {
    setError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Send OTP to My Gmail';
  }
});

document.getElementById('otpVerifyForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setError('');
  const btn = document.getElementById('otpVerifyBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const res = await fetch('/api/auth/otp/verify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        email: otpEmail || document.getElementById('custEmailInput').value.trim(),
        otp: document.getElementById('otpInput').value.trim(),
        name: document.getElementById('custNameInput').value.trim()
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not verify the OTP. Please try again.');
    csrfToken = data.csrfToken;
    showDashboard(data.customer);
  } catch (err) {
    setError(err.message);
  } finally {
    btn.disabled = false;
  }
});
document.getElementById('otpBackBtn').addEventListener('click', () => {
  document.getElementById('otpVerifyForm').classList.add('hidden');
  document.getElementById('otpInput').value = '';
  setError('');
});

document.getElementById('profileForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const msg = document.getElementById('profileMsg');
  try {
    const res = await fetch('/api/auth/profile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-csrf-token': csrfToken },
      body: JSON.stringify({
        name: document.getElementById('profileName').value.trim(),
        contact: document.getElementById('profileContact').value.trim()
      })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Could not save. Please try again.');
    msg.textContent = '✅ Profile saved. Going to the home page...';
    showDashboard(data.customer);
    setTimeout(() => { location.href = 'index.html'; }, 900);
  } catch (err) {
    msg.textContent = '❌ ' + err.message;
  }
});

document.getElementById('logoutBtn').addEventListener('click', async () => {
  await fetch('/api/auth/logout', {
    method: 'POST', headers: { 'x-csrf-token': csrfToken }
  }).catch(() => {});
  location.reload();
});

handleGoogleReturn();
checkSession();
