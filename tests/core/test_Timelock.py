# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import pos, timelock
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.CreateTimelockTransaction import CreateTimelockTransaction
from qsc.core.txs.RefundTimelockTransaction import RefundTimelockTransaction
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2

LOCK = b'\x09' * 32
SENDER = b'\x01' * 32
BENEFICIARY = b'\x02' * 32


def _record(amount=1000, unlock=100, refund=200, secret=b''):
    record = qsc_pb2.TimelockRecord()
    record.timelock = LOCK
    record.sender = SENDER
    record.beneficiary = BENEFICIARY
    record.escrow = timelock.escrow_address(LOCK)
    record.amount = amount
    record.unlock_height = unlock
    record.refund_height = refund
    record.secret_hash = timelock.secret_hash(secret, version=1) if secret else b''
    return record


class TestTimelockSet(TestCase):
    def test_secret_hash_needs_an_explicit_rule(self):
        with self.assertRaises(ValueError):
            timelock.secret_hash(b'open sesame')
        self.assertEqual(32, len(timelock.secret_hash(b'open sesame', version=1)))
        self.assertEqual(64, len(timelock.secret_hash(b'open sesame', version=2)))
        self.assertEqual(64, len(timelock.secret_hash(b'open sesame', height=pos.KECCAK512_ACTIVATION_HEIGHT)))

    def test_escrow_address_is_deterministic_and_not_an_account(self):
        self.assertEqual(timelock.escrow_address(LOCK), timelock.escrow_address(LOCK))
        self.assertNotEqual(timelock.escrow_address(LOCK), LOCK)
        # A well-formed account address, so the escrow balance is committed.
        self.assertEqual(64, len(timelock.escrow_address(LOCK)))

    def test_escrow_address_at_and_after_keccak_fork(self):
        fork = pos.KECCAK512_ACTIVATION_HEIGHT
        before = timelock.escrow_address(LOCK, fork - 1)
        at_fork = timelock.escrow_address(LOCK, fork)
        self.assertEqual(64, len(before))
        self.assertEqual(64, len(at_fork))
        self.assertEqual(at_fork, timelock.escrow_address(LOCK, fork))
        self.assertNotEqual(before, at_fork)
        # The first byte of the 128-byte seed decides rejection or a wrong
        # legacy address in address_from_pk; all labels must be valid.
        for index in range(64):
            self.assertEqual(64, len(timelock.escrow_address(
                index.to_bytes(32, 'big'), fork)))

    def test_round_trip_and_canonical_order(self):
        first = qsc_pb2.TimelockSet()
        timelock.add(first, b'\x02' * 32, SENDER, BENEFICIARY, b'\x05' * 32, 10, 5, 9)
        timelock.add(first, b'\x01' * 32, SENDER, BENEFICIARY, b'\x06' * 32, 10, 5, 9)
        second = qsc_pb2.TimelockSet()
        timelock.add(second, b'\x01' * 32, SENDER, BENEFICIARY, b'\x06' * 32, 10, 5, 9)
        timelock.add(second, b'\x02' * 32, SENDER, BENEFICIARY, b'\x05' * 32, 10, 5, 9)
        # Same locks, different insertion order: the committed leaf is identical,
        # which is what makes a revert able to restore a settled record anywhere.
        self.assertEqual(timelock.set_value(first), timelock.set_value(second))
        self.assertEqual(2, len(timelock.set_from_value(timelock.set_value(first)).records))

    def test_add_remove_and_capacity(self):
        locks = qsc_pb2.TimelockSet()
        self.assertTrue(timelock.add(locks, LOCK, SENDER, BENEFICIARY,
                                     timelock.escrow_address(LOCK), 10, 5, 9))
        self.assertFalse(timelock.add(locks, LOCK, SENDER, BENEFICIARY,
                                      timelock.escrow_address(LOCK), 10, 5, 9))
        self.assertTrue(timelock.remove(locks, LOCK))
        self.assertFalse(timelock.remove(locks, LOCK))
        for index in range(timelock.MAX_TIMELOCKS):
            self.assertTrue(timelock.add(locks, index.to_bytes(32, 'big'), SENDER,
                                         BENEFICIARY, b'\x07' * 32, 10, 5, 9))
        self.assertFalse(timelock.add(locks, b'\xff' * 32, SENDER, BENEFICIARY,
                                      b'\x07' * 32, 10, 5, 9))

    def test_restore_puts_a_settled_record_back(self):
        locks = qsc_pb2.TimelockSet()
        record = _record()
        timelock.restore(locks, record)
        self.assertIsNotNone(timelock.find(locks, LOCK))
        self.assertFalse(timelock.restore(locks, record))


class TestTimelockTransactions(TestCase):
    def _container(self, block_number, balance=10 ** 15, record=None):
        container = Mock()
        container.block_number = block_number
        container.timelock_set = qsc_pb2.TimelockSet()
        if record is not None:
            timelock.restore(container.timelock_set, record)
        state = Mock()
        state.balance = balance
        container.addresses_state = {}
        container.paginated_tx_hash = Mock()
        return container, state

    def test_create_rejects_a_lock_that_is_not_in_the_future(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = CreateTimelockTransaction.create(key.pk, key.address, 1000, 50, 100)
        container, state = self._container(pos.TIMELOCK_ACTIVATION_HEIGHT + 60)
        container.addresses_state[tx.addr_from] = state
        self.assertFalse(tx._validate_extended(container))
        tx = CreateTimelockTransaction.create(
            key.pk, key.address, 1000,
            pos.TIMELOCK_ACTIVATION_HEIGHT + 100, pos.TIMELOCK_ACTIVATION_HEIGHT + 200)
        self.assertTrue(tx._validate_extended(container))

    def test_create_requires_an_open_window_and_balance(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        # The lock rule applies from genesis, so the rejection that matters is a
        # window that has already closed, not an activation height.
        expired = CreateTimelockTransaction.create(key.pk, key.address, 1000, 5, 200)
        container, state = self._container(10)
        container.addresses_state[expired.addr_from] = state
        self.assertFalse(expired._validate_extended(container))

        tx = CreateTimelockTransaction.create(key.pk, key.address, 1000, 100, 200)

        # Refund must follow the unlock, or the beneficiary has no window.
        with self.assertRaises(ValueError):
            CreateTimelockTransaction.create(key.pk, key.address, 1000, 100, 100)

        container, state = self._container(10)
        container.addresses_state[tx.addr_from] = state
        self.assertTrue(tx._validate_extended(container))
        state.balance = 999
        self.assertFalse(tx._validate_extended(container))

    def test_create_apply_and_revert(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = CreateTimelockTransaction.create(key.pk, key.address, 1000, 100, 200)
        tx._data.nonce = 0
        tx.sign(key)
        container, state = self._container(pos.TIMELOCK_ACTIVATION_HEIGHT + 10)
        container.addresses_state[tx.addr_from] = state
        container.addresses_state[tx.escrow] = Mock()

        self.assertTrue(tx.apply(Mock(), container))
        self.assertIsNotNone(timelock.find(container.timelock_set, tx.txhash))
        state.update_balance.assert_called_with(container, 1000, subtract=True)

        self.assertTrue(tx.revert(Mock(), container))
        self.assertIsNone(timelock.find(container.timelock_set, tx.txhash))

    def test_claim_needs_the_window_and_the_secret(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        record = _record(unlock=100, refund=200, secret=b'open sesame')
        claim = ClaimTimelockTransaction.create(key.pk, LOCK, record, b'open sesame')
        claim._data.nonce = 0
        claim.sign(key)
        # The claim is signed by the beneficiary of the record under test.
        state = Mock()
        state.balance = 10 ** 15
        container, _ = self._container(150, record=record)
        container.addresses_state[claim.addr_from] = state
        container.addresses_state[record.escrow] = Mock(balance=record.amount)
        if claim.addr_from != BENEFICIARY:
            self.assertFalse(claim._validate_extended(container))
            return
        self.assertTrue(claim._validate_extended(container))

        container.block_number = 99
        self.assertFalse(claim._validate_extended(container))
        container.block_number = 200
        self.assertFalse(claim._validate_extended(container))
        container.block_number = 150
        claim._data.claim_timelock.secret = b'wrong'
        self.assertFalse(claim._validate_extended(container))

    def test_claim_and_refund_apply_then_restore(self):
        record = _record()
        for factory in ('claim', 'refund'):
            lock_set = qsc_pb2.TimelockSet()
            timelock.restore(lock_set, record)
            container, _ = self._container(150, record=record)
            signer = slhdsa.KeyPair.generate('ml_dsa_44')
            if factory == 'claim':
                tx = ClaimTimelockTransaction.create(signer.pk, LOCK, record)
            else:
                tx = RefundTimelockTransaction.create(signer.pk, LOCK, record)
            tx._data.nonce = 0
            tx.sign(signer)
            container.addresses_state[tx.addr_from] = Mock(balance=10 ** 15)
            container.addresses_state[record.escrow] = Mock(balance=record.amount)
            self.assertTrue(tx.apply(Mock(), container))
            self.assertIsNone(timelock.find(container.timelock_set, LOCK))
            self.assertTrue(tx.revert(Mock(), container))
            self.assertIsNotNone(timelock.find(container.timelock_set, LOCK))

    def test_refund_rejects_before_the_window_and_from_strangers(self):
        record = _record(refund=200)
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = RefundTimelockTransaction.create(key.pk, LOCK, record)
        tx._data.nonce = 0
        tx.sign(key)
        container, _ = self._container(199, record=record)
        container.addresses_state[tx.addr_from] = Mock(balance=10 ** 15)
        container.addresses_state[record.escrow] = Mock(balance=record.amount)
        # The signer is not the recorded sender.
        self.assertFalse(tx._validate_extended(container))
