"""Read notBefore/notAfter from a certificate with the standard library only. Not a trust decision: the TLS stack verifies."""
import binascii
import calendar
import ssl

MAX_INPUT = 64 * 1024
MAX_DEPTH = 4


def _tlv(buf: bytes, pos: int, end: int, depth: int) -> tuple[int, int, int, int]:
    """Returns (tag, value_start, value_end, next_pos). Definite lengths only, checked against `end`."""
    if depth > MAX_DEPTH or end - pos < 2:
        raise ValueError("truncated or too deep")
    tag, n = buf[pos], buf[pos + 1]
    pos += 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or k > 4 or end - pos < k:
            raise ValueError("bad length")
        n = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    if n > end - pos:
        raise ValueError("length exceeds data")
    return tag, pos, pos + n, pos + n


def _expect(buf: bytes, pos: int, end: int, tag: int, depth: int) -> tuple[int, int, int]:
    t, s, e, nxt = _tlv(buf, pos, end, depth)
    if t != tag:
        raise ValueError("unexpected tag")
    return s, e, nxt


def _time(buf: bytes, pos: int, end: int, depth: int) -> tuple[int, int]:
    t, s, e, nxt = _tlv(buf, pos, end, depth)
    raw = buf[s:e]
    if t == 0x17 and len(raw) == 13:
        yy, rest = int(raw[:2]), raw[2:]
        year = (1900 if yy >= 50 else 2000) + yy
    elif t == 0x18 and len(raw) == 15:
        year, rest = int(raw[:4]), raw[4:]
    else:
        raise ValueError("bad time type")
    if not (raw[:-1].isdigit() and raw.endswith(b"Z")):
        raise ValueError("bad time digits")
    mo, d, h, mi, sec = (int(rest[i:i + 2]) for i in range(0, 10, 2))
    if not (1 <= mo <= 12 and 1 <= d <= 31 and h < 24 and mi < 60 and sec < 61):
        raise ValueError("bad time value")
    return calendar.timegm((year, mo, d, h, mi, sec)), nxt


def validity(data: bytes) -> tuple[int, int]:
    """(not_before, not_after) as epoch seconds, from the first certificate in PEM or DER bytes. Raises ValueError on any problem."""
    if len(data) > MAX_INPUT:
        raise ValueError("input too large")
    try:
        if b"-----BEGIN" in data:
            text = data.decode("ascii")
            start = text.index("-----BEGIN CERTIFICATE-----")
            data = ssl.PEM_cert_to_DER_cert(text[start:text.index("-----END CERTIFICATE-----", start) + 25])
        # DER from here on; a PEM body that decodes to nothing falls out as a truncated read below
        s, e, nxt = _expect(data, 0, len(data), 0x30, 0)
        if nxt != len(data):
            raise ValueError("trailing bytes")
        s, e, _ = _expect(data, s, e, 0x30, 1)  # tbsCertificate
        if s < e and data[s] == 0xA0:
            s = _tlv(data, s, e, 2)[3]
        for tag in (0x02, 0x30, 0x30):  # serial, signature, issuer
            s = _expect(data, s, e, tag, 2)[2]
        vs, ve, _ = _expect(data, s, e, 0x30, 2)
        not_before, p = _time(data, vs, ve, 3)
        not_after, p = _time(data, p, ve, 3)
        if p != ve:
            raise ValueError("trailing bytes in validity")
        return not_before, not_after
    except (UnicodeDecodeError, binascii.Error) as exc:
        raise ValueError("unreadable certificate") from exc
