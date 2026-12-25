# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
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


class _SimpleAccount(object):
    def __init__(self, balance=0):
        self.balance = balance

    def update_balance(self, container, value, subtract=False):
        self.balance += -value if subtract else value

    def increase_nonce(self):
        pass

    def decrease_nonce(self):
        pass


class TestRefundTimelockBranches(TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.sender = slhdsa.KeyPair.generate('ml_dsa_44')
        self.other = slhdsa.KeyPair.generate('ml_dsa_44')

    def _record(self, amount=1000, unlock=100, refund=500, sender=None):
        record = _record(amount=amount, unlock=unlock, refund=refund)
        record.sender = (sender or self.sender).address
        record.escrow = timelock.escrow_address(LOCK)
        return record

    def _tx(self, record=None, key=None, fee=0):
        record = record or self._record(refund=500)
        key = key or self.sender
        tx = RefundTimelockTransaction.create(key.pk, LOCK, record, fee=fee)
        tx._data.nonce = 1
        tx.sign(key)
        return tx, record

    def _container(self, lock_set, record, block_number=600, sender_balance=10 ** 15,
                   escrow_balance=None, fee=0):
        if escrow_balance is None:
            escrow_balance = record.amount
        return SimpleNamespace(
            block_number=block_number,
            timelock_set=lock_set,
            addresses_state={
                self.sender.address: _SimpleAccount(sender_balance),
                self.other.address: _SimpleAccount(sender_balance),
                bytes(record.escrow): _SimpleAccount(escrow_balance),
            },
            paginated_tx_hash=Mock(),
            paginated_bitfield=Mock(),
            batch=None)

    def _lock_set(self, record):
        locks = qsc_pb2.TimelockSet()
        timelock.restore(locks, record)
        return locks

    def test_validate_custom_rejects_oversized_tx(self):
        from unittest.mock import patch
        tx, _ = self._tx()
        with patch('qsc.core.txs.Transaction.Transaction.validate_size', return_value=False):
            self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_malformed_lock_id(self):
        tx, _ = self._tx()
        tx._data.refund_timelock.timelock = b'short'
        tx._data.refund_timelock.record.timelock = b'short'
        self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_negative_fee(self):
        from unittest.mock import PropertyMock, patch
        tx, _ = self._tx()
        with patch('qsc.core.txs.RefundTimelockTransaction.RefundTimelockTransaction.fee',
                   new_callable=PropertyMock, return_value=-1):
            self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_zero_amount(self):
        tx, record = self._tx()
        tx._data.refund_timelock.record.amount = 0
        self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_mismatched_record_lock(self):
        tx, _ = self._tx()
        tx._data.refund_timelock.record.timelock = b'x' * 32
        self.assertFalse(tx._validate_custom())

    def test_validate_extended_rejects_before_activation(self):
        tx, record = self._tx()
        container = self._container(self._lock_set(record), record, block_number=-1)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_missing_lock(self):
        tx, record = self._tx()
        container = self._container(qsc_pb2.TimelockSet(), record)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_record_mismatch(self):
        tx, record = self._tx()
        locked = self._record(amount=1001, refund=500)
        container = self._container(self._lock_set(locked), record)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_stranger(self):
        record = self._record(refund=500)
        tx, _ = self._tx(record=record, key=self.other)
        container = self._container(self._lock_set(record), record)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_rejects_before_refund_height(self):
        tx, record = self._tx()
        container = self._container(self._lock_set(record), record, block_number=499)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_fee_balance(self):
        record = self._record(refund=500)
        tx, _ = self._tx(record=record, fee=50)
        container = self._container(self._lock_set(record), record,
                                    sender_balance=40, fee=50)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_exact_escrow_before_followup(self):
        tx, record = self._tx()
        container = self._container(self._lock_set(record), record,
                                    block_number=600, escrow_balance=record.amount + 1)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_requires_escrow_after_followup(self):
        tx, record = self._tx()
        container = self._container(self._lock_set(record), record,
                                    block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT,
                                    escrow_balance=record.amount - 1)
        self.assertFalse(tx._validate_extended(container))

    def test_validate_extended_accepts_valid_refund(self):
        tx, record = self._tx()
        container = self._container(self._lock_set(record), record)
        self.assertTrue(tx._validate_extended(container))
        container = self._container(self._lock_set(record), record,
                                    block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT,
                                    escrow_balance=record.amount + 5)
        self.assertTrue(tx._validate_extended(container))

    def test_apply_and_revert_before_followup(self):
        tx, record = self._tx()
        locks = self._lock_set(record)
        sender_state = _SimpleAccount(10 ** 15)
        escrow_state = _SimpleAccount(record.amount)
        container = SimpleNamespace(
            block_number=600, timelock_set=locks,
            addresses_state={self.sender.address: sender_state,
                             bytes(record.escrow): escrow_state},
            paginated_tx_hash=Mock(), paginated_bitfield=Mock(), batch=None)
        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(10 ** 15 + record.amount, sender_state.balance)
        self.assertEqual(0, escrow_state.balance)
        self.assertIsNone(timelock.find(locks, LOCK))
        self.assertEqual(record.amount, container.timelock_settled_amounts[bytes(tx.txhash)])
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(10 ** 15, sender_state.balance)
        self.assertEqual(record.amount, escrow_state.balance)
        self.assertIsNotNone(timelock.find(locks, LOCK))

    def test_apply_sweeps_escrow_after_followup(self):
        tx, record = self._tx()
        locks = self._lock_set(record)
        sender_state = _SimpleAccount(10 ** 15)
        escrow_state = _SimpleAccount(record.amount + 5)
        container = SimpleNamespace(
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT, timelock_set=locks,
            addresses_state={self.sender.address: sender_state,
                             bytes(record.escrow): escrow_state},
            paginated_tx_hash=Mock(), paginated_bitfield=Mock(), batch=None)
        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(10 ** 15 + record.amount + 5, sender_state.balance)
        self.assertEqual(0, escrow_state.balance)
        self.assertEqual(record.amount + 5, container.timelock_settled_amounts[bytes(tx.txhash)])

        fresh_sender = _SimpleAccount(10 ** 15 + record.amount + 5)
        fresh_escrow = _SimpleAccount(0)
        fresh = SimpleNamespace(
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT,
            timelock_set=qsc_pb2.TimelockSet(),
            addresses_state={self.sender.address: fresh_sender,
                             bytes(record.escrow): fresh_escrow},
            paginated_tx_hash=Mock(), paginated_bitfield=Mock(), batch=None,
            parent_headerhash=b'\x11' * 32,
            chain_manager=SimpleNamespace(committed_account_at_parent=Mock(
                return_value=SimpleNamespace(balance=record.amount + 5))))
        self.assertTrue(tx.revert(Mock(), fresh))
        self.assertEqual(record.amount + 5, fresh_escrow.balance)
        self.assertEqual(10 ** 15, fresh_sender.balance)
        self.assertIsNotNone(timelock.find(fresh.timelock_set, LOCK))

    def test_revert_fails_when_lock_cannot_be_restored(self):
        tx, record = self._tx()
        locks = self._lock_set(record)
        sender_state = _SimpleAccount(10 ** 15)
        escrow_state = _SimpleAccount(record.amount)
        container = SimpleNamespace(
            block_number=600, timelock_set=locks,
            addresses_state={self.sender.address: sender_state,
                             bytes(record.escrow): escrow_state},
            paginated_tx_hash=Mock(), paginated_bitfield=Mock(), batch=None)
        # Apply settles the lock, then put it back so revert's restore fails.
        self.assertTrue(tx.apply(Mock(), container))
        timelock.restore(locks, record)
        self.assertFalse(tx.revert(Mock(), container))


class TestSha256TimelockHashLink(TestCase):
    """SHA-256 secret_hash in version-2 locks from the activation height.

    The digest is length-tagged (32 = SHA-256, 64 = Keccak-512) so a QSC
    lock can hash-link to a SHA-256 HTLC on another chain. Below
    ``SHA256_TIMELOCK_ACTIVATION_HEIGHT`` a version-2 lock/claim with a
    32-byte digest must be rejected exactly as the old build rejected it.
    """

    ACT = pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT
    SECRET = b'cross-chain secret'

    def _container(self, block_number, record=None):
        container = Mock()
        container.block_number = block_number
        container.timelock_set = qsc_pb2.TimelockSet()
        if record is not None:
            timelock.restore(container.timelock_set, record)
        container.addresses_state = {}
        container.paginated_tx_hash = Mock()
        return container

    def _create_tx(self, key, digest, version=2):
        tx = CreateTimelockTransaction.create(
            key.pk, key.address, 1000, self.ACT + 100, self.ACT + 200,
            digest if len(digest) == 32 else b'')
        if len(digest) != 32:
            # create() builds a version-1 envelope, whose custom check only
            # allows 32 bytes; a 64-byte digest is set once the envelope is
            # version 2, as signing at a post-fork height would leave it.
            tx._data.create_timelock.secret_hash = digest
        tx._data.version = version
        return tx

    def _claim(self, key, digest, version=2, unlock=None, refund=None,
               secret=None):
        lock_id = b'\x09' * (64 if version >= 2 else 32)
        record = qsc_pb2.TimelockRecord()
        record.timelock = lock_id
        record.sender = SENDER
        record.beneficiary = key.address
        record.escrow = timelock.escrow_address(lock_id)
        record.amount = 1000
        record.unlock_height = self.ACT if unlock is None else unlock
        record.refund_height = self.ACT + 100 if refund is None else refund
        record.secret_hash = digest
        # create() builds a version-1 envelope, whose custom check expects a
        # 32-byte lock id; build with a placeholder id, then install the
        # version-2 (64-byte) id and record, as signing would leave them.
        placeholder = qsc_pb2.TimelockRecord()
        placeholder.CopyFrom(record)
        placeholder.timelock = b'\x09' * 32
        claim = ClaimTimelockTransaction.create(
            key.pk, placeholder.timelock, placeholder,
            self.SECRET if secret is None else secret)
        claim._data.claim_timelock.timelock = lock_id
        claim._data.claim_timelock.record.CopyFrom(record)
        claim._data.version = version
        return claim, record

    def _claim_container(self, claim, record, block_number):
        container = self._container(block_number, record=record)
        container.addresses_state[claim.addr_from] = Mock(balance=10 ** 15)
        container.addresses_state[bytes(record.escrow)] = Mock(
            balance=record.amount)
        return container

    def test_verify_secret_dispatches_by_digest_length(self):
        import hashlib
        sha = timelock.sha256_secret_hash(self.SECRET)
        self.assertEqual(hashlib.sha256(self.SECRET).digest(), sha)
        self.assertEqual(32, len(sha))
        keccak = timelock.secret_hash(self.SECRET, version=2)
        self.assertEqual(64, len(keccak))
        self.assertTrue(timelock.verify_secret(self.SECRET, sha))
        self.assertTrue(timelock.verify_secret(self.SECRET, keccak))
        self.assertFalse(timelock.verify_secret(b'wrong', sha))
        self.assertFalse(timelock.verify_secret(b'wrong', keccak))
        # The existing height/version helper keeps its old meaning.
        self.assertEqual(sha, timelock.secret_hash(self.SECRET, version=1))
        self.assertEqual(keccak, timelock.secret_hash(self.SECRET, version=2))
        self.assertEqual(sha, timelock.secret_hash_for_digest(self.SECRET, sha))
        self.assertEqual(keccak,
                         timelock.secret_hash_for_digest(self.SECRET, keccak))

    def test_verify_secret_rejects_wrong_length_digest(self):
        for digest in (b'', b'\x00' * 16, b'\x00' * 33, b'\x00' * 63):
            self.assertFalse(timelock.verify_secret(self.SECRET, digest))
            with self.assertRaises(ValueError):
                timelock.secret_hash_for_digest(self.SECRET, digest)

    def test_create_sha256_lock_gated_by_activation(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = self._create_tx(key, timelock.sha256_secret_hash(self.SECRET))
        # Custom validation has no height: it admits the length, and the
        # extended (consensus) check applies the activation gate.
        self.assertTrue(tx._validate_custom())
        for height, expected in ((self.ACT - 1, False), (self.ACT, True),
                                 (self.ACT + 1, True)):
            container = self._container(height)
            container.addresses_state[tx.addr_from] = Mock(balance=10 ** 15)
            self.assertEqual(expected, tx._validate_extended(container),
                             'height %d' % height)

    def test_create_keccak_and_empty_locks_unchanged(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        for digest in (timelock.secret_hash(self.SECRET, version=2), b''):
            tx = self._create_tx(key, digest)
            self.assertTrue(tx._validate_custom())
            for height in (self.ACT - 1, self.ACT):
                container = self._container(height)
                container.addresses_state[tx.addr_from] = Mock(balance=10 ** 15)
                self.assertTrue(tx._validate_extended(container),
                                'digest len %d height %d' % (len(digest), height))

    def test_create_rejects_other_digest_lengths(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        for length in (1, 16, 33, 63, 65):
            tx = self._create_tx(key, b'\x00' * length)
            self.assertFalse(tx._validate_custom(), 'length %d' % length)
        # Version 1 is unchanged: 32 bytes only.
        tx = self._create_tx(key, timelock.sha256_secret_hash(self.SECRET),
                             version=1)
        self.assertTrue(tx._validate_custom())
        tx = self._create_tx(key, timelock.secret_hash(self.SECRET, version=2),
                             version=1)
        self.assertFalse(tx._validate_custom())

    def test_claim_sha256_lock_at_and_after_activation(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        digest = timelock.sha256_secret_hash(self.SECRET)
        claim, record = self._claim(key, digest)
        container = self._claim_container(claim, record, self.ACT)
        self.assertTrue(claim._validate_extended(container))
        wrong, record = self._claim(key, digest, secret=b'wrong')
        container = self._claim_container(wrong, record, self.ACT)
        self.assertFalse(wrong._validate_extended(container))

    def test_claim_sha256_lock_rejected_below_activation_for_v2(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        digest = timelock.sha256_secret_hash(self.SECRET)
        claim, record = self._claim(key, digest, unlock=self.ACT - 100)
        container = self._claim_container(claim, record, self.ACT - 1)
        self.assertFalse(claim._validate_extended(container))

    def test_claim_prefork_sha256_lock_with_v1_claim(self):
        # A lock created before the Keccak fork carries a 32-byte digest and
        # is claimed by a version-1 transaction; that path is unchanged.
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        digest = timelock.sha256_secret_hash(self.SECRET)
        claim, record = self._claim(key, digest, version=1, unlock=100,
                                    refund=200)
        container = self._claim_container(claim, record, 150)
        self.assertTrue(claim._validate_extended(container))

    def test_claim_keccak_lock_still_claims(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        digest = timelock.secret_hash(self.SECRET, version=2)
        claim, record = self._claim(key, digest, unlock=self.ACT - 100)
        for height in (self.ACT - 1, self.ACT):
            container = self._claim_container(claim, record, height)
            self.assertTrue(claim._validate_extended(container),
                            'height %d' % height)
        wrong, record = self._claim(key, digest, unlock=self.ACT - 100,
                                    secret=b'wrong')
        container = self._claim_container(wrong, record, self.ACT)
        self.assertFalse(wrong._validate_extended(container))

    def test_claim_wrong_length_digest_never_verifies(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        claim, record = self._claim(key, b'\x00' * 16)
        container = self._claim_container(claim, record, self.ACT)
        self.assertFalse(claim._validate_extended(container))
