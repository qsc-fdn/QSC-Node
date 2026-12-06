# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""In-house replacements for the small `pyqrllib` helpers QSC used.

Only the byte/hash/random utilities live here; the QRL XMSS/XmssFast stack was
dropped in favour of ML-DSA (see ``qsc.crypto.slhdsa``). Signatures and address
derivation are handled elsewhere; this module exists so consensus code no longer
imports `pyqrllib` for trivial conversions.
"""
import hashlib
import os


def bin2hstr(data) -> str:
    """Lower-case hex string for ``bytes`` (mirrors ``pyqrllib.bin2hstr``)."""
    if isinstance(data, str):
        return data
    return bytes(data).hex()


def hstr2bin(text) -> bytes:
    """Bytes for a hex string (mirrors ``pyqrllib.hstr2bin``)."""
    if isinstance(text, (bytes, bytearray)):
        return bytes(text)
    return bytes.fromhex(text)


def sha2_256(message) -> bytes:
    return hashlib.sha256(bytes(message)).digest()


def sha2_256_n(message, count) -> bytes:
    data = bytes(message)
    for _ in range(int(count)):
        data = hashlib.sha256(data).digest()
    return data


def getRandomSeed(count, extra: str = '') -> bytes:
    return os.urandom(int(count))


def str2bin(text) -> bytes:
    if isinstance(text, str):
        return text.encode()
    return bytes(text)
