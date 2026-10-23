# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
SLH-DSA signatures (FIPS 205, SPHINCS+ lineage).

QSC uses ``SLH-DSA-SHA2-256s``: stateless, hash-based, NIST Level 5. Being
stateless there is no one-time-signature index, no key exhaustion and no tree
height - so an address is a plain 64-byte hash (see ``qsc.crypto.address``).
"""
from pqcrypto.sign import slh_dsa_sha2_256s as _slh

ALGORITHM = _slh.ALGORITHM
PUBLIC_KEY_SIZE = _slh.PUBLIC_KEY_SIZE      # 64 bytes
SECRET_KEY_SIZE = _slh.SECRET_KEY_SIZE      # 128 bytes
SIGNATURE_SIZE = _slh.SIGNATURE_SIZE        # 29,792 bytes


def generate_keypair():
    """Return ``(public_key, secret_key)``."""
    return _slh.keygen()


def sign(secret_key: bytes, message: bytes) -> bytes:
    return bytes(_slh.sign(bytes(secret_key), bytes(message)))


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        _slh.verify(bytes(public_key), bytes(message), bytes(signature))
        return True
    except Exception:
        return False


def validate_signature(message: bytes, signature, public_key) -> bool:
    """Full cryptographic verification (used by transaction validation)."""
    if public_key is None or len(public_key) != PUBLIC_KEY_SIZE:
        return False
    if signature is None or len(signature) != SIGNATURE_SIZE:
        return False
    return verify(public_key, message, signature)


def validate_signature_shape(signature, public_key) -> bool:
    """Cheap structural check (used when accepting txs from peers/API)."""
    return (public_key is not None and len(public_key) == PUBLIC_KEY_SIZE and
            signature is not None and len(signature) == SIGNATURE_SIZE)



def is_slhdsa_pk(public_key) -> bool:
    """SLH-DSA public keys are exactly 64 bytes (XMSS/XMSS^MT keys are 67)."""
    return public_key is not None and len(public_key) == PUBLIC_KEY_SIZE


class KeyPair:
    """Minimal SLH-DSA key pair used by wallets and tests."""

    def __init__(self, public_key: bytes, secret_key: bytes):
        self.pk = bytes(public_key)
        self.sk = bytes(secret_key)

    @classmethod
    def generate(cls):
        public_key, secret_key = generate_keypair()
        return cls(public_key, secret_key)

    def sign(self, message: bytes) -> bytes:
        return sign(self.sk, message)
