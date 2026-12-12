"""The name a console user's action is recorded under in another service (a document approval, an answer review)."""
import re

APPROVER = re.compile(r"[a-z][a-z0-9_.-]{1,40}")   # the knowledge service's approver and reviewer pattern


def approver_name(user) -> str:
    """The user's staff id (it matches the approver pattern). Documents and reviews stored before that carry a name or user-<id>."""
    return user.staff_id
