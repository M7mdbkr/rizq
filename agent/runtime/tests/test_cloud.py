"""Rizq Cloud hub: pairing, delta sync, the owner's live view -- over real HTTP."""
import gzip
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from rizq_agent import cloud, skills

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "rizq_dev.sqlite")
os.environ.setdefault("RIZQ_CLOUD_QUIET", "1")


def table_payload(db_path, tables=cloud.TABLES):
    """What a device sends on a full sync: every row of every allowed table."""
    db = sqlite3.connect(db_path)
    out = {}
    for t in tables:
        info = db.execute(f'PRAGMA table_info("{t}")').fetchall()
        if not info:
            continue
        cols = [r[1] for r in info]
        pk = [r[1] for r in info if r[5]][0]
        out[t] = {"pk": pk, "columns": cols,
                  "upsert": [list(r) for r in db.execute(f'SELECT * FROM "{t}"')], "delete": []}
    db.close()
    return out


class Client:
    def __init__(self, base):
        self.base = base

    def call(self, method, path, body=None, token="", gz=False, headers=None):
        data = None
        h = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
            if gz:
                data = gzip.compress(data)
                h["Content-Encoding"] = "gzip"
        if token:
            h["Authorization"] = "Bearer " + token
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw), r.headers
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw), e.headers
            except ValueError:
                return e.code, raw, e.headers


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.hub = cloud.Hub(self.dir)
        self.key = self.hub.init_owner()
        self.server = cloud.make_server(self.hub, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.server.server_address[1]}")
        self.clock = skills.CLOCK
        skills.CLOCK = "latest"         # the fixture is frozen in October 2026

    def tearDown(self):
        skills.CLOCK = self.clock
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def pair(self, name="فرع جدة"):
        s, code, _ = self.c.call("POST", "/cloud/api/pair/new", {}, token=self.key)
        self.assertEqual(s, 200)
        s, dev, _ = self.c.call("POST", "/cloud/api/pair/claim", {"code": code["code"], "name": name})
        self.assertEqual(s, 200, dev)
        return dev

    def full_sync(self, dev, db=FIXTURE, gz=True):
        s, out, _ = self.c.call("POST", "/cloud/api/sync",
                                {"full": True, "tables": table_payload(db)}, token=dev["token"], gz=gz)
        self.assertEqual(s, 200, out)
        return out

    def overview(self, **q):
        qs = "&".join(f"{k}={v}" for k, v in q.items())
        s, out, _ = self.c.call("GET", "/cloud/api/overview" + ("?" + qs if qs else ""), token=self.key)
        self.assertEqual(s, 200, out)
        return out

    # ------------------------------------------------------------------ owner + pairing
    def test_owner_key_is_shown_once_and_stored_hashed(self):
        self.assertIsNone(self.hub.init_owner())
        raw = open(os.path.join(self.dir, "hub.sqlite"), "rb").read()
        self.assertNotIn(self.key.encode(), raw)

    def test_owner_routes_need_the_owner_key(self):
        for token in ("", "rzo_wrong", self.pair()["token"]):
            s, out, _ = self.c.call("GET", "/cloud/api/overview", token=token)
            self.assertEqual(s, 401, token)
            s, _, _ = self.c.call("POST", "/cloud/api/pair/new", {}, token=token)
            self.assertEqual(s, 401)

    def test_pairing_code_is_single_use(self):
        s, code, _ = self.c.call("POST", "/cloud/api/pair/new", {}, token=self.key)
        self.assertRegex(code["code"], r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        s1, _, _ = self.c.call("POST", "/cloud/api/pair/claim", {"code": code["code"].lower().replace("-", " ")})
        s2, out, _ = self.c.call("POST", "/cloud/api/pair/claim", {"code": code["code"]})
        self.assertEqual((s1, s2, out["code"]), (200, 403, "bad_code"))

    def test_pairing_code_expires(self):
        code = self.hub.new_pairing_code()["code"]
        with sqlite3.connect(os.path.join(self.dir, "hub.sqlite")) as db:
            db.execute("UPDATE pairing SET expires = 0")
        s, out, _ = self.c.call("POST", "/cloud/api/pair/claim", {"code": code})
        self.assertEqual(s, 403)

    def test_guessing_codes_is_rate_limited(self):
        statuses = [self.c.call("POST", "/cloud/api/pair/claim", {"code": f"AAAA-AAA{i % 9 + 1}"})[0]
                    for i in range(12)]
        self.assertIn(429, statuses)
        self.assertNotIn(200, statuses)

    def test_removed_device_can_no_longer_sync(self):
        dev = self.pair()
        self.full_sync(dev)
        s, _, _ = self.c.call("POST", "/cloud/api/owner/device/remove", {"device_id": dev["device_id"]}, token=self.key)
        self.assertEqual(s, 200)
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "tables": {}}, token=dev["token"])
        self.assertEqual(s, 401)
        self.assertEqual(self.overview()["devices"], [])

    # ------------------------------------------------------------------ sync
    def test_full_sync_gives_the_owner_the_same_verified_figures_as_the_shop(self):
        dev = self.pair()
        self.full_sync(dev)
        ov = self.overview()
        d = ov["devices"][0]
        shop = sqlite3.connect(FIXTURE)
        shop.row_factory = sqlite3.Row
        for days, key in ((1, "today"), (7, "week")):
            local = skills.run(shop, "sales_period", {"days": days})
            self.assertEqual(local["status"], "ok")
            self.assertEqual(d[key]["status"], "ok")
            for f in ("orders", "sales", "vat"):
                self.assertAlmostEqual(d[key][f], local["value"][f], places=2)
        low = skills.run(shop, "low_stock", {})["value"]["items"]
        self.assertEqual(d["low_stock"], low)
        self.assertEqual(ov["combined"]["sales_today"], d["today"]["sales"])
        self.assertEqual(len(d["recent_orders"]), 15)
        self.assertTrue(all(o["items"] for o in d["recent_orders"]))
        self.assertEqual(d["counts"]["orders"], 477)
        self.assertEqual(d["name"], "فرع جدة")

    def test_pins_never_reach_the_cloud(self):
        dev = self.pair()
        self.full_sync(dev, gz=False)
        rep = sqlite3.connect(os.path.join(self.dir, "replicas", dev["device_id"] + ".sqlite"))
        self.assertEqual({r[0] for r in rep.execute("SELECT pin FROM users")}, {""})
        pins = {r[0] for r in sqlite3.connect(FIXTURE).execute("SELECT pin FROM users")}
        for f in os.listdir(os.path.join(self.dir, "replicas")):
            data = open(os.path.join(self.dir, "replicas", f), "rb").read()
            for pin in pins:
                self.assertNotIn(pin.encode(), data)

    def test_delta_sync_applies_new_sale_change_and_delete(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        before = self.overview()["devices"][0]
        order = ["o_cloud_1", "", "", 100.0, 0, 15.0, 115.0, "cash", "completed",
                 before["recent_orders"][0]["created_at"], "user_staff1", "takeaway", "", ""]
        cols = [r[1] for r in sqlite3.connect(FIXTURE).execute("PRAGMA table_info(orders)")]
        self.assertEqual(len(cols), len(order))
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": rev, "tables": {
            "orders": {"pk": "id", "columns": cols, "upsert": [order], "delete": []}}}, token=dev["token"])
        self.assertEqual(s, 200, out)
        after = self.overview()["devices"][0]
        self.assertEqual(after["today"]["orders"], before["today"]["orders"] + 1)
        self.assertAlmostEqual(after["today"]["sales"], before["today"]["sales"] + 115.0, places=2)
        self.assertEqual(after["recent_orders"][0]["id"], "o_cloud_1")
        self.assertEqual(after["recent_orders"][0]["staff"], "أحمد - كاشير")
        s, out2, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": out["rev"], "tables": {
            "orders": {"pk": "id", "columns": cols, "upsert": [], "delete": ["o_cloud_1"]}}}, token=dev["token"])
        self.assertEqual(s, 200)
        self.assertEqual(self.overview()["devices"][0]["today"], before["today"])

    def test_heartbeat_without_changes_keeps_the_revision(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": rev, "tables": {}}, token=dev["token"])
        self.assertEqual((s, out["rev"]), (200, rev))
        self.assertGreater(self.overview()["devices"][0]["last_seen"], time.time() - 5)

    def test_a_stale_revision_asks_for_a_full_resend(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": rev - 1, "tables": {}}, token=dev["token"])
        self.assertEqual((s, out["code"]), (409, "resync"))

    def test_only_business_tables_and_safe_names_are_accepted(self):
        dev = self.pair()
        bad = [
            {"rizq_meta": {"pk": "key", "columns": ["key", "value"], "upsert": [["a", "b"]]}},
            {"sqlite_master": {"pk": "name", "columns": ["name"], "upsert": [["x"]]}},
            {"orders": {"pk": "id", "columns": ["id", 'x"); DROP TABLE orders; --'], "upsert": [["1", "2"]]}},
            {"orders": {"pk": "nope", "columns": ["id"], "upsert": [["1"]]}},
            {"orders": {"pk": "id", "columns": ["id", "total"], "upsert": [["1"]]}},
            {"orders": {"pk": "id", "columns": ["id"], "upsert": [[{"nested": 1}]]}},
        ]
        for tables in bad:
            s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "tables": tables}, token=dev["token"])
            self.assertEqual(s, 400, tables)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "replicas", dev["device_id"] + ".sqlite")))

    def test_a_failed_full_sync_keeps_the_previous_replica(self):
        dev = self.pair()
        self.full_sync(dev)
        tables = table_payload(FIXTURE)
        tables["orders"]["upsert"].append(["short"])
        s, _, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "tables": tables}, token=dev["token"], gz=True)
        self.assertEqual(s, 400)
        self.assertEqual(self.overview()["devices"][0]["counts"]["orders"], 477)

    def test_oversized_and_broken_bodies_are_refused(self):
        dev = self.pair()
        s, _, _ = self.c.call("POST", "/cloud/api/sync", None, token=dev["token"],
                              headers={"Content-Length": str(cloud.MAX_BODY + 1)})
        self.assertIn(s, (413, 400))
        req = urllib.request.Request(self.c.base + "/cloud/api/sync", data=b"not gzip", method="POST",
                                     headers={"Authorization": "Bearer " + dev["token"], "Content-Encoding": "gzip"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 400)

    def test_two_devices_are_kept_apart_and_combined(self):
        a, b = self.pair("الرياض"), self.pair("جدة")
        self.full_sync(a)
        self.full_sync(b, os.path.join(os.path.dirname(FIXTURE), "rizq_heldout.sqlite"))
        ov = self.overview()
        self.assertEqual([d["name"] for d in ov["devices"]], ["الرياض", "جدة"])
        self.assertAlmostEqual(ov["combined"]["sales_today"],
                               sum(d["today"]["sales"] for d in ov["devices"]), places=2)
        self.assertEqual(ov["combined"]["orders_today"], sum(d["today"]["orders"] for d in ov["devices"]))

    # ------------------------------------------------------------------ review fixes
    def test_one_broken_till_does_not_blank_the_dashboard(self):
        good, bad = self.pair("سليم"), self.pair("معطوب")
        self.full_sync(good)
        tables = table_payload(FIXTURE)
        stock_at = tables["products"]["columns"].index("stock")
        for row in tables["products"]["upsert"]:
            row[stock_at] = None                            # a checker comparing None >= int
        del tables["orders"]["upsert"][0]                   # and an order table missing a column:
        cols = tables["orders"]["columns"]
        drop = cols.index("final_total")
        tables["orders"] = {"pk": "id", "columns": cols[:drop] + cols[drop + 1:],
                            "upsert": [r[:drop] + r[drop + 1:] for r in tables["orders"]["upsert"]], "delete": []}
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "tables": tables}, token=bad["token"], gz=True)
        self.assertEqual(s, 200, out)
        ov = self.overview()                                # must not be a 500
        by = {d["name"]: d for d in ov["devices"]}
        self.assertEqual(by["سليم"]["today"]["status"], "ok")
        self.assertTrue(by["معطوب"].get("error") or by["معطوب"]["today"]["status"] != "ok")
        self.assertEqual(ov["combined"]["sales_today"], by["سليم"]["today"]["sales"])
        self.assertIn("معطوب", ov["combined"]["unverified_devices"])

    def test_today_rolls_over_at_midnight_without_any_sync(self):
        dev = self.pair()
        self.full_sync(dev)
        calls = []
        real = cloud._device_figures
        cloud._device_figures = lambda path: calls.append(path) or real(path)
        day = ["2026-12-15"]
        old_key = cloud._day_key
        cloud._day_key = lambda: day[0]
        try:
            self.overview(); self.overview()
            self.assertEqual(len(calls), 1)                 # cached within the day
            day[0] = "2026-12-16"
            self.overview()
            self.assertEqual(len(calls), 2)                 # recomputed for the new day
        finally:
            cloud._device_figures, cloud._day_key = real, old_key

    def test_a_lost_replica_forces_a_full_resend(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        os.remove(os.path.join(self.dir, "replicas", dev["device_id"] + ".sqlite"))
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": rev, "tables": {}}, token=dev["token"])
        self.assertEqual((s, out["code"]), (409, "resync"))

    def test_heartbeats_do_not_wake_the_owner_but_keep_presence_fresh(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        before = self.overview()
        time.sleep(0.05)
        self.c.call("POST", "/cloud/api/sync", {"base_rev": rev, "tables": {}}, token=dev["token"])
        after = self.overview()
        self.assertEqual(after["version"], before["version"])
        self.assertGreater(after["devices"][0]["last_seen"], before["devices"][0]["last_seen"])

    def test_a_full_copy_in_chunks_is_shown_only_when_complete(self):
        dev = self.pair()
        tables = table_payload(FIXTURE)
        first = {k: tables[k] for k in list(tables)[:5]}
        rest = {k: tables[k] for k in list(tables)[5:]}
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "chunk": 0, "final": False, "tables": first}, token=dev["token"], gz=True)
        self.assertEqual((s, out["next_chunk"], out["rev"]), (200, 1, 0))
        self.assertFalse(self.overview()["devices"][0]["synced"])           # nothing half-built is shown
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "chunk": 2, "final": True, "tables": rest}, token=dev["token"], gz=True)
        self.assertEqual((s, out["code"]), (409, "resync"))                  # a skipped chunk restarts
        for i, part in enumerate((first, rest)):
            s, out, _ = self.c.call("POST", "/cloud/api/sync", {"full": True, "chunk": i, "final": i == 1, "tables": part}, token=dev["token"], gz=True)
            self.assertEqual(s, 200, out)
        d = self.overview()["devices"][0]
        self.assertEqual((d["counts"]["orders"], d["counts"]["order_items"], d["rev"]), (477, 1199, 1))

    def test_long_text_is_cut_not_refused_but_long_keys_are(self):
        dev = self.pair()
        rev = self.full_sync(dev)["rev"]
        cols = ["phone", "name", "notes"]
        long = "ن" * (cloud.MAX_TEXT + 50)
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": rev, "tables": {"customers": {
            "pk": "phone", "columns": cols, "upsert": [["0500000001", "طويل", long]], "delete": []}}}, token=dev["token"], gz=True)
        self.assertEqual(s, 200, out)
        rep = sqlite3.connect(os.path.join(self.dir, "replicas", dev["device_id"] + ".sqlite"))
        self.assertEqual(len(rep.execute("SELECT notes FROM customers WHERE phone='0500000001'").fetchone()[0]), cloud.MAX_TEXT)
        s, out, _ = self.c.call("POST", "/cloud/api/sync", {"base_rev": out["rev"], "tables": {"customers": {
            "pk": "phone", "columns": cols, "upsert": [[long, "x", ""]], "delete": []}}}, token=dev["token"], gz=True)
        self.assertEqual(s, 400)

    def test_a_bad_content_length_is_a_400_not_a_crash(self):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        conn.putrequest("POST", "/cloud/api/sync")
        conn.putheader("Content-Length", "abc")
        conn.putheader("Authorization", "Bearer " + self.pair()["token"])
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)

    def test_strangers_cannot_lock_the_owner_out_of_pairing(self):
        for ip in range(10):                                # many addresses, all guessing wrong
            for _ in range(10):
                with self.assertRaises(cloud.CloudError):
                    self.hub.claim("AAAA-AAAA", "x", f"10.0.0.{ip}")
        code = self.hub.new_pairing_code()["code"]
        self.assertTrue(self.hub.claim(code, "المالك", "10.9.9.9")["token"].startswith("rzd_"))

    # ------------------------------------------------------------------ live
    def test_long_poll_wakes_when_a_device_syncs(self):
        dev = self.pair()
        v = self.overview()["version"]
        got = {}

        def wait():
            t = time.time()
            got["ov"] = self.overview(since=v, wait=20)
            got["took"] = time.time() - t

        th = threading.Thread(target=wait)
        th.start()
        time.sleep(0.4)
        self.full_sync(dev)
        th.join(25)
        self.assertGreater(got["ov"]["version"], v)
        self.assertLess(got["took"], 10)
        self.assertTrue(got["ov"]["devices"][0]["synced"])

    def test_long_poll_returns_after_its_timeout_without_changes(self):
        v = self.overview()["version"]
        t = time.time()
        self.assertEqual(self.overview(since=v, wait=1)["version"], v)
        self.assertLess(time.time() - t, 5)

    # ------------------------------------------------------------------ the web apps
    def test_cashier_is_served_as_an_installable_app_without_the_local_agent(self):
        s, html, h = self.c.call("GET", "/")
        html = html.decode()
        self.assertEqual(s, 200)
        self.assertIn('rel="manifest"', html)
        self.assertIn("/web/pos-cloud.js", html)
        self.assertNotIn("pos-agent.js", html)
        self.assertNotIn("setup-entry.js", html)        # local first-run setup stays local
        self.assertNotIn("/setup/", html)
        s, manifest, _ = self.c.call("GET", "/manifest.webmanifest")
        manifest = json.loads(manifest)
        self.assertEqual(manifest["display"], "standalone")
        self.assertTrue(any(i["sizes"] == "512x512" for i in manifest["icons"]))
        for path in ("/sw.js", "/web/pos-cloud.js", "/sql-wasm.wasm", "/icon-192.png"):
            self.assertEqual(self.c.call("GET", path)[0], 200, path)
        self.assertEqual(self.c.call("GET", "/web/pos-agent.js")[0], 404)
        self.assertEqual(self.c.call("GET", "/assets/../../agent/runtime/rizq_agent/cloud.py")[0], 404)

    def test_owner_page_is_locked_down(self):
        s, html, h = self.c.call("GET", "/owner/")
        self.assertEqual(s, 200)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertEqual(self.c.call("GET", "/owner/../hub.sqlite")[0], 404)
        self.assertEqual(self.c.call("GET", "/owner/hub.sqlite")[0], 404)

    def test_only_device_routes_allow_other_origins(self):
        s, _, h = self.c.call("OPTIONS", "/cloud/api/sync")
        self.assertEqual((s, h["Access-Control-Allow-Origin"]), (204, "*"))
        s, _, h = self.c.call("OPTIONS", "/cloud/api/overview")
        self.assertIsNone(h.get("Access-Control-Allow-Origin"))


if __name__ == "__main__":
    unittest.main()
