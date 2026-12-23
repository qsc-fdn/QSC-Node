from unittest import TestCase
from unittest.mock import patch, PropertyMock

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs.LatticeTransaction import LatticeTransaction
from qsc.generated.qsc_pb2 import LatticePKMetadata
from tests.misc.helper import get_alice_key, get_bob_key, get_some_address, set_qsc_dir

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestLatticeTransaction(TestCase):

    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()
        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.pk1 = b'k' * 32
        self.pk2 = b'd' * 32
        self.pk3 = b'e' * 32

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    def _params(self):
        return {
            'pk1': self.pk1,
            'pk2': self.pk2,
            'pk3': self.pk3,
            'fee': 5,
            'public_key': self.alice.pk,
        }

    def _container(self, block_number=10, balance=100):
        alice_state = OptimizedAddressState.get_default(self.alice.address)
        alice_state.pbdata.balance = balance
        addresses_state = {self.alice.address: alice_state}
        return StateContainer(addresses_state=addresses_state,
                              tokens=Indexer(b'token', None),
                              slaves=Indexer(b'slave', None),
                              lattice_pk=Indexer(b'lattice_pk', None),
                              multi_sig_spend_txs=dict(),
                              votes_stats=dict(),
                              block_number=block_number,
                              total_coin_supply=1000,
                              current_dev_config=config.dev,
                              write_access=True,
                              my_db=self.state._db,
                              batch=None)

    def test_create_sets_fields_and_properties(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        self.assertEqual(self.pk1, tx.pk1)
        self.assertEqual(self.pk2, tx.pk2)
        self.assertEqual(self.pk3, tx.pk3)
        self.assertEqual(5, tx.fee)
        self.assertEqual(self.alice.address, tx.addr_from)
        self.assertEqual((5).to_bytes(8, 'big') + self.pk1 + self.pk2 + self.pk3,
                         tx.get_data_bytes())

    def test_create_with_master_addr(self, m_logger):
        target = get_some_address(1)
        tx = LatticeTransaction.create(master_addr=target, **self._params())
        self.assertEqual(target, tx.master_addr)
        self.assertEqual(target, tx.addr_from)
        self.assertIn(target, tx.get_data_bytes())

    def test_create_rejects_negative_fee(self, m_logger):
        params = self._params()
        params['fee'] = -1
        with self.assertRaises(ValueError):
            LatticeTransaction.create(**params)

    def test_validate_custom_rejects_oversized_tx(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        self.assertTrue(tx.validate_or_raise())
        with patch('qsc.core.txs.Transaction.Transaction.validate_size', return_value=False):
            self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_negative_fee(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        with patch('qsc.core.txs.LatticeTransaction.LatticeTransaction.fee',
                   new_callable=PropertyMock) as m_fee:
            m_fee.return_value = -1
            self.assertFalse(tx._validate_custom())

    def test_validate_extended_before_hard_fork(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container(block_number=0)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_long_public_keys(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container()
        self.assertTrue(tx._validate_extended(container))

        limits = [('pk1', config.dev.lattice_pk1_max_length),
                  ('pk2', config.dev.lattice_pk2_max_length),
                  ('pk3', config.dev.lattice_pk3_max_length)]
        for name, limit in limits:
            with patch('qsc.core.txs.LatticeTransaction.LatticeTransaction.%s' % name,
                       new_callable=PropertyMock) as m_pk:
                m_pk.return_value = b'x' * (limit + 1)
                self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_balance(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container(balance=4)
        self.assertFalse(tx._validate_extended(container))
        container = self._container(balance=5)
        self.assertTrue(tx._validate_extended(container))

    def test_validate_extended_rejects_existing_lattice_pk(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container()
        container.lattice_pk.data[(self.alice.address, self.pk1, self.pk2, self.pk3)] = \
            LatticePKMetadata(enabled=True)
        self.assertFalse(tx._validate_extended(container))

    def test_apply_creates_lattice_pk_and_charges_fee(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container()

        self.assertTrue(tx.apply(self.state, container))

        alice_state = container.addresses_state[self.alice.address]
        self.assertEqual(95, alice_state.balance)
        self.assertEqual(1, alice_state.nonce)
        entry = container.lattice_pk.data[(self.alice.address, self.pk1, self.pk2, self.pk3)]
        self.assertTrue(entry.enabled)
        self.assertFalse(entry.delete)
        self.assertIn(tx.txhash, self._find_paginated(container))

    def _find_paginated(self, container):
        values = []
        for entry in container.paginated_tx_hash.key_value.values():
            if isinstance(entry, list):
                values.extend(entry)
        return values

    def test_apply_then_revert_restores_state(self, m_logger):
        tx = LatticeTransaction.create(**self._params())
        tx.sign(self.alice)
        container = self._container()

        self.assertTrue(tx.apply(self.state, container))
        self.assertTrue(tx.revert(self.state, container))

        alice_state = container.addresses_state[self.alice.address]
        self.assertEqual(100, alice_state.balance)
        self.assertEqual(0, alice_state.nonce)
        entry = container.lattice_pk.data[(self.alice.address, self.pk1, self.pk2, self.pk3)]
        self.assertTrue(entry.delete)
        self.assertFalse(entry.enabled)
        self.assertNotIn(tx.txhash, self._find_paginated(container))

    def test_set_affected_address(self, m_logger):
        target = get_some_address(1)
        tx = LatticeTransaction.create(master_addr=target, **self._params())
        addresses = set()
        tx.set_affected_address(addresses)
        self.assertIn(target, addresses)
        self.assertIn(self.alice.address, addresses)
