"""The device half of Rizq Cloud, run for real: the patched POS bundle's table reader and
web/pos-cloud.js under Node, syncing a real SQLite till to a live hub over HTTP. The owner's
figures must then equal the shop's own verified skills on the same database."""
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest

from rizq_agent import cloud, skills

ROOT = pathlib.Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "rizq-pos/assets/index-c3uFjRpt.js"
POS_CLOUD = ROOT / "agent/runtime/web/pos-cloud.js"
FIXTURE = ROOT / "agent/runtime/fixtures/rizq_dev.sqlite"

HARNESS = r"""
const fs = require('fs');
const {DatabaseSync} = require('node:sqlite');
const [hub, code, dbPath, bundlePath, cloudPath] = process.argv.slice(-5);
const src = fs.readFileSync(bundlePath, 'utf8');
const start = src.indexOf('window.rizqTableRows=');
const endMark = 'catch(e){return null}}';
if (start < 0) throw new Error('bundle is missing the cloud patch (tools/pos_patches/patch_cloud_rows.py)');
const readerSrc = src.slice(start, src.indexOf(endMark, start) + endMark.length);

const db = new DatabaseSync(dbPath);
const F = {exec(sql) { const rows = db.prepare(sql).all(); return rows.length ? [{values: rows.map(r => Object.values(r))}] : []; },
           run() { throw new Error('the reader must never write'); }};
const window = {};
new Function('window', 'F', readerSrc)(window, F);
const {diff, parsePairLink, ownerPinOk, allowedHub} = require(cloudPath);
const read = n => window.rizqTableRows(n);

async function post(path, body, token) {
  const r = await fetch(hub + path, {method: 'POST', headers: {'Content-Type': 'application/json', ...(token ? {Authorization: 'Bearer ' + token} : {})}, body: JSON.stringify(body)});
  const out = await r.json(); if (!r.ok) throw new Error(r.status + ' ' + JSON.stringify(out)); return out;
}

(async () => {
  const out = {};
  out.pin = [ownerPinOk(read, '12345678'), ownerPinOk(read, '11112222'), ownerPinOk(read, ''), ownerPinOk(() => null, '12345678')];
  out.hubs = [allowedHub('https://evil.example', 'https://rizq.shop', true), allowedHub('https://rizq.shop', 'https://rizq.shop', true), allowedHub('https://rizq.shop', 'http://127.0.0.1:8000', false)];
  out.injection = [read('orders"; DROP TABLE orders; --'), read('sqlite_master'), read('no_such_table')];
  const link = parsePairLink(hub + '/#pair=' + code);
  out.parsed = link;
  out.bareCode = parsePairLink(code.replace('-', ' ').toLowerCase(), hub);
  const dev = await post('/cloud/api/pair/claim', {code: link.code, name: 'فرع الدمام'});

  let state = null;
  const push = async () => {
    const d = diff(read, state);
    const res = await post('/cloud/api/sync', d.payload, dev.token);
    state = {...d.next, rev: res.rev};
    return {changes: d.changes, bytes: JSON.stringify(d.payload).length, rev: res.rev, full: !!d.payload.full,
            tables: Object.keys(d.payload.tables), pins: (d.payload.tables.users || {upsert: []}).upsert.map(r => r[3])};
  };
  out.first = await push();
  out.idle = await push();

  // a new sale on the till: one order, one line, one stock movement
  const [o] = db.prepare("SELECT * FROM orders WHERE status='completed' ORDER BY created_at DESC LIMIT 1").all();
  db.prepare("INSERT INTO orders (id,customer_name,customer_phone,total,discount_amount,vat_amount,final_total,payment_method,status,created_at,staff_id,order_type) VALUES ('ord_node_1','','',200,0,30,230,'cash','completed',?, 'user_staff1','takeaway')").run(o.created_at);
  db.prepare("INSERT INTO order_items (id,order_id,product_id,quantity,unit_price,total,name) SELECT 'oi_node_1','ord_node_1',id,2,100,200,name_ar FROM products LIMIT 1").run();
  db.prepare("UPDATE products SET stock = stock - 2 WHERE id = (SELECT id FROM products LIMIT 1)").run();
  out.sale = await push();

  // an order is cancelled and a discount code is deleted
  db.prepare("UPDATE orders SET status='cancelled' WHERE id=?").run(o.id);
  db.prepare("DELETE FROM discount_codes WHERE id = (SELECT id FROM discount_codes LIMIT 1)").run();
  out.edit = await push();
  out.devId = dev.device_id;
  console.log(JSON.stringify(out));
})().catch(e => console.log(JSON.stringify({error: String(e.stack || e)})));
"""


@unittest.skipUnless(shutil.which("node"), "node is required to run the device code")
class CloudDeviceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["RIZQ_CLOUD_QUIET"] = "1"
        cls.tmp = tempfile.mkdtemp()
        cls.db = os.path.join(cls.tmp, "till.sqlite")
        shutil.copy(FIXTURE, cls.db)
        cls.hub = cloud.Hub(os.path.join(cls.tmp, "hub"))
        cls.key = cls.hub.init_owner()
        cls.server = cloud.make_server(cls.hub, "127.0.0.1", 0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        code = cls.hub.new_pairing_code()["code"]
        run = subprocess.run([shutil.which("node"), "--no-warnings", "-e", HARNESS, "--",
                              base, code, cls.db, str(BUNDLE), str(POS_CLOUD)],
                             capture_output=True, text=True, timeout=120)
        lines = [line for line in run.stdout.splitlines() if line.startswith("{")]
        if not lines:
            raise AssertionError(run.stdout + run.stderr)
        cls.out = json.loads(lines[-1])
        if "error" in cls.out:
            raise AssertionError(cls.out["error"])
        cls.clock, skills.CLOCK = skills.CLOCK, "latest"

    @classmethod
    def tearDownClass(cls):
        skills.CLOCK = cls.clock
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_reader_cannot_be_turned_into_sql(self):
        self.assertEqual(self.out["injection"], [None, None, None])

    def test_only_the_owner_pin_can_pair_the_till(self):
        # owner PIN yes; a cashier's PIN, an empty PIN, or a till not loaded yet: no
        self.assertEqual(self.out["pin"], [True, False, False, False])

    def test_a_till_installed_from_a_hub_reports_only_to_that_hub(self):
        self.assertEqual(self.out["hubs"], [False, True, True])

    def test_pairing_links_and_bare_codes_both_work(self):
        self.assertEqual(self.out["parsed"]["code"], self.out["bareCode"]["code"])
        self.assertTrue(self.out["parsed"]["hub"].startswith("http://127.0.0.1:"))

    def test_first_push_is_full_and_pins_are_blank_before_leaving_the_device(self):
        first = self.out["first"]
        self.assertTrue(first["full"])
        self.assertNotIn("rizq_meta", first["tables"])
        self.assertEqual(set(first["pins"]), {""})

    def test_an_idle_till_sends_only_a_heartbeat(self):
        idle = self.out["idle"]
        self.assertEqual((idle["changes"], idle["tables"], idle["rev"]), (0, [], self.out["first"]["rev"]))
        self.assertLess(idle["bytes"], 100)

    def test_a_sale_sends_only_the_rows_it_touched(self):
        sale = self.out["sale"]
        self.assertEqual(sale["changes"], 3)
        self.assertEqual(sorted(sale["tables"]), ["order_items", "orders", "products"])
        self.assertLess(sale["bytes"] * 50, self.out["first"]["bytes"])     # a few hundred bytes, not the database
        edit = self.out["edit"]
        self.assertEqual((edit["changes"], sorted(edit["tables"])), (2, ["discount_codes", "orders"]))

    def test_owner_sees_exactly_what_the_till_has(self):
        till = sqlite3.connect(self.db)
        till.row_factory = sqlite3.Row
        figures = cloud._device_figures(self.hub.replica_path(self.out["devId"]))
        for days, key in ((1, "today"), (7, "week")):
            local = skills.run(till, "sales_period", {"days": days})["value"]
            self.assertEqual(figures[key]["status"], "ok")
            for f in ("orders", "sales", "vat"):
                self.assertAlmostEqual(figures[key][f], local[f], places=2)
        self.assertEqual(figures["low_stock"], skills.run(till, "low_stock", {})["value"]["items"])
        rep = sqlite3.connect(self.hub.replica_path(self.out["devId"]))
        for t in cloud.TABLES:
            self.assertEqual(rep.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0],
                             till.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0], t)
        self.assertIn("ord_node_1", [o["id"] for o in figures["recent_orders"]])


if __name__ == "__main__":
    unittest.main()
