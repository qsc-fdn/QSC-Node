# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import base64
from unittest import TestCase

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.algorithms import AES

from qsc.crypto.AESHelper import MAGIC, SALT_SIZE, NONCE_SIZE, TAG_SIZE, AESHelper
from qsc.crypto.misc import sha256


class TestAESHelper(TestCase):
    def test_round_trip_uses_authenticated_format(self):
        helper = AESHelper('correct horse battery staple')
        payload = helper.encrypt(b'secret wallet material')
        raw = base64.standard_b64decode(payload.encode())
        self.assertTrue(raw.startswith(MAGIC))
        self.assertGreaterEqual(len(raw), len(MAGIC) + SALT_SIZE + NONCE_SIZE + TAG_SIZE)
        self.assertEqual(b'secret wallet material', helper.decrypt(payload))

    def test_wrong_password_is_rejected(self):
        payload = AESHelper('right').encrypt(b'secret')
        with self.assertRaises(ValueError):
            AESHelper('wrong').decrypt(payload)

    def test_tampered_ciphertext_is_rejected(self):
        payload = AESHelper('passphrase').encrypt(b'secret')
        raw = bytearray(base64.standard_b64decode(payload.encode()))
        raw[-1] ^= 0x01
        tampered = base64.standard_b64encode(bytes(raw)).decode()
        with self.assertRaises(ValueError):
            AESHelper('passphrase').decrypt(tampered)

    def test_legacy_ctr_payload_still_decrypts(self):
        # Payloads written before the format upgrade are CTR + sha256 KDF.
        password = 'legacy'
        iv = b'\x11' * 16
        key = sha256(password.encode())
        cipher = Cipher(AES(key), modes.CTR(iv), default_backend())
        encryptor = cipher.encryptor()
        ciphertext = encryptor.update(b'old secret') + encryptor.finalize()
        payload = base64.standard_b64encode(iv + ciphertext).decode()
        self.assertEqual(b'old secret', AESHelper(password).decrypt(payload))

    def test_payload_structural_check(self):
        self.assertTrue(AESHelper.is_encrypted_payload(AESHelper('p').encrypt(b'x')))
        self.assertFalse(AESHelper.is_encrypted_payload('not base64!'))
        self.assertFalse(AESHelper.is_encrypted_payload(b'\x00' * 64))
