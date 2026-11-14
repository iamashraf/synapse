import calendar
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES
from synapse.tls.certdates import validity
from tests.tlsutil import NOW


def epoch(dt):
    return calendar.timegm(dt.utctimetuple())


@pytest.fixture(scope="module")
def pem(tmp_path_factory):
    ca = LocalCA.create(tmp_path_factory.mktemp("ca") / "ca", NOW)
    return ca.issue(IDENTITIES["callstate"], "server", NOW).cert_pem


def make(not_before, not_after):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "t")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(not_before).not_valid_after(not_after).sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.DER)


def test_matches_cryptography_for_pem_and_der(pem):
    c = x509.load_pem_x509_certificate(pem)
    want = (epoch(c.not_valid_before_utc), epoch(c.not_valid_after_utc))
    assert validity(pem) == want
    assert validity(c.public_bytes(serialization.Encoding.DER)) == want


def test_pem_bundle_uses_first_certificate(pem):
    assert validity(pem + pem) == validity(pem)


def test_utctime_before_and_after_1950_split():
    d = make(datetime(1999, 1, 2, 3, 4, 5, tzinfo=timezone.utc), datetime(2049, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
    assert validity(d) == (epoch(datetime(1999, 1, 2, 3, 4, 5)), epoch(datetime(2049, 12, 31, 23, 59, 59)))


def test_generalized_time_after_2049():
    d = make(datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2051, 6, 7, 8, 9, 10, tzinfo=timezone.utc))
    assert b"20510607080910Z" in d
    assert validity(d) == (epoch(datetime(2024, 1, 1)), epoch(datetime(2051, 6, 7, 8, 9, 10)))


def test_every_truncation_raises(pem):
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    for n in range(len(der)):
        with pytest.raises(ValueError):
            validity(der[:n])


def test_trailing_bytes_rejected(pem):
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    with pytest.raises(ValueError):
        validity(der + b"\x00")


def test_wrong_outer_tag(pem):
    der = bytearray(x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER))
    der[0] = 0x31
    with pytest.raises(ValueError):
        validity(bytes(der))


def test_wrong_inner_tag_serial(pem):
    der = x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)
    i = der.index(b"\xa0\x03\x02\x01\x02") + 5  # the serial INTEGER follows the [0] version
    bad = bytearray(der)
    bad[i] = 0x04
    with pytest.raises(ValueError):
        validity(bytes(bad))


def test_oversized_and_indefinite_lengths():
    for blob in (b"\x30\x84\xff\xff\xff\xff", b"\x30\x85\x01\x00\x00\x00\x00", b"\x30\x80\x00\x00", b"\x30\x82\x00\x05\x00"):
        with pytest.raises(ValueError):
            validity(blob)


def test_input_cap():
    with pytest.raises(ValueError):
        validity(b"\x30\x82\xff\xff" + b"\x00" * 70000)


def test_bad_time_digits_and_zone():
    d = make(datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2030, 1, 1, tzinfo=timezone.utc))
    for old, new in ((b"240101000000Z", b"24010100000XZ"), (b"240101000000Z", b"240101000000+"), (b"240101000000Z", b"241301000000Z")):
        with pytest.raises(ValueError):
            validity(d.replace(old, new, 1))


def test_pem_without_certificate_and_garbage():
    for blob in (b"", b"-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n", b"hello", b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"):
        with pytest.raises(ValueError):
            validity(blob)
