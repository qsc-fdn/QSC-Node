# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
import os
import shutil
import tempfile
from unittest import TestCase

from qsc.core import genesis_allocation as ga
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk

TOTAL = 30_000_000 * ga.SHOR_PER_QRL
SHARE = 3_000_000 * ga.SHOR_PER_QRL


class TestGenesisAllocation(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='qsc-genesis-alloc-')
        self.keys = [slhdsa.KeyPair.generate('ml_dsa_44') for _ in range(10)]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _path(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def test_line_based_addresses_default_split(self):
        path = self._path('founders.txt', '\n'.join(key.qaddress for key in self.keys))
        founders = ga.load_founders(path, TOTAL, 10)
        self.assertEqual(10, len(founders))
        self.assertEqual([SHARE] * 10, [f['amount'] for f in founders])
        self.assertEqual(self.keys[0].address, founders[0]['address'])

    def test_json_public_keys_derive_addresses(self):
        data = [{'pk': key.pk.hex()} for key in self.keys]
        path = self._path('founders.json', json.dumps(data))
        founders = ga.load_founders(path, TOTAL, 10)
        for key, founder in zip(self.keys, founders):
            self.assertEqual(key.address, founder['address'])
            self.assertEqual(address_from_pk(key.pk), founder['address'])

    def test_explicit_amounts_must_total(self):
        data = [{'address': key.qaddress, 'amount': 3_000_000} for key in self.keys]
        path = self._path('founders.json', json.dumps(data))
        self.assertEqual(10, len(ga.load_founders(path, TOTAL, 10)))

        data[0]['amount'] = 2_000_000
        path = self._path('bad.json', json.dumps(data))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

    def test_partial_amounts_rejected(self):
        data = [{'address': key.qaddress} for key in self.keys]
        data[0]['amount'] = 3_000_000
        path = self._path('partial.json', json.dumps(data))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

    def test_duplicate_and_wrong_count(self):
        path = self._path('dupe.txt', '\n'.join([self.keys[0].qaddress] * 10))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

        path = self._path('short.txt', '\n'.join(key.qaddress for key in self.keys[:9]))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

    def test_invalid_address_and_pk_mismatch(self):
        path = self._path('bad.txt', '\n'.join(['zz' * 32] * 10))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

        data = [{'pk': self.keys[0].pk.hex(), 'address': self.keys[1].qaddress}]
        data += [{'address': key.qaddress} for key in self.keys[1:]]
        path = self._path('mismatch.json', json.dumps(data))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_founders(path, TOTAL, 10)

    def test_load_treasury_key(self):
        treasury = slhdsa.KeyPair.generate('ml_dsa_44')
        path = self._path('treasury.json', json.dumps({
            'key_id': 'treasury',
            'algorithm': treasury.hash_function,
            'public_key': treasury.pk.hex(),
            'secret_key': treasury.sk.hex(),
        }))
        loaded = ga.load_treasury_key(path, allowed_schemes=('ml_dsa_44',))
        self.assertEqual(treasury.address, loaded.address)

        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_treasury_key(path, allowed_schemes=('slh_dsa_sha2_256s',))

    def test_load_treasury_rejects_non_pq_and_bad_lengths(self):
        path = self._path('ed.json', json.dumps({
            'algorithm': 'ed25519', 'public_key': '00' * 32, 'secret_key': '00' * 32}))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_treasury_key(path)

        treasury = slhdsa.KeyPair.generate('ml_dsa_44')
        path = self._path('short.json', json.dumps({
            'algorithm': 'ml_dsa_44',
            'public_key': treasury.pk.hex(),
            'secret_key': treasury.sk.hex()[:-2],
        }))
        with self.assertRaises(ga.GenesisAllocationError):
            ga.load_treasury_key(path)
