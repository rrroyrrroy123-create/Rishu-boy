// Telegram bot ka webhook set karta hai (server khud bhi startup par set kar deta hai,
// ye script sirf tab chahiye jab manually set karna ho).
// Zaroori env: TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, BASE_URL
const token = process.env.TELEGRAM_BOT_TOKEN;
const secret = process.env.TELEGRAM_WEBHOOK_SECRET;
const base = process.env.BASE_URL || process.env.RENDER_EXTERNAL_URL;

if (!token || !secret || !base) {
  console.error('TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET aur BASE_URL set karo.');
  process.exit(1);
}

fetch(`https://api.telegram.org/bot${token}/setWebhook`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    url: `${base.replace(/\/$/, '')}/api/telegram/webhook`,
    secret_token: secret,
    allowed_updates: ['message', 'pre_checkout_query']
  })
})
  .then((res) => res.json())
  .then((data) => {
    console.log(data.ok ? 'Webhook set ho gaya ✅' : `Fail: ${data.description}`);
    process.exit(data.ok ? 0 : 1);
  })
  .catch((err) => { console.error('Fail:', err.message); process.exit(1); });
