from unittest import TestCase
from unittest.mock import Mock, PropertyMock, patch

from qsc.core import config
from qsc.core.ChainManager import ChainManager
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.generated.qsc_pb2 import TokenBalance
from tests.misc.helper import get_alice_key, get_bob_key, get_some_address, set_qsc_dir

logger.initialize_default()


class TestTransferTokenTransactionStateChanges(TestCase):
    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()

        self.alice = get_alice_key()
        self.bob = get_bob_key()

        alice_address_state = OptimizedAddressState.get_default(self.alice.address)
        alice_address_state.pbdata.balance = 100
        self.addresses_state = {
            self.alice.address: alice_address_state,
            self.bob.address: OptimizedAddressState.get_default(self.bob.address)
        }

        self.params = {
            "token_txhash": b'0' * 32,
            "addrs_to": [self.bob.address],
            "amounts": [100],
            "fee": 1,
            "public_key": self.alice.pk
        }

        self.unused_chain_manager_mock = Mock(autospec=ChainManager, name='unused ChainManager')

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    def _container(self, token_balance=200, addresses_state=None, block_number=1):
        addresses_state = dict(addresses_state or self.addresses_state)
        tokens = Indexer(b'token', None)
        tokens.data[(self.alice.address, self.params["token_txhash"])] = \
            TokenBalance(balance=token_balance, decimals=7, delete=False)
        return StateContainer(addresses_state=addresses_state,
                              tokens=tokens,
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

    def _tx(self, **overrides):
        params = dict(self.params)
        params.update(overrides)
        tx = TransferTokenTransaction.create(**params)
        tx.sign(self.alice)
        return tx

    def test_apply_transfers_token_and_fee(self):
        tx = self._tx()
        container = self._container()
        tokens = container.tokens.data

        self.assertTrue(tx.apply(self.state, container))

        self.assertEqual(100, tokens[(self.alice.address, tx.token_txhash)].balance)
        self.assertEqual(100, tokens[(self.bob.address, tx.token_txhash)].balance)
        self.assertEqual(7, tokens[(self.bob.address, tx.token_txhash)].decimals)
        self.assertEqual(tx.txhash, tokens[(self.bob.address, tx.token_txhash)].tx_hash)
        self.assertFalse(tokens[(self.bob.address, tx.token_txhash)].delete)
        self.assertEqual(99, container.addresses_state[self.alice.address].balance)
        self.assertEqual(1, container.addresses_state[self.alice.address].nonce)
        self.assertEqual(1, container.addresses_state[self.bob.address].transaction_hash_count())
        self.assertEqual(1, container.addresses_state[self.alice.address].transaction_hash_count())

    def test_apply_to_existing_token_holder_adds_balance(self):
        tx = self._tx()
        addresses_state = dict(self.addresses_state)
        container = self._container(token_balance=200, addresses_state=addresses_state)
        container.tokens.data[(self.bob.address, tx.token_txhash)] = \
            TokenBalance(balance=10, decimals=7, delete=False)

        self.assertTrue(tx.apply(self.state, container))

        self.assertEqual(110, container.tokens.data[(self.bob.address, tx.token_txhash)].balance)
        self.assertEqual(100, container.tokens.data[(self.alice.address, tx.token_txhash)].balance)

    def test_apply_to_self(self):
        tx = self._tx(addrs_to=[self.alice.address])
        container = self._container()

        self.assertTrue(tx.apply(self.state, container))

        self.assertEqual(200, container.tokens.data[(self.alice.address, tx.token_txhash)].balance)
        self.assertEqual(99, container.addresses_state[self.alice.address].balance)

    def test_apply_then_revert_restores_token_and_coin_state(self):
        tx = self._tx()
        container = self._container()
        tokens = container.tokens.data

        self.assertTrue(tx.apply(self.state, container))
        self.assertTrue(tx.revert(self.state, container))

        self.assertEqual(200, tokens[(self.alice.address, tx.token_txhash)].balance)
        self.assertFalse(tokens[(self.alice.address, tx.token_txhash)].delete)
        self.assertEqual(0, tokens[(self.bob.address, tx.token_txhash)].balance)
        self.assertTrue(tokens[(self.bob.address, tx.token_txhash)].delete)
        self.assertEqual(100, container.addresses_state[self.alice.address].balance)
        self.assertEqual(0, container.addresses_state[self.alice.address].nonce)
        self.assertEqual(0, container.addresses_state[self.alice.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.bob.address].transaction_hash_count())

    def test_apply_revert_with_multiple_recipients(self):
        carol = get_some_address(1)
        addresses_state = dict(self.addresses_state)
        addresses_state[carol] = OptimizedAddressState.get_default(carol)
        tx = self._tx(addrs_to=[self.bob.address, carol, self.bob.address],
                      amounts=[10, 20, 30])
        container = self._container(token_balance=200, addresses_state=addresses_state)

        self.assertTrue(tx.apply(self.state, container))
        self.assertEqual(40, container.tokens.data[(self.bob.address, tx.token_txhash)].balance)
        self.assertEqual(20, container.tokens.data[(carol, tx.token_txhash)].balance)
        self.assertEqual(140, container.tokens.data[(self.alice.address, tx.token_txhash)].balance)

        self.assertTrue(tx.revert(self.state, container))
        self.assertEqual(0, container.tokens.data[(self.bob.address, tx.token_txhash)].balance)
        self.assertEqual(0, container.tokens.data[(carol, tx.token_txhash)].balance)
        self.assertTrue(container.tokens.data[(carol, tx.token_txhash)].delete)
        self.assertEqual(200, container.tokens.data[(self.alice.address, tx.token_txhash)].balance)

    def test_validate_extended_accepts_valid_transfer(self):
        tx = self._tx()
        container = self._container()
        self.assertTrue(tx._validate_extended(container))

    def test_validate_extended_rejects_empty_recipients(self):
        tx = self._tx(addrs_to=[], amounts=[])
        container = self._container()
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_too_many_outputs(self):
        tx = self._tx()
        container = self._container()
        with patch.object(type(config.dev), 'transaction_multi_output_limit',
                          new_callable=PropertyMock, return_value=0):
            self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_negative_fee(self):
        tx = self._tx()
        container = self._container()
        with patch('qsc.core.txs.TransferTokenTransaction.TransferTokenTransaction.fee',
                   new_callable=PropertyMock, return_value=-1):
            self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_coin_balance_for_fee(self):
        tx = self._tx(fee=200)
        container = self._container()
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_token_ownership(self):
        tx = self._tx()
        container = self._container()
        del container.tokens.data[(self.alice.address, tx.token_txhash)]
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_enough_token_balance(self):
        tx = self._tx(amounts=[101])
        container = self._container(token_balance=100)
        self.assertFalse(tx._validate_extended(container))
