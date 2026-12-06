# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import address


class TestAddress(TestCase):
    def test_keccak_512_is_legacy_keccak(self):
        # Keccak-512('') differs from SHA3-512(''): QRL 2.0 uses legacy Keccak.
        self.assertEqual(
            '0eab42de4c3ceb9235fc91acffe746b29c29a8c366b7c60e4e67c466f36a4304'
            'c00fa9caf9d87976ba469bcbe06713b435f091ef2769fb160cdab33d3670680e',
            address.keccak_512(b'').hex())

    def test_address_from_pk(self):
        pk = bytes(range(64))
        addr = address.address_from_pk(pk)
        self.assertEqual(address.ADDRESS_LENGTH, len(addr))
        self.assertTrue(address.address_is_well_formed(addr))
        self.assertEqual(addr, address.address_from_pk(pk))
        self.assertNotEqual(addr, address.address_from_pk(pk[:63] + b'\x00'))
        # domain separation: not simply keccak(pk)
        self.assertNotEqual(addr, address.keccak_512(pk)[-address.ADDRESS_LENGTH:])

    def test_string_round_trip_and_qip55(self):
        pk = bytes((i * 7 + 1) % 256 for i in range(64))
        addr = address.address_from_pk(pk)
        value = address.address_to_string(addr)

        self.assertEqual('Q', value[0])
        self.assertEqual(1 + 2 * address.ADDRESS_LENGTH, len(value))
        self.assertEqual(addr, address.address_from_string(value))
        self.assertTrue(address.address_is_valid_string(value))
        self.assertEqual(value, address.address_to_string(addr))

        self.assertFalse(address.address_is_valid_string(value[:-1]))
        self.assertFalse(address.address_is_valid_string('Q' + 'zz' * address.ADDRESS_LENGTH))

    def test_length_enforced(self):
        self.assertFalse(address.address_is_well_formed(b''))
        self.assertFalse(address.address_is_well_formed(b'\x00' * 39))
        self.assertFalse(address.address_is_well_formed(b'\x00' * 71))
        self.assertTrue(address.address_is_well_formed(b'\x00' * address.ADDRESS_LENGTH))
