"""The id shapes: 32 lowercase hex characters (secrets.token_hex(16)) for call ids and answer ids; the staff id for a person."""
import re

HEX32 = re.compile(r"[0-9a-f]{32}")
# One id per person at every service boundary: a role prefix and a counter. One map, so a new role changes one place.
STAFF_PREFIX = {"superuser": "su", "admin": "adm", "flow_designer": "fd", "supervisor": "sup", "agent": "agent"}
STAFF_ID = re.compile(rf"({'|'.join(STAFF_PREFIX.values())})-[0-9]{{4,8}}")
# Actor names that are not people. A login name may be neither of these nor shaped like a staff id, so the two never collide.
SERVICE_ACTORS = frozenset({"seed", "improvement-loop", "studio-assistant"})
