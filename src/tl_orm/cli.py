from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
CAP = 32768
BASE = ("authors", "posts")
EXTRA = ("tags", "post_tags", "comments")
RELATIONS = {
    "author_posts": (("authors", "posts"), "SELECT p.* FROM authors a JOIN posts p ON p.author_id=a.id WHERE a.id=? AND a.deleted_at IS NULL AND p.deleted_at IS NULL ORDER BY p.id"),
    "post_author": (("authors", "posts"), "SELECT a.* FROM authors a JOIN posts p ON p.author_id=a.id WHERE p.id=? AND a.deleted_at IS NULL AND p.deleted_at IS NULL ORDER BY a.id"),
    "post_tags": (("posts", "tags", "post_tags"), "SELECT t.* FROM posts p JOIN post_tags x ON x.post_id=p.id JOIN tags t ON t.id=x.tag_id WHERE p.id=? AND p.deleted_at IS NULL AND t.deleted_at IS NULL ORDER BY t.id"),
    "author_comments": (("authors", "comments"), "SELECT c.* FROM authors a JOIN comments c ON c.subject_type='author' AND c.subject_id=a.id WHERE a.id=? AND a.deleted_at IS NULL AND c.deleted_at IS NULL ORDER BY c.id"),
    "post_comments": (("posts", "comments"), "SELECT c.* FROM posts p JOIN comments c ON c.subject_type='post' AND c.subject_id=p.id WHERE p.id=? AND p.deleted_at IS NULL AND c.deleted_at IS NULL ORDER BY c.id"),
    "author_tags": (("authors", "posts", "tags", "post_tags"), "SELECT DISTINCT t.* FROM authors a JOIN posts p ON p.author_id=a.id JOIN post_tags x ON x.post_id=p.id JOIN tags t ON t.id=x.tag_id WHERE a.id=? AND a.deleted_at IS NULL AND p.deleted_at IS NULL AND t.deleted_at IS NULL ORDER BY t.id"),
}


class Refusal(Exception):
    pass


def pairs(values):
    d = {}
    for k, v in values:
        if k in d:
            raise ValueError
        d[k] = v
    return d


def bad_constant(_):
    raise ValueError


def parse(raw):
    if len(raw) > CAP:
        raise ValueError
    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=bad_constant)


def wire(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), allow_nan=False)


def keys(v, required, optional=()):
    if type(v) is not dict or not set(required) <= v.keys() <= set(required) | set(optional):
        raise ValueError


def number(x, lower=1, upper=2**63-1):
    if type(x) is not int or not lower <= x <= upper:
        raise ValueError
    return x


def ident(x):
    if type(x) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", x):
        raise ValueError
    return '"' + x + '"'


class Language:
    def __init__(self):
        self.bin = shutil.which("thirsty")
        if not self.bin or self.run(["--version"]) != b"Thirsty-Lang 0.9.25\n":
            raise Refusal("runtime_mismatch")

    def run(self, args, incoming=b""):
        try:
            v = subprocess.run([self.bin, *args], input=incoming, capture_output=True, timeout=40)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refusal("runtime_unavailable") from exc
        if v.returncode or v.stderr:
            raise Refusal("runtime_refused")
        return v.stdout

    def guest(self, program, args=None):
        return parse(self.run(["run", "--policy", str(ROOT/"authority.tarl"),
                     "--authority", "local-orm", "--max-stdin-bytes", str(CAP),
                     "--max-stdout-bytes", str(CAP), "--max-steps", "18000", str(ROOT/program)],
                     b"" if args is None else wire(args).encode()+b"\n"))

    def authorize(self, op, grants):
        result = self.guest("models.thirsty", {"op": op, **{x: x in grants for x in ("read","write","migrate")}})
        if type(result) is not dict or result.get("action") != op:
            raise Refusal("authority_required")
        keys(result, ("action","models"))
        data = result["models"]
        if not isinstance(data, list) or len(data) != 5:
            raise Refusal("schema_unverified")
        out = {}
        for model in data:
            keys(model, ("table", "columns"))
            table = model["table"]
            if table not in BASE + EXTRA or table in out:
                raise Refusal("schema_unverified")
            cols = {}
            for c in model["columns"]:
                keys(c, ("name", "kind", "flags"))
                name, kind, flag = c["name"], c["kind"], c["flags"]
                ident(name)
                if name in cols or kind not in ("integer", "text") or flag not in (
                        "pk","required","unique","nullable",*BASE,*EXTRA):
                    raise Refusal("schema_unverified")
                cols[name] = (kind,flag)
            if cols.get("id") != ("integer","pk"):
                raise Refusal("schema_unverified")
            out[table] = cols
        return out


def ddl(table, columns):
    terms = []
    for column, (kind, flag) in columns.items():
        extra = {"pk": "PRIMARY KEY", "required": "NOT NULL", "unique": "NOT NULL UNIQUE",
                 "nullable": ""}.get(flag)
        if extra is None:
            extra = "NOT NULL REFERENCES " + ident(flag) + '("id")'
        terms.append(f"{ident(column)} {kind.upper()} {extra}".rstrip())
    if table == "post_tags":
        terms.append('UNIQUE ("post_id","tag_id")')
    return f"CREATE TABLE {ident(table)} (" + ",".join(terms) + ")"


def active_tables(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0,1,2):
        raise Refusal("unrecognized_schema")
    return BASE + EXTRA if version == 2 else BASE if version == 1 else ()


def audit(db, operation, count):
    db.execute("INSERT INTO orm_audit(operation, effects) VALUES (?, ?)", (operation, count))


def migrate(db, schema, target):
    number(target,1,2)
    have = active_tables(db)
    current = 2 if "tags" in have else 1 if have else 0
    if target == current:
        return {"schema_version": current, "changed": False}
    if current == 0:
        db.execute("CREATE TABLE orm_audit(id INTEGER PRIMARY KEY, operation TEXT NOT NULL, effects INTEGER NOT NULL)")
        for table in BASE:
            db.execute(ddl(table, schema[table]))
        db.execute("PRAGMA user_version=1")
    if target == 2:
        for table in EXTRA:
            db.execute(ddl(table, schema[table]))
        db.execute("PRAGMA user_version=2")
    if current == 2 and target == 1:
        if any(db.execute(f"SELECT EXISTS(SELECT 1 FROM {ident(x)})").fetchone()[0] for x in EXTRA):
            raise Refusal("rollback_would_lose_data")
        for table in reversed(EXTRA):
            db.execute("DROP TABLE "+ident(table))
        db.execute("PRAGMA user_version=1")
    audit(db, "migrate", 1)
    return {"schema_version": target, "changed": True}


def scalar(v, kind, *, null=False):
    if v is None and null:
        return v
    if kind == "integer":
        return number(v)
    if type(v) is not str or not 1 <= len(v) <= 5000 or "\x00" in v:
        raise ValueError
    return v


def predicate(p, columns, depth=0):
    if depth > 3 or type(p) is not dict:
        raise ValueError
    if set(p) in ({"and"}, {"or"}):
        group, entries = next(iter(p.items()))
        if type(entries) is not list or not 1 <= len(entries) <= 8:
            raise ValueError
        parts = [predicate(e, columns, depth+1) for e in entries]
        return "(" + f" {group.upper()} ".join(s for s,_ in parts) + ")", [v for _,p in parts for v in p]
    keys(p, ("field","op"), ("value",))
    field, op = p["field"], p["op"]
    name = ident(field)
    kind, _ = columns[field]
    if op == "null":
        if "value" in p:
            raise ValueError
        return f"{name} IS NULL", []
    v = p["value"]
    if op == "eq":
        return f"{name} = ?", [scalar(v,kind)]
    if op == "gt":
        return f"{name} > ?", [scalar(v,kind)]
    if op == "like" and kind == "text":
        return f"{name} LIKE ?", [scalar(v,kind)]
    if op in ("in","between") and type(v) is list:
        if op == "between" and len(v) == 2:
            return f"{name} BETWEEN ? AND ?", [scalar(x,kind) for x in v]
        if op == "in" and 1 <= len(v) <= 20:
            return f"{name} IN ("+",".join("?" for _ in v)+")", [scalar(x,kind) for x in v]
    raise ValueError


def query(db, schema, req):
    keys(req,("op","table"),("where","select","order","limit","offset","include_deleted","aggregate"))
    table = req["table"]
    if table not in active_tables(db):
        raise ValueError
    cols = schema[table]
    selected = req.get("select",list(cols))
    if type(selected) is not list or not selected or len(selected)>len(cols) or len(set(selected)) != len(selected) or any(c not in cols for c in selected):
        raise ValueError
    projection = ",".join(ident(x) for x in selected)
    if "aggregate" in req:
        a = req["aggregate"]
        keys(a,("function",),("field",))
        fun = a["function"]
        if fun not in ("count","min","max","sum","avg") or "select" in req:
            raise ValueError
        if fun != "count" or "field" in a:
            field = a["field"]
            if field not in cols or (fun in ("sum","avg") and cols[field][0] != "integer"):
                raise ValueError
            column = ident(field)
        else:
            column = "*"
        projection = f"{fun.upper()}({column}) AS value"
    conds, values = [], []
    show = req.get("include_deleted",False)
    if type(show) is not bool:
        raise ValueError
    if not show and "deleted_at" in cols:
        conds.append("deleted_at IS NULL")
    if "where" in req:
        clause, values = predicate(req["where"],cols)
        if len(values)>128:
            raise ValueError
        conds.append(clause)
    field, direction = req.get("order",["id","asc"])
    if field not in cols or direction not in ("asc","desc"):
        raise ValueError
    where = " WHERE " + " AND ".join(conds) if conds else ""
    sql = f"SELECT {projection} FROM {ident(table)}{where} ORDER BY {ident(field)} {direction.upper()}, id LIMIT ? OFFSET ?"
    return [dict(r) for r in db.execute(sql, (*values,number(req.get("limit",50),1,100),number(req.get("offset",0),0,10000)))]


def mutable_columns(cols):
    return {k for k,v in cols.items() if v[1] != "pk" and k != "deleted_at"}


def apply_one(db, schema, op):
    keys(op,("type","table"),("values","id"))
    table, action = op["table"], op["type"]
    if table not in active_tables(db):
        raise ValueError
    cols = schema[table]
    if action in ("insert","update"):
        values = op["values"]
        if type(values) is not dict or not values or not set(values) <= mutable_columns(cols):
            raise ValueError
        p=[scalar(v,cols[k][0],null=cols[k][1]=="nullable") for k,v in values.items()]
        if table == "comments":
            if action != "insert" or values.get("subject_type") not in ("author","post"):
                raise ValueError
            target = {"author":"authors","post":"posts"}[values["subject_type"]]
            if not db.execute(f"SELECT 1 FROM {ident(target)} WHERE id=? AND deleted_at IS NULL",
                              (number(values["subject_id"]),)).fetchone():
                raise Refusal("relation_not_found")
        if action == "insert":
            if "id" in op:
                raise ValueError
            q="INSERT INTO "+ident(table)+" ("+",".join(ident(x) for x in values)+") VALUES ("+",".join("?" for _ in p)+")"
            return db.execute(q,p).lastrowid
        q="UPDATE "+ident(table)+" SET "+",".join(ident(x)+"=?" for x in values)+" WHERE id=?"
        if "deleted_at" in cols:
            q+=" AND deleted_at IS NULL"
        row=db.execute(q,(*p,number(op["id"]))).rowcount
    elif action in ("delete","restore") and "deleted_at" in cols and "values" not in op:
        expr="CURRENT_TIMESTAMP" if action=="delete" else "NULL"
        prior="NULL" if action=="delete" else "NOT NULL"
        row=db.execute(f"UPDATE {ident(table)} SET deleted_at={expr} WHERE id=? AND deleted_at IS {prior}",(number(op["id"]),)).rowcount
    elif action == "detach" and table == "post_tags" and "values" not in op:
        row=db.execute("DELETE FROM post_tags WHERE id=?",(number(op["id"]),)).rowcount
    else:
        raise ValueError
    if row != 1:
        raise Refusal("record_not_found")
    return op["id"]


def orm(request, path, grants):
    if type(request) is not dict or type(request.get("op")) is not str:
        raise ValueError
    op = request["op"]
    runtime = Language()
    schema = runtime.authorize(op,grants)
    if op == "schema":
        keys(request,("op",))
        return {"models":schema}
    access = "rwc" if op == "migrate" else "rw" if op == "transaction" else "ro"
    db = sqlite3.connect(path.resolve().as_uri()+"?mode="+access,uri=True,timeout=2,isolation_level=None)
    try:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE" if access in ("rwc","rw") else "BEGIN")
        if op == "migrate":
            keys(request,("op","target"))
            result=migrate(db,schema,request["target"])
        elif op == "transaction":
            keys(request,("op","steps"))
            steps=request["steps"]
            if type(steps) is not list or not 1 <= len(steps) <= 20:
                raise ValueError
            ids=[apply_one(db,schema,step) for step in steps]
            audit(db,"transaction",len(ids))
            result={"ids":ids}
        elif op == "query":
            result={"rows":query(db,schema,request)}
        elif op == "related":
            keys(request,("op","relation","id"))
            tables,sql=RELATIONS[request["relation"]]
            if not set(tables)<=set(active_tables(db)):
                raise ValueError
            result={"rows":[dict(x) for x in db.execute(sql+" LIMIT 100",(number(request["id"]),))]}
        elif op == "audit":
            keys(request,("op",))
            result={"rows":[dict(x) for x in db.execute("SELECT id,operation,effects FROM orm_audit ORDER BY id DESC LIMIT 100")]}
        else:
            raise Refusal("unsupported_operation")
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv=None):
    parser=argparse.ArgumentParser(description="Governed local SQLite ORM; request JSON is read from stdin.")
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--grant",action="append",choices=["read","write","migrate"],default=[])
    args=parser.parse_args(argv)
    try:
        result=orm(parse(sys.stdin.buffer.read(CAP+1)),args.db,frozenset(args.grant))
        print(wire(result))
        return 0
    except Refusal as e:
        print(wire({"error":str(e)}))
        return 2
    except sqlite3.IntegrityError:
        print(wire({"error":"constraint_violation"}))
        return 3
    except (sqlite3.Error,OSError):
        print(wire({"error":"storage_error"}))
        return 3
    except (ValueError,KeyError,TypeError,RecursionError):
        print(wire({"error":"invalid_request"}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
