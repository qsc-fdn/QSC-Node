# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest.mock import MagicMock
from unittest import TestCase
from qsc.crypto.qrllib_compat import sha2_256

from tests.misc.helper import get_slave_key
from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.core.TokenMetadata import TokenMetadata

from tests.misc.helper import set_qsc_dir, get_alice_key, get_bob_key, get_token_transaction

logger.initialize_default()

alice = get_alice_key()
slave = get_slave_key()


class TestTokenMetadata(TestCase):
    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    def test_create_token_metadata(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()

        token_transaction = get_token_transaction(alice_key, bob_key)
        TokenMetadata.create_token_metadata(self.state, token_transaction, None)

        token_metadata = TokenMetadata.get_token_metadata(self.state, token_transaction.txhash)
        self.assertEqual(token_metadata.token_txhash, token_transaction.txhash)
        self.assertEqual(token_metadata.transfer_token_tx_hashes[0], token_transaction.txhash)

    def test_update_token_metadata(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()

        token_transaction = get_token_transaction(alice_key, bob_key)
        TokenMetadata.create_token_metadata(self.state, token_transaction, None)

        transfer_token_transaction = TransferTokenTransaction.create(token_txhash=token_transaction.txhash,
                                                                     addrs_to=[alice_key.address],
                                                                     amounts=[100000000],
                                                                     fee=1,
                                                                     public_key=bob_key.pk)

        TokenMetadata.update_token_metadata(self.state, transfer_token_transaction, None)

        token_metadata = TokenMetadata.get_token_metadata(self.state, token_transaction.txhash)
        self.assertEqual(len(token_metadata.transfer_token_tx_hashes), 2)
        self.assertEqual(token_metadata.transfer_token_tx_hashes[0], token_transaction.txhash)
        self.assertEqual(token_metadata.transfer_token_tx_hashes[1], transfer_token_transaction.txhash)

    def test_get_token_metadata(self):
        token_txhash = bytes(sha2_256(b'alpha'))
        token_metadata = TokenMetadata.create(token_txhash,
                                              [bytes(sha2_256(b'delta')),
                                               bytes(sha2_256(b'gamma'))])
        self.state._db.get_raw = MagicMock(return_value=token_metadata.serialize())
        self.assertEqual(TokenMetadata.get_token_metadata(self.state, token_txhash).to_json(),
                         token_metadata.to_json())

    def test_remove_transfer_token_metadata(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()

        token_transaction = get_token_transaction(alice_key, bob_key)
        TokenMetadata.create_token_metadata(self.state, token_transaction, None)

        transfer_token = TransferTokenTransaction.create(token_txhash=token_transaction.txhash,
                                                         addrs_to=[alice_key.address],
                                                         amounts=[100000000],
                                                         fee=1,
                                                         public_key=bob_key.pk)
        transfer_token.sign(alice_key)

        TokenMetadata.update_token_metadata(self.state, transfer_token, None)
        token_metadata = TokenMetadata.get_token_metadata(self.state, transfer_token.token_txhash)
        self.assertIn(transfer_token.txhash,
                      token_metadata.transfer_token_tx_hashes)

        TokenMetadata.remove_transfer_token_metadata(self.state, transfer_token, None)
        token_metadata = TokenMetadata.get_token_metadata(self.state, transfer_token.token_txhash)
        self.assertNotIn(transfer_token.txhash,
                         token_metadata.transfer_token_tx_hashes)

    def test_remove_token_metadata(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()

        token_tx = get_token_transaction(alice_key, bob_key)
        TokenMetadata.create_token_metadata(self.state, token_tx, None)

        token_metadata = TokenMetadata.get_token_metadata(self.state, token_tx.txhash)
        self.assertEqual(token_metadata.token_txhash, token_tx.txhash)
        TokenMetadata.remove_token_metadata(self.state, token_tx, None)
        self.assertIsNone(TokenMetadata.get_token_metadata(self.state, token_tx.txhash))