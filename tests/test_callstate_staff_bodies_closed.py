"""Every body a /staff or /admin route reads refuses a field it does not name (extra=forbid), nested models included.
A field that is accepted but never read is how a dead input (the old presence display_name) survives a migration."""
import typing

from pydantic import BaseModel

from tests.test_staff_escalation import World


def _models(t, seen):
    if isinstance(t, type) and issubclass(t, BaseModel) and t not in seen:
        seen.add(t)
        for f in t.model_fields.values():
            _models(f.annotation, seen)
    for a in typing.get_args(t):
        _models(a, seen)
    return seen


def _bodies(dep):
    for b in dep.body_params:
        found = _models(b.field_info.annotation, set())
        yield from found or [b.field_info.annotation]  # a dict, Any or dataclass body has no closed model: flagged below
    for sub in dep.dependencies:
        yield from _bodies(sub)


def test_every_staff_route_body_is_closed(tmp_path, monkeypatch):
    app = World(tmp_path, monkeypatch).app
    seen, open_ = 0, []
    for r in app.routes:
        if not getattr(r, "path", "").startswith(("/staff", "/admin")) or getattr(r, "dependant", None) is None:
            continue
        for m in _bodies(r.dependant):
            seen += 1
            if not (isinstance(m, type) and issubclass(m, BaseModel)) or m.model_config.get("extra") != "forbid":
                open_.append(f"{sorted(r.methods)} {r.path}: {getattr(m, '__name__', m)}")
    assert seen >= 10 and open_ == []  # the floor proves the walk found the bodies
