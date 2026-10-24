# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
from unittest import TestCase

from qsc.core import state_commitment as sc
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.state_tree import EMPTY, DEPTH, SparseMerkleTree, address_key


class TestSparseMerkleTree(TestCase):
    def test_empty_root_and_add_remove(self):
        tree = SparseMerkleTree()
        self.assertEqual(EMPTY[DEPTH], tree.root)
        self.assertEqual(0, len(tree))

        key = address_key(b'address-1')
        self.assertEqual(0, len(tree))
        tree.update(key, b'value')
        self.assertNotEqual(EMPTY[DEPTH], tree.root)
        self.assertEqual(b'value', tree.get(key))

        empty_again = SparseMerkleTree()
        empty_again.update(key, b'value')
        empty_again.update(key, None)
        self.assertEqual(EMPTY[DEPTH], empty_again.root)
        self.assertEqual(0, len(empty_again))

    def test_inclusion_and_non_inclusion_proofs(self):
        tree = SparseMerkleTree()
        for i in range(64):
            tree.update(address_key(b'address-%d' % i), b'value-%d' % i)

        for i in range(64):
            proof = tree.prove(address_key(b'address-%d' % i))
            self.assertTrue(SparseMerkleTree.verify_proof(proof['key'], proof['value'],
                                                          proof['siblings'], tree.root))
            self.assertFalse(SparseMerkleTree.verify_proof(proof['key'], b'wrong',
                                                           proof['siblings'], tree.root))

        absent = tree.prove(address_key(b'missing'))
        self.assertIsNone(absent['value'])
        self.assertTrue(SparseMerkleTree.verify_proof(absent['key'], None,
                                                      absent['siblings'], tree.root))

    def test_tampered_proof_is_rejected(self):
        tree = SparseMerkleTree()
        key = address_key(b'address')
        tree.update(key, b'value')
        proof = tree.prove(key)
        siblings = list(proof['siblings'])
        siblings[0] = bytes([siblings[0][0] ^ 1]) + siblings[0][1:]
        self.assertFalse(SparseMerkleTree.verify_proof(key, b'value', siblings, tree.root))
        self.assertFalse(SparseMerkleTree.verify_proof(key, b'value', siblings[:-1], tree.root))

    def test_update_overwrites(self):
        tree = SparseMerkleTree()
        key = address_key(b'address')
        tree.update(key, b'one')
        first = tree.root
        tree.update(key, b'two')
        self.assertNotEqual(first, tree.root)
        proof = tree.prove(key)
        self.assertEqual(b'two', proof['value'])
        self.assertTrue(SparseMerkleTree.verify_proof(key, b'two', proof['siblings'], tree.root))

    def test_rejects_bad_keys(self):
        tree = SparseMerkleTree()
        with self.assertRaises(ValueError):
            tree.update(b'short', b'value')
        with self.assertRaises(ValueError):
            tree.prove(b'short')


class TestStateCommitment(TestCase):
    def test_account_value_and_root(self):
        address = b'\x11' * 64
        state = OptimizedAddressState.get_default(address)
        state.pbdata.balance = 1000
        state.pbdata.nonce = 3
        value = sc.account_value(state)
        self.assertTrue(value.startswith(b'QSC-ACCOUNT-V1'))

        tree = SparseMerkleTree()
        tree.update(address_key(address), value)
        proof = sc.account_proof(tree, address)
        self.assertTrue(sc.verify_account_proof(address, value, proof['siblings'], tree.root))

        self.assertEqual(sc.state_root({address: state}), tree.root)
        self.assertNotEqual(sc.state_root({address: state}), EMPTY[DEPTH])

    def test_root_is_order_independent_and_value_sensitive(self):
        states = {}
        for i in range(8):
            address = bytes([i]) * 64
            state = OptimizedAddressState.get_default(address)
            state.pbdata.balance = i * 100
            states[address] = state

        root_a = sc.state_root(states)
        root_b = sc.state_root(dict(reversed(list(states.items()))))
        self.assertEqual(root_a, root_b)

        address = bytes([0]) * 64
        states[address].pbdata.balance = 1
        self.assertNotEqual(root_a, sc.state_root(states))
