"""Re-runnable surgical patch for the compiled Rizq POS bundle: a read-only table reader for cloud sync.

Same contract as the other patches: exact-string replacement of a unique literal in
`rizq-pos/assets/index-*.js`, idempotent, `--check` dry-runs, timestamped `.bak` on first write.

C1 Rizq Cloud needs the rows of the business tables to send only what changed. The live
   database (`F`, sql.js) was reachable only as a whole file through rizqExportSnapshot.
   `window.rizqTableRows(name)` returns {pk, columns, values} for ONE table:
     * the name must be a plain identifier (never sqlite_*), and it is quoted;
     * the statement is a fixed `SELECT *`; there is no way to pass SQL in;
     * a missing table returns null instead of throwing.
   Nothing here can write to the till's database.

Proper fix when the React source is used instead (RIZQ-CLOUD-1): expose a typed read API from
the database module itself.
"""
from __future__ import annotations

import datetime
import glob
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POS = os.path.abspath(os.path.join(HERE, "..", "..", "..", "..", "rizq-pos"))

C1_OLD = "window.rizqExportSnapshot=()=>F?F.export():null"
C1_NEW = ("window.rizqExportSnapshot=()=>F?F.export():null;"
          "window.rizqTableRows=t=>{if(!F||!/^(?!sqlite_)[a-z_][a-z0-9_]{0,39}$/.test(String(t)))return null;"
          "try{let i=F.exec(`PRAGMA table_info(\"${t}\")`);if(!i.length)return null;"
          "let c=i[0].values.map(r=>r[1]),k=i[0].values.filter(r=>r[5]).map(r=>r[1]),"
          "d=F.exec(`SELECT * FROM \"${t}\"`);"
          "return{pk:k.length===1?k[0]:null,columns:c,values:d.length?d[0].values:[]}}catch(e){return null}}")

# C2 Two read-only helpers so an idle till costs nothing and a busy one never freezes:
#    rizqTablePage(name, afterRowid, limit): one page of a table, in rowid order. Both numbers
#      are coerced to integers before they reach SQL; the name is checked as in C1.
#    rizqChangeMark(): {id, n, hook}. `n` counts writes through sqlite's update hook. sql.js
#      closes and reopens the database inside export() (which the POS calls on every save)
#      and does not re-attach the hook, so export is wrapped to re-attach it and to count
#      itself as a change. `id` changes when the POS swaps in a new database object.
#      The hook is only a hint: pos-cloud.js still compares every row, and also does so
#      every few minutes regardless, which covers writes sqlite does not report
#      (e.g. DELETE without WHERE uses the truncate optimisation and skips the hook).
C2_OLD = C1_NEW
C2_NEW = (C1_NEW + ";"
          "window.rizqTablePage=(t,a,n)=>{if(!F||!/^(?!sqlite_)[a-z_][a-z0-9_]{0,39}$/.test(String(t)))return null;"
          "try{let i=F.exec(`PRAGMA table_info(\"${t}\")`);if(!i.length)return null;"
          "let c=i[0].values.map(r=>r[1]),k=i[0].values.filter(r=>r[5]).map(r=>r[1]),"
          "m=Math.max(1,Math.min(5000,Math.floor(Number(n))||1000)),f=Math.max(0,Math.floor(Number(a))||0),"
          "d=F.exec(`SELECT rowid,* FROM \"${t}\" WHERE rowid>${f} ORDER BY rowid LIMIT ${m}`),v=d.length?d[0].values:[];"
          "return{pk:k.length===1?k[0]:null,columns:c,values:v.map(r=>r.slice(1)),last:v.length?v[v.length-1][0]:f,done:v.length<m}}"
          "catch(e){return null}};"
          "window.rizqChangeMark=()=>{if(!F)return null;let d=F;if(!d.__rizqId){d.__rizqId=Math.random().toString(36).slice(2);d.__rizqN=0;"
          "let h=()=>{d.__rizqN++};try{d.updateHook(h);let x=d.export;"
          "d.export=function(){let r=x.apply(d,arguments);try{d.updateHook(h)}catch(e){}d.__rizqN++;return r}}"
          "catch(e){d.__rizqHookless=1}}return{id:d.__rizqId,n:d.__rizqN,hook:!d.__rizqHookless}}")

PATCHES = [
    ("C1  read-only table rows for cloud sync", C1_OLD, C1_NEW),
    ("C2  paged reads and a change mark for cloud sync", C2_OLD, C2_NEW),
]


def bundle_path() -> str:
    hits = glob.glob(os.path.join(POS, "assets", "index-*.js"))
    hits = [h for h in hits if not h.endswith(".bak")]
    if len(hits) != 1:
        raise SystemExit(f"expected exactly one assets/index-*.js in {POS}, found {len(hits)}")
    return hits[0]


def main(check_only: bool = False) -> int:
    path = bundle_path()
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    original = text
    report, applied, already, missing = [], 0, 0, 0

    for label, old, new in PATCHES:
        if new in text:
            report.append(f"  = {label}: already patched")
            already += 1
            continue
        n = text.count(old)
        if n != 1:
            report.append(f"  ! {label}: target found {n} times (expected 1) - NOT applied")
            missing += 1
            continue
        text = text.replace(old, new, 1)
        report.append(f"  + {label}: applied")
        applied += 1

    print(f"bundle: {path}")
    print("\n".join(report))

    if missing:
        print(f"\n{missing} patch target(s) not found as a unique string. Nothing written.")
        return 2
    if check_only:
        print("\ncheck-only: no file written.")
        return 0 if not applied else 1
    if text == original:
        print("\nno change needed.")
        return 0

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{path}.before-cloud-patch-{stamp}.bak"
    shutil.copy2(path, backup)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"\nbackup: {backup}")
    print(f"written: {path}  ({applied} applied, {already} already in place)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(check_only="--check" in sys.argv))
