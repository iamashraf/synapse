"""The two ways SQL text may vary at run time: a table or column name from a fixed set, and a list of ? marks.

tests/test_security_patterns.py accepts a call to either inside SQL text; any other run-time value there fails it.
Values always go in as bound parameters.
"""
import re

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def ident(name: str, allowed) -> str:
    """Return name for use as a table or column name, or raise ValueError unless it is in allowed."""
    if name not in allowed or not _NAME.match(name):
        raise ValueError(f"SQL identifier not allowed: {name!r}")
    return name


def marks(n: int) -> str:
    """'?,?,?' for an IN (...) list of n bound values."""
    return ",".join("?" * int(n))
