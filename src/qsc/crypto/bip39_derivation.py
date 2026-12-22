# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Fixed QSC BIP39 key derivation rule (V1).

Two layers:

1. QSC wallet seed: SHAKE256("QSC-BIP39-SEED-V1" || index_be32 || BIP39 seed),
   first 48 bytes.
2. Scheme seed: SHA-256 for ML-DSA (32 bytes) or SHAKE256 for SLH-DSA
   (96 bytes) of the scheme tag || scheme id || QSC wallet seed.

Never change these tags or sizes. A new rule needs a new V1/V2 tag.
"""
import hashlib

from qsc.crypto import bip39
from qsc.crypto.slhdsa import KeyPair, SIGNATURE_TYPES

WALLET_SEED_TAG = b"QSC-BIP39-SEED-V1"
ML_DSA_TAG = b"QSC-BIP39-ML-DSA-V1"
SLH_DSA_TAG = b"QSC-BIP39-SLH-DSA-V1"

WALLET_SEED_SIZE = 48
ML_DSA_SEED_SIZE = 32
SLH_DSA_SEED_SIZE = 96
MAX_INDEX = 0xFFFFFFFF
ML_DSA_SCHEMES = ('ml_dsa_44', 'ml_dsa_65', 'ml_dsa_87')
SLH_DSA_SCHEMES = ('slh_dsa_sha2_256s',)


def validate_index(index: int) -> int:
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValueError("Key index must be an integer")
    if index < 0 or index > MAX_INDEX:
        raise ValueError("Key index must be between 0 and 4294967295")
    return index


def qsc_wallet_seed(bip39_seed: bytes, index: int) -> bytes:
    bip39_seed = bytes(bip39_seed)
    if len(bip39_seed) != 64:
        raise ValueError("BIP39 seed must be 64 bytes")
    index = validate_index(index)
    data = WALLET_SEED_TAG + index.to_bytes(4, 'big') + bip39_seed
    return hashlib.shake_256(data).digest(WALLET_SEED_SIZE)


def scheme_seed(wallet_seed: bytes, scheme: str) -> bytes:
    if scheme not in SIGNATURE_TYPES:
        raise ValueError("Unsupported signature scheme: %s" % scheme)
    wallet_seed = bytes(wallet_seed)
    if len(wallet_seed) != WALLET_SEED_SIZE:
        raise ValueError("QSC wallet seed must be 48 bytes")
    scheme_id = SIGNATURE_TYPES[scheme]
    if scheme in ML_DSA_SCHEMES:
        return hashlib.sha256(ML_DSA_TAG + bytes([scheme_id]) + wallet_seed).digest()
    if scheme in SLH_DSA_SCHEMES:
        return hashlib.shake_256(SLH_DSA_TAG + bytes([scheme_id]) + wallet_seed).digest(SLH_DSA_SEED_SIZE)
    raise ValueError("Unsupported signature scheme: %s" % scheme)


def derive_keypair(mnemonic: str, scheme: str = 'ml_dsa_44', index: int = 0,
                   passphrase: str = '') -> KeyPair:
    normalized = bip39.normalize_mnemonic(mnemonic)
    bip39.mnemonic_to_entropy(normalized)
    index = validate_index(index)
    seed = bip39.mnemonic_to_seed(normalized, passphrase)
    seed_bytes = qsc_wallet_seed(seed, index)
    key_seed = scheme_seed(seed_bytes, scheme)
    key = KeyPair.from_seed(key_seed, scheme, normalized)
    key.ots_index = index
    return key
