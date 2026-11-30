"""Static guard against injection-class patterns in shipped code (docs/security-checks.md).

Python under synapse/, scripts/ and deploy/ is parsed with ast and fails on:
  sql      SQL text built at run time (f-string, %, +, .format, .join) passed to execute/executemany/executescript,
           unless every run-time piece is a constant, synapse.sqlsafe.ident(...) or synapse.sqlsafe.marks(...)
  shell    shell= anything but False, os.system, os.popen, subprocess.getoutput, create_subprocess_shell
  eval     eval(...) or exec(...)
  deser    pickle/marshal/shelve/dill loads, yaml.load without a safe Loader, yaml.unsafe_load/full_load
  tls      verify=False, ssl._create_unverified_context
Web sources fail on raw HTML sinks (web-html). Reviewed exceptions live in security_baseline.txt, one per line:
  <path> :: <rule> :: <key> :: <reason>
The key is the offending expression as ast.unparse prints it (the source line, for web-html), so a new or changed
site never matches an old entry. An entry that matches nothing also fails, so the baseline only shrinks.
"""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY_ROOTS = ("synapse", "scripts", "deploy")
WEB_ROOTS = ("synapse/console/web/src", "synapse/console/web/customer/src", "demos/player/src")
BASELINE = Path(__file__).with_name("security_baseline.txt")

SQL_CALLS = {"execute", "executemany", "executescript"}
SAFE_SQL_HELPERS = {"ident", "marks"}  # synapse/sqlsafe.py
SAFE_FUNCS = {"len", "int"}  # an int cannot carry SQL
SHELL_CALLS = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput",
               "asyncio.create_subprocess_shell"}
DESER_MODULES = {"pickle", "cPickle", "_pickle", "marshal", "dill"}
SAFE_YAML_LOADERS = {"SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader"}
WEB_SINK = re.compile(r"dangerouslySetInnerHTML|\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML|document\.write"
                      r"|createContextualFragment")


def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _beside_module(node) -> bool:
    """Path(__file__)[.parent...].with_name/joinpath/'/' with literal names only."""
    if isinstance(node, ast.Call) and _dotted(node.func) in ("Path", "pathlib.Path"):
        return len(node.args) == 1 and _dotted(node.args[0]) == "__file__"
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return _beside_module(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("with_name", "joinpath"):
        return _beside_module(node.func.value) and all(isinstance(a, ast.Constant) for a in node.args)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _beside_module(node.left) and isinstance(node.right, ast.Constant)
    return False


class _Scopes:
    """Name lookups for one module: function locals, class attributes and module globals."""

    def __init__(self, tree):
        self.module = self._binds(tree.body)
        self.imports = {a.asname or a.name: (n.module, a.name) for n in tree.body if isinstance(n, ast.ImportFrom)
                        and n.module and n.level == 0 for a in n.names}
        self.classes = {}
        self.loaders = set()  # classes that subclass a safe yaml loader
        for n in ast.walk(tree):
            if isinstance(n, ast.ClassDef):
                for k, v in self._binds(n.body).items():
                    self.classes.setdefault(k, []).extend(v)
            targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(
                n, (ast.AugAssign, ast.AnnAssign)) else []
            for t in targets:  # self.X = ... anywhere counts too; its value is unknown outside its method
                if isinstance(t, ast.Attribute) and _dotted(t.value) in ("self", "cls"):
                    self.classes.setdefault(t.attr, []).append(None)
        self.class_names = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
        changed = True
        classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
        while changed:
            changed = False
            for c in classes:
                if c.name not in self.loaders and any(
                        _dotted(b).rsplit(".", 1)[-1] in SAFE_YAML_LOADERS | self.loaders for b in c.bases):
                    self.loaders.add(c.name)
                    changed = True

    @staticmethod
    def _binds(body) -> dict:
        """name -> list of bound value nodes, for the statements of one scope (not nested functions/classes)."""
        out = {}

        def visit(stmts):
            for s in stmts:
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if isinstance(s, ast.Assign):
                    for t in s.targets:
                        _target(t, s.value)
                elif isinstance(s, ast.AugAssign):  # x += v builds x
                    _target(s.target, ast.BinOp(left=ast.Constant(""), op=s.op, right=s.value))
                elif isinstance(s, ast.AnnAssign) and s.value is not None:
                    _target(s.target, s.value)
                elif isinstance(s, (ast.For, ast.AsyncFor)):
                    _target(s.target, ("iter", s.iter))
                elif isinstance(s, (ast.With, ast.AsyncWith)):
                    for it in s.items:
                        if it.optional_vars is not None:
                            _target(it.optional_vars, None)
                for field in ("body", "orelse", "finalbody", "handlers"):
                    visit(getattr(s, field, []) or [])
                if isinstance(s, ast.ExceptHandler) and s.name:
                    out.setdefault(s.name, []).append(None)
                for case in getattr(s, "cases", []) or []:
                    visit(case.body)

        def _target(t, value):
            if isinstance(t, ast.Name):
                out.setdefault(t.id, []).append(value)
            elif isinstance(t, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(
                    value.elts) == len(t.elts) and not any(isinstance(e, ast.Starred) for e in t.elts + value.elts):
                for e, v in zip(t.elts, value.elts):  # a, b = x, y
                    _target(e, v)
            elif isinstance(t, (ast.Tuple, ast.List)):
                for e in t.elts:  # unpacking: safe only if the whole value is safe, element by element
                    _target(e, ("iter", value) if value is not None and not isinstance(value, tuple) else value)

        visit(body)
        return out


_MODULES: dict[str, "_Scopes | None"] = {}


def _module_scopes(mod: str):
    if mod not in _MODULES:
        base = ROOT.joinpath(*mod.split("."))
        f = next((c for c in (base.with_suffix(".py"), base / "__init__.py") if c.is_file()), None)
        _MODULES[mod] = _Scopes(ast.parse(f.read_text(encoding="utf-8"))) if f else None
    return _MODULES[mod]


class _Checker:
    def __init__(self, scopes: _Scopes, func):
        self.s = scopes
        self.local = _Scopes._binds(func.body) if func is not None else {}
        self.params = set()
        for comp in ast.walk(func) if func is not None else ():  # names a comprehension binds take values of its iter
            for g in getattr(comp, "generators", ()):
                for n in ast.walk(g.target):
                    if isinstance(n, ast.Name):
                        self.local.setdefault(n.id, []).append(("iter", g.iter))
        if func is not None:
            a = func.args
            self.params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg] if x}

    def safe(self, node, bound=frozenset(), seen=frozenset()) -> bool:
        """True when node can only evaluate to text fixed in the source (or an int)."""
        if node is None:
            return False
        if isinstance(node, tuple):  # ("iter", node): an element of node
            return self.safe(node[1], bound, seen)
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.JoinedStr):
            return all(self.safe(v, bound, seen) for v in node.values)
        if isinstance(node, ast.FormattedValue):
            return self.safe(node.value, bound, seen)
        if isinstance(node, ast.Starred):
            return self.safe(node.value, bound, seen)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return all(self.safe(e, bound, seen) for e in node.elts)
        if isinstance(node, ast.Dict):
            return all(self.safe(v, bound, seen) for v in node.values)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Mult):  # "?" * n repeats fixed text
                return self.safe(node.left, bound, seen) and self.safe(node.right, bound, seen) or (
                    isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)) or (
                    isinstance(node.right, ast.Constant) and isinstance(node.right.value, str))
            return self.safe(node.left, bound, seen) and self.safe(node.right, bound, seen)
        if isinstance(node, ast.IfExp):
            return self.safe(node.body, bound, seen) and self.safe(node.orelse, bound, seen)
        if isinstance(node, ast.Subscript):  # an entry of a fixed table
            return self.safe(node.value, bound, seen)
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
            names = set(bound)
            for g in node.generators:
                if not self.safe(g.iter, frozenset(names), seen):
                    return False
                names |= {n.id for n in ast.walk(g.target) if isinstance(n, ast.Name)}
            return self.safe(node.elt, frozenset(names), seen)
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name in SAFE_FUNCS or name in {f"sqlsafe.{h}" for h in SAFE_SQL_HELPERS} or (
                    name in SAFE_SQL_HELPERS and self.s.imports.get(name, ("",))[0] == "synapse.sqlsafe"):
                return True
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                    "join", "format", "strip", "upper", "lower", "replace"):
                return self.safe(node.func.value, bound, seen) and all(
                    self.safe(a, bound, seen) for a in node.args) and all(
                    self.safe(k.value, bound, seen) for k in node.keywords)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get":  # an entry of a fixed table, or the default
                return self.safe(node.func.value, bound, seen) and all(self.safe(a, bound, seen) for a in node.args[1:])
            if isinstance(node.func, ast.Attribute) and node.func.attr == "read_text" and _beside_module(node.func.value):
                return True  # a .sql file shipped next to this module
            if name in ("sorted", "tuple", "list", "reversed", "str", "enumerate", "zip"):
                return all(self.safe(a, bound, seen) for a in node.args)
            return False
        if isinstance(node, ast.Name):
            if node.id in bound:
                return True
            if node.id in seen:
                return True  # a cycle adds no new run-time value
            seen = seen | {node.id}
            if node.id in self.params:  # checked before locals: the lookup ignores statement order
                return False
            if node.id in self.local:
                return all(self.safe(v, bound, seen) for v in self.local[node.id])
            if node.id in self.s.module:
                return all(self.safe(v, bound, seen) for v in self.s.module[node.id])
            if node.id in self.s.imports:  # a constant of another module in this repo
                mod, name = self.s.imports[node.id]
                other = _module_scopes(mod)
                return other is not None and name in other.module and all(
                    _Checker(other, None).safe(v, frozenset(), frozenset({name})) for v in other.module[name])
            return False
        if isinstance(node, ast.Attribute):  # self.X / Cls.X -> a class attribute of this module
            key = "." + node.attr
            if _dotted(node.value) not in {"self", "cls"} | self.s.class_names:
                return False
            if key in seen or node.attr not in self.s.classes:
                return key in seen
            return all(self.safe(v, bound, seen | {key}) for v in self.s.classes[node.attr])
        return False

    def built(self, node) -> bool:
        """True when node is SQL text assembled here (not a bare value handed in from elsewhere)."""
        if isinstance(node, ast.Name):
            vals = self.local.get(node.id) or ([] if node.id in self.params else self.s.module.get(node.id, []))
            return any(v is not None and not isinstance(v, tuple) and self.built(v) for v in vals)
        return isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Call, ast.IfExp))


def scan_python(src: str, path: str = "<snippet>") -> list[tuple[str, str, str, int]]:
    """(path, rule, key, line) for each unsafe pattern in src."""
    tree = ast.parse(src)
    scopes = _Scopes(tree)
    found = []
    parents = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[c] = p

    def enclosing(n):  # a lambda's parameters stay unknown, so text built from them fails
        while n in parents:
            n = parents[n]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return n
        return None

    def hit(rule, node, key_node=None):
        found.append((path, rule, " ".join(ast.unparse(key_node or node).split()), node.lineno))

    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = _dotted(n.func)
        attr = n.func.attr if isinstance(n.func, ast.Attribute) else name
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        if attr in SQL_CALLS and n.args:
            chk = _Checker(scopes, enclosing(n))
            if chk.built(n.args[0]) and not chk.safe(n.args[0]):
                hit("sql", n, n.args[0])
        if "shell" in kw and not (isinstance(kw["shell"], ast.Constant) and kw["shell"].value is False):
            hit("shell", n)
        elif name in SHELL_CALLS or attr == "subprocess_shell":
            hit("shell", n)
        if isinstance(n.func, ast.Name) and name in ("eval", "exec"):
            hit("eval", n)
        mod, _, fn = name.rpartition(".")
        if (mod in DESER_MODULES and fn in ("load", "loads", "Unpickler")) or name == "shelve.open":
            hit("deser", n)
        if mod == "yaml" and fn in ("unsafe_load", "unsafe_load_all", "full_load", "full_load_all"):
            hit("deser", n)
        if mod == "yaml" and fn in ("load", "load_all"):
            loader = kw.get("Loader", n.args[1] if len(n.args) > 1 else None)
            if _dotted(loader).rsplit(".", 1)[-1] not in SAFE_YAML_LOADERS | scopes.loaders:
                hit("deser", n)
        if isinstance(kw.get("verify"), ast.Constant) and kw["verify"].value is False:
            hit("tls", n)
        if name.endswith("_create_unverified_context"):
            hit("tls", n)
    return found


def scan_web(src: str, path: str = "<snippet>") -> list[tuple[str, str, str, int]]:
    return [(path, "web-html", line.strip(), i) for i, line in enumerate(src.splitlines(), 1)
            if WEB_SINK.search(line) and not line.lstrip().startswith(("//", "*"))]


def _shipped_web(p: Path) -> bool:
    return not re.search(r"\.(test|spec)\.[jt]sx?$", p.name) and "node_modules" not in p.parts


def scan_repo() -> list[tuple[str, str, str, int]]:
    found = []
    for root in PY_ROOTS:
        for f in sorted((ROOT / root).rglob("*.py")):
            found += scan_python(f.read_text(encoding="utf-8"), f.relative_to(ROOT).as_posix())
    for root in WEB_ROOTS:
        for f in sorted(p for ext in ("*.ts", "*.tsx", "*.js", "*.jsx") for p in (ROOT / root).rglob(ext)):
            if _shipped_web(f):
                found += scan_web(f.read_text(encoding="utf-8"), f.relative_to(ROOT).as_posix())
    return found


def load_baseline(text: str) -> dict[tuple[str, str, str], str]:
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(" :: ")
        assert len(parts) == 4 and all(p.strip() for p in parts), f"security_baseline.txt:{n} needs path :: rule :: key :: reason"
        out[tuple(p.strip() for p in parts[:3])] = parts[3].strip()
    return out


# ------------------------------------------------------------------ the guard


def test_every_scanned_root_exists():  # a moved folder must not silently drop out of the scan
    assert [r for r in PY_ROOTS + WEB_ROOTS if not (ROOT / r).is_dir()] == []


def test_no_new_unsafe_pattern():
    allowed, used = load_baseline(BASELINE.read_text(encoding="utf-8")), set()
    new = []
    for p, rule, key, line in scan_repo():
        if (p, rule, key) not in allowed or (p, rule, key) in used:  # one line covers one site: a copy elsewhere fails
            new.append(f"{p}:{line} [{rule}] {key}")
        used.add((p, rule, key))
    assert not new, ("unsafe pattern (see docs/security-checks.md): use bound parameters, synapse.sqlsafe, an argv "
                     "list, a safe loader; or add a reviewed line to tests/security_baseline.txt\n" + "\n".join(new))


def test_baseline_has_no_stale_entries():
    seen = {(p, rule, key) for p, rule, key, _ in scan_repo()}
    stale = [" :: ".join(k) for k in load_baseline(BASELINE.read_text(encoding="utf-8")) if k not in seen]
    assert not stale, "these baseline lines match no code any more; delete them:\n" + "\n".join(stale)


# ------------------------------------------------------------------ self-test: the guard catches seeded bad code

BAD = {
    "sql": [
        'def f(db, name):\n    db.execute(f"SELECT * FROM t WHERE name = \'{name}\'")',
        'def f(db, name):\n    db.execute("SELECT * FROM t WHERE name = \'%s\'" % name)',
        'def f(db, name):\n    db.execute("SELECT * FROM t WHERE name = \'" + name + "\'")',
        'def f(db, name):\n    db.execute("SELECT * FROM t WHERE name = \'{}\'".format(name))',
        'def f(db, name):\n    q = f"DELETE FROM {name}"\n    db.executescript(q)',
        'def f(db, cols):\n    db.executemany(f"INSERT INTO t ({\',\'.join(cols)}) VALUES (?)", [])',
        'def f(db, req):\n    sql = "SELECT 1"\n    if req:\n        sql += req.args["w"]\n    db.execute(sql)',
        'def f(db, w):\n    sql, args = "SELECT 1 WHERE " + w, []\n    db.execute(sql, args)',
        'def f(db, tables):\n    for t in tables:\n        db.execute(f"DELETE FROM {t}")',
        'def f(db, ts):\n    return sum(db.execute(f"DELETE FROM {t}").rowcount for t in ts)',
        'T = {"a": "x"}\ndef f(db, k, d):\n    db.execute(f"DELETE FROM {T.get(k, d)}")',
        'def f(db):\n    q = lambda t: db.execute(f"SELECT COUNT(*) FROM {t}")',
        'def f(db, t):\n    db.execute(f"DELETE FROM {t}")\n    t = "x"',
        'class B:\n    name: str = ""\ndef f(db, body):\n    db.execute(f"SELECT 1 FROM t WHERE n=\'{body.name}\'")',
        'class S:\n    t = "a"\n    def __init__(self, t):\n        self.t = t\n    def g(self, db):\n'
        '        db.execute(f"DELETE FROM {self.t}")',
        'def ident(x, y):\n    return x\ndef f(db, t):\n    db.execute(f"DELETE FROM {ident(t, ())}")',  # not synapse.sqlsafe
        'from pathlib import Path\ndef f(db, n):\n    db.executescript(Path(__file__).with_name(n).read_text())',
    ],
    "shell": ['import subprocess\nsubprocess.run(cmd, shell=True)', 'import os\nos.system("ls " + d)',
              'import subprocess\nsubprocess.Popen(c, shell=flag)', 'import asyncio\nasyncio.create_subprocess_shell(c)'],
    "eval": ['eval(x)', 'exec(code)'],
    "deser": ['import pickle\npickle.loads(b)', 'import yaml\nyaml.load(s)', 'import yaml\nyaml.load(s, Loader=yaml.Loader)',
              'import yaml\nyaml.unsafe_load(s)', 'import marshal\nmarshal.load(f)'],
    "tls": ['import httpx\nhttpx.get(u, verify=False)', 'import requests\nrequests.Session().post(u, verify=False)',
            'import ssl\nssl._create_unverified_context()'],
}

GOOD = [
    'def f(db, name):\n    db.execute("SELECT * FROM t WHERE name = ?", (name,))',
    'COLS = "a, b"\ndef f(db, i):\n    db.execute(f"SELECT {COLS} FROM t WHERE id=?", (i,))',
    '_C = ("a", "b")\ndef f(db, v):\n    db.execute(f"INSERT INTO t({\', \'.join(_C)}) VALUES({\',\'.join(\'?\' * len(_C))})", v)',
    'from synapse.sqlsafe import ident, marks\ndef f(db, t, ids):\n'
    '    db.execute(f"DELETE FROM {ident(t, {\'a\', \'b\'})} WHERE id IN ({marks(len(ids))})", ids)',
    'def f(db):\n    for t in ("mem", "episodes"):\n        db.execute(f"DELETE FROM {t}")',
    'def f(db, w):\n    sql = "SELECT 1 FROM t"\n    if w:\n        sql += " WHERE a=?"\n    db.execute(sql, (w,) if w else ())',
    'class S:\n    _COLS = "a, b"\n    def g(self, i):\n        self._db.execute(f"SELECT {self._COLS} FROM t WHERE id=?", (i,))',
    'def f(db, w):\n    sql, args = "SELECT 1 FROM t", []\n    if w:\n        sql, args = sql + " AND a=?", args + [w]\n    db.execute(sql, args)',
    'def f(db, c):\n    return sum(db.execute(f"DELETE FROM {t} WHERE c=?", (c,)).rowcount for t in ("a", "b"))',
    'T = {"a": ("x",)}\ndef f(db, k):\n    for t in T.get(k, ()):\n        db.execute(f\'DELETE FROM "{t}"\')',
    'R = "CASE " + " ".join(f"WHEN \'{t}\' THEN {i}" for i, t in enumerate(("a", "b"))) + " END"\n'
    'def f(db):\n    db.execute("SELECT 1 ORDER BY " + R)',
    'from pathlib import Path\ndef f(db):\n    db.executescript(Path(__file__).with_name("schema.sql").read_text())',
    'from synapse import sqlsafe\ndef f(db, t):\n    db.execute(f"DELETE FROM {sqlsafe.ident(t, {\'a\'})}")',
    'def f(db, sql, args):\n    db.execute(sql, args)',  # built by the caller; the caller is what gets checked
    'import subprocess\nsubprocess.run(["ls", d], shell=False)',
    'import yaml\nyaml.load(s, Loader=yaml.SafeLoader)',
    'import yaml\nclass L(yaml.SafeLoader):\n    pass\nyaml.load(s, Loader=L)',
    'import httpx\nhttpx.get(u, verify="/ca.pem")',
    'x = "eval(1)"  # a string, not a call',
]


@pytest.mark.parametrize("rule,src", [(r, s) for r, srcs in BAD.items() for s in srcs])
def test_self_test_catches_seeded_bad_code(rule, src):
    assert rule in {f[1] for f in scan_python(src)}, src


@pytest.mark.parametrize("src", GOOD)
def test_self_test_passes_safe_code(src):
    assert scan_python(src) == [], src


def test_self_test_web_sinks():
    assert scan_web("el.innerHTML = msg;\n<div dangerouslySetInnerHTML={{__html: x}} />")[0][1] == "web-html"
    assert len(scan_web("el.innerHTML = msg;\n<div dangerouslySetInnerHTML={{__html: x}} />")) == 2
    assert scan_web("el.textContent = msg; // innerHTML is banned") == []


def test_self_test_baseline_matches_only_the_exact_site(tmp_path):
    src = 'def f(db, t):\n    db.execute(f"DELETE FROM {t}")'
    (p, rule, key, _), = scan_python(src, "synapse/x.py")
    allowed = load_baseline(f"{p} :: {rule} :: {key} :: reviewed")
    changed = scan_python(src.replace("DELETE FROM", "DROP TABLE"), "synapse/x.py")[0]
    assert (p, rule, key) in allowed and changed[:3] not in allowed
    with pytest.raises(AssertionError):
        load_baseline("synapse/x.py :: sql :: key-without-reason")


def test_sqlsafe_helpers():
    from synapse.sqlsafe import ident, marks
    assert ident("dob", ("voice", "dob")) == "dob" and marks(3) == "?,?,?" and marks(0) == ""
    for bad in ("x", "dob; DROP TABLE customers", ""):
        with pytest.raises(ValueError):
            ident(bad, ("voice", "dob", "dob; DROP TABLE customers"))
