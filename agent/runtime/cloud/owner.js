/* Rizq owner dashboard: live figures from every paired device.

   The owner key arrives once in the URL fragment (#key=...), which browsers never send
   to a server. It is moved into localStorage on this device and wiped from the address
   bar. Everything a device sent (names, products, staff) is untrusted text, so it is
   only ever put on the page with textContent. */
(() => {
  const KEY = 'rizq-owner-key';
  const $ = id => document.getElementById(id);
  const num = new Intl.NumberFormat('ar-SA-u-nu-latn', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const int = new Intl.NumberFormat('ar-SA-u-nu-latn');
  const money = v => num.format(v || 0) + ' ر.س';
  const ORDER_TYPES = {dine_in: 'محلي', takeaway: 'سفري', delivery: 'توصيل'};
  let key = '', version = -1, data = null, clockSkew = 0, seenOrders = new Set(), firstPaint = true;

  try {
    const m = location.hash.match(/key=([A-Za-z0-9_\-]+)/);
    if (m) { localStorage.setItem(KEY, m[1]); history.replaceState(null, '', location.pathname); }
    key = localStorage.getItem(KEY) || '';
  } catch (e) {}

  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/owner/owner-sw.js', {scope: '/owner/'}).catch(() => {});

  async function api(path, body, signal) {
    const opts = {headers: {Authorization: 'Bearer ' + key}, signal, cache: 'no-store'};
    if (body !== undefined) { opts.method = 'POST'; opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    const r = await fetch(path, opts);
    const out = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(out.error || 'HTTP ' + r.status); e.status = r.status; throw e; }
    return out;
  }

  function setLive(state, text) { $('live').dataset.state = state; $('live-text').textContent = text; }

  function showLogin(message) {
    $('app').hidden = true; $('login').hidden = false;
    $('login-error').hidden = !message; $('login-error').textContent = message || '';
    setLive('offline', 'غير مسجّل');
  }

  $('login-form').addEventListener('submit', async e => {
    e.preventDefault();
    key = $('key').value.trim(); $('key').value = '';
    try { await api('/cloud/api/owner/check', {}); localStorage.setItem(KEY, key); start(); }
    catch (err) { showLogin(err.status === 401 ? 'المفتاح غير صحيح' : 'تعذر الاتصال: ' + err.message); }
  });

  // ------------------------------------------------------------------ rendering
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  function ago(ts) {
    if (!ts) return 'لم يتزامن بعد';
    const s = Math.max(0, Math.round(Date.now() / 1000 - clockSkew - ts));
    if (s < 60) return `آخر تحديث قبل ${s} ث`;
    if (s < 3600) return `آخر تحديث قبل ${Math.round(s / 60)} د`;
    if (s < 86400) return `آخر تحديث قبل ${Math.round(s / 3600)} س`;
    return `آخر تحديث قبل ${Math.round(s / 86400)} يوم`;
  }
  const online = d => d.last_seen && (Date.now() / 1000 - clockSkew - d.last_seen) < data.online_window;

  function setKpi(id, text) {
    const n = $(id);
    if (n.textContent !== text) { n.textContent = text; if (!firstPaint) { n.classList.remove('flash'); void n.offsetWidth; n.classList.add('flash'); } }
  }

  function list(ul, rows, empty) {
    ul.replaceChildren();
    if (!rows.length) { ul.append(el('li', 'none', empty)); return; }
    for (const [a, b] of rows) { const li = el('li'); li.append(el('span', '', a), el('span', '', b)); ul.append(li); }
  }

  function renderDevice(d) {
    const node = $('device-tpl').content.firstElementChild.cloneNode(true);
    node.dataset.id = d.id;
    node.classList.toggle('online', !!online(d));
    node.querySelector('.name').textContent = d.name;
    node.querySelector('.seen').textContent = (online(d) ? 'متصل · ' : 'غير متصل · ') + ago(d.last_seen);
    node.querySelector('.rename').onclick = () => rename(d);
    node.querySelector('.remove').onclick = () => remove(d);
    if (d.error) {      // one till's data could not be read: say so on its card only
      node.querySelector('.figures').replaceChildren(el('p', 'warn', d.error + '. باقي الأجهزة سليمة. افتح هذا الكاشير وتأكد من بياناته.'));
      node.querySelector('.cols').remove(); node.querySelector('.orders').previousElementSibling.remove(); node.querySelector('.orders').remove();
      node.querySelector('.badge').remove();
      return node;
    }
    if (!d.synced) {
      node.querySelector('.figures').replaceChildren(el('p', 'empty', 'مربوط، بانتظار أول مزامنة من الجهاز.'));
      node.querySelector('.cols').remove(); node.querySelector('.orders').previousElementSibling.remove(); node.querySelector('.orders').remove();
      node.querySelector('.badge').remove();
      return node;
    }
    const t = d.today || {}, w = d.week || {};
    const ok = t.status === 'ok' && w.status === 'ok';
    node.querySelector('.today').textContent = t.status === 'ok' ? money(t.sales) : '—';
    node.querySelector('.today-orders').textContent = t.status === 'ok' ? `${int.format(t.orders)} طلب` : '';
    node.querySelector('.week').textContent = w.status === 'ok' ? money(w.sales) : '—';
    node.querySelector('.week-orders').textContent = w.status === 'ok' ? `${int.format(w.orders)} طلب` : '';
    const badge = node.querySelector('.badge');
    badge.textContent = ok ? '✓ متحقق منه: حسبتين مستقلتين متطابقتين' : '⚠ الأرقام المخزّنة في هذا الجهاز ما تتطابق؛ راجعها من الكاشير قبل الاعتماد عليها';
    badge.classList.toggle('bad', !ok);
    const pname = id => (d.payment_names || {})[id] || id;
    list(node.querySelector('.payments'), (d.payments_today || []).map(p => [`${pname(p.method)} (${int.format(p.orders)})`, money(p.total)]), 'لا مبيعات اليوم');
    list(node.querySelector('.staff'), (d.staff_today || []).map(s => [`${s.name || '—'} (${int.format(s.orders)})`, money(s.total)]), 'لا مبيعات اليوم');
    list(node.querySelector('.low'), (d.low_stock || []).map(([n, s, m]) => [n, `${int.format(s)} / ${int.format(m)}`]), 'كل شيء متوفر');
    const ol = node.querySelector('.orders');
    for (const o of d.recent_orders || []) {
      const li = el('li', o.status === 'cancelled' ? 'cancelled' : '');
      if (!firstPaint && !seenOrders.has(d.id + o.id)) li.classList.add('new');
      seenOrders.add(d.id + o.id);
      const when = String(o.created_at || '').replace('T', ' ').slice(5, 16);
      li.append(el('time', '', when), el('span', 'items', (o.items || []).join('، ') || '—'), el('span', 'amount', money(o.final_total)));
      const meta = [pname(o.payment_method), ORDER_TYPES[o.order_type] || o.order_type, o.staff,
                    o.status === 'cancelled' ? 'ملغي' : o.status === 'pending' ? 'معلّق' : ''].filter(Boolean).join(' · ');
      li.append(el('span', 'meta', meta));
      ol.append(li);
    }
    if (!ol.children.length) ol.append(el('li', 'empty', 'لا طلبات بعد'));
    return node;
  }

  function render() {
    if (!data) return;
    const c = data.combined;
    setKpi('k-sales', money(c.sales_today));
    setKpi('k-orders', int.format(c.orders_today));
    setKpi('k-vat', money(c.vat_today));
    setKpi('k-devices', `${int.format(data.devices.filter(online).length)} من ${int.format(data.devices.length)}`);
    $('unverified').hidden = !c.unverified_devices.length;
    $('unverified').textContent = c.unverified_devices.length
      ? `لم تُحسب في المجموع لأن أرقامها ما تطابقت: ${c.unverified_devices.join('، ')}` : '';
    // Online devices first, then the most recently active: what the owner checks first.
    const order = [...data.devices].sort((a, b) => (online(b) ? 1 : 0) - (online(a) ? 1 : 0) || (b.last_seen || 0) - (a.last_seen || 0));
    $('devices').replaceChildren(...order.map(renderDevice));
    $('empty').hidden = data.devices.length > 0;
    firstPaint = false;
  }

  // ------------------------------------------------------------------ live loop
  let backoff = 2000, running = false;
  async function loop() {
    if (running) return; running = true;
    while (key) {
      try {
        const out = await api(`/cloud/api/overview?since=${version}&wait=${version < 0 ? 0 : 25}`);
        clockSkew = Date.now() / 1000 - out.now;
        if (out.version !== version || !data) { version = out.version; data = out; render(); }
        else { data.now = out.now; render(); }
        setLive('live', 'مباشر'); backoff = 2000;
      } catch (err) {
        if (err.status === 401) { localStorage.removeItem(KEY); key = ''; showLogin('انتهت صلاحية المفتاح أو تغيّر. ادخل من جديد.'); break; }
        setLive('offline', navigator.onLine === false ? 'لا يوجد إنترنت' : 'يعيد الاتصال…');
        await new Promise(r => setTimeout(r, backoff)); backoff = Math.min(backoff * 2, 30000);
      }
    }
    running = false;
  }
  setInterval(() => { if (data) document.querySelectorAll('.device').forEach(n => {
    const d = data.devices.find(x => x.id === n.dataset.id); if (!d) return;
    n.classList.toggle('online', !!online(d));
    n.querySelector('.seen').textContent = (online(d) ? 'متصل · ' : 'غير متصل · ') + ago(d.last_seen);
  }); }, 5000);
  window.addEventListener('online', () => { backoff = 500; });

  // ------------------------------------------------------------------ devices
  let expiryTimer = null;
  $('add-device').onclick = async () => {
    try {
      const out = await api('/cloud/api/pair/new', {});
      const link = `${location.origin}/#pair=${out.code}`;
      $('pair-code').textContent = out.code;
      $('pair-link').value = link;
      const until = Date.now() + out.expires_in * 1000;
      clearInterval(expiryTimer);
      const tick = () => { const s = Math.max(0, Math.round((until - Date.now()) / 1000));
        $('pair-expiry').textContent = s ? `ينتهي بعد ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : 'انتهى الرمز؛ اطلب رمزًا جديدًا.'; };
      tick(); expiryTimer = setInterval(tick, 1000);
      $('pair-share').hidden = !navigator.share;
      $('pair-dialog').showModal();
    } catch (err) { alert('تعذر إنشاء رمز: ' + err.message); }
  };
  $('pair-close').onclick = () => { clearInterval(expiryTimer); $('pair-dialog').close(); };
  $('pair-copy').onclick = async () => { try { await navigator.clipboard.writeText($('pair-link').value); $('pair-copy').textContent = 'تم النسخ'; } catch (e) { $('pair-link').select(); } };
  $('pair-share').onclick = () => navigator.share({title: 'ربط جهاز رزق', text: 'افتح الرابط لتثبيت كاشير رزق وربطه:', url: $('pair-link').value}).catch(() => {});

  async function rename(d) {
    const name = prompt('اسم الجهاز (مثال: فرع جدة)', d.name);
    if (!name || name === d.name) return;
    try { await api('/cloud/api/owner/device/rename', {device_id: d.id, name}); } catch (err) { alert(err.message); }
  }
  async function remove(d) {
    if (!confirm(`إلغاء ربط «${d.name}»؟ تُحذف نسخته من السحابة ويتوقف عن الإرسال. بيانات الكاشير نفسه ما تتأثر.`)) return;
    try { await api('/cloud/api/owner/device/remove', {device_id: d.id}); } catch (err) { alert(err.message); }
  }

  function start() { $('login').hidden = true; $('app').hidden = false; loop(); }
  if (key) start(); else showLogin();
})();
