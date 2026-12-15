# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Golden vectors for every byte string the chain signs or identifies.

These are not behavioural tests: each one pins an exact encoding, so a change
that silently moves a transaction hash, a header hash, the transaction tree or
a certificate has to be deliberate enough to update a vector. The values were
produced by the code and are checked here, not generated, so a reordering of
fields fails loudly instead of following the implementation.
"""
import unittest.mock as mock
from unittest import TestCase

from qsc.core import config, finality
from qsc.core.BlockHeader import BlockHeader
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto.misc import certificate_digest, merkle_tx_hash
from qsc.crypto.qrllib_compat import bin2hstr

CHAIN = bytes(range(32))
PK = bytes([0x07]) * 1312
SIGNATURE = bytes([0x09]) * 2420


def _tx():
    """A transfer with fixed key/signature bytes: no crypto, just the encoding."""
    tx = TransferTransaction.create(addrs_to=[b'\x11' * 64], amounts=[1000],
                                    message_data=None, fee=7, public_key=PK)
    tx._data.nonce = 5
    tx.signature_scheme = 3
    tx._data.signature = SIGNATURE
    return tx


class TestTransactionEnvelope(TestCase):
    def test_signed_bytes_layout(self):
        tx = _tx()
        self.assertEqual(
            '5153432d54582d5632'  # "QSC-TX-V2"
            '000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f'  # chain id
            '01'                  # transaction type (transfer)
            '00000001'            # envelope version
            '0000000000000005'    # nonce
            'd22bd76a4dce5519f4331b47acb411196a5997d306d8e23fa900404b8455ddb1'  # payload
            '00000003',           # scheme id (ml_dsa_44)
            bytes(tx.get_signable_bytes(CHAIN)).hex())

    def test_transaction_hash(self):
        self.assertEqual('2035758297b0a9a30741db221fc6a2c925f84699103f07f38b85126a01f2d6f5',
                         bin2hstr(_tx().generate_txhash(CHAIN)))

    def test_the_version_moves_the_transaction_hash(self):
        tx = _tx()
        before = tx.generate_txhash(CHAIN)
        tx.pbdata.version = 2
        self.assertNotEqual(before, tx.generate_txhash(CHAIN))


class TestHeaderPreimage(TestCase):
    def _header(self, round_number=2):
        with mock.patch('qsc.core.misc.ntp.getTime', return_value=1728271370):
            header = BlockHeader.create(config.dev, 42, b'\x01' * 32,
                                        1728271370, b'\x02' * 32, 3, None, None)
        header.pbdata.base_fee = 11
        header.pbdata.state_root = b'\x03' * 32
        header.pbdata.certificate_digest = b'\x04' * 32
        header.update_header_hash(config.dev, round_number)
        return header

    def test_header_hash(self):
        header = self._header()
        self.assertEqual('0956fcb74fc1142caef289f60de784e6713fffc6b736cd24e60646d984f32044',
                         bin2hstr(header.generate_headerhash(config.dev)))
        self.assertEqual(bin2hstr(header.generate_headerhash(config.dev)),
                         bin2hstr(header.headerhash))

    def test_the_round_is_in_the_preimage(self):
        self.assertNotEqual(self._header(2).headerhash, self._header(3).headerhash)

    def test_the_certificate_digest_is_the_last_field(self):
        header = self._header()
        payload = (BlockHeader.HEADERHASH_DOMAIN +
                   header.version.to_bytes(4, 'big') +
                   header.block_number.to_bytes(8, 'big') +
                   header.timestamp.to_bytes(8, 'big') +
                   header.prev_headerhash +
                   header.block_reward.to_bytes(8, 'big') +
                   header.fee_reward.to_bytes(8, 'big') +
                   header.tx_merkle_root +
                   bytes(header.state_root) +
                   header.base_fee.to_bytes(8, 'big') +
                   header.round_number.to_bytes(4, 'big') +
                   bytes(header.certificate_digest))
        from qsc.crypto.misc import sha256
        self.assertEqual(sha256(payload), header.generate_headerhash(config.dev))


class TestTransactionTree(TestCase):
    IDS = [bytes([index]) * 32 for index in (1, 2, 3)]

    def test_root_commits_leaf_count_and_domains(self):
        self.assertEqual('dfad7ae8e324fd91e4cb1a92788e2a795dc0fa0af3c58d2265d0b768092a1639',
                         bin2hstr(merkle_tx_hash(self.IDS)))

    def test_a_one_transaction_root_is_not_the_transaction_hash(self):
        single = merkle_tx_hash(self.IDS[:1])
        self.assertEqual('b6c9106b4efc84aa57abc82962786cebc0c11b79e354c1233c8f823e6b12af4a',
                         bin2hstr(single))
        self.assertNotEqual(single, self.IDS[0])

    def test_duplicating_the_last_entry_changes_the_root(self):
        self.assertNotEqual(merkle_tx_hash(self.IDS),
                            merkle_tx_hash(self.IDS + [self.IDS[-1]]))


class TestCertificateEncoding(TestCase):
    CERT = {'height': 7, 'headerhash': b'\x05' * 32,
            'signers': [{'key_id': 'v1', 'signature': b'\x08' * 8},
                        {'key_id': 'v2', 'signature': b'\x06' * 8}]}
    RAW = ('5153432d46494e414c4954592d434552542d5631'      # domain tag
           '0801'                                        # version 1
           '1007'                                        # height 7
           '1a20' + '05' * 32 +                          # header hash
           '220e0a02763112080808080808080808' +          # signer v1
           '220e0a02763212080606060606060606')          # signer v2

    def test_encoding(self):
        self.assertEqual(self.RAW, finality.encode_certificate(self.CERT).hex())

    def test_digest(self):
        raw = finality.encode_certificate(self.CERT)
        self.assertEqual('7a00c9813fa31769a5a15e0e6a8e8c674289234328197cd40ebf7f03df6fff7f',
                         bin2hstr(certificate_digest(raw)))

    def test_signers_are_sorted_so_the_encoding_is_unique(self):
        reversed_cert = dict(self.CERT, signers=list(reversed(self.CERT['signers'])))
        self.assertEqual(self.RAW, finality.encode_certificate(reversed_cert).hex())

    def test_only_the_canonical_encoding_decodes(self):
        raw = finality.encode_certificate(self.CERT)
        self.assertEqual(['v1', 'v2'],
                         [entry['key_id'] for entry in finality.decode_certificate(raw)['signers']])
        self.assertIsNone(finality.decode_certificate(raw + b'\x00'))
        self.assertIsNone(finality.decode_certificate(b'garbage'))
