"""Key files: read once at start-up, never held in a type that prints.

The ownership check needs the in-container st_uid to equal the process euid. On the compose
bind mounts the file shows as owned by the container uid (1000). The pre-deploy gate measures
this with a throwaway container using the same bind.

secret_from_env is the one way a service reads a credential named in its environment: NAME_FILE names the file,
a plain NAME is the transition fallback (refused under SYNAPSE_REQUIRE_SECRET_FILES=1). Standard library only:
call-state, memory and the console import it without the provider SDKs (tests/test_secret_reads_use_helper.py)."""
import errno
import hmac
import logging
import os
import re
import stat
from collections.abc import Mapping

MAX_SECRET_BYTES = 4096
STRICT_ENV = "SYNAPSE_REQUIRE_SECRET_FILES"
CONTAINER_SECRETS = "/run/secrets/"  # mounts here may be 0444 (podman native secrets): no mode warning
# a credential-looking variable name; ALLOWED_NAMES are matches that hold config, not a credential (ids, paths, switches)
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|_KEY$|KEYS|AUTH|SALT|PEPPER")
ALLOWED_NAMES = frozenset({
    STRICT_ENV, "LIVEKIT_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_INIT_PROJECT_PUBLIC_KEY",  # key ids, public by design
    "NEXTAUTH_URL", "AUTH_DISABLE_SIGNUP", "CALL_TOKEN_TTL", "CALLER_ENDED_TOKEN_SECONDS", "TOKENIZERS_PARALLELISM",
    "ASSISTANT_DAILY_TOKENS_PER_ADMIN", "ASSISTANT_SESSION_TOKENS",
    "ASSISTANT_DAILY_TOKENS_PER_ADMIN_SOFT", "ASSISTANT_SESSION_TOKENS_SOFT",
    "FIRST_TOKEN_DEADLINE", "HANDOFF_FIRST_TOKEN_DEADLINE",  # numeric caps and seconds, not credentials
    "GF_AUTH_ANONYMOUS_ENABLED",  # Grafana switch ("false"), not a credential
    "AUDIT_KEYS",  # stack.sh's audit key directory, a path
})

log = logging.getLogger(__name__)


class ConfigError(ValueError):
    """The message names the file, the entry and the field. It never holds a configured value."""


class SecretFileError(ConfigError):
    def __init__(self, message: str, why: str):
        super().__init__(message)
        self.why = why  # the reason alone, for a caller that words its own message


class Redacted:
    """A secret value. Every way of printing or pickling it hides it; reveal() is the one way out."""
    __slots__ = ("_v",)

    def __init__(self, value: str):
        self._v = value

    def reveal(self) -> str:
        return self._v

    def __repr__(self) -> str:
        return "Redacted(***)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "Redacted(***)"

    def __reduce__(self):
        raise TypeError("a secret is not pickled")

    def __eq__(self, other) -> bool:
        if not isinstance(other, Redacted):
            return NotImplemented
        return hmac.compare_digest(self._v.encode(), other._v.encode())

    __hash__ = None  # type: ignore[assignment]


def _read_checked(path: str, entry: str, *, perms: bool = True) -> bytes:
    def refuse(why: str) -> SecretFileError:
        return SecretFileError(f"entry {entry}: key file {path}: {why}", why)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOFOLLOW: a symlink is refused, not read
    except OSError as e:
        raise refuse("is a symlink" if e.errno == errno.ELOOP else "cannot be opened") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise refuse("is not a regular file")
        if perms and st.st_mode & 0o077:
            raise refuse(f"mode {st.st_mode & 0o777:o} lets group or other read it; use 600")
        if not perms and st.st_mode & 0o777 & ~0o600 and not path.startswith(CONTAINER_SECRETS):
            log.warning("entry %s: key file %s has mode %o; use 600 on the host", entry, path, st.st_mode & 0o777)
        if perms and st.st_uid != os.geteuid():
            raise refuse("is not owned by the running user")
        if st.st_size == 0 or st.st_size > MAX_SECRET_BYTES:
            raise refuse(f"must be 1 to {MAX_SECRET_BYTES} bytes")
        data = os.read(fd, MAX_SECRET_BYTES + 1)
        if len(data) > MAX_SECRET_BYTES:  # the file grew after fstat
            raise refuse(f"must be 1 to {MAX_SECRET_BYTES} bytes")
        return data
    finally:
        os.close(fd)


def read_secret_bytes(path: str, *, entry: str) -> bytes:
    """The exact file bytes (no decode, no strip), 1 to 4096 bytes, same checks as read_secret_file.
    The return is a plain bytes: the caller keeps it out of logs and error text."""
    return _read_checked(path, entry)


def read_secret_file(path: str, *, entry: str) -> Redacted:
    """Refuses a missing, empty, oversize, symlinked or non-regular file, one a group or other can access,
    one not owned by the running user, or one that is not valid UTF-8 text.
    The error names the entry and the path, never the content."""
    data = _read_checked(path, entry)
    try:
        value = data.decode("utf-8").strip()
        err = None
    except UnicodeDecodeError:
        err = "is not valid UTF-8 text; use read_secret_bytes"
    if err:  # raised outside the except block so no __context__ keeps the raw bytes
        raise SecretFileError(f"entry {entry}: key file {path}: {err}", err)
    if not value:
        why = "is empty"
        raise SecretFileError(f"entry {entry}: key file {path}: {why}", why)
    return Redacted(value)


def plain_secret_names(env: Mapping[str, str]) -> list[str]:
    """The names in env that look like a credential carried as a plain value: set, non-empty, not NAME_FILE, not allowed."""
    return sorted(k for k, v in env.items() if v and SECRET_NAME.search(k) and not k.endswith("_FILE") and k not in ALLOWED_NAMES)


def check_secret_env(env: Mapping[str, str] = os.environ) -> None:
    """Start-up check: under SYNAPSE_REQUIRE_SECRET_FILES=1 any plain credential in the environment stops the service (names only)."""
    if env.get(STRICT_ENV) == "1" and (bad := plain_secret_names(env)):
        raise ConfigError(f"{STRICT_ENV}=1: plain credential variables set: {', '.join(bad)}; deliver each as NAME_FILE")


def secret_from_env(name: str, env: Mapping[str, str] | None = None, *, required: bool = True,
                    as_bytes: bool = False, strict_mode: bool = False) -> "Redacted | bytes | None":
    """NAME_FILE set: the file's text stripped, as read_secret_file does (as_bytes: the exact bytes). NAME and NAME_FILE both set:
    refused. Plain NAME only: refused under SYNAPSE_REQUIRE_SECRET_FILES=1, else used with a warning (the transition).
    Neither: None, or refused when required. The group/other and owner checks run only with strict_mode, since
    container secret mounts are often 0444 root; a host file wider than 600 is logged. Errors name the variable and the
    path, never the value."""
    env = os.environ if env is None else env
    path, plain = env.get(f"{name}_FILE", ""), env.get(name, "")

    def refuse(why: str) -> SecretFileError:
        return SecretFileError(f"{name}: {why}", why)
    if path and plain:
        raise refuse(f"both {name} and {name}_FILE are set; set only {name}_FILE")
    if plain:
        if env.get(STRICT_ENV) == "1":
            raise refuse(f"a plain environment value is refused under {STRICT_ENV}=1; set {name}_FILE")
        log.warning("%s is read from a plain environment value; move it to %s_FILE", name, name)
        return plain.encode() if as_bytes else Redacted(plain)
    if not path:
        if required:
            raise refuse(f"{name}_FILE is not set")
        return None
    data = _read_checked(path, f"{name}_FILE", perms=strict_mode)
    if as_bytes:
        return data
    try:
        text = data.decode("utf-8")
        err = None
    except UnicodeDecodeError:
        err = f"{path} is not valid UTF-8 text"
    if err:  # outside the except block: no __context__ keeps the raw bytes
        raise refuse(err)
    text = text.strip()   # as read_secret_file: one key file gives one value whichever reader loads it
    if not text:
        raise refuse(f"{path} is empty")
    return Redacted(text)
