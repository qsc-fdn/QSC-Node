# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Tests for the consensus rule that protects the OTS "sweep reserve".

The top ``config.RESERVED_OTS_KEYS`` one-time-signature keys of an address may
only be used by a transaction that drains the account (``sum(amounts) + fee ==
balance``) - i.e. by the final "transfer all". Otherwise a normal transaction
could burn the reserve and leave the remaining coins locked forever.
"""
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2
from tests.misc.helper import get_alice_xmss, get_bob_xmss, get_slave_xmss, set_qrl_dir

logger.initialize_default()


class TestReservedOTS(TestCase):
    def setUp(self):
        ctx = set_qrl_dir('no_data')
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        self.state = State()
        self.alice = get_alice_xmss()   # height 6 -> 64 keys
        self.bob = get_bob_xmss()
        # last reserved index (63 for a height-6 tree)
        self.reserved_from = 2 ** self.alice.height - config.RESERVED_OTS_KEYS

    def _container(self, balance, extra_states=None, address=None):
        address = address or self.alice.address
        sender_state = OptimizedAddressState.get_default(address)
        sender_state.pbdata.balance = balance
        addresses_state = {address: sender_state}
        if extra_states:
            addresses_state.update(extra_states)
        return StateContainer(addresses_state=addresses_state,
                              tokens=Indexer(b'token', None),
                              slaves=Indexer(b'slave', None),
                              lattice_pk=Indexer(b'lattice_pk', None),
                              multi_sig_spend_txs=dict(),
                              votes_stats=dict(),
                              block_number=1,
                              total_coin_supply=100,
                              current_dev_config=config.dev,
                              write_access=True,
                              my_db=self.state._db,
                              batch=None)

    def _transfer(self, ots_index, amounts, fee, nonce=1, master_addr=None):
        xmss = get_alice_xmss()
        xmss.set_ots_index(ots_index)
        tx = TransferTransaction.create(addrs_to=[self.bob.address],
                                        amounts=amounts,
                                        message_data=None,
                                        fee=fee,
                                        xmss_pk=xmss.pk,
                                        master_addr=master_addr)
        tx._data.nonce = nonce
        tx.sign(xmss)
        return tx

    # ------------------------------------------------------------------
    # Boundary: the last normal key is fine, the first reserved key is not
    # ------------------------------------------------------------------

    def test_last_normal_key_allows_partial_spend(self):
        tx = self._transfer(self.reserved_from - 1, [100], 5)
        self.assertTrue(tx.validate_all(self._container(200)))

    def test_first_reserved_key_rejects_partial_spend(self):
        tx = self._transfer(self.reserved_from, [100], 5)
        self.assertFalse(tx.validate_all(self._container(200)))

    # ------------------------------------------------------------------
    # The sweep itself is valid, in all of its shapes
    # ------------------------------------------------------------------

    def test_reserved_key_allows_full_drain(self):
        tx = self._transfer(self.reserved_from, [195], 5)
        self.assertTrue(tx.validate_all(self._container(200)))

    def test_reserved_key_allows_full_drain_with_zero_fee(self):
        tx = self._transfer(self.reserved_from, [200], 0)
        self.assertTrue(tx.validate_all(self._container(200)))

    def test_reserved_key_allows_full_drain_with_multiple_outputs(self):
        other = get_slave_xmss()
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.bob.address, other.address],
                                        amounts=[100, 95],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=xmss.pk)
        tx._data.nonce = 1
        tx.sign(xmss)
        self.assertTrue(tx.validate_all(self._container(200)))

    def test_reserved_key_rejects_one_shor_short_of_drain(self):
        tx = self._transfer(self.reserved_from, [194], 5)  # 194 + 5 = 199 != 200
        self.assertFalse(tx.validate_all(self._container(200)))

    def test_reserved_key_rejects_overpay(self):
        # sum + fee > balance is rejected by the balance check anyway
        tx = self._transfer(self.reserved_from, [200], 5)
        self.assertFalse(tx.validate_all(self._container(200)))

    def test_reserved_key_rejects_self_transfer(self):
        """
        Sending the whole balance back to the sender does not drain the account
        (it only pays the fee); it must not be accepted as a sweep, otherwise the
        reserved key is burned while the coins stay locked.
        """
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.alice.address],
                                        amounts=[195],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=xmss.pk)
        tx._data.nonce = 1
        tx.sign(xmss)
        self.assertFalse(tx.validate_all(self._container(200)))

    def test_reserved_key_rejects_sweep_that_partially_returns_to_sender(self):
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.bob.address, self.alice.address],
                                        amounts=[100, 95],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=xmss.pk)
        tx._data.nonce = 1
        tx.sign(xmss)
        # Only 100 leaves the account (+5 fee), so 95 would remain.
        self.assertFalse(tx.validate_all(self._container(200)))

    def test_reserved_key_allows_mixed_sweep_that_really_drains(self):
        other = get_slave_xmss()
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.bob.address, other.address],
                                        amounts=[100, 95],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=xmss.pk)
        tx._data.nonce = 1
        tx.sign(xmss)
        self.assertTrue(tx.validate_all(self._container(200)))

    # ------------------------------------------------------------------
    # Only balance-draining transfers may use the reserve
    # ------------------------------------------------------------------

    def test_reserved_key_rejects_message_transaction(self):
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        tx = MessageTransaction.create(message_hash=b'm',
                                       addr_to=self.bob.address,
                                       fee=0,
                                       xmss_pk=xmss.pk)
        tx._data.nonce = 1
        tx.sign(xmss)
        self.assertFalse(tx.validate_all(self._container(200)))

    def test_reserved_sweep_still_requires_correct_nonce(self):
        tx = self._transfer(self.reserved_from, [195], 5, nonce=2)  # expected 1
        self.assertFalse(tx.validate_all(self._container(200)))

    # ------------------------------------------------------------------
    # The rule follows the protocol constant and the tree height
    # ------------------------------------------------------------------

    def test_boundary_follows_protocol_constant(self):
        with patch.object(config, 'RESERVED_OTS_KEYS', 5):
            reserved_from = 2 ** self.alice.height - 5  # 59
            # still a normal key
            normal = self._transfer(reserved_from - 1, [100], 5)
            self.assertTrue(normal.validate_all(self._container(200)))
            # first of the five reserved keys
            partial = self._transfer(reserved_from, [100], 5)
            self.assertFalse(partial.validate_all(self._container(200)))
            sweep = self._transfer(reserved_from, [195], 5)
            self.assertTrue(sweep.validate_all(self._container(200)))

    def test_boundary_follows_tree_height(self):
        small = get_alice_xmss(4)  # 16 keys
        reserved_from = 2 ** small.height - config.RESERVED_OTS_KEYS
        container = self._container(200, address=small.address)

        small.set_ots_index(reserved_from)
        sweep = TransferTransaction.create(addrs_to=[self.bob.address],
                                           amounts=[195],
                                           message_data=None,
                                           fee=5,
                                           xmss_pk=small.pk)
        sweep._data.nonce = 1
        sweep.sign(small)
        self.assertTrue(sweep.validate_all(container))

        small_partial = get_alice_xmss(4)
        small_partial.set_ots_index(reserved_from)
        partial = TransferTransaction.create(addrs_to=[self.bob.address],
                                             amounts=[100],
                                             message_data=None,
                                             fee=5,
                                             xmss_pk=small_partial.pk)
        partial._data.nonce = 1
        partial.sign(small_partial)
        self.assertFalse(partial.validate_all(container))

    # ------------------------------------------------------------------
    # _is_final_sweep edge cases
    # ------------------------------------------------------------------

    def test_is_final_sweep_false_for_zero_balance(self):
        tx = self._transfer(self.reserved_from, [195], 5)
        self.assertFalse(tx._is_final_sweep(self._container(0)))

    def test_is_final_sweep_false_when_spending_state_missing(self):
        tx = self._transfer(self.reserved_from, [195], 5)
        container = self._container(200)
        del container.addresses_state[self.alice.address]
        self.assertFalse(tx._is_final_sweep(container))

    def test_is_final_sweep_uses_master_address_for_slave(self):
        """
        A slave-signed transaction spends the master's balance, so the drain
        check must use addr_from (the master), not the signer.
        """
        xmss = get_alice_xmss()
        xmss.set_ots_index(self.reserved_from)
        dest = get_slave_xmss()
        tx = TransferTransaction.create(addrs_to=[dest.address],
                                        amounts=[195],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=xmss.pk,
                                        master_addr=self.bob.address)
        tx._data.nonce = 1
        tx.sign(xmss)

        bob_state = OptimizedAddressState.get_default(self.bob.address)
        bob_state.pbdata.balance = 200
        container = self._container(0, extra_states={self.bob.address: bob_state})
        self.assertTrue(tx._is_final_sweep(container))

    def test_is_final_sweep_false_for_non_transfer(self):
        tx = self._transfer(self.reserved_from, [195], 5)
        tx._data.ClearField('transfer')
        tx._data.message.message_hash = b'm'
        self.assertFalse(tx._is_final_sweep(self._container(200)))

    # ------------------------------------------------------------------
    # Full validation path for a slave-signed sweep
    # ------------------------------------------------------------------

    def _slave_container(self, master_balance):
        slave = get_slave_xmss()
        alice_state = OptimizedAddressState.get_default(self.alice.address)
        alice_state.pbdata.balance = master_balance
        slave_state = OptimizedAddressState.get_default(slave.address)
        container = self._container(master_balance,
                                    extra_states={slave.address: slave_state})
        container.slaves.data[(self.alice.address, slave.pk)] = qsc_pb2.SlaveMetadata(access_type=0)
        return slave, container

    def test_slave_signed_sweep_of_master_balance_is_valid(self):
        slave, container = self._slave_container(200)
        slave.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.bob.address],
                                        amounts=[195],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=slave.pk,
                                        master_addr=self.alice.address)
        tx._data.nonce = 1
        tx.sign(slave)
        self.assertTrue(tx.validate_all(container))

    def test_slave_signed_partial_spend_with_reserved_key_rejected(self):
        slave, container = self._slave_container(200)
        slave.set_ots_index(self.reserved_from)
        tx = TransferTransaction.create(addrs_to=[self.bob.address],
                                        amounts=[100],
                                        message_data=None,
                                        fee=5,
                                        xmss_pk=slave.pk,
                                        master_addr=self.alice.address)
        tx._data.nonce = 1
        tx.sign(slave)
        self.assertFalse(tx.validate_all(container))

    # ------------------------------------------------------------------
    # OTS reuse is still detected for reserved keys
    # ------------------------------------------------------------------

    def test_reserved_sweep_still_detects_key_reuse(self):
        container = self._container(200)
        tx = self._transfer(self.reserved_from, [195], 5)
        container.paginated_bitfield.set_ots_key(container.addresses_state,
                                                 self.alice.address,
                                                 tx.ots_key)
        self.assertFalse(tx.validate_all(container))
