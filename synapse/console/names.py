"""The name a console user's action is recorded under in another service (a document approval, an answer review)."""
import re

APPROVER = re.compile(r"[a-z][a-z0-9_.-]{1,40}")   # the knowledge service's approver and reviewer pattern


def approver_name(user) -> str:
    """The user's name when it is a plain one, else user-<id>."""
    name = user.name.lower()
    return name if APPROVER.fullmatch(name) else f"user-{user.id}"
