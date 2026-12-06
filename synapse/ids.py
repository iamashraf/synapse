"""The one id shape: 32 lowercase hex characters (secrets.token_hex(16)), for call ids and answer ids."""
import re

HEX32 = re.compile(r"[0-9a-f]{32}")
