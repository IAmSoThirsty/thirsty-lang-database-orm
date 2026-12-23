import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

APP=[str(Path(sys.executable).parent/"tl-orm")] if os.environ.get("ORM_INSTALLED") else [sys.executable,"-m","tl_orm.cli"]


def entry(kind,table,**kw):
    return {"type":kind,"table":table,**kw}


class Integration(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path=Path(t.name)/"project.db"

    def call(self,req,grant=None,code=0):
        opts=[] if grant is None else ["--grant",grant]
        p=subprocess.run([*APP,"--db",str(self.path),*opts],input=json.dumps(req).encode(),
                         capture_output=True,timeout=120)
        self.assertEqual(p.returncode,code,(p.stdout,p.stderr))
        self.assertEqual(p.stderr,b"")
        return json.loads(p.stdout)

    def migrate(self,target=2,code=0):
        return self.call({"op":"migrate","target":target},"migrate",code)

    def txn(self,*steps,code=0,grant="write"):
        return self.call({"op":"transaction","steps":steps},grant,code)

    def query(self,table,**criteria):
        return self.call({"op":"query","table":table,**criteria},"read")["rows"]

    def audit(self):
        return self.call({"op":"audit"},"read")["rows"]

    def disk(self):
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def test_01_native_schema_no_io(self):
        data=self.call({"op":"schema"})
        self.assertEqual(set(data["models"]),{"authors","posts","tags","post_tags","comments"})
        self.assertFalse(self.path.exists())

    def test_02_migration_rollback_retains_base(self):
        self.migrate(1)
        self.txn(entry("insert","authors",values={"name":"Ada"}))
        self.migrate(2)
        self.assertEqual(self.migrate(2)["changed"],False)
        self.migrate(1)
        self.assertEqual([x["name"] for x in self.query("authors")],["Ada"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(),(1,))
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='tags'").fetchone())

    def test_03_destructive_rollback_refused(self):
        self.migrate()
        self.txn(entry("insert","tags",values={"name":"keep"}))
        before=self.disk()
        self.assertEqual(self.migrate(1,2)["error"],"rollback_would_lose_data")
        self.assertEqual(self.disk(),before)
        self.assertEqual(self.query("tags")[0]["name"],"keep")

    def test_04_values_and_bounded_query(self):
        self.migrate(1)
        punctuation="O’Connor's; [draft] %"
        self.txn(entry("insert","authors",values={"name":punctuation}),
                 entry("insert","authors",values={"name":"Ada"}))
        where={"or":[{"field":"name","op":"eq","value":punctuation},
                     {"field":"name","op":"in","value":["never-selected"]}]}
        self.assertEqual(self.query("authors",where=where,select=["name"]),[{"name":punctuation}])
        self.assertEqual(self.query("authors",aggregate={"function":"count"}),[{"value":2}])
        before=self.disk()
        self.call({"op":"query","table":"authors","select":["unknown"]},"read",2)
        self.assertEqual(self.disk(),before)

    def test_05_relationships(self):
        self.migrate()
        self.txn(entry("insert","authors",values={"name":"Ada"}),
                 entry("insert","posts",values={"author_id":1,"title":"Book"}),
                 entry("insert","tags",values={"name":"reading"}),
                 entry("insert","post_tags",values={"post_id":1,"tag_id":1}),
                 entry("insert","comments",values={"subject_type":"post","subject_id":1,"body":"Notes"}))
        def related(rel):
            return self.call({"op":"related","relation":rel,"id":1},"read")["rows"][0]
        self.assertEqual(related("author_posts")["title"],"Book")
        self.assertEqual(related("post_author")["name"],"Ada")
        self.assertEqual(related("post_tags")["name"],"reading")
        self.assertEqual(related("author_tags")["name"],"reading")
        self.assertEqual(related("post_comments")["body"],"Notes")
        self.assertEqual(self.txn(entry("insert","comments",values={"subject_type":"post","subject_id":99,"body":"Not linked"}),code=2)["error"],"relation_not_found")

    def test_06_atomic_integrity_failure(self):
        self.migrate()
        before=self.disk()
        self.txn(entry("insert","authors",values={"name":"Ada"}),
                 entry("insert","posts",values={"author_id":2,"title":"Unlinked"}),code=3)
        self.assertEqual(self.disk(),before)
        self.assertEqual(self.query("authors"),[])

    def test_07_audit_failure_rolls_back(self):
        self.migrate(1)
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE orm_audit")
        before=self.disk()
        self.txn(entry("insert","authors",values={"name":"Ada"}),code=3)
        self.assertEqual(self.disk(),before)
        self.assertEqual(self.query("authors"),[])

    def test_08_unauthorized_preserves_database(self):
        self.call({"op":"migrate","target":1},"write",2)
        self.assertFalse(self.path.exists())
        self.migrate(1)
        before=self.disk()
        r=self.txn(entry("insert","authors",values={"name":"Ada"}),grant="read",code=2)
        self.assertEqual(r["error"],"authority_required")
        self.assertEqual(self.disk(),before)

    def test_09_update_soft_delete_restore_and_audit(self):
        self.migrate(1)
        self.txn(entry("insert","authors",values={"name":"Ada"}))
        self.txn(entry("update","authors",id=1,values={"name":"Ada Jr."}))
        self.txn(entry("delete","authors",id=1))
        self.assertEqual(self.query("authors"),[])
        self.assertEqual(self.query("authors",include_deleted=True)[0]["name"],"Ada Jr.")
        self.txn(entry("restore","authors",id=1))
        self.assertIsNone(self.query("authors")[0]["deleted_at"])
        self.assertEqual([x["operation"] for x in self.audit()],["transaction"]*4+["migrate"])

    def test_10_native_no_policy_has_no_effect(self):
        p=subprocess.run(["thirsty","run",str(Path(imported_root())/"models.thirsty")],
                         input=b'{"op":"schema","read":false,"write":false,"migrate":false}\n',
                         capture_output=True,timeout=45)
        self.assertNotEqual(p.returncode,0)
        self.assertEqual(p.stdout,b"")
        self.assertFalse(self.path.exists())


def imported_root():
    from tl_orm.cli import ROOT
    return ROOT


if __name__=="__main__":
    unittest.main(verbosity=2)
