from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from qsc.core import config, pos
from qsc.core.finality import make_vote
from qsc.core.txs.SlashTransaction import (EVIDENCE_HEADERS, SlashTransaction)
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2
from tests.misc.helper import get_some_address

ALG = 'ml_dsa_44'


class TestSlashTransaction(TestCase):
    def setUp(self):
        self.key = slhdsa.KeyPair.generate(ALG)
        self.other = slhdsa.KeyPair.generate(ALG)
        self.hash_a = b'\x11' * 32
        self.hash_b = b'\x22' * 32
        self.vote_a = make_vote('v0', ALG, self.key.sk, 100, self.hash_a)
        self.vote_b = make_vote('v0', ALG, self.key.sk, 100, self.hash_b)

    def _tx(self, **overrides):
        params = dict(
            public_key=self.key.pk,
            algorithm=ALG,
            height=100,
            hash_a=self.vote_a.headerhash,
            signature_a=self.vote_a.signature,
            hash_b=self.vote_b.headerhash,
            signature_b=self.vote_b.signature,
            staked_amount=1000,
            unbonding_amount=50,
            unbonding_height=7,
            fee=0,
            reporter=b'',
        )
        params.update(overrides)
        return SlashTransaction.create(**params)

    def _container(self, block_number=5000, staked=1000, unbonding=50, height=7,
                   registry=None, account_address=None):
        account = SimpleNamespace(staked_balance=staked,
                                  unbonding_balance=unbonding,
                                  unbonding_height=height)
        return SimpleNamespace(
            block_number=block_number,
            current_dev_config=config.dev,
            addresses_state={account_address or self.key.address: account},
            validator_registry=registry or qsc_pb2.ValidatorRegistry(),
            delegation_book=qsc_pb2.DelegationBook(),
            chain_manager=None)

    def test_create_and_verify_votes(self):
        tx = self._tx()
        self.assertEqual(100, tx.height)
        self.assertEqual(0, tx.evidence_kind)
        self.assertEqual(b'', tx.reporter)
        self.assertTrue(tx.verify_evidence())
        self.assertTrue(tx.validate_or_raise())

    def test_data_hash_includes_reporter_and_dropped_delegations(self):
        plain = self._tx()
        with_reporter = self._tx(reporter=b'\x03' * 32)
        self.assertNotEqual(plain.get_data_bytes(), with_reporter.get_data_bytes())
        self.assertNotEqual(plain.txhash, with_reporter.txhash)

        with_dropped = self._tx()
        with_dropped._data.slash.dropped_delegations.add(
            delegator=self.other.address, validator=self.key.address, amount=5)
        self.assertNotEqual(plain.get_data_bytes(), with_dropped.get_data_bytes())

    def test_header_evidence_fields_and_verification(self):
        header_a = qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x11' * 32)
        header_b = qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x22' * 32)
        tx = SlashTransaction.create_header_evidence(
            self.key.pk, ALG, header_a.SerializeToString(),
            header_b.SerializeToString(), 1000, 50, 7, 0)
        self.assertEqual(EVIDENCE_HEADERS, tx.evidence_kind)
        self.assertEqual(100, tx.height)
        self.assertTrue(tx._validate_custom())
        # Unsigned headers fail evidence verification.
        with self.assertRaises(ValueError):
            tx.validate_or_raise()
        self.assertFalse(tx.verify_evidence())

    def test_header_evidence_rejects_bad_fields(self):
        tx = SlashTransaction.create_header_evidence(
            self.key.pk, ALG, qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x11' * 32).SerializeToString(),
            qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x22' * 32).SerializeToString(),
            1000, 50, 7, 0)
        tx._data.slash.header_a = b''
        self.assertFalse(tx._validate_custom())
        tx = SlashTransaction.create_header_evidence(
            self.key.pk, ALG, qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x11' * 32).SerializeToString(),
            qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x22' * 32).SerializeToString(),
            1000, 50, 7, 0)
        tx._data.slash.header_a = b'x' * 65537
        self.assertFalse(tx._validate_custom())
        tx = SlashTransaction.create_header_evidence(
            self.key.pk, ALG, qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x11' * 32).SerializeToString(),
            qsc_pb2.BlockHeader(block_number=100, hash_header=b'\x22' * 32).SerializeToString(),
            1000, 50, 7, 0)
        tx._data.slash.hash_b = b'\x11' * 32
        self.assertFalse(tx._validate_custom())

    def test_custom_validation_rejections(self):
        tx = self._tx()
        tx._data.slash.algorithm = 'unknown'
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.slash.public_key = b''
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.slash.reporter = b'short'
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.public_key = self.other.pk
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.master_addr = self.other.address
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.slash.hash_a = b'short'
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.slash.hash_b = bytes(tx._data.slash.hash_a)
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.slash.signature_b = b''
        self.assertFalse(tx._validate_custom())

        tx = self._tx()
        tx._data.fee = 1
        self.assertFalse(tx._validate_custom())

    def test_validate_or_raise_rejects_version_hash_and_evidence(self):
        tx = self._tx()
        with self.assertRaises(ValueError):
            tx.validate_or_raise(height=pos.KECCAK512_ACTIVATION_HEIGHT)

        tx = self._tx()
        tx._data.transaction_hash = b'\x00' * 32
        with self.assertRaises(ValueError):
            tx.validate_or_raise()

        tx = self._tx(hash_a=b'\x33' * 32)
        with self.assertRaises(ValueError):
            tx.validate_or_raise()

    def test_extended_accepts_valid_slash(self):
        tx = self._tx()
        self.assertTrue(tx._validate_extended(self._container()))

    def test_extended_rejects_before_activation_and_future_height(self):
        tx = self._tx()
        self.assertFalse(tx._validate_extended(self._container(block_number=-1)))
        self.assertFalse(tx._validate_extended(self._container(block_number=50)))

    def test_extended_rejects_wrong_offender(self):
        tx = self._tx()
        tx._data.master_addr = self.other.address
        self.assertFalse(tx._validate_extended(self._container()))

    def test_extended_rejects_stake_mismatch(self):
        tx = self._tx()
        self.assertFalse(tx._validate_extended(self._container(staked=999)))
        self.assertFalse(tx._validate_extended(self._container(unbonding=49)))
        self.assertFalse(tx._validate_extended(self._container(height=8)))
        self.assertFalse(tx._validate_extended(self._container(staked=0, unbonding=0)))

    def test_extended_rejects_reporter_before_activation_and_self_report(self):
        reporter = b'\x03' * 32
        earlier = pos.SLASH_REPORTER_ACTIVATION_HEIGHT - 1
        tx = self._tx(reporter=reporter)
        self.assertFalse(tx._validate_extended(self._container(block_number=earlier)))
        self.assertTrue(tx._validate_extended(
            self._container(block_number=pos.SLASH_REPORTER_ACTIVATION_HEIGHT)))

        tx = self._tx(reporter=reporter)
        tx._data.master_addr = reporter
        container = self._container(account_address=reporter)
        with patch('qsc.core.txs.SlashTransaction.address_from_pk', return_value=reporter):
            self.assertFalse(tx._validate_extended(container))

    def test_extended_rejects_already_slashed_validator(self):
        entry = qsc_pb2.ValidatorRegistryEntry(
            address=self.key.address, public_key=self.key.pk,
            algorithm=ALG, key_id='v0', slashed=True)
        registry = qsc_pb2.ValidatorRegistry(entries=[entry])
        tx = self._tx()
        self.assertFalse(tx._validate_extended(self._container(registry=registry)))

    def test_extended_rejects_evidence_before_last_slash(self):
        entry = qsc_pb2.ValidatorRegistryEntry(
            address=self.key.address, public_key=self.key.pk,
            algorithm=ALG, key_id='v0', slashed=False, slashed_height=500)
        registry = qsc_pb2.ValidatorRegistry(entries=[entry])
        tx = self._tx()
        self.assertFalse(tx._validate_extended(self._container(registry=registry)))
