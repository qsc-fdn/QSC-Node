# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Wallet payload encryption.

Current format (version 4) is AES-256-GCM with Scrypt (RFC 7914) memory-hard
key derivation:

    base64("QSCW4" || salt(16) || nonce(12) || ciphertext || tag(16))

Version 3 (QSCW3) uses iterative Keccak-512 and version 2 (QSCW2) uses
PBKDF2-HMAC-SHA256; both remain readable so existing wallets keep working.

The version tag is authenticated as associated data, the salt is random per
payload and the KDF parameters are fixed by the version. A wrong password
fails the GCM tag check instead of silently decrypting to garbage.

Version 1 (legacy) payloads are AES-256-CTR with key = sha256(passphrase) and a
leading 16-byte IV. They are still decrypted when ``allow_legacy_ctr=True``
(default) so existing wallets keep working, but every newly written payload uses
the authenticated Scrypt format.
"""
import base64

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from qsc.crypto.qrllib_compat import getRandomSeed

from qsc.crypto.misc import sha256, keccak512

MAGIC = b'QSCW4'
MAGIC_V3 = b'QSCW3'
MAGIC_V2 = b'QSCW2'
SALT_SIZE = 16
NONCE_SIZE = 12
TAG_SIZE = 16
KDF_ITERATIONS = 200_000
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
LEGACY_IV_SIZE = 16


class AESHelper(object):
    def __init__(self, key_str: str):
        self.key = key_str.encode()
        # Legacy CTR key, kept only to read pre-v2 payloads.
        self.key_hash = sha256(self.key)

    def _derive(self, salt: bytes) -> bytes:
        """Legacy version-2 derivation (PBKDF2-HMAC-SHA256)."""
        return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                          iterations=KDF_ITERATIONS,
                          backend=default_backend()).derive(self.key)

    def _derive_scrypt(self, salt: bytes) -> bytes:
        """Version-4 derivation: memory-hard Scrypt (RFC 7914), 32-byte key."""
        return Scrypt(salt=bytes(salt), length=32, n=SCRYPT_N, r=SCRYPT_R,
                      p=SCRYPT_P, backend=default_backend()).derive(self.key)

    def _derive_keccak512(self, salt: bytes) -> bytes:
        """Legacy version-3 derivation: salted iterative Keccak-512, 32-byte key."""
        salt = bytes(salt)
        digest = keccak512(self.key + salt)
        for _ in range(1, KDF_ITERATIONS):
            digest = keccak512(digest + self.key + salt)
        return digest[:32]

    def encrypt(self, message: bytes, iv=None) -> str:
        salt = bytes(getRandomSeed(SALT_SIZE, ''))
        if iv is None or len(bytes(iv)) != NONCE_SIZE:
            nonce = bytes(getRandomSeed(NONCE_SIZE, ''))
        else:
            nonce = bytes(iv)
        ciphertext = AESGCM(self._derive_scrypt(salt)).encrypt(nonce, bytes(message), MAGIC)
        return base64.standard_b64encode(MAGIC + salt + nonce + ciphertext).decode()

    def decrypt(self, data: str, allow_legacy_ctr: bool = True) -> bytes:
        secret_message = base64.standard_b64decode(data.encode())
        for magic, derive in ((MAGIC, self._derive_scrypt),
                              (MAGIC_V3, self._derive_keccak512),
                              (MAGIC_V2, self._derive)):
            if secret_message.startswith(magic):
                body = secret_message[len(magic):]
                if len(body) < SALT_SIZE + NONCE_SIZE + TAG_SIZE:
                    raise ValueError('truncated encrypted payload')
                salt = body[:SALT_SIZE]
                nonce = body[SALT_SIZE:SALT_SIZE + NONCE_SIZE]
                ciphertext = body[SALT_SIZE + NONCE_SIZE:]
                try:
                    return AESGCM(derive(salt)).decrypt(nonce, ciphertext, magic)
                except InvalidTag:
                    raise ValueError('invalid password or corrupted payload')

        if not allow_legacy_ctr:
            raise ValueError('legacy unauthenticated wallet payload is disabled')
        # Legacy AES-CTR payload: IV || ciphertext, key = sha256(passphrase).
        if len(secret_message) < LEGACY_IV_SIZE:
            raise ValueError('truncated encrypted payload')
        secret_iv = secret_message[:LEGACY_IV_SIZE]
        secret_ciphertext = secret_message[LEGACY_IV_SIZE:]
        cipher = Cipher(AES(self.key_hash), modes.CTR(secret_iv), default_backend())
        dec = cipher.decryptor()
        return dec.update(secret_ciphertext) + dec.finalize()

    @staticmethod
    def is_encrypted_payload(value) -> bool:
        """Structural check used to validate a wallet without its password."""
        if not isinstance(value, str):
            return False
        try:
            raw = base64.standard_b64decode(value.encode())
        except Exception:
            return False
        for magic in (MAGIC, MAGIC_V3, MAGIC_V2):
            if raw.startswith(magic):
                return len(raw) >= len(magic) + SALT_SIZE + NONCE_SIZE + TAG_SIZE
        return len(raw) >= LEGACY_IV_SIZE + 1
