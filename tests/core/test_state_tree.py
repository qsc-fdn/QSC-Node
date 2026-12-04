# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import state_commitment as sc
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.state_tree import (DEPTH, EMPTY, ContentAddressedStateTree, SparseMerkleTree,
                                 address_key)
from tests.misc.helper import set_qrl_dir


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
        address = b'\x22' * 64
        state = OptimizedAddressState.get_default(address)
        state.pbdata.balance = 1000
        state.pbdata.nonce = 3
        value = sc.account_value(state)
        self.assertTrue(value.startswith(b'QSC-ACCOUNT-V3'))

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


class TestPersistentStateTree(TestCase):
    def _accounts(self):
        accounts = {}
        for i in range(4):
            address = bytes([i + 1]) * 64
            state = OptimizedAddressState.get_default(address)
            state.pbdata.balance = 100 + i
            accounts[address] = state
        zero = OptimizedAddressState.get_default(sc.ZERO_ADDRESS)
        zero.pbdata.balance = 1000
        accounts[sc.ZERO_ADDRESS] = zero
        return accounts

    def test_persistent_root_and_proof(self):
        from qsc.core.State import State
        from tests.misc.helper import set_qrl_dir

        with set_qrl_dir('no_data'):
            state = State()
            accounts = self._accounts()
            batch = state.batch
            OptimizedAddressState.put_optimized_addresses_state(state, accounts, batch)
            state.write_batch(batch)

            batch = state.batch
            root_tree = sc.build_persistent_tree(state, state._db, batch)
            root = root_tree.root
            state.write_batch(batch)

            self.assertEqual(root, sc.state_root_from_state(state))
            reloaded = ContentAddressedStateTree(state._db, root=root)
            self.assertEqual(root, reloaded.root)

            address = next(iter(accounts))
            proof = reloaded.prove(address_key(address))
            self.assertTrue(SparseMerkleTree.verify_proof(proof['key'], proof['value'],
                                                          proof['siblings'], reloaded.root))
            self.assertEqual(sc.account_value(accounts[address]), proof['value'])

    def test_rollback_and_commit(self):
        from qsc.core.State import State
        from tests.misc.helper import set_qrl_dir

        with set_qrl_dir('no_data'):
            state = State()
            accounts = self._accounts()
            batch = state.batch
            OptimizedAddressState.put_optimized_addresses_state(state, accounts, batch)
            state.write_batch(batch)

            batch = state.batch
            initial_tree = sc.build_persistent_tree(state, state._db, batch)
            initial_root = initial_tree.root
            state.write_batch(batch)

            address = next(iter(accounts))
            updated = OptimizedAddressState.get_default(address)
            updated.pbdata.balance = 99999

            batch = state.batch
            tree = ContentAddressedStateTree(state._db, root=initial_root, batch=batch)
            tree.begin()
            tree.update(address_key(address), sc.account_value(updated))
            self.assertNotEqual(initial_root, tree.root)
            tree.rollback()
            self.assertEqual(initial_root, tree.root)

            tree.begin()
            tree.update(address_key(address), sc.account_value(updated))
            tree.commit()
            new_root = tree.root
            state.write_batch(batch)
            self.assertNotEqual(initial_root, new_root)
            self.assertEqual(new_root, ContentAddressedStateTree(state._db, root=new_root).root)


class TestAuxiliaryStateCommitment(TestCase):
    def test_tokens_slaves_and_paginated_state_are_committed(self):
        from types import SimpleNamespace

        from qsc.core.Indexer import Indexer
        from qsc.core.PaginatedBitfield import PaginatedBitfield
        from qsc.core.PaginatedData import PaginatedData
        from qsc.core.State import State
        from qsc.generated import qsc_pb2
        from tests.misc.helper import set_qrl_dir

        with set_qrl_dir('no_data'):
            state = State()
            address = b'\x22' * 64
            account = OptimizedAddressState.get_default(address)
            account.pbdata.balance = 1

            state._db.put_raw(b'token_' + address + b'_' + b'token-1',
                              qsc_pb2.TokenBalance(balance=5).SerializeToString())

            db_value = sc.account_value_db(state._db, address, account)
            self.assertNotEqual(sc.account_value(account), db_value)

            paginated = PaginatedData(b'p_tx_hash', True, state._db)
            paginated.key_value[paginated.generate_key(address, 0)] = [b'txhash']
            token_index = Indexer(b'token', state._db)
            token_index.data[(address, b'token-2')] = qsc_pb2.TokenBalance(balance=7)

            def paginated_data(name):
                return PaginatedData(name, True, state._db)

            container = SimpleNamespace(
                paginated_tx_hash=paginated,
                paginated_tokens_hash=paginated_data(b'p_tokens'),
                paginated_slaves_hash=paginated_data(b'p_slaves'),
                paginated_lattice_pk=paginated_data(b'p_lattice_pk'),
                paginated_multisig_address=paginated_data(b'p_multisig_address'),
                paginated_multi_sig_spend=paginated_data(b'p_multi_sig_spend'),
                paginated_inbox_message=paginated_data(b'p_inbox_message'),
                paginated_bitfield=PaginatedBitfield(True, state._db),
                tokens=token_index,
                slaves=Indexer(b'slave', state._db),
                lattice_pk=Indexer(b'lattice_pk', state._db),
            )
            overlay = sc.account_value_overlay(state._db, address, account, container)
            self.assertNotIn(b'txhash', overlay)
            self.assertIn(b'token-2', overlay)
            self.assertNotEqual(db_value, overlay)

            paginated.key_value[paginated.generate_key(address, 0)] = [b'h' * 32 for _ in range(1000)]
            bounded = sc.account_value_overlay(state._db, address, account, container)
            self.assertLess(len(bounded), 1024)
            self.assertNotIn(b'h' * 32, bounded)


class TestContentAddressedStateTree(TestCase):
    def test_historical_proofs(self):
        from qsc.core.State import State
        from qsc.core.state_tree import ContentAddressedStateTree
        from tests.misc.helper import set_qrl_dir

        with set_qrl_dir('no_data'):
            state = State()
            address = b'\x44' * 64
            key = address_key(address)
            account = OptimizedAddressState.get_default(address)
            account.pbdata.balance = 1
            first = sc.account_value(account)

            tree = ContentAddressedStateTree(state._db)
            tree.update(key, first)
            root_one = tree.root

            account.pbdata.balance = 2
            second = sc.account_value(account)
            tree.update(key, second)
            root_two = tree.root
            self.assertNotEqual(root_one, root_two)

            old = tree.prove_at(root_one, key)
            self.assertEqual(first, old['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(key, old['value'], old['siblings'], root_one))

            new = tree.prove_at(root_two, key)
            self.assertEqual(second, new['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(key, new['value'], new['siblings'], root_two))

            reloaded = ContentAddressedStateTree(state._db, root=root_one)
            persisted = reloaded.prove(key)
            self.assertEqual(first, persisted['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(key, persisted['value'],
                                                          persisted['siblings'], root_one))

            missing = address_key(b'\x55' * 64)
            absent = tree.prove_at(root_two, missing)
            self.assertIsNone(absent['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(missing, None,
                                                          absent['siblings'], root_two))


class TestPruning(TestCase):
    def test_prune_keeps_retained_root_only(self):
        from qsc.core.State import State
        from qsc.core.state_tree import ContentAddressedStateTree
        from tests.misc.helper import set_qrl_dir

        with set_qrl_dir('no_data'):
            state = State()
            address = b'\x66' * 64
            key = address_key(address)
            account = OptimizedAddressState.get_default(address)
            account.pbdata.balance = 1
            first = sc.account_value(account)

            tree = ContentAddressedStateTree(state._db)
            tree.update(key, first)
            old_root = tree.root

            account.pbdata.balance = 2
            second = sc.account_value(account)
            tree.update(key, second)
            new_root = tree.root

            self.assertGreater(tree.prune([new_root]), 0)
            with self.assertRaises(KeyError):
                tree.prove_at(old_root, key)
            proof = tree.prove_at(new_root, key)
            self.assertEqual(second, proof['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(key, second,
                                                          proof['siblings'], new_root))


class TestPersistentTreeCacheRelease(TestCase):
    def test_commit_clears_node_and_leaf_caches(self):
        with set_qrl_dir('no_data'):
            from qsc.core.State import State
            state = State()
            tree = ContentAddressedStateTree(state._db, root=None)
            tree.begin()
            tree.update(b'\x11' * 32, b'value')
            self.assertTrue(tree._nodes or tree._leaves)
            tree.commit()
            self.assertFalse(tree._nodes)
            self.assertFalse(tree._leaves)
