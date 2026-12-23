from unittest import TestCase
from unittest.mock import PropertyMock, patch

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from tests.misc.helper import get_alice_key, get_bob_key, get_random_key, get_slave_key, set_qsc_dir

logger.initialize_default()


class TestMultiSigCreate(TestCase):
    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()

        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.random = get_slave_key()
        self.random_signer = get_random_key()
        self.signatories = [self.alice.address, self.bob.address, self.random.address]
        self.weights = [20, 30, 10]
        self.threshold = 30

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    def _params(self):
        return {
            'signatories': list(self.signatories),
            'weights': list(self.weights),
            'threshold': self.threshold,
            'fee': 1,
            'public_key': self.random_signer.pk,
        }

    def _container(self, block_number=10):
        addresses_state = {
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
            self.bob.address: OptimizedAddressState.get_default(self.bob.address),
            self.random.address: OptimizedAddressState.get_default(self.random.address),
            self.random_signer.address: OptimizedAddressState.get_default(self.random_signer.address),
        }
        addresses_state[self.random_signer.address].pbdata.balance = 200
        addresses_state[self.alice.address].pbdata.balance = 200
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

    def test_create_sets_fields(self):
        tx = MultiSigCreate.create(**self._params())
        self.assertEqual(list(self.signatories), list(tx.signatories))
        self.assertEqual(list(self.weights), list(tx.weights))
        self.assertEqual(self.threshold, tx.threshold)
        self.assertEqual(60, tx.total_weight)
        self.assertEqual(1, tx.fee)

    def test_data_hash_changes_with_fields(self):
        tx = MultiSigCreate.create(**self._params())
        base = tx.get_data_hash()
        other = MultiSigCreate.create(**dict(self._params(), threshold=31))
        self.assertNotEqual(base, other.get_data_hash())
        other = MultiSigCreate.create(**dict(self._params(), weights=[21, 30, 10]))
        self.assertNotEqual(base, other.get_data_hash())

    def test_create_with_master_addr(self):
        params = self._params()
        params['master_addr'] = self.alice.address
        tx = MultiSigCreate.create(**params)
        self.assertEqual(self.alice.address, tx.master_addr)
        self.assertEqual(self.alice.address, tx.addr_from)

    def test_create_with_duplicate_signatories_is_rejected(self):
        params = self._params()
        params['signatories'] = self.signatories + [self.bob.address]
        params['weights'] = self.weights + [2]
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_no_signatories_is_rejected(self):
        params = self._params()
        params['signatories'] = []
        params['weights'] = []
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_zero_weight_is_rejected(self):
        params = self._params()
        params['weights'] = [20, 0, 10]
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_fee_below_zero_is_rejected(self):
        params = self._params()
        params['fee'] = -1
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_insufficient_weight_is_rejected(self):
        params = self._params()
        params['threshold'] = 61
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_mismatched_weights_is_rejected(self):
        params = self._params()
        params['weights'] = [20, 30]
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_invalid_signer_address_is_rejected(self):
        params = self._params()
        params['signatories'] = [self.alice.address, b'Bad address']
        params['weights'] = [20, 30]
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_create_with_invalid_master_addr_is_rejected(self):
        params = self._params()
        params['master_addr'] = b'Bad address'
        with self.assertRaises(ValueError):
            MultiSigCreate.create(**params)

    def test_validate_custom_rejects_oversized_tx(self):
        tx = MultiSigCreate.create(**self._params())
        tx.sign(self.random_signer)
        with patch('qsc.core.txs.Transaction.Transaction.validate_size', return_value=False):
            self.assertFalse(tx._validate_custom())

    def test_validate_extended_accepts_valid_tx(self):
        tx = MultiSigCreate.create(**self._params())
        tx.sign(self.random_signer)
        self.assertTrue(tx._validate_extended(self._container()))

    def test_validate_extended_before_hard_fork(self):
        tx = MultiSigCreate.create(**self._params())
        tx.sign(self.random_signer)
        self.assertFalse(tx._validate_extended(self._container(block_number=0)))

    def test_validate_extended_rejects_too_many_signatories(self):
        tx = MultiSigCreate.create(**self._params())
        tx.sign(self.random_signer)
        with patch.object(type(config.dev), 'transaction_multi_output_limit',
                          new_callable=PropertyMock, return_value=2):
            self.assertFalse(tx._validate_extended(self._container()))

    def test_validate_extended_requires_balance_for_fee(self):
        params = self._params()
        params['fee'] = 201
        tx = MultiSigCreate.create(**params)
        tx.sign(self.random_signer)
        self.assertFalse(tx._validate_extended(self._container()))

    def test_set_affected_address(self):
        tx = MultiSigCreate.create(**self._params())
        addresses = set()
        tx.set_affected_address(addresses)
        for signatory in self.signatories:
            self.assertIn(signatory, addresses)
        self.assertIn(self.random_signer.address, addresses)

    def test_apply_and_revert(self):
        tx = MultiSigCreate.create(**self._params())
        tx.sign(self.random_signer)
        container = self._container()
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(tx.txhash)

        self.assertTrue(tx.apply(self.state, container))

        self.assertEqual(199, container.addresses_state[self.random_signer.address].balance)
        self.assertEqual(1, container.addresses_state[self.random_signer.address].nonce)
        multi_sig = container.addresses_state[multi_sig_address]
        self.assertEqual(list(self.signatories), list(multi_sig.signatories))
        self.assertEqual(list(self.weights), list(multi_sig.weights))
        self.assertEqual(self.threshold, multi_sig.threshold)
        self.assertEqual(1, container.addresses_state[self.alice.address].transaction_hash_count())
        self.assertEqual(1, container.addresses_state[self.bob.address].transaction_hash_count())
        self.assertEqual(1, container.addresses_state[self.random.address].transaction_hash_count())
        self.assertEqual(1, container.addresses_state[self.random_signer.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.random_signer.address].multi_sig_address_count())
        for signatory in self.signatories:
            self.assertEqual(1, container.addresses_state[signatory].multi_sig_address_count())

        self.assertTrue(tx.revert(self.state, container))

        self.assertEqual(200, container.addresses_state[self.random_signer.address].balance)
        self.assertEqual(0, container.addresses_state[self.random_signer.address].nonce)
        self.assertNotIn(multi_sig_address, container.addresses_state)
        self.assertEqual(0, container.addresses_state[self.random_signer.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.alice.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.bob.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.random.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.random_signer.address].multi_sig_address_count())

    def test_apply_with_signatory_as_sender(self):
        params = self._params()
        params['public_key'] = self.alice.pk
        tx = MultiSigCreate.create(**params)
        tx.sign(self.alice)
        container = self._container()
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(tx.txhash)

        self.assertTrue(tx.apply(self.state, container))

        # The sender already gets a transaction hash entry from the base apply,
        # so the signatory loop must not add a second one for it.
        self.assertEqual(1, container.addresses_state[self.alice.address].transaction_hash_count())
        self.assertIn(multi_sig_address, container.addresses_state)

        self.assertTrue(tx.revert(self.state, container))
        self.assertEqual(0, container.addresses_state[self.alice.address].transaction_hash_count())
        self.assertEqual(0, container.addresses_state[self.alice.address].multi_sig_address_count())
