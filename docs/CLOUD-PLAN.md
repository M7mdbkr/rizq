# Rizq Cloud: install anywhere, owner sees everything live

Status: built on branch `claude/cloud-live-owner`, rebased onto the Mac commit `2f776ba`
(9 Nov 2026, setup UI + HTTP hardening), which is newer than `main` (1 Nov).

## 1. What Rizq has today (verified on `main`, 351 + 4 tests passing)

**Cashier (rizq-pos)**: Arabic RTL till, 15% VAT, ZATCA-style QR receipts, SQLite
running inside the browser (works with no server and no internet), categories, products,
stock, discount codes, customers, dine-in / takeaway / delivery apps, payment methods,
one PIN per employee (duplicates refused), sign-in survives reload, Excel/CSV product
import, payment-device setting (simulator / LAN terminal reachability), Telegram daily
report.

**Agent (agent/runtime)**, a stdlib-only Python server:
- Verified answers: sales, VAT, profit, zakat, inventory value, low stock, top products and
  customers. Each is computed twice by independent queries; any disagreement escalates.
- Confidence gate at 95%: below it, escalate to a bigger local model, then to the owner.
- Repairs derived data on a copy with dry run and audit; integrity scan.
- Builds new read-only skills (owner approval). Proposes code edits (owner + code-admin password).
- Safety in the tools: SELECT-only SQL, never edits issued-invoice money, never deletes,
  refuses injection before calling a model, append-only audit log.
- Roles checked on the server (owner / cashier), persistent sessions, owner TOTP 2FA,
  rate limits, spend cap for paid models.
- Offline mode: no model without internet; quick actions keep working.
- Workflows: day close, payment reconciliation, stock alert, daily report, zakat reminder.
- Scheduler for Saudi occasions (discounts are queued, never auto-applied).
- Form filling from data, a one-click ZIP export (PINs redacted), and Excel import.
- Models: rules first, then local Ollama (with a device-fit check), OpenAI or Claude.
- LAN mode (`--lan`) for tablets on the shop Wi-Fi.

**Desktop**: pywebview window plus PyInstaller spec, and launch/stop scripts for macOS.

### What was missing for the goal
Everything is **one device**. Each device keeps its own database in its own browser.
An owner who is not in the shop has no way to see anything, and a new branch far away
has to clone the repo and run Python.

## 2. Design (cloud-first, low-cost)

```
 Shop device (any browser, anywhere)            Rizq Cloud (one small server)          Owner (phone)
 ┌──────────────────────────────┐   HTTPS     ┌───────────────────────────────┐  HTTPS  ┌────────────┐
 │ POS (sql.js, offline-first)  │──delta────▶ │ /cloud/api/sync                │ ◀─────  │ /owner/    │
 │ pos-cloud.js: diff rows,     │   rows      │ one SQLite replica per device  │ long-   │ installable│
 │ gzip, retry when back online │             │ figures from the SAME verified │ poll    │ PWA, live  │
 └──────────────────────────────┘             │ skills as the shop             │         └────────────┘
                                              └───────────────────────────────┘
```

Decisions and why:

1. **Row-level delta sync, not file upload.** Every POS table has a text primary key, so
   the device hashes each row and sends only rows that changed or were deleted. A sale is
   a few KB, not the whole 450 KB database. A revision number detects drift; if it drifts,
   the device resends everything, once.
2. **Replica per device on the hub, so the existing skills run there unchanged.** The owner
   sees the same verified (maker + checker) numbers the shop would get. No second
   implementation of "sales today" can drift from the first.
3. **The till stays offline-first.** Selling never waits for the network. Sync is a
   background loop, and unsent changes simply go in the next successful push.
4. **PINs never leave the device.** The device blanks `users.pin` before sending. The hub
   blanks it again (defense in depth).
5. **Pairing with one-time codes.** The owner taps "add device" and gets a code (one use,
   15 minutes). The device trades it for its own token. Tokens are stored only as SHA-256
   hashes. The owner key is created by a CLI command and shown once. No keys live in git.
6. **Install = open a link.** The hub also serves the cashier as an installable PWA with
   an offline cache. A far device opens `https://<hub>/`, taps "Add to Home Screen", enters
   the pairing code and sells. No Python, no git, no installer. The full local agent
   (Python) still works as before and syncs the same way.
7. **Long-poll instead of WebSockets.** It's stdlib-only, survives proxies and cheap hosts,
   and keeps the auth header out of URLs.
8. **Hosting.** One container, standard library only, one volume for data. Cheapest good
   options: a small VPS with Docker and Caddy for automatic HTTPS (about $4–5/month), or
   Fly.io with a 1 GB volume. HTTPS is required for the PWA install and the offline cache.

## 3. Verification plan

- `tests/test_cloud.py`: pairing (expiry, single use, brute-force limit), auth on every
  route, full sync, delta sync, deletes, revision drift (409 then full resync), PIN
  stripped even if sent, table/column name injection refused, body limits, figures equal
  `skills.run` on the same data, long-poll wakes on a sync, combined totals across devices.
- `tests/test_cloud_device.py`: pos-cloud.js diff/hash logic under Node.
- End-to-end in Chromium (Playwright): hub up → owner pairs a device → cashier sells in the
  browser POS → the sale appears on the owner's dashboard without a reload.
- The whole existing suite stays green.

## 4. Known limits / next steps

- "Today" follows the till's UTC calendar day (as the POS dashboard does), not the Riyadh
  day. Fixing that belongs in the POS and skills together.
- Read-only owner view. Remote actions (change a price, push a discount) are the next
  step and need a signed command queue the device approves.
- Customer names and phones are synced to the owner's hub. The owner hosts it, but PDPL
  still applies: tell customers, and keep the hub private.
- The cloud dashboard can't run the AI chat yet; the verified figures are there.

## 5. Verified (15 Dec 2026)

| Check | Result |
|---|---|
| Full suite (after rebasing onto the 9 Nov Mac commit, plus review fixes) | **415 passing**: 402 agent + 4 desktop + 9 setup-flow (Node); 40 for the cloud |
| Locally installed till (hardened local server) pairing with the hub | works across origins; the till names the destination before sending; 0 requests refused by the local server |
| Real browser (Chromium): sale rung up in the cashier UI → owner's open dashboard | arrived in **~4.8 s**, no reload, exact amount (2 × 65 + 15% VAT = 149.50) |
| Shop offline: sell, then reconnect | till kept selling; chip showed "4 changes waiting"; owner unchanged meanwhile; sale arrived **0.4 s** after reconnect |
| Installed app with no network: reload, sign in, sell | opens from the offline cache and issues the receipt |
| Owner figures vs the till's own verified skills | equal (today, 7 days, low stock, row counts per table) |
| Sale payload | 3 rows, a few hundred bytes, vs ~1 MB for a first full sync |
| Pairing with a cashier's PIN / to a foreign hub | both refused |
| Idle till (no sales) | sends a heartbeat only: 0 pages read across 6 ticks |
| Docker image | builds (181 MB), runs as non-root, contains no fixture databases; Compose and Caddyfile validate |

Found and fixed during review: the table reader could read `sqlite_master` (now refused),
and a pairing link could have sent a till's data to any server (now: owner PIN + same-hub rule).
After the rebase: the cashier now boots through `rizq-boot.js`, which imports the bundle at
runtime, so the offline cache missed it. The service worker now follows small loader scripts.
The hub also leaves out the first-run setup page, which only makes sense on a local install.

A second, high-effort review found 10 more issues, all fixed with tests:
- one till with odd data no longer blanks the owner's whole dashboard (each device is read on its own);
- "today" now rolls over at midnight even when no till syncs;
- a lost replica on the hub asks the till for a full resend instead of failing forever;
- heartbeats keep "last seen" fresh without waking every owner screen;
- deletes still reach the owner after a column is added, or while a table can't be read;
- an idle till no longer rescans every table each tick (write counter + full compare every 5 min);
- a stranger guessing pairing codes can no longer lock the owner out (limit is per address);
- very long text is cut instead of stalling sync, and big shops send the first copy in ~2 MB chunks;
- a malformed request size is a 400, not a crash;
- the setup guide now matches the app (owner PIN, ☁ chip).
