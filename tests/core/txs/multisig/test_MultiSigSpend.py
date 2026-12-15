from unittest import TestCase


from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from tests.misc.helper import get_alice_key, get_bob_key, set_qrl_dir, set_hard_fork_block_number
from tests.misc.multisig_expiry import MultiSigExpiryTestCase

logger.initialize_default()


class TestMultiSigSpend(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestMultiSigSpend, self).__init__(*args, **kwargs)
        with set_qrl_dir('no_data'):
            self.state = State()

        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.random = get_alice_key(4)
        self.random_signer = get_bob_key(4)
        self.signatories = [self.alice.address, self.bob.address, self.random.address]
        self.weights = [20, 30, 10]
        self.threshold = 30

    def test_create(self):
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(b'')
        tx = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                  addrs_to=[self.bob.address],
                                  amounts=[100],
                                  expiry_block_number=15000,
                                  fee=0,
                                  public_key=self.alice.pk)
        self.assertIsInstance(tx, MultiSigSpend)


    def test_validate_custom(self):
        """
        MultiSigCreate _validate_custom() only checks if fee == 0
        """
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(b'')
        tx = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                  addrs_to=[self.alice.address],
                                  amounts=[100],
                                  expiry_block_number=15000,
                                  fee=0,
                                  public_key=self.random_signer.pk)
        del tx._data.multi_sig_spend.addrs_to[-1]
        result = tx._validate_custom()
        self.assertFalse(result)

        tx._data.multi_sig_spend.addrs_to.extend([self.alice.address])
        result = tx._validate_custom()
        self.assertTrue(result)

        del tx._data.multi_sig_spend.amounts[-1]
        result = tx._validate_custom()
        self.assertFalse(result)

        tx._data.multi_sig_spend.amounts.extend([100])
        result = tx._validate_custom()
        self.assertTrue(result)

        tx._data.multi_sig_spend.multi_sig_address = self.bob.address
        result = tx._validate_custom()
        self.assertFalse(result)

    @set_hard_fork_block_number()
    def test_validate_extended(self):
        """
        TODO: Check by signing txn from a non signatory address
        """
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(b'')
        tx = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                  addrs_to=[self.bob.address],
                                  amounts=[100],
                                  expiry_block_number=15000,
                                  fee=5,
                                  public_key=self.alice.pk)
        tx.sign(self.alice)

        alice_address_state = OptimizedAddressState.get_default(address=self.alice.address)
        alice_address_state.pbdata.balance = 5
        multi_sig_address_state = MultiSigAddressState.create(creation_tx_hash=b'',
                                                              balance=100,
                                                              signatories=[self.alice.address, self.bob.address],
                                                              weights=[4, 6],
                                                              threshold=5,
                                                              transaction_hash_count=0)
        addresses_state = {
            self.alice.address: alice_address_state,
            multi_sig_address: multi_sig_address_state,
        }
        state_container = StateContainer(addresses_state=addresses_state,
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=10,
                                         total_coin_supply=100,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=None,
                                         batch=None)

        result = tx._validate_extended(state_container)
        self.assertTrue(result)

        alice_address_state.pbdata.balance = 0
        result = tx._validate_extended(state_container)
        self.assertFalse(result)

        alice_address_state.pbdata.balance = 5
        result = tx._validate_extended(state_container)
        self.assertTrue(result)

        multi_sig_address_state.pbdata.balance = 99
        result = tx._validate_extended(state_container)
        self.assertFalse(result)

        multi_sig_address_state.pbdata.balance = 100
        result = tx._validate_extended(state_container)
        self.assertTrue(result)

        tx.pbdata.multi_sig_spend.expiry_block_number = 10
        result = tx._validate_extended(state_container)
        self.assertFalse(result)

        tx.pbdata.multi_sig_spend.expiry_block_number = 15000
        result = tx._validate_extended(state_container)
        self.assertTrue(result)




    def test_affected_address(self):
        # This transaction can only involve 2 addresses.
        affected_addresses = set()
        multi_sig_address = MultiSigAddressState.generate_multi_sig_address(b'')
        tx = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                  addrs_to=[self.bob.address],
                                  amounts=[100],
                                  expiry_block_number=15000,
                                  fee=5,
                                  public_key=self.alice.pk)
        tx.set_affected_address(affected_addresses)

        self.assertEqual(3, len(affected_addresses))
        self.assertIn(self.alice.address, affected_addresses)
        self.assertIn(multi_sig_address, affected_addresses)




class TestMultiSigSpendExpiry(MultiSigExpiryTestCase):
    def test_admission_rejects_spends_expiring_by_the_next_block(self):
        for expiry in (self.tip - 1, self.tip, self.tip + 1):
            with self.subTest(expiry=expiry):
                tx = self.make_spend(expiry)
                self.assertFalse(self.chain_manager.validate_all(tx, check_nonce=False))

    def test_admission_accepts_spend_expiring_after_the_next_block(self):
        tx = self.make_spend(self.tip + 2)
        self.assertTrue(self.chain_manager.validate_all(tx, check_nonce=False))

    def test_miner_removes_expiring_spend_and_builds_valid_block(self):
        # Distinct nonces: the pool holds one transaction per (sender, nonce).
        expiring = self.make_spend(self.tip + 1, fee=5, nonce=2)
        valid = self.make_spend(self.tip + 2)
        self.assertTrue(self.pool.add_tx_to_pool(expiring, self.tip))
        self.assertTrue(self.pool.add_tx_to_pool(valid, self.tip))
        valid_size = valid.size

        block = self.mine_next_block()

        self.assertIsNotNone(block)
        self.assertEqual(block.block_number, self.tip + 1)
        self.assertEqual([tx.transaction_hash for tx in block.transactions[1:]], [valid.txhash])
        self.assertEqual(self.pool.get_tx_index_from_pool(expiring.txhash), -1)
        self.assertEqual(self.pool._transaction_pool_size_in_bytes, valid_size)
        self.assertTrue(self.chain_manager._apply_state_changes(block, self.state.batch))

    def test_miner_removes_spend_that_expires_while_waiting(self):
        tx = self.make_spend(self.tip + 2)
        self.assertTrue(self.chain_manager.validate_all(tx, check_nonce=False))
        self.assertTrue(self.pool.add_tx_to_pool(tx, self.tip))
        self.chain_manager._last_block.block_number += 1

        block = self.mine_next_block()

        self.assertIsNotNone(block)
        self.assertEqual(block.block_number, self.tip + 2)
        self.assertEqual(len(block.transactions), 1)  # Coinbase only.
        self.assertEqual(self.pool.transactions, [])
        self.assertEqual(self.pool._transaction_pool_size_in_bytes, 0)
        self.assertTrue(self.chain_manager._apply_state_changes(block, self.state.batch))

    def test_stale_cleanup_validates_next_block_and_records_current_tip(self):
        expiring = self.make_spend(self.tip + 4, fee=5, nonce=2)
        valid = self.make_spend(self.tip + 5)
        for tx in (expiring, valid):
            self.assertTrue(self.chain_manager.validate_all(tx, check_nonce=False))
            self.assertTrue(self.pool.add_tx_to_pool(tx, self.tip))
        self.chain_manager._last_block.block_number += 3

        self.check_stale()

        self.assertEqual(self.pool.get_tx_index_from_pool(expiring.txhash), -1)
        self.assertEqual(len(self.pool.transactions), 1)
        tx_info = self.pool.transactions[0][1]
        self.assertEqual(tx_info.transaction.txhash, valid.txhash)
        self.assertEqual(tx_info.block_number, self.chain_manager.height)
        self.assertEqual(self.pool._transaction_pool_size_in_bytes, valid.size)
        self.broadcast.assert_called_once_with(valid)

    def test_stale_cleanup_preserves_age_threshold(self):
        tx = self.make_spend(self.tip + 3)
        self.assertTrue(self.chain_manager.validate_all(tx, check_nonce=False))
        self.assertTrue(self.pool.add_tx_to_pool(tx, self.tip))
        self.chain_manager._last_block.block_number += 2

        self.check_stale()

        self.assertEqual(len(self.pool.transactions), 1)
        self.assertEqual(self.pool.transactions[0][1].block_number, self.tip)
        self.broadcast.assert_not_called()

        self.chain_manager._last_block.block_number += 1
        self.check_stale()
        self.assertEqual(self.pool.transactions, [])
        self.broadcast.assert_not_called()
