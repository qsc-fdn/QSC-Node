# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Stateless post-quantum signatures: SLH-DSA (FIPS 205) and ML-DSA (FIPS 204).

QSC supports the hash-based ``slh_dsa_sha2_256s`` and the lattice-based
``ml_dsa_44/65/87``. All are stateless - no one-time-signature index, no key
exhaustion and no tree height - so an address is a plain 64-byte hash (see
``qsc.crypto.address``).

A transaction may name its scheme (``Transaction.signature_scheme``) using the
ids below; ``resolve_scheme`` turns that pair of key and id into the scheme to
verify with. Untagged transactions, which is every transaction below
``pos.SCHEME_TAG_ACTIVATION_HEIGHT``, still fall back to the public-key length
(SLH-DSA 64 B; ML-DSA 1312/1952/2592 B). The fallback is unambiguous only while
no two registered schemes share a key length, which is why the explicit id
exists: a new scheme with a colliding length must not be able to change how an
already-signed transaction is checked.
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
# On-chain scheme ids, also used as the wallet's signature type marker
# (SLH-DSA=2, ML-DSA=3/4/5). 0 is reserved for "unnamed", which is how every
# transaction is encoded before SCHEME_TAG_ACTIVATION_HEIGHT. An id is part of
# the signed bytes once it is set, so an existing id must never be reused for a
# different scheme: retire a scheme by disabling it through policy, not by
# re-pointing its id.
SIGNATURE_TYPES = {
    "slh_dsa_sha2_256s": 2,
    "ml_dsa_44": 3,
    "ml_dsa_65": 4,
    "ml_dsa_87": 5,
}
TYPE_TO_SCHEME = {v: k for k, v in SIGNATURE_TYPES.items()}
#: Every algorithm a node can verify: the transaction schemes plus ed25519,
#: which is only ever a validator key. One list, because adoption that touches
#: five literals is adoption that gets half done -- an algorithm in ``SCHEMES``
#: but missing from an allowlist silently cannot serve that role.
SUPPORTED_ALGORITHMS = ('ed25519',) + tuple(SCHEMES)

#: First height at which an algorithm may author a signature. A scheme shipped
#: ahead of its activation goes here; empty means everything supported is live
#: from genesis, which is what a fresh chain wants. This is the scheduling hook
#: for "adopt it later without an emergency cutover".
SCHEME_ACTIVATION_HEIGHTS: dict = {}

#: Ids held for schemes adopted after genesis. A new scheme takes the lowest
#: free id from here instead of inventing one, and nothing may interpret a
#: reserved id: ``scheme_from_id`` returns ``None`` for it, which is what makes a
#: node that predates the assignment reject rather than guess.
RESERVED_SCHEME_IDS = tuple(range(6, 16))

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


def scheme_active(scheme: str, height) -> bool:
    """Whether ``scheme`` may author a signature at ``height``.

    A scheme with no activation height is active from genesis. ``height=None``
    means the caller has no height to judge with and gets the algorithm's own
    availability, not a schedule decision.
    """
    if not scheme:
        return False
    if height is None:
        return True
    return int(height) >= int(SCHEME_ACTIVATION_HEIGHTS.get(scheme, 0))


def scheme_id(scheme: str) -> int:
    """Registered on-chain id for a scheme name."""
    try:
        return SIGNATURE_TYPES[scheme]
    except KeyError:
        raise ValueError("Unsupported signature scheme: %s" % scheme)


def scheme_from_id(scheme_id_value) -> str:
    """Scheme name for an on-chain id, or None for 0/unknown ids."""
    try:
        return TYPE_TO_SCHEME.get(int(scheme_id_value or 0))
    except (TypeError, ValueError):
        return None


def resolve_scheme(public_key, scheme_id_value=0) -> str:
    """Scheme to verify a signature with.

    An explicit id wins and must agree with the key: a transaction cannot claim
    a scheme its public key does not belong to, so the id is a commitment, not
    a hint. ``0`` falls back to the public-key length (legacy transactions).
    """
    by_key = scheme_from_public_key(public_key)
    if not scheme_id_value:
        return by_key
    declared = scheme_from_id(scheme_id_value)
    if declared is None or declared != by_key:
        return None
    return declared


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
        return bool(result)
    except Exception:
        return False


def validate_signature(message: bytes, signature, public_key, scheme=None) -> bool:
    """Full cryptographic verification (used by transaction validation).

    ``scheme`` is the scheme the transaction declared, or None when it declared
    none; passing it makes the id authoritative instead of the key length.
    """
    resolved = resolve_scheme(public_key, scheme_id(scheme) if scheme else 0)
    if resolved is None:
        return False
    module = SCHEMES[resolved]
    if signature is None or len(signature) != module.SIGNATURE_SIZE:
        return False
    return verify(public_key, message, signature)


def validate_signature_shape(signature, public_key, scheme=None) -> bool:
    """Cheap structural check (used when accepting txs from peers/API)."""
    resolved = resolve_scheme(public_key, scheme_id(scheme) if scheme else 0)
    if resolved is None:
        return False
    return signature is not None and len(signature) == SCHEMES[resolved].SIGNATURE_SIZE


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
