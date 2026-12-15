"""Rizq Cloud: install the cashier anywhere, and let the owner watch every device live.

One small server (Python standard library only) that

  * serves the cashier as an installable, offline-capable web app, so a device in another
    city installs Rizq by opening a link -- no Python, no git, no installer;
  * pairs each device with a one-time code the owner creates;
  * receives row-level changes from each device and keeps one SQLite replica per device;
  * shows the owner, on any phone, live figures computed by the SAME verified skills the
    shop uses (maker + independent checker), so the cloud can never invent its own numbers.

Security model
  * The owner key is made once by `python -m rizq_agent cloud init` and shown once.
    Only its SHA-256 is stored. Device tokens are the same.
  * Pairing codes are single use, expire after 15 minutes and are rate limited.
  * Only an explicit allowlist of business tables is accepted. Secret-looking columns
    (PINs above all) are blanked on arrival even if a device sends them.
  * Identifiers are validated and quoted; values are bound parameters.
  * Owner routes are same-origin; only the two device routes allow cross-origin calls
    (a locally installed till syncs to the hub from http://127.0.0.1).
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import secrets
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import security, skills

ROOT = pathlib.Path(__file__).resolve().parents[1]
POS = ROOT.parent.parent / "rizq-pos"
WEB = ROOT / "web"
CLOUD_WEB = ROOT / "cloud"
DEFAULT_DIR = pathlib.Path(os.environ.get("RIZQ_CLOUD_DIR", str(ROOT / "data" / "cloud")))

# Business tables a device may send. rizq_meta (migration flags) and anything new stay
# on the device until someone decides, in code review, that the owner should see them.
TABLES = ("users", "categories", "products", "orders", "order_items", "discount_codes",
          "stock_transactions", "daily_ledger", "customers", "report_exports",
          "payment_methods", "stock_consumption")
SECRET_COLUMNS = {"pin", "password", "passcode", "token", "secret", "api_key", "apikey"}
IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,39}$")
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"     # no 0/O, 1/I/L: read aloud on a phone call
PAIR_TTL = 15 * 60
ONLINE_WINDOW = 90              # seconds since the last sync for a device to count as online
MAX_BODY = 8 * 1024 * 1024      # compressed request
MAX_INFLATED = 64 * 1024 * 1024
MAX_TEXT = 100_000         # longer text is cut, not refused: one long note must not stall a till
MAX_WAIT = 25

STATIC_OWNER = {"owner.html", "owner.js", "owner.css", "owner.webmanifest", "owner-sw.js",
                "icon-192.png", "icon-512.png"}


class CloudError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.status, self.code = status, code


def _day_key() -> str:
    """Which calendar day the figures are for. Live: the UTC day, the same clock the till's own
    dashboard uses (date('now')). Frozen evaluations ("latest") depend on the data alone."""
    if skills.CLOCK == "real":
        return datetime.now(timezone.utc).date().isoformat()
    return "latest"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())


def _q(name: str) -> str:
    if not IDENT.match(name):
        raise CloudError(f"اسم غير مسموح: {name[:40]}")
    return f'"{name}"'


class Hub:
    """All hub state. One instance per data directory; thread-safe."""

    def __init__(self, directory: pathlib.Path | str = DEFAULT_DIR):
        self.dir = pathlib.Path(directory)
        self.replicas = self.dir / "replicas"
        self.replicas.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        # `version` moves only when what the owner sees changes (data, devices). A heartbeat
        # just refreshes last_seen, which every overview reads fresh; it must not wake every
        # owner screen and recompute every till's figures 8 times a minute per device.
        self.version = 0
        # device id -> ((rev, utc day), figures). Keyed on the day too: "today" rolls over at
        # midnight even if no till syncs, and yesterday's sales must not stay "today".
        self._figures: dict[str, tuple[tuple, dict]] = {}
        self._assembling: dict[str, int] = {}      # device id -> next chunk of a full sync
        self.limiter = security.RateLimiter()
        self.meta_path = self.dir / "hub.sqlite"
        with self._meta() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK (id = 1),
                    key_hash TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL, rev INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, last_seen REAL, last_change REAL, app_version TEXT);
                CREATE TABLE IF NOT EXISTS pairing (code_hash TEXT PRIMARY KEY,
                    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            """)

    # ------------------------------------------------------------------ storage helpers
    def _meta(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.meta_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        return _Closing(db)

    def replica_path(self, device_id: str) -> pathlib.Path:
        if not re.fullmatch(r"d_[a-f0-9]{16}", device_id):
            raise CloudError("جهاز غير معروف", 404, "not_found")
        return self.replicas / f"{device_id}.sqlite"

    def _bump(self) -> None:
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    # ------------------------------------------------------------------ owner
    def has_owner(self) -> bool:
        with self._meta() as db:
            return db.execute("SELECT 1 FROM owner").fetchone() is not None

    def init_owner(self, rotate: bool = False) -> str | None:
        """Create the owner key (or a new one with rotate=True). Returns it once; None if it exists."""
        with self.lock, self._meta() as db:
            if db.execute("SELECT 1 FROM owner").fetchone() and not rotate:
                return None
            key = "rzo_" + secrets.token_urlsafe(32)
            db.execute("INSERT OR REPLACE INTO owner (id, key_hash, created_at) VALUES (1, ?, ?)",
                       (_hash(key), time.time()))
            return key

    def check_owner(self, key: str) -> None:
        with self._meta() as db:
            row = db.execute("SELECT key_hash FROM owner").fetchone()
        if not key or row is None or not secrets.compare_digest(row["key_hash"], _hash(key)):
            raise CloudError("مفتاح المالك غير صحيح", 401, "unauthorized")

    # ------------------------------------------------------------------ pairing
    def new_pairing_code(self) -> dict:
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        with self.lock, self._meta() as db:
            db.execute("DELETE FROM pairing WHERE expires < ? OR used = 1", (time.time(),))
            db.execute("INSERT INTO pairing (code_hash, expires) VALUES (?, ?)",
                       (_hash(raw), time.time() + PAIR_TTL))
        return {"code": f"{raw[:4]}-{raw[4:]}", "expires_in": PAIR_TTL}

    def claim(self, code: str, name: str, client: str) -> dict:
        # Per address only. A hub-wide cap would let anyone lock the owner out of pairing.
        # Guessing is hopeless anyway: 31^8 codes, each alive 15 minutes, 10 tries a minute.
        self.limiter.check("pair", client, 10, 60)
        name = re.sub(r"\s+", " ", str(name or "")).strip()[:60] or "جهاز كاشير"
        with self.lock, self._meta() as db:
            row = db.execute("SELECT expires, used FROM pairing WHERE code_hash = ?",
                             (_hash(normalize_code(code)),)).fetchone()
            if row is None or row["used"] or row["expires"] < time.time():
                raise CloudError("رمز الربط غير صحيح أو انتهت صلاحيته. اطلب رمزًا جديدًا من المالك.",
                                 403, "bad_code")
            db.execute("UPDATE pairing SET used = 1 WHERE code_hash = ?", (_hash(normalize_code(code)),))
            device_id = "d_" + secrets.token_hex(8)
            token = "rzd_" + secrets.token_urlsafe(32)
            db.execute("INSERT INTO devices (id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
                       (device_id, name, _hash(token), time.time()))
        self._bump()
        return {"device_id": device_id, "token": token, "name": name, "rev": 0}

    def device_for(self, token: str) -> dict:
        if not token:
            raise CloudError("هذا الجهاز غير مربوط", 401, "unauthorized")
        with self._meta() as db:
            row = db.execute("SELECT * FROM devices WHERE token_hash = ?", (_hash(token),)).fetchone()
        if row is None:
            raise CloudError("هذا الجهاز أُلغي ربطه أو غير معروف. اربطه من جديد.", 401, "unauthorized")
        return dict(row)

    def remove_device(self, device_id: str) -> None:
        path = self.replica_path(device_id)
        with self.lock, self._meta() as db:
            db.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            path.unlink(missing_ok=True)
            path.with_suffix(".tmp").unlink(missing_ok=True)
            self._figures.pop(device_id, None)
            self._assembling.pop(device_id, None)
        self._bump()

    def rename_device(self, device_id: str, name: str) -> None:
        name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
        if not name:
            raise CloudError("اكتب اسمًا للجهاز")
        with self.lock, self._meta() as db:
            db.execute("UPDATE devices SET name = ? WHERE id = ?", (name, self.replica_path(device_id).stem))
        self._bump()

    # ------------------------------------------------------------------ sync
    def sync(self, token: str, payload: dict) -> dict:
        """Apply one push from a device.

        delta:  {"base_rev": n, "tables": {...}}            -- must start from the hub's rev
        full:   {"full": true, "chunk": i, "final": bool, "tables": {...}}
                A full copy may arrive in chunks (big tills, size limits). It is built in a
                side file and swapped in only when the final chunk lands, so the owner never
                sees half a till. A missing or out-of-order chunk restarts the full copy.
        """
        device = self.device_for(token)
        self.limiter.check("sync", device["id"], 240, 60)
        full = bool(payload.get("full"))
        try:
            chunk = int(payload.get("chunk", 0))
        except (TypeError, ValueError):
            raise CloudError("رقم الجزء غير صحيح")
        final = bool(payload.get("final", True))
        tables = payload.get("tables") or {}
        if not isinstance(tables, dict):
            raise CloudError("صيغة المزامنة غير صحيحة")
        unknown = [t for t in tables if t not in TABLES]
        if unknown:
            raise CloudError(f"جدول غير مسموح: {str(unknown[0])[:40]}")
        with self.lock:
            device = self.device_for(token)       # re-read under the lock: rev may have moved
            dev_id = device["id"]
            target = self.replica_path(dev_id)
            if full:
                work = target.with_suffix(".tmp")
                if chunk == 0:
                    work.unlink(missing_ok=True)
                    self._assembling[dev_id] = 0
                if self._assembling.get(dev_id) != chunk:
                    self._assembling.pop(dev_id, None)
                    raise CloudError("انقطع إرسال النسخة الكاملة؛ يبدأ من جديد", 409, "resync")
            else:
                work = target
                if payload.get("base_rev") != device["rev"]:
                    raise CloudError("النسخة في السحابة تغيّرت؛ أعد إرسال كل البيانات", 409, "resync")
                if not target.exists():
                    # The replica was lost (restored backup, wiped disk). Deltas on an empty
                    # file would leave the owner with only the latest rows, silently.
                    raise CloudError("نسخة هذا الجهاز في السحابة مفقودة؛ أعد إرسال كل البيانات", 409, "resync")
            has_rows = any((spec or {}).get("upsert") or (spec or {}).get("delete")
                           for spec in tables.values() if isinstance(spec, dict))
            if full or has_rows:
                db = sqlite3.connect(work, isolation_level=None)
                try:
                    db.execute("BEGIN")
                    db.execute("PRAGMA user_version = 1")      # the file exists even for an empty till
                    for name, spec in tables.items():
                        _apply_table(db, name, spec)
                    db.execute("COMMIT")
                except Exception:
                    db.execute("ROLLBACK")
                    if full:
                        self._assembling.pop(dev_id, None)
                    raise
                finally:
                    db.close()
            now = time.time()
            visible = has_rows if not full else final       # did what the owner sees change?
            if full and final:
                os.replace(work, target)
                self._assembling.pop(dev_id, None)
            elif full:
                self._assembling[dev_id] = chunk + 1
            rev = device["rev"] + 1 if visible else device["rev"]
            with self._meta() as meta:
                meta.execute("UPDATE devices SET rev = ?, last_seen = ?, app_version = ?"
                             + (", last_change = ?" if visible else "") + " WHERE id = ?",
                             (rev, now, str(payload.get("app_version", ""))[:40])
                             + ((now,) if visible else ()) + (dev_id,))
        if visible:
            self._bump()
        out = {"ok": True, "rev": rev, "device_id": dev_id, "name": device["name"]}
        if full and not final:
            out["next_chunk"] = chunk + 1
        return out

    # ------------------------------------------------------------------ owner view
    def wait_for_change(self, since: int, wait: float) -> None:
        with self.changed:
            self.changed.wait_for(lambda: self.version > since, timeout=max(0.0, min(wait, MAX_WAIT)))

    def _figures_for(self, device: dict) -> dict:
        """One device's figures, recomputed only when its data or the calendar day changed.
        Whatever goes wrong with one till's data stays on that till's card."""
        key = (device["rev"], _day_key())
        cached = self._figures.get(device["id"])
        if cached and cached[0] == key:
            return cached[1]
        try:
            figures = _device_figures(self.replicas / f"{device['id']}.sqlite")
        except Exception as e:      # noqa: BLE001 -- isolation is the point
            print("[rizq-cloud] figures failed for", device["id"], type(e).__name__, e)
            figures = {"synced": True, "error": "تعذر قراءة بيانات هذا الجهاز"}
        with self.lock:
            self._figures[device["id"]] = (key, figures)
        return figures

    def overview(self) -> dict:
        with self.lock:
            version = self.version
            with self._meta() as db:
                devices = [dict(r) for r in db.execute("SELECT id, name, rev, created_at, last_seen, "
                                                       "last_change, app_version FROM devices ORDER BY created_at")]
        out = []
        for d in devices:
            d.update(self._figures_for(d))
            out.append(d)
        ok = [d for d in out if d.get("today", {}).get("status") == "ok"]
        combined = {
            "devices": len(out),
            "sales_today": skills.r2(sum(d["today"]["sales"] for d in ok)),
            "orders_today": sum(d["today"]["orders"] for d in ok),
            "vat_today": skills.r2(sum(d["today"]["vat"] for d in ok)),
            "unverified_devices": [d["name"] for d in out if d.get("synced") and d not in ok],
        }
        return {"version": version, "devices": out, "combined": combined,
                "online_window": ONLINE_WINDOW, "now": time.time()}


class _Closing:
    """sqlite3's context manager commits but does not close; this one closes."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        self.db.close()


def _scalar(value, key: bool = False):
    if value is None or isinstance(value, (bool, int, float)):
        return int(value) if isinstance(value, bool) else value
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            if key:     # cutting a primary key could merge two rows: refuse that one
                raise CloudError("مفتاح أطول من المسموح")
            return value[:MAX_TEXT]
        return value
    raise CloudError("قيمة غير مدعومة في المزامنة")


def _apply_table(db: sqlite3.Connection, name: str, spec: dict) -> None:
    if not isinstance(spec, dict):
        raise CloudError("صيغة الجدول غير صحيحة")
    columns = spec.get("columns") or []
    pk = spec.get("pk", "")
    if (not isinstance(columns, list) or not columns or len(columns) > 64
            or len(set(columns)) != len(columns) or pk not in columns):
        raise CloudError(f"أعمدة غير صحيحة في {name}")
    for c in columns:
        _q(str(c))
    table = _q(name)
    have = {r[1]: r[5] for r in db.execute(f"PRAGMA table_info({table})")}
    if not have:
        # Untyped columns: SQLite stores what the till stored (numbers stay numbers).
        cols = ", ".join(_q(c) for c in columns)
        db.execute(f"CREATE TABLE {table} ({cols}, PRIMARY KEY ({_q(pk)}))")
    else:
        current_pk = [c for c, ispk in have.items() if ispk]
        if current_pk != [pk]:
            raise CloudError(f"المفتاح الأساسي في {name} تغيّر؛ أعد إرسال كل البيانات", 409, "resync")
        for c in columns:
            if c not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {_q(c)}")
    secret_idx = [i for i, c in enumerate(columns) if c.lower() in SECRET_COLUMNS]
    pk_at = columns.index(pk)
    rows = spec.get("upsert") or []
    if not isinstance(rows, list):
        raise CloudError("صيغة الصفوف غير صحيحة")
    sql = (f"INSERT OR REPLACE INTO {table} ({', '.join(_q(c) for c in columns)}) "
           f"VALUES ({', '.join('?' * len(columns))})")
    clean = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            raise CloudError(f"صف غير مكتمل في {name}")
        values = [_scalar(v, i == pk_at) for i, v in enumerate(row)]
        for i in secret_idx:
            values[i] = ""          # never stored in the cloud, whatever the device sent
        clean.append(values)
    db.executemany(sql, clean)
    deletes = spec.get("delete") or []
    if not isinstance(deletes, list):
        raise CloudError("صيغة الحذف غير صحيحة")
    db.executemany(f"DELETE FROM {table} WHERE {_q(pk)} = ?", [(_scalar(k, True),) for k in deletes])


def _device_figures(path: pathlib.Path) -> dict:
    """Everything the owner sees for one device, read-only, from its replica."""
    if not path.exists():
        return {"synced": False}
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    out: dict = {"synced": True}
    try:
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "orders" not in names:
            return out

        def verified(skill: str, params: dict) -> dict:
            try:
                res = skills.run(db, skill, params)
            except Exception as e:      # noqa: BLE001 -- e.g. a NULL stock in one product
                return {"status": "error", "error": type(e).__name__}
            if res.get("status") == "ok":
                return {"status": "ok", **res["value"]}
            return {"status": res.get("status", "error")}

        out["today"] = verified("sales_period", {"days": 1})
        out["week"] = verified("sales_period", {"days": 7})
        if "products" in names:
            low = verified("low_stock", {})
            out["low_stock"] = low.get("items", []) if low["status"] == "ok" else []
            out["low_stock_status"] = low["status"]
        users = {}
        if "users" in names:
            users = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM users")}
        today = skills._latest(db).date().isoformat()
        out["payments_today"] = [
            {"method": r[0] or "-", "orders": r[1], "total": skills.r2(r[2])}
            for r in db.execute("SELECT payment_method, COUNT(*), SUM(final_total) FROM orders "
                                "WHERE status='completed' AND date(created_at) = ? "
                                "GROUP BY payment_method ORDER BY 3 DESC", (today,))]
        out["staff_today"] = [
            {"name": users.get(r[0], r[0] or "-"), "orders": r[1], "total": skills.r2(r[2])}
            for r in db.execute("SELECT staff_id, COUNT(*), SUM(final_total) FROM orders "
                                "WHERE status='completed' AND date(created_at) = ? "
                                "GROUP BY staff_id ORDER BY 3 DESC", (today,))]
        recent = [dict(r) for r in db.execute(
            "SELECT id, created_at, final_total, status, payment_method, staff_id, "
            + ("order_type" if _has_col(db, "orders", "order_type") else "NULL AS order_type")
            + " FROM orders ORDER BY created_at DESC, rowid DESC LIMIT 15")]
        if recent and "order_items" in names:
            item_name = "COALESCE(oi.name, p.name_ar, oi.product_id)" if "products" in names and _has_col(db, "order_items", "name") \
                else ("COALESCE(p.name_ar, oi.product_id)" if "products" in names else "oi.product_id")
            join = "LEFT JOIN products p ON p.id = oi.product_id" if "products" in names else ""
            marks = ",".join("?" * len(recent))
            items: dict = {}
            for r in db.execute(f"SELECT oi.order_id, {item_name}, oi.quantity FROM order_items oi {join} "
                                f"WHERE oi.order_id IN ({marks})", [o["id"] for o in recent]):
                items.setdefault(r[0], []).append(f"{r[1]} ×{r[2]}")
            for o in recent:
                o["items"] = items.get(o["id"], [])
        for o in recent:
            o["staff"] = users.get(o.pop("staff_id"), "")
        out["recent_orders"] = recent
        out["payment_names"] = ({r[0]: r[1] for r in db.execute("SELECT id, name FROM payment_methods")}
                                if "payment_methods" in names else {})
        out["counts"] = {t: db.execute(f"SELECT COUNT(*) FROM {_q(t)}").fetchone()[0]
                         for t in TABLES if t in names}
    finally:
        db.close()
    return out


def _has_col(db, table: str, column: str) -> bool:
    return any(r[1] == column for r in db.execute(f"PRAGMA table_info({_q(table)})"))


# ---------------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "RizqCloud/1.0"
    hub: Hub = None            # set by make_server

    def log_message(self, fmt, *args):
        if os.environ.get("RIZQ_CLOUD_QUIET") != "1":
            print("[rizq-cloud] " + fmt % args)

    # --- plumbing
    def client(self) -> str:
        if os.environ.get("RIZQ_CLOUD_TRUST_PROXY") == "1":
            fwd = self.headers.get("X-Forwarded-For", "")
            if fwd:
                return fwd.split(",")[-1].strip()       # the hop our own proxy appended
        return self.client_address[0]

    def bearer(self) -> str:
        auth = self.headers.get("Authorization", "")
        return auth[7:].strip() if auth.startswith("Bearer ") else ""

    def cors(self) -> bool:
        return urlparse(self.path).path in ("/cloud/api/sync", "/cloud/api/pair/claim")

    def common_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.cors():
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Content-Encoding")
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")

    def send_json(self, obj: dict, status: int = 200):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def send_bytes(self, data: bytes, ctype: str, cache: str = "no-cache", extra: dict | None = None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.common_headers()
        self.end_headers()
        self.wfile.write(data)

    def send_path(self, path: pathlib.Path, cache: str = "no-cache", extra: dict | None = None):
        if not path.is_file():
            return self.send_json({"error": "not found"}, 404)
        types = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".html": "text/html; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".wasm": "application/wasm", ".webmanifest": "application/manifest+json",
                 ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf"}
        self.send_bytes(path.read_bytes(), types.get(path.suffix, "application/octet-stream"), cache, extra)

    def content_length(self) -> int:
        try:
            return int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise CloudError("Content-Length غير صحيح")

    def read_body(self) -> dict:
        length = self.content_length()
        if length <= 0 or length > MAX_BODY:
            raise CloudError("حجم الطلب غير مسموح", 413, "too_large")
        raw = self.rfile.read(length)
        if self.headers.get("Content-Encoding", "").lower() == "gzip":
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                raw = inflater.decompress(raw, MAX_INFLATED)
            except zlib.error:
                raise CloudError("ضغط غير صالح")
            if inflater.unconsumed_tail:
                raise CloudError("البيانات بعد فك الضغط أكبر من المسموح", 413, "too_large")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise CloudError("JSON غير صالح")
        if not isinstance(body, dict):
            raise CloudError("JSON غير صالح")
        return body

    def run(self, fn):
        try:
            fn()
        except CloudError as e:
            self.send_json({"error": str(e), "code": e.code}, e.status)
        except security.RateLimited as e:
            self.send_json({"error": str(e), "code": "rate_limited", "retry_after": e.retry_after}, 429)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:      # never leak a traceback to the network
            print("[rizq-cloud] error:", type(e).__name__, e)
            self.send_json({"error": "خطأ داخلي في الخادم", "code": "internal"}, 500)

    def do_OPTIONS(self):
        self.send_response(204 if self.cors() else 405)
        self.send_header("Content-Length", "0")
        self.common_headers()
        self.end_headers()

    def do_GET(self):
        self.run(self._get)

    def do_POST(self):
        self.run(self._post)

    # --- routes
    def _get(self):
        url = urlparse(self.path)
        path = unquote(url.path)
        hub = self.hub
        if path == "/cloud/api/health":
            return self.send_json({"ok": True, "owner_ready": hub.has_owner()})
        if path == "/cloud/api/overview":
            hub.limiter.check("owner", self.client(), 240, 60)
            hub.check_owner(self.bearer())
            qs = parse_qs(url.query)
            try:
                since = int(qs.get("since", ["-1"])[0])
                wait = float(qs.get("wait", ["0"])[0])
            except ValueError:
                raise CloudError("معاملات غير صحيحة")
            if since >= 0 and wait > 0:
                hub.wait_for_change(since, wait)
            return self.send_json(hub.overview())
        # --- the cashier, as an installable offline web app
        if path in ("/", "/index.html"):
            return self.send_bytes(pos_index_html(), "text/html; charset=utf-8")
        if path == "/manifest.webmanifest":
            return self.send_path(CLOUD_WEB / "pos.webmanifest")
        if path == "/sw.js":
            return self.send_path(CLOUD_WEB / "pos-sw.js", extra={"Service-Worker-Allowed": "/"})
        if path in ("/icon-192.png", "/icon-512.png"):
            return self.send_path(CLOUD_WEB / path.lstrip("/"), "public, max-age=86400")
        if path == "/web/pos-cloud.js":
            return self.send_path(WEB / "pos-cloud.js")
        if path.startswith("/assets/") or path in ("/sql-wasm.wasm", "/favicon.svg", "/icons.svg"):
            target = (POS / path.lstrip("/")).resolve()
            if POS.resolve() not in target.parents or target.suffix == ".bak":
                return self.send_json({"error": "not found"}, 404)
            return self.send_path(target, "public, max-age=3600")
        # --- the owner's live view
        if path == "/owner":
            self.send_response(302)
            self.send_header("Location", "/owner/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/owner/":
            return self.send_path(CLOUD_WEB / "owner.html", extra=OWNER_HEADERS)
        if path.startswith("/owner/") and path[len("/owner/"):] in STATIC_OWNER:
            name = path[len("/owner/"):]
            extra = dict(OWNER_HEADERS, **({"Service-Worker-Allowed": "/owner/"} if name == "owner-sw.js" else {}))
            return self.send_path(CLOUD_WEB / name, extra=extra)
        self.send_json({"error": "not found"}, 404)

    def _post(self):
        path = unquote(urlparse(self.path).path)
        hub = self.hub
        if path == "/cloud/api/pair/claim":
            body = self.read_body()
            return self.send_json(hub.claim(str(body.get("code", "")), str(body.get("name", "")), self.client()))
        if path == "/cloud/api/sync":
            return self.send_json(hub.sync(self.bearer(), self.read_body()))
        if path.startswith("/cloud/api/owner/") or path.startswith("/cloud/api/pair/new"):
            hub.limiter.check("owner", self.client(), 240, 60)
            hub.check_owner(self.bearer())
            body = self.read_body() if self.content_length() else {}
            if path == "/cloud/api/owner/check":
                return self.send_json({"ok": True})
            if path == "/cloud/api/pair/new":
                return self.send_json(hub.new_pairing_code())
            if path == "/cloud/api/owner/device/remove":
                hub.remove_device(str(body.get("device_id", "")))
                return self.send_json({"ok": True})
            if path == "/cloud/api/owner/device/rename":
                hub.rename_device(str(body.get("device_id", "")), str(body.get("name", "")))
                return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


OWNER_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Frame-Options": "DENY",
}


def pos_index_html() -> bytes:
    """The cashier's own index.html, made installable: a manifest, and without the parts that
    belong to a local install -- the agent bridge (no assistant API here) and the first-run
    setup page (it checks the local server). On the hub, pairing is the setup."""
    html = (POS / "index.html").read_text(encoding="utf-8")
    html = html.replace('<script defer src="/web/pos-agent.js"></script>', "")
    html = html.replace('<script src="/web/setup-entry.js"></script>', "")
    html = re.sub(r'<footer class="rizq-setup-footer">.*?</footer>', "", html, flags=re.S)
    extra = ('<link rel="manifest" href="/manifest.webmanifest">'
             '<meta name="theme-color" content="#18211b">'
             '<link rel="apple-touch-icon" href="/icon-192.png">')
    if "/web/pos-cloud.js" not in html:
        extra += '<script defer src="/web/pos-cloud.js"></script>'
    return html.replace("</head>", extra + "</head>", 1).encode()


def make_server(hub: Hub, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"hub": hub})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="rizq_agent cloud", description="Rizq Cloud hub")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="create the owner key (shown once)")
    i.add_argument("--rotate", action="store_true", help="replace the owner key")
    i.add_argument("--url", default="", help="public address, e.g. https://rizq.example.com")
    s = sub.add_parser("serve", help="run the hub")
    s.add_argument("--host", default=os.environ.get("RIZQ_CLOUD_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    for p in (i, s):
        p.add_argument("--dir", default=str(DEFAULT_DIR), help="data directory (keep it on a volume)")
    args = ap.parse_args(argv)
    hub = Hub(args.dir)
    if args.cmd == "init":
        key = hub.init_owner(rotate=args.rotate)
        if key is None:
            print("An owner key already exists. Use --rotate to replace it (the old one stops working).")
            return
        base = args.url.rstrip("/") or "https://<your-hub>"
        print("Owner key (shown once -- keep it like a password):\n  " + key)
        print("Open this on the owner's phone, then 'Add to Home Screen':\n  "
              f"{base}/owner/#key={key}")
        return
    skills.CLOCK = "real"           # live figures: the calendar day, as the till's dashboard
    if not hub.has_owner():
        print("No owner key yet. Run:  python3 -m rizq_agent cloud init --url https://<your-hub>")
    server = make_server(hub, args.host, args.port)
    print(f"Rizq Cloud on http://{args.host}:{args.port}  (cashier: /   owner: /owner/)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
