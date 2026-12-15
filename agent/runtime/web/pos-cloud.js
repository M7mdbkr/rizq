/* Rizq Cloud, device side: send the till's changes to the owner's hub.

   Selling never waits for this. Every few seconds the till's own tables are read
   (window.rizqTableRows, read-only), each row is hashed, and only rows that changed
   or disappeared since the last ACKNOWLEDGED push are sent. If the push fails (no
   internet), nothing is marked as sent, so the next successful push carries it all.

   PINs are blanked here before anything is hashed or sent; the hub blanks them again.
   The device token lives in localStorage, like the agent token; the owner can revoke
   it from the dashboard at any time. */
(function (root) {
  'use strict';
  const TABLES = ['users', 'categories', 'products', 'orders', 'order_items', 'discount_codes',
    'stock_transactions', 'daily_ledger', 'customers', 'report_exports', 'payment_methods', 'stock_consumption'];
  const SECRET = new Set(['pin', 'password', 'passcode', 'token', 'secret', 'api_key', 'apikey']);
  const VERSION = 'pos-cloud/1';

  // 53-bit string hash (cyrb53): collisions are ~1 in 9e15 per pair of row versions.
  function hash(str) {
    let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (let i = 0; i < str.length; i++) {
      const ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761); h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
  }

  /* Pure: given the current tables and the last acknowledged state, what to send.
     read(name) -> {pk, columns, values} | null.  state -> {rev, tables: {name: {cols, rows: {pk: hash}}}} | null.
     Returns {payload, next, changes}: `next` becomes the state only after the hub says OK. */
  function diff(read, state) {
    const full = !state || typeof state.rev !== 'number';
    const payload = full ? {full: true, tables: {}} : {base_rev: state.rev, tables: {}};
    const next = {tables: {}};
    let changes = 0;
    for (const name of TABLES) {
      const t = read(name);
      if (!t || !t.pk || !t.columns || !t.columns.includes(t.pk)) continue;
      const pkAt = t.columns.indexOf(t.pk);
      const secretAt = t.columns.map((c, i) => SECRET.has(String(c).toLowerCase()) ? i : -1).filter(i => i >= 0);
      const cols = t.columns.join('\u0001');
      const prev = !full && state.tables && state.tables[name];
      const sameShape = prev && prev.cols === cols;
      const rows = {}, upsert = [];
      for (const raw of t.values) {
        const row = raw.slice();
        for (const i of secretAt) row[i] = '';
        const key = String(row[pkAt]);
        const h = hash(JSON.stringify(row));
        rows[key] = h;
        if (!sameShape || prev.rows[key] !== h) upsert.push(row);
      }
      const del = sameShape ? Object.keys(prev.rows).filter(k => !(k in rows)) : [];
      next.tables[name] = {cols, rows};
      if (full || upsert.length || del.length) {
        payload.tables[name] = {pk: t.pk, columns: t.columns, upsert, delete: del};
        changes += upsert.length + del.length;
      }
    }
    return {payload, next, changes};
  }

  /* "https://hub.example.com/#pair=ABCD-EFGH" or a bare code (when served by the hub). */
  function parsePairLink(text, here) {
    const s = String(text || '').trim();
    const m = s.match(/^(https?:\/\/[^/#?\s]+)[^#]*#.*?pair=([A-Za-z0-9-]{8,12})/);
    if (m) return {hub: m[1], code: m[2].toUpperCase()};
    const code = s.replace(/[\s-]/g, '').toUpperCase();
    if (/^[A-Z0-9]{8}$/.test(code) && here) return {hub: here, code: code.slice(0, 4) + '-' + code.slice(4)};
    return null;
  }

  /* Pairing decides where this till's customers and sales go, so it takes the owner's PIN,
     checked against the till's own users table (the same check the POS makes for owner
     screens). A cashier at the counter cannot point the till at a server of their own. */
  function ownerPinOk(read, pin) {
    const t = read('users');
    if (!t || !pin) return false;
    const role = t.columns.indexOf('role'), at = t.columns.indexOf('pin');
    return role >= 0 && at >= 0 && t.values.some(r => r[role] === 'owner' && String(r[at]) === String(pin));
  }

  /* A till installed from a hub may only report to that same hub. */
  function allowedHub(target, here, servedByHub) {
    return !servedByHub || target === here;
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = {diff, hash, parsePairLink, ownerPinOk, allowedHub, TABLES, SECRET};
  if (typeof window === 'undefined' || !root.document) return;

  // ------------------------------------------------------------------ browser
  const CONF = 'rizq-cloud';
  const servedByHub = !!document.querySelector('link[rel="manifest"][href="/manifest.webmanifest"]');
  let conf = (() => { try { return JSON.parse(localStorage.getItem(CONF) || 'null'); } catch (e) { return null; } })();
  let state = null, busy = false, last = {ok: 0, error: '', pending: 0}, timer = null, backoff = 5000;
  const saveConf = c => { conf = c; try { c ? localStorage.setItem(CONF, JSON.stringify(c)) : localStorage.removeItem(CONF); } catch (e) {} };

  if (servedByHub && 'serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

  // The acknowledged state is kept in IndexedDB: it can outgrow localStorage on a busy till.
  const idb = () => new Promise((res, rej) => {
    const r = indexedDB.open('rizq-cloud', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('state');
    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
  });
  async function loadState(id) {
    try { const db = await idb(); return await new Promise(res => { const q = db.transaction('state').objectStore('state').get(id); q.onsuccess = () => res(q.result || null); q.onerror = () => res(null); }); }
    catch (e) { return null; }
  }
  async function saveState(id, value) {
    try { const db = await idb(); await new Promise(res => { const tx = db.transaction('state', 'readwrite'); value ? tx.objectStore('state').put(value, id) : tx.objectStore('state').delete(id); tx.oncomplete = tx.onerror = () => res(); }); }
    catch (e) {}
  }

  async function post(url, body, token) {
    const headers = {'Content-Type': 'application/json'};
    if (token) headers.Authorization = 'Bearer ' + token;
    let data = JSON.stringify(body);
    if (typeof CompressionStream !== 'undefined' && data.length > 2048) {
      data = await new Response(new Blob([data]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
      headers['Content-Encoding'] = 'gzip';
    }
    const r = await fetch(url, {method: 'POST', headers, body: data, cache: 'no-store'});
    const out = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(out.error || 'HTTP ' + r.status); e.status = r.status; e.code = out.code; throw e; }
    return out;
  }

  async function syncNow() {
    if (busy || !conf || !conf.token || typeof root.rizqTableRows !== 'function' || !root.rizqTableRows('orders')) return;
    busy = true;
    try {
      if (state === null) state = (await loadState(conf.device_id)) || {};
      const {payload, next, changes} = diff(n => root.rizqTableRows(n), state.rev === undefined ? null : state);
      last.pending = changes;
      payload.app_version = VERSION;
      const out = await post(conf.hub + '/cloud/api/sync', payload, conf.token);
      next.rev = out.rev;
      state = next; await saveState(conf.device_id, next);
      if (out.name && out.name !== conf.name) saveConf({...conf, name: out.name});
      last = {ok: Date.now(), error: '', pending: 0}; backoff = 5000;
    } catch (e) {
      if (e.code === 'resync') { state = {}; await saveState(conf.device_id, null); backoff = 500; }
      else if (e.status === 401) { await saveState(conf.device_id, null); saveConf(null); state = null; last.error = 'أُلغي ربط هذا الجهاز من لوحة المالك'; }
      else { last.error = navigator.onLine === false ? 'بانتظار الإنترنت' : (e.message || 'تعذر الاتصال'); backoff = Math.min(backoff * 2, 60000); }
    } finally {
      busy = false; paint(); schedule();
    }
  }
  function schedule(ms) { clearTimeout(timer); if (conf) timer = setTimeout(syncNow, ms != null ? ms : (last.error ? backoff : 8000)); }
  root.rizqCloudSyncNow = () => { clearTimeout(timer); return syncNow(); };
  root.rizqCloudStatus = () => ({paired: !!conf, hub: conf && conf.hub, name: conf && conf.name, ...last});

  const readRows = n => (typeof root.rizqTableRows === 'function' ? root.rizqTableRows(n) : null);
  function needOwner(pin) {
    if (!readRows('users')) throw new Error('انتظر حتى يكتمل تحميل الكاشير ثم أعد المحاولة');
    if (!ownerPinOk(readRows, pin)) throw new Error('رمز المالك غير صحيح');
  }

  async function pair(link, name, pin) {
    needOwner(pin);
    const p = parsePairLink(link, servedByHub ? location.origin : '');
    if (!p) throw new Error('الصق رابط الربط كاملًا كما أرسله المالك');
    if (!allowedHub(p.hub, location.origin, servedByHub))
      throw new Error(`هذا الكاشير مثبّت من ${location.host} ولا يُربط إلا به. الرابط يشير إلى ${new URL(p.hub).host}.`);
    if (!servedByHub && !confirm(`سيتم إرسال مبيعات هذا الجهاز وبيانات العملاء إلى:\n${new URL(p.hub).host}\nمتأكد أن هذا خادم المالك؟`))
      throw new Error('أُلغي الربط');
    const out = await post(p.hub + '/cloud/api/pair/claim', {code: p.code, name: name || 'جهاز كاشير'});
    saveConf({hub: p.hub, token: out.token, device_id: out.device_id, name: out.name});
    state = {}; await saveState(out.device_id, null);
    last = {ok: 0, error: '', pending: 0}; paint(); schedule(100);
    return out;
  }

  // ------------------------------------------------------------------ UI: one small chip
  const chip = document.createElement('button');
  chip.type = 'button'; chip.id = 'rizq-cloud-chip';
  chip.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:9999;border:1px solid #3c4d40;border-radius:999px;padding:6px 12px;' +
    'background:rgba(24,33,27,.92);color:#f5ecd7;font:12px/1.2 system-ui,sans-serif;cursor:pointer;direction:rtl;backdrop-filter:blur(6px)';
  function ago(ms) { const s = Math.round((Date.now() - ms) / 1000); return s < 60 ? `${s} ث` : s < 3600 ? `${Math.round(s / 60)} د` : `${Math.round(s / 3600)} س`; }
  function paint() {
    if (!conf) { chip.textContent = last.error ? `☁ ${last.error}` : '☁ ربط بالسحابة'; chip.style.borderColor = '#3c4d40'; return; }
    if (last.error) { chip.textContent = `☁ ${last.error}${last.pending ? ` · ${last.pending} تغيير بانتظار الإرسال` : ''}`; chip.style.borderColor = '#e3b25b'; }
    else if (last.ok) { chip.textContent = `☁ المالك يشوف المبيعات · قبل ${ago(last.ok)}`; chip.style.borderColor = '#79aa82'; }
    else { chip.textContent = '☁ يرسل أول نسخة…'; chip.style.borderColor = '#d4af37'; }
  }
  setInterval(paint, 5000);

  function dialog() {
    const d = document.createElement('dialog'); d.dir = 'rtl';
    d.style.cssText = 'width:min(440px,92vw);border:1px solid #d4af37;border-radius:16px;background:#18211b;color:#f5ecd7;padding:20px;font:14px/1.5 system-ui,sans-serif';
    const input = (ph, v) => { const i = document.createElement('input'); i.placeholder = ph; i.value = v || ''; i.autocomplete = 'off';
      i.style.cssText = 'width:100%;box-sizing:border-box;margin:6px 0;padding:9px;background:#26352b;color:#fff;border:1px solid #8a967f;border-radius:8px'; return i; };
    const btn = t => { const b = document.createElement('button'); b.type = 'button'; b.textContent = t;
      b.style.cssText = 'margin:10px 0 0 8px;padding:8px 14px;border:1px solid #d4af37;border-radius:8px;background:#2e4835;color:#fff;cursor:pointer'; return b; };
    const h = document.createElement('h3'); h.style.cssText = 'margin:0 0 8px;font-size:18px;font-weight:700;color:#d4af37'; const p = document.createElement('p'); const err = document.createElement('p'); err.style.color = '#e07a6a';
    d.append(h, p);
    if (conf) {
      h.textContent = 'مربوط بالسحابة';
      p.textContent = `هذا الجهاز «${conf.name}» يرسل مبيعاته إلى ${conf.hub}. ` + (last.ok ? `آخر إرسال قبل ${ago(last.ok)}.` : '');
      const now = btn('أرسل الآن'), off = btn('فك الربط من هذا الجهاز'), close = btn('إغلاق');
      now.onclick = () => { root.rizqCloudSyncNow(); d.close(); };
      const pin = input('رمز المالك (لفك الربط)'); pin.type = 'password'; pin.inputMode = 'numeric';
      off.onclick = async () => { err.textContent = '';
        try { needOwner(pin.value); } catch (e) { err.textContent = e.message; return; } finally { pin.value = ''; }
        if (!confirm('فك الربط؟ يتوقف الإرسال للمالك. بيانات الكاشير تبقى كما هي.')) return;
        await saveState(conf.device_id, null); saveConf(null); state = null; paint(); d.close(); };
      close.onclick = () => d.close();
      d.append(pin, err, now, off, close);
    } else {
      h.textContent = 'ربط هذا الجهاز بالمالك';
      p.textContent = 'اطلب من المالك «ربط جهاز جديد» من لوحته، والصق الرابط هنا. بعدها يشوف مبيعات هذا الجهاز مباشرة من جواله، والبيع يستمر حتى بدون إنترنت.';
      const link = input('https://…/#pair=XXXX-XXXX', (location.hash.match(/pair=([A-Za-z0-9-]+)/) || [])[0] ? location.href : '');
      const name = input('اسم الجهاز، مثال: فرع جدة');
      const pin = input('رمز المالك على هذا الكاشير'); pin.type = 'password'; pin.inputMode = 'numeric';
      const ok = btn('ربط'), cancel = btn('لاحقًا');
      ok.onclick = async () => { ok.disabled = true; err.textContent = '';
        try { await pair(link.value, name.value.trim(), pin.value); history.replaceState(null, '', location.pathname); d.close(); }
        catch (e) { err.textContent = e.message; ok.disabled = false; } finally { pin.value = ''; } };
      cancel.onclick = () => d.close();
      d.append(link, name, pin, err, ok, cancel);
    }
    d.addEventListener('close', () => d.remove(), {once: true});
    document.body.appendChild(d); d.showModal();
  }
  chip.onclick = dialog;

  function boot() {
    document.body.appendChild(chip); paint();
    if (!conf && /pair=/.test(location.hash)) dialog();
    else if (conf) schedule(1500);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
  window.addEventListener('online', () => schedule(300));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) schedule(300); });
})(typeof window !== 'undefined' ? window : globalThis);
