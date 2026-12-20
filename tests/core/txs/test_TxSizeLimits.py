# coding=utf-8
"""Per-scheme transaction size limits (D-19)."""
from unittest import TestCase
from unittest.mock import PropertyMock, patch

from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.CreateTimelockTransaction import CreateTimelockTransaction
from qsc.core.txs.DelegateTransaction import DelegateTransaction
from qsc.core.txs.DeregisterValidatorTransaction import DeregisterValidatorTransaction
from qsc.core.txs.LatticeTransaction import LatticeTransaction
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.txs.PolicyUpdateTransaction import PolicyUpdateTransaction
from qsc.core.txs.RefundTimelockTransaction import RefundTimelockTransaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.UndelegateTransaction import UndelegateTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from qsc.core.txs.multisig.MultiSigVote import MultiSigVote
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.crypto import slhdsa
from tests.misc.helper import get_alice_key, set_qrl_dir

# (transaction class, base limit) for each type that widens by signature size.
TYPES = (
    (TransferTransaction, 8497),
    (TransferTokenTransaction, 8449),
    (TokenTransaction, 8797),
    (MessageTransaction, 3434),
    (LatticeTransaction, 5945),
    (SlaveTransaction, 10314),
    (StakeTransaction, 10314),
    (UnstakeTransaction, 10314),
    (WithdrawStakeTransaction, 10314),
    (DelegateTransaction, 10346),
    (UndelegateTransaction, 10346),
    (RegisterValidatorTransaction, 10314),
    (DeregisterValidatorTransaction, 10314),
    (ReinstateValidatorTransaction, 10314),
    (PenalizeLivenessTransaction, 10314),
    (CreateTimelockTransaction, 10394),
    (ClaimTimelockTransaction, 10362),
    (RefundTimelockTransaction, 10362),
    (PolicyUpdateTransaction, 200_000),
    (MultiSigCreate, 7917),
    (MultiSigSpend, 8467),
    (MultiSigVote, 3348),
)


def _tx_with_key(cls, pk):
    tx = cls()
    tx._data.public_key = pk
    return tx


class TestTxSizeLimits(TestCase):
    def test_each_type_uses_its_scheme_signature_size(self):
        for cls, base in TYPES:
            for scheme, module in slhdsa.SCHEMES.items():
                pk = b'\x01' * module.PUBLIC_KEY_SIZE
                tx = _tx_with_key(cls, pk)
                pk_growth = max(0, module.PUBLIC_KEY_SIZE - Transaction.LEGACY_MAX_PUBLIC_KEY_SIZE)
                expected = (base - Transaction.LEGACY_MAX_SIGNATURE_SIZE
                            + module.SIGNATURE_SIZE + pk_growth)
                self.assertEqual(expected, tx.max_size_limit,
                                 '%s %s' % (cls.__name__, scheme))

    def test_ml_dsa_transfer_limits_include_key_growth(self):
        expected = {
            'ml_dsa_44': 9022,
            'ml_dsa_65': 10551,
            'ml_dsa_87': 12509,
            'slh_dsa_sha2_256s': 35149,
        }
        for scheme, limit in expected.items():
            pk = b'\x01' * slhdsa.SCHEMES[scheme].PUBLIC_KEY_SIZE
            tx = _tx_with_key(TransferTransaction, pk)
            self.assertEqual(limit, tx.max_size_limit)

    def test_validate_size_uses_per_scheme_boundary(self):
        pk = b'\x01' * slhdsa.SCHEMES['ml_dsa_44'].PUBLIC_KEY_SIZE
        tx = _tx_with_key(TransferTransaction, pk)
        limit = tx.max_size_limit
        with patch.object(Transaction, 'size', new_callable=PropertyMock) as size:
            size.return_value = limit
            self.assertTrue(tx.validate_size())
            size.return_value = limit + 1
            self.assertFalse(tx.validate_size())

    def test_legacy_descriptor_and_unknown_keys_keep_old_limits(self):
        legacy_mt_pk = bytes([0x10]) + b'\x00' * 66
        tx = _tx_with_key(TransferTransaction, legacy_mt_pk)
        self.assertEqual(8497 - 3140 + 8192, tx.max_size_limit)

        tx = _tx_with_key(TransferTransaction, b'\x01' * 32)
        self.assertEqual(8497, tx.max_size_limit)

        tx = _tx_with_key(TransferTransaction, b'')
        self.assertEqual(8497, tx.max_size_limit)

    def test_signed_ml_dsa_message_and_vote_fit(self):
        with set_qrl_dir('no_data'):
            alice = get_alice_key()
            msg = MessageTransaction.create(message_hash=b'Test Message',
                                            addr_to=None, fee=1,
                                            public_key=alice.pk)
            msg.sign(alice)
            self.assertTrue(msg.validate_size())

            multi_sig_address = MultiSigAddressState.generate_multi_sig_address(b'')
            spend = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                         addrs_to=[alice.address], amounts=[100],
                                         expiry_block_number=15000, fee=0,
                                         public_key=alice.pk)
            spend.sign(alice)
            vote = MultiSigVote.create(shared_key=spend.txhash, unvote=False,
                                       fee=0, public_key=alice.pk)
            vote.sign(alice)
            self.assertTrue(vote.validate_size())
