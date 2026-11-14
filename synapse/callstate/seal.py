"""Seal and open a byte string with AES-256-GCM. The only module that imports `cryptography`, so the choice is easy to swap.

File layout: MAGIC (4 bytes, "SVP" + version) + nonce (12 random bytes, new on every seal) + ciphertext and tag.
The header is the authenticated data, so a changed header fails like a changed body. Whole-file AEAD."""
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"SVP\x01"
NONCE = 12


def seal(plaintext: bytes, key: bytes) -> bytes:
    nonce = os.urandom(NONCE)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, plaintext, MAGIC)


def open_sealed(blob: bytes, key: bytes) -> bytes:
    """The plaintext, or ValueError for a wrong key, a changed byte, a wrong header or a plaintext file."""
    if len(blob) < len(MAGIC) + NONCE + 16 or blob[:len(MAGIC)] != MAGIC:
        raise ValueError("not a sealed file")
    try:
        return AESGCM(key).decrypt(blob[len(MAGIC):len(MAGIC) + NONCE], blob[len(MAGIC) + NONCE:], MAGIC)
    except InvalidTag:
        raise ValueError("sealed file failed authentication") from None
