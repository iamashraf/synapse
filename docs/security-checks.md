# Security checks

`tests/test_security_patterns.py` reads the shipped code and fails on patterns that lead to injection. It runs in the normal pytest suite and takes under a second. It needs no extra tools.

## What fails the check

| Rule | Fails on | Use instead |
|------|----------|-------------|
| `sql` | SQL text built at run time (f-string, `%`, `+`, `.format`, `.join`) and passed to `execute`, `executemany` or `executescript` | `?` bound parameters; `synapse.sqlsafe` for names |
| `shell` | `shell=` set to anything but `False`, `os.system`, `os.popen`, `subprocess.getoutput`, `create_subprocess_shell` | an argv list |
| `eval` | `eval(...)`, `exec(...)` | `json.loads`, `ast.literal_eval` |
| `deser` | `pickle`, `marshal` or `dill` loads, `shelve.open`, `yaml.load` without a safe loader, `yaml.unsafe_load`, `yaml.full_load` | JSON, `yaml.safe_load` |
| `tls` | `verify=False`, `ssl._create_unverified_context` | a CA file path for `verify` |
| `web-html` | `dangerouslySetInnerHTML`, `.innerHTML`, `.outerHTML`, `insertAdjacentHTML`, `document.write` in the web apps | text nodes and JSX |

Python is checked under `synapse/`, `scripts/` and `deploy/` with `ast`, so comments and strings never trigger it. Web sources are checked under `synapse/console/web/src`, `synapse/console/web/customer/src` and `demos/player/src`. Test files are skipped.

## Writing SQL that passes

Values always go in as `?` parameters. SQL text may still vary when every run-time piece is fixed in the source: a constant, a constant of another `synapse` module, or a loop over a literal tuple.

A table or column name chosen at run time goes through `ident`, which raises unless the name is in a fixed set. An `IN (...)` list uses `marks`:

```python
from synapse.sqlsafe import ident, marks

col = ident(kind, ("voice", "dob"))
db.execute(f"SELECT {col}_failures FROM customers WHERE id IN ({marks(len(ids))})", ids)
```

## The baseline

`tests/security_baseline.txt` lists reviewed sites that are safe but that the check cannot prove safe. Each line is one site:

```
<path> :: <rule> :: <expression, as the failing test prints it> :: <why it is safe>
```

- The key is the exact expression, so a new site or a changed one fails again.
- One line covers one site. The same expression added again in that file fails.
- A line that matches no code fails the test, so the file only shrinks.
- Never list a whole file or directory. Prefer `ident` over a new line.

A function parameter is always treated as unknown, even when it is reassigned. Put the `ident` result in a new name, as in the example above.

## What it does not catch

- SQL built in one function and passed as a parameter to a wrapper. The check follows names inside a function and module constants, not calls between functions.
- Path traversal, SSRF, open redirects, weak hashing and secrets in logs. These need a reviewer. The last audit found none.
- Calls through an alias, such as `from os import system` or `from pickle import loads`.
