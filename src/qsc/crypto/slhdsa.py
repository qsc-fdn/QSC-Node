# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Stateless post-quantum signatures: SLH-DSA (FIPS 205) and ML-DSA (FIPS 204).

QSC supports the hash-based ``slh_dsa_sha2_256s`` and the lattice-based
``ml_dsa_44/65/87``. All are stateless - no one-time-signature index, no key
exhaustion and no tree height - so an address is a plain 64-byte hash (see
``qsc.crypto.address``) and the verifier picks the scheme from the public-key
length (SLH-DSA 64 B; ML-DSA 1312/1952/2592 B).
"""
from pqcrypto.sign import ml_dsa_44, ml_dsa_65, ml_dsa_87

try:
    from pqcrypto.sign import slh_dsa_sha2_256s
except ImportError:  # pqcrypto 0.3.x uses the pre-FIPS module name
    from pqcrypto.sign import sphincs_sha2_256s_simple as slh_dsa_sha2_256s

from qsc.crypto.address import address_from_pk as _address_from_pk, address_to_string as _address_to_string

SCHEME_NAME = "slh_dsa_sha2_256s"
SIGNATURE_TYPE = 2

# Tiering policy: SLH-DSA for critical use, ML-DSA-44 for daily use, with
# XMSS^MT as the daily fallback. 'xmss_mt' maps to XMSS-SHA2_20/2_256.
CRITICAL_SCHEME = SCHEME_NAME
DAILY_SCHEME = "ml_dsa_44"
XMSS_MT_SCHEME = "xmss_mt"

SCHEMES = {
    "slh_dsa_sha2_256s": slh_dsa_sha2_256s,
    "ml_dsa_44": ml_dsa_44,
    "ml_dsa_65": ml_dsa_65,
    "ml_dsa_87": ml_dsa_87,
}
# Wallet-local signature type markers (SLH-DSA=2, ML-DSA=3/4/5).
SIGNATURE_TYPES = {
    "slh_dsa_sha2_256s": 2,
    "ml_dsa_44": 3,
    "ml_dsa_65": 4,
    "ml_dsa_87": 5,
}
TYPE_TO_SCHEME = {v: k for k, v in SIGNATURE_TYPES.items()}
PK_SIZE_TO_SCHEME = {module.PUBLIC_KEY_SIZE: name for name, module in SCHEMES.items()}
MAX_SIGNATURE_SIZE = max(module.SIGNATURE_SIZE for module in SCHEMES.values())

# Backward-compatible SLH-DSA constants.
ALGORITHM = slh_dsa_sha2_256s.ALGORITHM
PUBLIC_KEY_SIZE = slh_dsa_sha2_256s.PUBLIC_KEY_SIZE      # 64 bytes
SECRET_KEY_SIZE = slh_dsa_sha2_256s.SECRET_KEY_SIZE      # 128 bytes
SIGNATURE_SIZE = slh_dsa_sha2_256s.SIGNATURE_SIZE        # 29,792 bytes


def scheme_from_public_key(public_key):
    if public_key is None:
        return None
    return PK_SIZE_TO_SCHEME.get(len(public_key))


def is_stateless_pk(public_key) -> bool:
    """True for any supported stateless PQ public key (SLH-DSA / ML-DSA)."""
    return scheme_from_public_key(public_key) is not None


# Backward-compatible alias: all supported schemes are stateless.
is_slhdsa_pk = is_stateless_pk


def _keygen(module):
    if hasattr(module, 'keygen'):
        return module.keygen()
    return module.generate_keypair()


def generate_keypair(scheme=SCHEME_NAME):
    """Return ``(public_key, secret_key)`` for ``scheme``."""
    return _keygen(SCHEMES[scheme])


def sign(secret_key: bytes, message: bytes, scheme=SCHEME_NAME) -> bytes:
    return bytes(SCHEMES[scheme].sign(bytes(secret_key), bytes(message)))


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    scheme = scheme_from_public_key(public_key)
    if scheme is None:
        return False
    try:
        result = SCHEMES[scheme].verify(bytes(public_key), bytes(message), bytes(signature))
        return result is not False
    except Exception:
        return False


def validate_signature(message: bytes, signature, public_key) -> bool:
    """Full cryptographic verification (used by transaction validation)."""
    scheme = scheme_from_public_key(public_key)
    if scheme is None:
        return False
    module = SCHEMES[scheme]
    if signature is None or len(signature) != module.SIGNATURE_SIZE:
        return False
    return verify(public_key, message, signature)


def validate_signature_shape(signature, public_key) -> bool:
    """Cheap structural check (used when accepting txs from peers/API)."""
    scheme = scheme_from_public_key(public_key)
    if scheme is None:
        return False
    return signature is not None and len(signature) == SCHEMES[scheme].SIGNATURE_SIZE


class KeyPair:
    """
    Stateless PQ key pair with the attribute surface the wallet expects.

    SLH-DSA secret keys embed the public key (``sk[64:]``) so they can be
    restored from the secret key alone; ML-DSA does not, so wallets store the
    public key alongside the secret key.
    """

    def __init__(self, public_key: bytes, secret_key: bytes, scheme: str = SCHEME_NAME):
        if scheme not in SCHEMES:
            raise ValueError("Unsupported signature scheme: %s" % scheme)
        self.scheme = scheme
        self.pk = bytes(public_key)
        self.sk = bytes(secret_key)
        self.address = _address_from_pk(self.pk)
        self.qaddress = _address_to_string(self.address)
        self.hexseed = self.sk.hex()
        self.mnemonic = ''            # not mnemonic-encodable; use hexseed
        self.extended_seed = self.sk
        self.seed = self.sk
        self.height = 0
        self.hash_function = scheme
        self.signature_type = SIGNATURE_TYPES[scheme]
        self.ots_index = 0            # no one-time keys; kept for the wallet API
        self.number_signatures = None
        self.remaining_signatures = None

    @classmethod
    def generate(cls, scheme: str = SCHEME_NAME):
        public_key, secret_key = _keygen(SCHEMES[scheme])
        return cls(public_key, secret_key, scheme)

    @classmethod
    def from_keys(cls, public_key: bytes, secret_key: bytes, scheme: str = SCHEME_NAME):
        return cls(public_key, secret_key, scheme)

    @classmethod
    def from_secret_key(cls, secret_key: bytes, scheme: str = SCHEME_NAME):
        secret_key = bytes(secret_key)
        if scheme != SCHEME_NAME:
            raise ValueError("Public key must be provided for %s" % scheme)
        if len(secret_key) != SECRET_KEY_SIZE:
            raise ValueError("Invalid SLH-DSA secret key length")
        return cls(secret_key[64:], secret_key, scheme)

    def sign(self, message: bytes) -> bytes:
        return sign(self.sk, message, self.scheme)

    def set_ots_index(self, new_index):
        # Stateless: no OTS index to track.
        pass


def is_stateless_key(key) -> bool:
    return getattr(key, 'signature_type', None) in TYPE_TO_SCHEME


# Backward-compatible alias.
is_slhdsa_key = is_stateless_key
