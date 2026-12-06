# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import hashlib
from unittest import TestCase


from qsc.crypto.misc import address_is_well_formed
from tests.misc.helper import MAINNET_UNKNOWN_HASH_FN_ADDRESS


def address_with_descriptor(descriptor: bytes) -> bytes:
    payload = descriptor + b'\xab' * 32
    return payload + hashlib.sha256(payload).digest()[-4:]


class TestAddressIsWellFormed(TestCase):
    def test_stateless_account_address(self):
        self.assertTrue(address_is_well_formed(b'\x00' * 64))
        self.assertTrue(address_is_well_formed(b'\xff' * 64))

    def test_multisig_address(self):
        self.assertTrue(address_is_well_formed(address_with_descriptor(b'\x11\x00\x00')))

    def test_multisig_checksum_enforced(self):
        corrupted = bytearray(address_with_descriptor(b'\x11\x00\x00'))
        corrupted[-1] ^= 0xFF
        self.assertFalse(address_is_well_formed(bytes(corrupted)))

    def test_unspendable_legacy_forms_are_refused(self):
        # No scheme on this chain produces these signatures, so a payment to one
        # is a burn: consensus must not accept the address.
        self.assertFalse(address_is_well_formed(MAINNET_UNKNOWN_HASH_FN_ADDRESS))
        for descriptor in (b'\x0c\x0d\x00',   # legacy hash function
                           b'\x21\x00\x00',   # legacy signature type
                           b'\x00\x00\x00',   # height 0
                           b'\x00\x02\x01'):  # reserved byte set
            self.assertFalse(address_is_well_formed(address_with_descriptor(descriptor)),
                             descriptor.hex())
        # 71-byte SHA-512 form: 3 + 64 + 4.
        payload = b'\x0c\x09\x00' + b'\xab' * 64
        sha512_form = payload + hashlib.sha512(payload).digest()[-4:]
        self.assertFalse(address_is_well_formed(sha512_form))

    def test_length_enforced(self):
        self.assertFalse(address_is_well_formed(b''))
        self.assertFalse(address_is_well_formed(b'\x00' * 63))
        self.assertFalse(address_is_well_formed(b'\x00' * 65))

    def test_non_bytes_rejected(self):
        self.assertFalse(address_is_well_formed(None))
        self.assertFalse(address_is_well_formed('Q' + '00' * 39))
