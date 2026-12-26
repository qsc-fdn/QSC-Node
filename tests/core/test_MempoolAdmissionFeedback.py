# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Admission feedback for invalid transactions (devnet adversarial findings).

PushTransaction used to report SUBMITTED for transactions that state
validation then silently dropped in the tx processor (wrong-secret timelock
claim, double claim, early refund, late claim): the client waited out its
confirmation timeout holding the sender nonce. It also labelled every
validate() failure 'signature validation failed', including a 64-byte
secret_hash before the keccak512 fork. These tests pin the synchronous
refusal with the real reason. Block validity is untouched: the same
validate_all check runs, just earlier.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import timelock
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.CreateTimelockTransaction import CreateTimelockTransaction
from qsc.core.txs.RefundTimelockTransaction import RefundTimelockTransaction
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService

LOCK = b'\x09' * 32


def _record(sender, beneficiary, unlock=100, refund=200, secret=b'open sesame'):
    record = qsc_pb2.TimelockRecord()
    record.timelock = LOCK
    record.sender = sender
    record.beneficiary = beneficiary
    record.escrow = timelock.escrow_address(LOCK)
    record.amount = 1000
    record.unlock_height = unlock
    record.refund_height = refund
    record.secret_hash = timelock.secret_hash(secret, version=1) if secret else b''
    return record


def _container(block_number, record=None):
    container = SimpleNamespace(block_number=block_number,
                                timelock_set=qsc_pb2.TimelockSet(),
                                addresses_state={},
                                paginated_tx_hash=Mock())
    if record is not None:
        timelock.restore(container.timelock_set, record)
        container.addresses_state[record.escrow] = Mock(balance=record.amount)
    return container


class TestValidationErrorReasons(TestCase):
    def test_wrong_secret_claim_records_reason(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        record = _record(b'\x01' * 32, key.address)
        claim = ClaimTimelockTransaction.create(key.pk, LOCK, record, b'wrong')
        container = _container(150, record)
        container.addresses_state[claim.addr_from] = Mock(balance=10 ** 15)
        self.assertFalse(claim._validate_extended(container))
        self.assertEqual('wrong or missing secret', claim.validation_error)

    def test_correct_secret_pre_fork_claim_validates(self):
        # Regression: the claim check passed height=None to secret_hash(),
        # which raises for an unspecified rule, so every version-1 claim
        # with a secret_hash raised instead of validating.
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        record = _record(b'\x01' * 32, key.address)
        claim = ClaimTimelockTransaction.create(key.pk, LOCK, record, b'open sesame')
        container = _container(150, record)
        container.addresses_state[claim.addr_from] = Mock(balance=10 ** 15)
        self.assertTrue(claim._validate_extended(container))

    def test_double_claim_records_lock_missing(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        record = _record(b'\x01' * 32, key.address)
        claim = ClaimTimelockTransaction.create(key.pk, LOCK, record, b'open sesame')
        container = _container(150)  # lock already settled: not in the set
        container.addresses_state[claim.addr_from] = Mock(balance=10 ** 15)
        self.assertFalse(claim._validate_extended(container))
        self.assertEqual('lock does not exist', claim.validation_error)

    def test_early_refund_and_late_claim_record_reasons(self):
        sender = slhdsa.KeyPair.generate('ml_dsa_44')
        beneficiary = slhdsa.KeyPair.generate('ml_dsa_44')
        record = _record(sender.address, beneficiary.address)

        refund = RefundTimelockTransaction.create(sender.pk, LOCK, record)
        container = _container(199, record)
        container.addresses_state[refund.addr_from] = Mock(balance=10 ** 15)
        self.assertFalse(refund._validate_extended(container))
        self.assertEqual('refund window has not opened', refund.validation_error)

        claim = ClaimTimelockTransaction.create(
            beneficiary.pk, LOCK, record, b'open sesame')
        container = _container(200, record)
        container.addresses_state[claim.addr_from] = Mock(balance=10 ** 15)
        self.assertFalse(claim._validate_extended(container))
        self.assertEqual('the refund window has opened', claim.validation_error)

    def test_64_byte_secret_hash_pre_fork_explains_itself(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        with self.assertRaises(ValueError) as ctx:
            CreateTimelockTransaction.create(
                key.pk, key.address, 1000, 100, 200,
                secret_hash=b'\x07' * 64)
        message = str(ctx.exception)
        self.assertIn('secret_hash must be 32 bytes', message)
        self.assertIn('64-byte Keccak-512', message)
        self.assertNotIn('signature', message)


class TestPushTransactionAdmission(TestCase):
    def _service(self, validate_result):
        qrlnode = Mock()
        qrlnode.block_height = 41
        qrlnode.validate_send_tx.return_value = validate_result
        qrlnode.submit_send_tx.return_value = True
        return PublicAPIService(qrlnode), qrlnode

    def _signed_create(self, secret_hash=b''):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = CreateTimelockTransaction.create(
            key.pk, key.address, 1000, 100, 200, secret_hash=secret_hash)
        tx._data.nonce = 1
        tx.sign(key)
        return tx

    def _push(self, service, tx):
        request = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        context = Mock()
        context.peer.return_value = 'ipv4:127.0.0.1:12345'
        return service.PushTransaction(request, context)

    def test_state_invalid_tx_refused_synchronously_with_reason(self):
        service, qrlnode = self._service(validate_result=False)

        def refuse(tx):
            tx.validation_error = 'wrong or missing secret'
            return False
        qrlnode.validate_send_tx.side_effect = refuse

        answer = self._push(service, self._signed_create())
        self.assertEqual(qsc_pb2.PushTransactionResp.VALIDATION_FAILED,
                         answer.error_code)
        self.assertEqual('wrong or missing secret (not valid at next block height 42)',
                         answer.error_description)
        qrlnode.submit_send_tx.assert_not_called()

    def test_state_valid_tx_still_submitted(self):
        service, qrlnode = self._service(validate_result=True)
        answer = self._push(service, self._signed_create())
        self.assertEqual(qsc_pb2.PushTransactionResp.SUBMITTED, answer.error_code)
        qrlnode.submit_send_tx.assert_called_once()

    def test_secret_hash_length_not_reported_as_signature_failure(self):
        service, qrlnode = self._service(validate_result=True)
        tx = self._signed_create()
        # Rebuild the wire form with a 64-byte secret_hash on a version-1
        # envelope, as a pre-fork client using the keccak512 hashlock would.
        tx._data.create_timelock.secret_hash = b'\x07' * 64
        tx.update_txhash()
        answer = self._push(service, tx)
        self.assertEqual(qsc_pb2.PushTransactionResp.VALIDATION_FAILED,
                         answer.error_code)
        self.assertIn('secret_hash must be 32 bytes', answer.error_description)
        qrlnode.validate_send_tx.assert_not_called()
        qrlnode.submit_send_tx.assert_not_called()


class TestReactorWatchdog(TestCase):
    def test_heartbeat_rearms_instead_of_dumping_unconditionally(self):
        from qsc import main as node_main

        reactor = Mock()
        scheduled = []
        reactor.callLater.side_effect = (
            lambda delay, fn: scheduled.append((delay, fn)))
        with patch.object(node_main.faulthandler, 'dump_traceback_later') as dump, \
                patch.object(node_main.faulthandler,
                             'cancel_dump_traceback_later') as cancel:
            node_main.arm_reactor_watchdog(reactor, stall_seconds=120,
                                           heartbeat_seconds=30)
            dump.assert_called_once_with(120, repeat=True)
            self.assertEqual(30, scheduled[0][0])

            # Reactor alive: heartbeat cancels and re-arms, so the dump
            # timer never expires on a healthy node.
            scheduled[0][1]()
            cancel.assert_called_once_with()
            self.assertEqual(2, dump.call_count)
            self.assertEqual(2, len(scheduled))
