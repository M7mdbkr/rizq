/* Local onboarding only: never uploads a database or configures a paid provider. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const storage = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); return true; } catch { return false; } }
  };
  let step = 0, ready = false, checking = false;
  let theme = storage.get('rizq-theme') || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');

  function applyTheme(value) {
    theme = value === 'light' ? 'light' : 'dark';
    document.documentElement.classList.toggle('light', theme === 'light');
    document.documentElement.classList.toggle('dark', theme === 'dark');
    storage.set('rizq-theme', theme);
    document.querySelectorAll('[data-theme]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.theme === theme)));
    $('theme-toggle').setAttribute('aria-label', theme === 'dark' ? 'تفعيل المظهر النهاري' : 'تفعيل المظهر الليلي');
  }
  applyTheme(theme);
  $('theme-toggle').onclick = () => applyTheme(theme === 'dark' ? 'light' : 'dark');
  document.querySelectorAll('[data-theme]').forEach(button => { button.onclick = () => applyTheme(button.dataset.theme); });

  function status(id, state, message) {
    $(id).dataset.state = state;
    $(id).textContent = message;
  }

  function probeStorage() {
    return new Promise(resolve => {
      let finished = false, db;
      // Use a unique, empty database: never open or migrate the cashier database.
      const name = 'rizq-setup-check-' + Date.now() + '-' + Math.random().toString(36).slice(2);
      const finish = value => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        if (db) db.close();
        try { indexedDB.deleteDatabase(name); } catch { /* best-effort empty probe cleanup */ }
        resolve(value);
      };
      const timer = setTimeout(() => finish(false), 5000);
      try {
        const request = indexedDB.open(name, 1);
        request.onupgradeneeded = () => request.result.createObjectStore('probe');
        request.onerror = () => finish(false);
        request.onblocked = () => finish(false);
        request.onsuccess = () => {
          db = request.result;
          if (finished) { db.close(); indexedDB.deleteDatabase(name); return; }
          const transaction = db.transaction('probe', 'readwrite');
          transaction.objectStore('probe').put('ready', 'probe');
          transaction.oncomplete = () => {
            const read = db.transaction('probe', 'readonly').objectStore('probe').get('probe');
            read.onsuccess = () => finish(read.result === 'ready');
            read.onerror = () => finish(false);
          };
          transaction.onerror = transaction.onabort = () => finish(false);
        };
      } catch { finish(false); }
    });
  }

  async function checkReadiness() {
    if (checking) return;
    checking = true; ready = false;
    $('next').disabled = true;
    $('retry-checks').hidden = true;
    $('check-message').textContent = 'جارٍ التحقق من جاهزية الجهاز…';
    ['server', 'database', 'storage'].forEach(name => status('check-' + name, 'waiting', 'جارٍ الفحص…'));
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6000);
    const health = fetch('/api/health', { cache: 'no-store', signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error('unavailable'); return response.json(); })
      .catch(() => null).finally(() => clearTimeout(timer));
    const [result, stored] = await Promise.all([health, probeStorage()]);
    const alive = result?.ok === true, database = alive && result?.database?.ready === true;
    status('check-server', alive ? 'ok' : 'error', alive ? 'متصل ✓' : 'تعذر الاتصال');
    status('check-database', database ? 'ok' : 'error', database ? 'جاهزة ✓' : 'تحتاج مراجعة');
    status('check-storage', stored ? 'ok' : 'error', stored ? 'جاهز ✓' : 'غير متاح');
    ready = alive && database && stored;
    checking = false;
    if (step === 1) $('next').disabled = !ready;
    $('retry-checks').hidden = ready;
    $('check-message').textContent = ready
      ? 'كل الفحوصات مكتملة. نضبط المظهر ونبدأ.'
      : !alive ? 'تأكد أن خادم رزق يعمل، ثم أعد الفحص.'
      : !database ? 'قاعدة الخادم غير جاهزة. راجع ملفات المشروع وأعد تشغيل رزق.'
      : 'المتصفح لا يسمح بحفظ البيانات. جرّب نافذة عادية واسمح بالتخزين ثم أعد الفحص.';
  }

  function showStep(value) {
    step = value;
    for (let index = 0; index < 3; index++) $('step-' + index).hidden = index !== step;
    document.querySelectorAll('.setup-steps li').forEach((item, index) => {
      if (index === step) item.setAttribute('aria-current', 'step');
      else item.removeAttribute('aria-current');
    });
    $('step-label').textContent = ['الخطوة ١ من ٣', 'الخطوة ٢ من ٣', 'الخطوة ٣ من ٣'][step];
    $('back').hidden = step === 0;
    $('next').textContent = ['نبدأ الإعداد ←', 'متابعة ←', 'افتح الكاشير ←'][step];
    $('next').disabled = step === 1 && !ready;
    $('action-hint').textContent = ['بضع خطوات، وتبدأ.', 'بياناتك تبقى مثل ما هي.', 'كل شيء جاهز لأول طلب.'][step];
    document.querySelector('#step-' + step + ' h2').focus();
    if (step === 1) checkReadiness();
  }
  $('back').onclick = () => showStep(Math.max(0, step - 1));
  $('next').onclick = () => {
    if (step === 1 && !ready) return;
    if (step < 2) { showStep(step + 1); return; }
    if (!storage.set('rizq-setup-v1', 'complete')) {
      $('setup-status').textContent = 'تعذر حفظ الإعداد. اسمح بالتخزين في المتصفح ثم حاول مجددًا.';
      return;
    }
    location.assign('/pos/');
  };
  $('retry-checks').onclick = checkReadiness;
  document.querySelectorAll('[data-platform]').forEach(button => {
    button.onclick = () => {
      document.querySelectorAll('[data-platform]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
      $('install-command').textContent = 'git clone https://github.com/M7mdbkr/rizq.git\ncd rizq/agent/runtime\n'
        + (button.dataset.platform === 'windows' ? 'py -3' : 'python3') + ' -m rizq_agent web --port 8000';
      $('copy-command').textContent = 'نسخ الأوامر';
    };
  });
  $('copy-command').onclick = async () => {
    try {
      await navigator.clipboard.writeText($('install-command').textContent);
      $('copy-command').textContent = 'تم النسخ ✓';
    } catch {
      const range = document.createRange(); range.selectNodeContents($('install-command'));
      const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
      $('copy-command').textContent = 'تم تحديد الأوامر — انسخها يدويًا';
    }
  };
})();
