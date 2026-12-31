# Rishu OSINT

Public information tools website. Stdlib-only Python, no packages needed.

- Landing page with tool categories and plans
- User signup/login and workspace (search, tool pages, result table + raw JSON)
- Safe public tools: DNS, Domain WHOIS (RDAP), IP info, SSL check, HTTP headers,
  IFSC lookup, PIN code lookup, username check
- Separate admin panel at `/admin`: users, plans, tools on/off, site settings,
  and **Connect an API** — add an API URL with `{input}` plus its key; it becomes
  a new tool. Keys stay server-side and are masked in the panel.

## Run

```bash
ADMIN_USER=admin ADMIN_PASSWORD='your-password' SECRET_KEY='random' PORT=10000 python3 app.py
```

Data is stored in `data.json` next to `app.py`. On free hosting it may reset
on redeploy/restart; add a database later for permanent data.
