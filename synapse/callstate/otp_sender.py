"""One-time code delivery (ADR 0079). Call-state hands each new code to a CodeSender.
A sender never logs, audits or traces the code, and never puts it or the contact in an exception message.
A production provider is a new class here and a new OTP_SENDER value in sender_from_env."""
import re
from typing import Protocol

DEMO_CONTACTS = {"C1001": "+44 7700 900101", "C1002": "+44 7700 900102", "C2001": "+44 7700 900201",
                 "C2002": "+44 7700 900202", "C2003": "+44 7700 900203", "C2004": "+44 7700 900204",
                 "C2005": "+44 7700 900205", "C2006": "+44 7700 900206"}  # the registered contact the code is "sent" to
ADDED_CONTACT = re.compile(r"\+44 7700 900[3-9][0-9]{2}")  # add-customer's: inside Ofcom's reserved drama numbers (07700 900000 to 900999)
SENDERS = ("demo_phone",)  # the OTP_SENDER values


class SendFailed(Exception):
    """The code did not go out. Fixed text only: never the code or the contact."""


class CodeSender(Protocol):
    def send(self, call_id: str, contact: str, code: str) -> None: ...  # raises SendFailed

    def withdraw(self, call_id: str) -> None: ...  # the code is dead: stop showing it. Idempotent


class DemoPhoneSender:
    """Demo callers only: the code waits in process memory for the demo phone (the caller page's and the console's).
    No db, log, audit row or trace sees it. A contact that is not a demo caller's is refused, so no real number is ever sent to."""

    def __init__(self, cap: int = 1000) -> None:
        self.outbox: dict[str, str] = {}  # call id -> the code last sent; insertion order is age
        self.cap = cap  # a call that is never ended or read cannot grow it without bound: the oldest goes first

    def send(self, call_id: str, contact: str, code: str) -> None:
        if contact not in DEMO_CONTACTS.values() and not ADDED_CONTACT.fullmatch(contact):
            raise SendFailed("not a demo contact")
        self.outbox.pop(call_id, None)
        self.outbox[call_id] = code
        while len(self.outbox) > self.cap:
            del self.outbox[next(iter(self.outbox))]

    def withdraw(self, call_id: str) -> None:
        self.outbox.pop(call_id, None)

    def peek(self, call_id: str) -> str | None:
        return self.outbox.get(call_id)


def sender_from_env(env) -> CodeSender | None:
    name = env.get("OTP_SENDER", "")
    if not name:
        return None
    if name == "demo_phone":
        if env.get("SYNAPSE_REQUIRE_TLS", "") not in ("", "0"):  # the product posture, same allowlist as the demo seed
            raise ValueError("the demo phone sender is refused in the product posture")
        return DemoPhoneSender()
    raise ValueError(f"OTP_SENDER must be unset or one of: {', '.join(SENDERS)}")  # never the input: it may be anything
