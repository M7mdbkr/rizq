/* Run the actual onboarding script with browser API doubles, without a web server. */
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, '../web/setup.js'), 'utf8');
const entry = fs.readFileSync(path.join(__dirname, '../web/setup-entry.js'), 'utf8');
const flush = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setImmediate(resolve)); };

function browser({ health = true, database = true, disk = true, save = true } = {}) {
  const elements = new Map(), values = new Map(), classes = new Set(), visits = [];
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      id, textContent: '', dataset: {}, hidden: false, disabled: false, attrs: {},
      setAttribute(key, value) { this.attrs[key] = value; },
      removeAttribute(key) { delete this.attrs[key]; },
      focus() { this.focused = true; }
    });
    return elements.get(id);
  };
  const themes = ['light', 'dark'].map(value => Object.assign(element(value), { dataset: { theme: value } }));
  const steps = [0, 1, 2].map(value => element('nav-' + value));
  const platforms = ['mac', 'windows'].map(value => Object.assign(element(value), { dataset: { platform: value } }));
  const document = {
    getElementById: element,
    documentElement: { classList: { toggle(name, active) { active ? classes.add(name) : classes.delete(name); } } },
    querySelector: element,
    querySelectorAll(selector) { return selector === '[data-theme]' ? themes : selector === '[data-platform]' ? platforms : steps; }
  };
  const indexedDB = {
    deletes: [],
    deleteDatabase(name) { this.deletes.push(name); },
    open() {
      const request = {};
      queueMicrotask(() => {
        if (!disk) { request.onerror(); return; }
        request.result = {
          createObjectStore() {}, close() {},
          transaction(_name, mode) {
            const transaction = {
              objectStore() { return {
                put() { queueMicrotask(() => transaction.oncomplete()); },
                get() { const read = { result: 'ready' }; queueMicrotask(() => read.onsuccess()); return read; }
              }; }
            };
            return transaction;
          }
        };
        request.onupgradeneeded(); request.onsuccess();
      });
      return request;
    }
  };
  const context = {
    document, indexedDB, console, setTimeout, clearTimeout, AbortController, Math, Date,
    matchMedia: () => ({ matches: true }),
    localStorage: { getItem: key => values.get(key) || null, setItem(key, value) { if (!save) throw Error('blocked'); values.set(key, value); } },
    location: { assign: url => visits.push(url) },
    navigator: { clipboard: { writeText: async text => { context.copied = text; } } },
    fetch: async () => { if (!health) throw Error('offline'); return { ok: true, json: async () => ({ ok: true, database: { ready: database } }) }; }
  };
  vm.runInNewContext(script, context);
  return { element, values, visits, themes, platforms, context };
}

test('successful setup persists the chosen theme and opens the cashier', async () => {
  const b = browser();
  b.element('next').onclick(); await flush();
  assert.equal(b.element('check-storage').dataset.state, 'ok');
  assert.equal(b.element('next').disabled, false);
  b.element('next').onclick();
  b.themes[1].onclick();
  b.element('next').onclick();
  assert.equal(b.values.get('rizq-theme'), 'dark');
  assert.equal(b.values.get('rizq-setup-v1'), 'complete');
  assert.deepEqual(b.visits, ['/pos/']);
});

for (const [name, options] of [['server unavailable', { health: false }], ['database invalid', { database: false }], ['storage blocked', { disk: false }]]) {
  test('setup blocks completion when ' + name, async () => {
    const b = browser(options);
    b.element('next').onclick(); await flush();
    assert.equal(b.element('next').disabled, true);
    assert.equal(b.element('retry-checks').hidden, false);
    b.element('next').onclick();
    assert.deepEqual(b.visits, []);
    assert.equal(b.values.has('rizq-setup-v1'), false);
  });
}

test('a failed preference save keeps the user on setup with an explanation', async () => {
  const b = browser({ save: false });
  b.element('next').onclick(); await flush();
  b.element('next').onclick(); b.element('next').onclick();
  assert.deepEqual(b.visits, []);
  assert.match(b.element('setup-status').textContent, /تعذر/);
});

test('Windows commands and the clipboard use the same selected instructions', async () => {
  const b = browser();
  b.platforms[1].onclick(); await b.element('copy-command').onclick();
  assert.match(b.context.copied, /py -3 -m rizq_agent/);
  assert.doesNotMatch(b.context.copied, /python3 -m/);
});

test('readiness checks can be retried after restoring the server', async () => {
  const b = browser({ health: false });
  b.element('next').onclick(); await flush();
  b.context.fetch = async () => ({ ok: true, json: async () => ({ ok: true, database: { ready: true } }) });
  await b.element('retry-checks').onclick();
  assert.equal(b.element('next').disabled, false);
});

test('setup entry preserves existing databases, users and completed setup', async () => {
  for (const [saved, databases, expected] of [
    [{}, [], ['/setup/']], [{}, [{ name: 'rizq-pos' }], []],
    [{ 'rizq-user': 'owner' }, [], []], [{ 'rizq-setup-v1': 'complete' }, [], []]
  ]) {
    const visits = [];
    vm.runInNewContext(entry, {
      window: {},
      localStorage: { getItem: key => saved[key] },
      indexedDB: { databases: async () => databases },
      location: { replace: value => visits.push(value) }
    });
    await flush(); assert.deepEqual(visits, expected);
  }
});

test('a browser without database enumeration is left on the cashier', () => {
  const visits = [];
  vm.runInNewContext(entry, {
    window: {},
    localStorage: { getItem: () => null }, indexedDB: {},
    location: { replace: value => visits.push(value) }
  });
  assert.deepEqual(visits, []);
});
