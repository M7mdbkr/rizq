# Rizq Cloud: set up in 15 minutes

One small server that the owner rents. Every shop device, in any city, sends its sales to
it, and the owner watches them live from a phone. Design and reasoning: [CLOUD-PLAN.md](CLOUD-PLAN.md).

```
till in Jeddah ─┐
till in Abha  ──┼──▶  https://rizq.your-domain.com  ◀── owner's phone (/owner/)
laptop at home ─┘          one container, one volume
```

## 1. Put the hub online (once)

You need a small Linux server with Docker (1 vCPU / 512 MB is plenty; about $4–6 a month at
Hetzner, DigitalOcean, Vultr or Lightsail) and a domain or subdomain whose DNS `A` record
points at it. HTTPS is required, because phones only install the app on a secure address,
and Caddy obtains the certificate automatically.

```bash
git clone https://github.com/M7mdbkr/rizq.git && cd rizq/deploy/cloud
echo "RIZQ_DOMAIN=rizq.your-domain.com" > .env
docker compose up -d --build
docker compose exec hub python3 -m rizq_agent cloud init --url https://rizq.your-domain.com
```

The last command prints the **owner key** and an owner link, **once**. Only a hash is stored,
so if it is lost, run `init --rotate` to issue a new one (the old one stops working).

Without Docker: `cd agent/runtime && python3 -m rizq_agent cloud serve --host 0.0.0.0 --port 8080 --dir /path/on/a/disk`
behind any HTTPS proxy, with `RIZQ_CLOUD_TRUST_PROXY=1`.

## 2. Owner: open the dashboard

Open the owner link on your phone, then **Add to Home Screen** (Safari: Share → Add to Home Screen;
Chrome: ⋮ → Install app). The key moves into the phone's storage and disappears from the
address bar. The screen shows today's sales for all devices, orders, VAT, which devices are
online, and for each device: today, the last 7 days, payment methods, sales by staff member,
low stock, and the latest orders as they happen.

## 3. Add a device anywhere

On the dashboard: **+ ربط جهاز جديد** → **مشاركة الرابط** (WhatsApp, SMS…).

On the far device (tablet, phone, laptop), open the link → type a name (e.g. "فرع أبها") and
the **owner PIN of that till** → **ربط** → **Add to Home Screen**. Done. No Python, no installer, no git.

Why the PIN: pairing decides where the till's sales and customers go. Without it, anyone at the
counter could point the till at a server of their own. A till installed from your hub can only
ever pair with that same hub.

- The till keeps its own database on the device and **sells with no internet**. Sales go up
  when the connection returns. The small ☁ chip in the corner says what is waiting.
- The code works once and expires after 15 minutes.
- **A device that already runs Rizq locally** (the Python agent, `--lan`, or the desktop app):
  tap the ☁ chip in the corner → paste the same link → enter the owner PIN. It shows the server's
  address and asks you to confirm before sending anything. It syncs exactly the same way, and keeps its AI
  assistant.
- To stop a device: **إلغاء الربط** on the dashboard. Its copy in the cloud is deleted, and the
  device's own data is untouched.

## What leaves the shop, and what never does

| Sent to the owner's hub | Never sent |
|---|---|
| Orders, order lines, products, stock moves, categories, discount codes, payment methods, customers (name, phone, totals), staff **names** | Employee **PINs** (blanked on the device, and again on the hub), Telegram tokens, AI keys, the agent's settings, chat history, the `rizq_meta` table |

Customer names and phones are personal data under the PDPL: keep the hub private (only the
owner key opens it), and tell customers that their details are kept.

## Costs

| | Monthly |
|---|---|
| Small VPS (Docker + Caddy) | ~ $4–6 |
| Domain | ~ $1 |
| AI models | $0 (the dashboard uses verified rules, not a model) |
| Bandwidth | negligible: a sale is a few hundred bytes; an idle till sends a tiny heartbeat every 8 s |

## Operations

- **Backup**: copy the volume (`docker run --rm -v cloud_rizq-data:/d -v $PWD:/b alpine tar czf /b/rizq-cloud.tgz -C /d .`).
  Each shop device still holds its own full database, so the hub can be rebuilt from them: a
  device whose copy is missing simply resends everything.
- **Update**: `git pull && docker compose up -d --build`. Devices pick up the new cashier on their
  next online start.
- **Health**: `GET /cloud/api/health`.
