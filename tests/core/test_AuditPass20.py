# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Regression tests for Audit Pass 20 (review findings & height-11500 fixes)."""
import base64
import hashlib
import io
import os
import stat
import tempfile
from collections import OrderedDict
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import zstandard as zstd
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from qsc.core import config, finality, pos, state_snapshot
from qsc.core.ChainManager import ChainManager
from qsc.core.TransactionPool import TransactionPool
from qsc.core.Wallet import Wallet, _is_slhdsa_item as wallet_is_slhdsa_item
from qsc.core.finality import FinalityManager, make_prevote, make_vote
from qsc.core.p2p.p2pPeerManager import P2PPeerManager
from qsc.core.p2p.p2pTxManagement import (P2PTxManagement,
                                          SFM_RATE_LIMIT_MAX_REQUESTS)
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.p2p.pq_handshake import load_or_create_identity
from qsc.core.security import BearerAuthInterceptor
from qsc.core.state_tree import PersistentStateTree
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.Transaction import TX_VERSION_KECCAK512
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa
from qsc.crypto.AESHelper import (AESHelper, KDF_ITERATIONS, MAGIC, MAGIC_V2,
                                  MAGIC_V3, NONCE_SIZE, SALT_SIZE)
from qsc.crypto.misc import MULTISIG_ADDRESS_DESCRIPTOR, keccak512, sha256
from qsc.daemon.helper.DaemonHelper import (
    Wallet as DaemonWallet,
    _is_slhdsa_item as daemon_is_slhdsa_item,
)
from qsc.generated import qsc_pb2, qsclegacy_pb2, qscstateinfo_pb2
from qsc.network_manifest import generate_signing_key
from qsc.services.BaseService import BaseService
from tests.core.test_VoteRounds import FakeChain


def _make_multisig_address(payload: bytes) -> bytes:
    body = MULTISIG_ADDRESS_DESCRIPTOR + bytes(payload)
    return body + hashlib.sha256(body).digest()[-4:]


def _make_tx(txhash=b'hash', fee=10, size=100, addr_from=b'\x01' * 64, nonce=1):
    return Mock(
        autospec=TransferTransaction,
        txhash=txhash,
        fee=fee,
        size=size,
        addr_from=addr_from,
        nonce=nonce,
        PK=b'pk',
    )


class TestFinalityV2AndPrevoteBounds(TestCase):
    def _setup(self, height=11500):
        parent = SimpleNamespace(block_number=height - 1,
                                 headerhash=b'\x01' * 64,
                                 prev_headerhash=b'\x00' * 64,
                                 timestamp=1000)
        block_a = SimpleNamespace(block_number=height,
                                  headerhash=b'\xaa' * 64,
                                  prev_headerhash=parent.headerhash,
                                  timestamp=1010)
        block_b = SimpleNamespace(block_number=height,
                                  headerhash=b'\xbb' * 64,
                                  prev_headerhash=parent.headerhash,
                                  timestamp=1010)
        chain = FakeChain(parent, [block_a, block_b])
        chain.height = height
        chain.record_equivocation = Mock()
        chain.record_slash_evidence = Mock()
        keys = [generate_signing_key('ed25519') for _ in range(4)]
        keyring = {'v%d' % i: {'algorithm': 'ed25519', 'public_key': pub.hex()}
                   for i, (pub, _) in enumerate(keys)}
        secrets = [secret for _, secret in keys]
        local_key = {'key_id': 'v0', 'algorithm': 'ed25519',
                     'secret_key': secrets[0]}
        manager = FinalityManager(chain, keyring, local_key)
        manager._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(4)})
        return chain, block_a, block_b, secrets, manager

    def test_activation_boundary_preserves_safe_split_rules(self):
        self.assertFalse(finality.dual_precommit_recovery_active(
            pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT - 1))
        self.assertTrue(finality.dual_precommit_recovery_active(
            pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT))
        self.assertTrue(finality.dual_precommit_recovery_active(
            pos.FINALITY_V2_ACTIVATION_HEIGHT - 1))
        self.assertFalse(finality.dual_precommit_recovery_active(
            pos.FINALITY_V2_ACTIVATION_HEIGHT))
        self.assertTrue(finality.split_fix_active(
            pos.FINALITY_V2_ACTIVATION_HEIGHT))

    def test_v2_disables_dual_precommit_and_records_equivocation(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        chain, block_a, block_b, secrets, manager = self._setup(height)
        vote_a = make_vote('v1', 'ed25519', secrets[1], height, block_a.headerhash)
        vote_b = make_vote('v1', 'ed25519', secrets[1], height, block_b.headerhash)
        vote_c = make_vote('v2', 'ed25519', secrets[2], height, block_b.headerhash)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(manager.on_vote(vote_a))
            self.assertTrue(manager.on_vote(vote_c))
            # Dual-precommit split recovery must be disabled at height >= 11500.
            self.assertIsNone(manager._split_recovery_hash(height))
            # Conflicting precommit must NOT overwrite _first_vote and must equivocate.
            self.assertFalse(manager.on_vote(vote_b))
        self.assertIn('v1', manager._equivocated)
        self.assertEqual(block_a.headerhash, manager._first_vote[(height, 'v1')])
        self.assertIs(vote_a, manager._first_vote_obj[(height, 'v1')])
        chain.record_equivocation.assert_called_once_with('v1')
        chain.record_slash_evidence.assert_called_once_with(vote_a, vote_b)

    def test_v2_maybe_precommit_refuses_second_precommit(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, block_b, secrets, manager = self._setup(height)
        manager._last_voted = (height, block_a.headerhash)
        manager._last_voted_height = height
        manager._last_voted_round = 0
        manager._lock = (height, block_a.headerhash, 0)
        manager._votes = {
            (height, block_a.headerhash): {'v0'},
            (height, block_b.headerhash): {'v2'},
        }
        manager._prevotes = {(height, 1, block_b.headerhash): {'v0', 'v2', 'v3'}}
        self.assertFalse(manager._maybe_precommit(height, block_b.headerhash, 1))
        self.assertEqual(block_a.headerhash, manager._last_voted[1])

    def test_v2_vote_tip_keeps_locked_block_despite_higher_sibling(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, block_b, _secrets, manager = self._setup(height)
        manager._last_voted = (height, block_a.headerhash)
        manager._last_voted_height = height
        manager._last_voted_round = 0
        manager._lock = (height, block_a.headerhash, 0)
        manager._votes = {
            (height, block_a.headerhash): {'v0', 'v1'},
            (height, block_b.headerhash): {'v2', 'v3'},
        }
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = manager.vote_tip(block_b)
        self.assertIsNotNone(vote)
        self.assertEqual(finality.PREVOTE_PHASE, int(vote.phase))
        self.assertEqual(block_a.headerhash, bytes(vote.headerhash))

    def test_recover_split_does_not_bleed_last_voted_round_across_heights(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT - 1
        _chain, block_a, block_b, _secrets, manager = self._setup(height)
        manager._votes = {
            (height, block_a.headerhash): {'v1'},
            (height, block_b.headerhash): {'v2'},
        }
        manager._last_voted_height = height - 1
        manager._last_voted_round = 500
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(manager._recover_split(height))
        self.assertEqual(0, manager._last_prevote[1])

    def test_on_prevote_rejects_far_future_round_and_accepts_slack_boundary(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, _block_b, secrets, manager = self._setup(height)
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            # Local _vote_round(block_a) is 0 at ntp=1000.
            too_far = make_prevote('v1', 'ed25519', secrets[1], height,
                                   block_a.headerhash,
                                   finality.MAX_PREVOTE_ROUND_SLACK + 1)
            self.assertFalse(manager.on_vote(too_far))
            self.assertEqual({}, manager._prevotes)

            at_limit = make_prevote('v1', 'ed25519', secrets[1], height,
                                    block_a.headerhash,
                                    finality.MAX_PREVOTE_ROUND_SLACK)
            self.assertTrue(manager.on_vote(at_limit))
            self.assertIn((height, finality.MAX_PREVOTE_ROUND_SLACK,
                           block_a.headerhash), manager._prevotes)

    def test_on_prevote_skips_auto_prevote_when_not_in_draw_or_unknown_block(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT - 1
        chain, block_a, block_b, secrets, manager = self._setup(height)
        manager._votes = {
            (height, block_a.headerhash): {'v1'},
            (height, block_b.headerhash): {'v2'},
        }
        manager._send_prevote = Mock()
        manager._in_attester_draw = Mock(return_value=False)
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            prevote = make_prevote('v2', 'ed25519', secrets[2], height,
                                   block_b.headerhash, 0)
            self.assertTrue(manager.on_vote(prevote))
        manager._send_prevote.assert_not_called()

        # Unknown block must not trigger auto-prevote either.
        unknown_hash = b'\xcc' * 64
        manager._in_attester_draw = Mock(return_value=True)
        manager._votes[(height, unknown_hash)] = {'v3'}
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            prevote_unknown = make_prevote('v3', 'ed25519', secrets[3], height,
                                           unknown_hash, 0)
            self.assertTrue(manager.on_vote(prevote_unknown))
        manager._send_prevote.assert_not_called()

    def test_on_prevote_allows_own_and_observed_rounds_after_clock_step(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, _block_b, secrets, manager = self._setup(height)
        with patch.object(finality.ntp, 'getTime', return_value=5000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            issued_round = (manager._vote_round(block_a)
                            + finality.MAX_PREVOTE_ROUND_SLACK + 10)
            vote = manager._send_prevote(height, block_a.headerhash,
                                         issued_round)
            self.assertIsNotNone(vote)
            self.assertIn((height, issued_round, block_a.headerhash),
                          manager._prevotes)
        # A backward clock step must not reject the issued or observed round.
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            peer_same = make_prevote('v1', 'ed25519', secrets[1], height,
                                     block_a.headerhash, issued_round)
            self.assertTrue(manager.on_vote(peer_same))
            far = make_prevote('v2', 'ed25519', secrets[2], height,
                               block_a.headerhash,
                               issued_round + finality.MAX_PREVOTE_ROUND_SLACK + 1)
            self.assertFalse(manager.on_vote(far))

    def test_on_prevote_allows_persisted_round_after_restart(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, _block_b, secrets, manager = self._setup(height)
        manager._last_voted_height = height
        manager._last_voted = (height, b'\xdd' * 64)
        manager._last_voted_round = 25
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            at_persisted = make_prevote('v1', 'ed25519', secrets[1], height,
                                        block_a.headerhash, 25)
            self.assertTrue(manager.on_vote(at_persisted))
            beyond = make_prevote('v2', 'ed25519', secrets[2], height,
                                  block_a.headerhash, 26)
            self.assertFalse(manager.on_vote(beyond))

    def test_on_prevote_rejects_far_future_round_for_unknown_block(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, _block_a, _block_b, secrets, manager = self._setup(height)
        unknown_hash = b'\xcc' * 64
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            too_far = make_prevote('v1', 'ed25519', secrets[1], height,
                                   unknown_hash,
                                   finality.MAX_PREVOTE_ROUND_SLACK + 1)
            self.assertFalse(manager.on_vote(too_far))
            self.assertEqual({}, manager._prevotes)
            self.assertEqual({}, manager._prevote_first)

            at_limit = make_prevote('v1', 'ed25519', secrets[1], height,
                                    unknown_hash,
                                    finality.MAX_PREVOTE_ROUND_SLACK)
            self.assertTrue(manager.on_vote(at_limit))
            # An accepted unknown-block prevote must not raise the limit.
            ratchet = make_prevote('v2', 'ed25519', secrets[2], height,
                                   b'\xdd' * 64,
                                   finality.MAX_PREVOTE_ROUND_SLACK + 1)
            self.assertFalse(manager.on_vote(ratchet))

    def test_prevote_first_is_capped_for_unknown_blocks(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, _block_a, _block_b, secrets, manager = self._setup(height)
        with patch.object(finality, 'MAX_PENDING_VOTES', 4), \
                patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            for index in range(10):
                key_id = 'v1' if index < 5 else 'v2'
                round_number = index % 5
                unknown_hash = bytes([0xc0 + index]) * 64
                vote = make_prevote(key_id, 'ed25519', secrets[1],
                                    height, unknown_hash, round_number)
                self.assertTrue(manager.on_vote(vote))
        self.assertLessEqual(len(manager._prevote_first), 4)
        self.assertLessEqual(len(manager._prevote_objs), 4)
        self.assertLessEqual(len(manager._prevotes), 4)


class TestSlashReporterFix(TestCase):
    def setUp(self):
        self.key = slhdsa.KeyPair.generate('ml_dsa_44')

    def _v2_slash(self, reporter: bytes):
        tx = SlashTransaction()
        tx._data.version = TX_VERSION_KECCAK512
        slash = tx._data.slash
        slash.public_key = self.key.pk
        tx._data.public_key = self.key.pk
        slash.algorithm = 'ml_dsa_44'
        slash.height = 11000
        slash.hash_a = b'\x11' * 64
        slash.hash_b = b'\x22' * 64
        slash.signature_a = b'\xaa' * 10
        slash.signature_b = b'\xbb' * 10
        tx._data.signature = slash.signature_a
        slash.staked_amount = 1000
        slash.unbonding_amount = 0
        slash.reporter = bytes(reporter)
        tx._data.fee = 0
        tx._data.transaction_hash = tx.generate_txhash()
        return tx

    def test_reporter_validation_gated_at_11500(self):
        addr_32 = b'\x03' * 32
        addr_64 = b'\x04' * 64
        addr_ms = _make_multisig_address(b'\x05' * 32)
        bad_ms = addr_ms[:-1] + bytes([addr_ms[-1] ^ 0xFF])
        before = pos.SLASH_REPORTER_FIX_ACTIVATION_HEIGHT - 1
        at = pos.SLASH_REPORTER_FIX_ACTIVATION_HEIGHT

        # Before activation: historical 32-byte rule.
        self.assertTrue(self._v2_slash(addr_32).validate_or_raise(False, height=before))
        with self.assertRaises(ValueError):
            self._v2_slash(addr_64).validate_or_raise(False, height=before)

        # At/after activation: spendable 64-byte or valid 39-byte multisig only.
        self.assertTrue(self._v2_slash(addr_64).validate_or_raise(False, height=at))
        self.assertTrue(self._v2_slash(addr_ms).validate_or_raise(False, height=at))
        with self.assertRaises(ValueError):
            self._v2_slash(addr_32).validate_or_raise(False, height=at)
        with self.assertRaises(ValueError):
            self._v2_slash(bad_ms).validate_or_raise(False, height=at)

        # Unknown height (off-chain create()): accepts either 32-byte or well-formed.
        self.assertTrue(self._v2_slash(addr_32).validate_or_raise(False, height=None))
        self.assertTrue(self._v2_slash(addr_64).validate_or_raise(False, height=None))
        with self.assertRaises(ValueError):
            self._v2_slash(b'\x09' * 16).validate_or_raise(False, height=None)


class TestWalletAndAESHelperFixes(TestCase):
    def test_get_key_by_index_is_not_lru_cached(self):
        for cls in (Wallet, DaemonWallet):
            self.assertFalse(hasattr(cls.get_key_by_index, 'cache_info'))
            self.assertFalse(hasattr(cls.get_key_by_index, 'cache_clear'))
            instance = cls.__new__(cls)
            instance._clear_key_cache()

    def test_encrypted_key_access_does_not_mutate_or_reencrypt_item(self):
        for cls in (Wallet, DaemonWallet):
            with tempfile.TemporaryDirectory() as tmp:
                wallet = cls(os.path.join(tmp, 'wallet.json'))
                wallet.add_new_address(0, 'ml_dsa_44')
                wallet.encrypt('passphrase')
                before = wallet.address_items[0]
                self.assertTrue(before.encrypted)
                ciphertext_before = (before.hexseed, before.mnemonic)
                with patch.object(wallet, 'decrypt_item',
                                  side_effect=AssertionError('decrypt_item called')), \
                        patch.object(wallet, 'encrypt_item',
                                     side_effect=AssertionError('encrypt_item called')), \
                        patch.object(AESHelper, 'encrypt',
                                     side_effect=AssertionError('re-encrypted')):
                    key = wallet.get_key_by_index(0, 'passphrase')
                self.assertIsNotNone(key)
                after = wallet.address_items[0]
                self.assertTrue(after.encrypted)
                self.assertEqual(ciphertext_before,
                                 (after.hexseed, after.mnemonic))

    def test_is_slhdsa_item_matches_integer_signature_type(self):
        for checker in (wallet_is_slhdsa_item, daemon_is_slhdsa_item):
            for sig_type in (2, 3, 4, 5):
                item = SimpleNamespace(signatureType=sig_type, hashFunction='')
                self.assertTrue(checker(item))
            bad = SimpleNamespace(signatureType=99, hashFunction='')
            self.assertFalse(checker(bad))

    def test_aeshelper_qscw4_scrypt_and_legacy_readers(self):
        password = 'correct horse battery staple'
        plaintext = b'top-secret wallet payload'
        helper = AESHelper(password)
        qscw4 = helper.encrypt(plaintext)
        self.assertTrue(base64.standard_b64decode(qscw4).startswith(MAGIC))
        self.assertEqual(b'QSCW4', MAGIC)
        self.assertEqual(plaintext, helper.decrypt(qscw4))
        self.assertTrue(AESHelper.is_encrypted_payload(qscw4))

        # QSCW3 (iterative Keccak-512) remains readable.
        salt = b'\x11' * SALT_SIZE
        nonce = b'\x22' * NONCE_SIZE
        digest = keccak512(password.encode() + salt)
        for _ in range(1, KDF_ITERATIONS):
            digest = keccak512(digest + password.encode() + salt)
        ct3 = AESGCM(digest[:32]).encrypt(nonce, plaintext, MAGIC_V3)
        qscw3 = base64.standard_b64encode(MAGIC_V3 + salt + nonce + ct3).decode()
        self.assertEqual(plaintext, helper.decrypt(qscw3))
        self.assertTrue(AESHelper.is_encrypted_payload(qscw3))

        # QSCW2 (PBKDF2-HMAC-SHA256) remains readable.
        key2 = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                          iterations=KDF_ITERATIONS,
                          backend=default_backend()).derive(password.encode())
        ct2 = AESGCM(key2).encrypt(nonce, plaintext, MAGIC_V2)
        qscw2 = base64.standard_b64encode(MAGIC_V2 + salt + nonce + ct2).decode()
        self.assertEqual(plaintext, helper.decrypt(qscw2))
        self.assertTrue(AESHelper.is_encrypted_payload(qscw2))

        # Legacy AES-CTR obeys allow_legacy_ctr flag.
        iv = b'\x33' * 16
        cipher = Cipher(AES(sha256(password.encode())), modes.CTR(iv),
                        default_backend())
        enc = cipher.encryptor()
        legacy = base64.standard_b64encode(iv + enc.update(plaintext) + enc.finalize()).decode()
        self.assertEqual(plaintext, helper.decrypt(legacy))
        with self.assertRaises(ValueError):
            helper.decrypt(legacy, allow_legacy_ctr=False)


class TestSnapshotAndStateTreeBounds(TestCase):
    def test_decode_snapshot_bounds_zstd_output(self):
        payload = {'hello': 'x' * 4096}
        encoded = state_snapshot.encode_snapshot(payload, compress=True)
        self.assertEqual(payload, state_snapshot.decode_snapshot(encoded))

        # Frame without embedded content size must still decode when under the cap.
        cctx = zstd.ZstdCompressor()
        io_buf = io.BytesIO()
        streamed = cctx.stream_writer(io_buf, closefd=False)
        streamed.write(b'{"a":1}')
        streamed.close()
        self.assertEqual({'a': 1}, state_snapshot.decode_snapshot(io_buf.getvalue()))

        with patch.object(state_snapshot, 'MAX_SNAPSHOT_DECOMPRESSED_BYTES', 1024):
            with self.assertRaises(ValueError):
                state_snapshot.decode_snapshot(encoded)

    def test_persistent_state_tree_trims_outside_journal_only(self):
        class _FakeDB:
            def __init__(self):
                self.data = {}

            def get_optional(self, key):
                return self.data.get(key)

            def put_raw(self, key, value, batch=None):
                self.data[key] = bytes(value)

            def delete(self, key, batch=None):
                self.data.pop(key, None)

        tree = PersistentStateTree(_FakeDB(), keccak=False)
        tree.CACHE_LIMIT = 4
        for i in range(10):
            tree._nodes[(1, i)] = b'\x01' * 32
            tree._values[b'%02d' % i] = b'v'
        tree.begin()
        tree._nodes[(1, 100)] = b'\x02' * 32
        tree._trim_cache()
        self.assertGreater(len(tree._nodes), tree.CACHE_LIMIT)
        tree.commit()
        self.assertLessEqual(len(tree._nodes), tree.CACHE_LIMIT)
        self.assertLessEqual(len(tree._values), tree.CACHE_LIMIT)


class TestForkRecoveryAndTransactionPool(TestCase):
    def test_fork_recovery_deletes_stale_fork_state_on_same_branch_failure(self):
        manager = ChainManager.__new__(ChainManager)
        manager._invalidate_shadow_tree = Mock()
        manager._last_block = SimpleNamespace(headerhash=b'old_tip')
        manager._state = Mock()
        manager._rollback = Mock(return_value=([b'old_tip'], False))
        manager.add_chain = Mock(return_value=False)
        fork_state = qscstateinfo_pb2.ForkState(
            fork_point_headerhash=b'fp',
            new_mainchain_hash_path=[b'new1'],
            old_mainchain_hash_path=[b'old_tip'],
        )
        with patch('qsc.core.ChainManager.Block.get_block', return_value=None):
            self.assertFalse(manager._fork_recovery(Mock(), fork_state))
        manager._state.delete_fork_state.assert_called_once_with()

    def test_fork_recovery_keeps_fork_state_when_interrupted_mid_rollback(self):
        manager = ChainManager.__new__(ChainManager)
        manager._invalidate_shadow_tree = Mock()
        manager._last_block = SimpleNamespace(headerhash=b'fp')
        manager._state = Mock()
        manager._rollback = Mock(return_value=([b'old_tip'], False))
        manager.add_chain = Mock(return_value=False)
        fork_state = qscstateinfo_pb2.ForkState(
            fork_point_headerhash=b'fp',
            new_mainchain_hash_path=[b'new1'],
            old_mainchain_hash_path=[b'old_tip'],
        )
        with patch('qsc.core.ChainManager.Block.get_block', return_value=None):
            self.assertFalse(manager._fork_recovery(Mock(), fork_state))
        manager._state.delete_fork_state.assert_not_called()

    def test_add_tx_from_block_continues_after_rejected_tx(self):
        pool = TransactionPool(None)
        tx1 = _make_tx(txhash=b'tx1', fee=10, size=100)
        tx2 = _make_tx(txhash=b'tx2', fee=20, size=100)
        block = SimpleNamespace(
            block_number=5,
            headerhash=b'\xaa' * 32,
            transactions=[b'coinbase', tx1, tx2],
        )
        with patch('qsc.core.TransactionPool.Transaction.from_pbdata',
                   side_effect=lambda x: x):
            pool.add_tx_to_pool = Mock(side_effect=[False, True])
            pool.add_tx_from_block_to_pool(block, 5)
        self.assertEqual(2, pool.add_tx_to_pool.call_count)

    def test_pending_pool_orders_by_fee_rate(self):
        pool = TransactionPool(None)
        big_low_rate = _make_tx(txhash=b'big', fee=150, size=100)   # 1.5/B
        small_high_rate = _make_tx(txhash=b'small', fee=100, size=10)  # 10/B
        with patch.object(config.user, 'transaction_minimum_fee', 0):
            self.assertTrue(pool.update_pending_tx_pool(big_low_rate, '1.1.1.1'))
            self.assertTrue(pool.update_pending_tx_pool(small_high_rate, '1.1.1.2'))
        first_tx, _, _ = pool.get_pending_transaction()
        self.assertEqual(b'small', first_tx.txhash)

    def test_conflicting_tx_ignores_slash_but_not_penalize_liveness(self):
        pool = TransactionPool(None)
        slash_a = SlashTransaction()
        slash_a._data.fee = 0
        slash_a._data.transaction_hash = b'sa'
        slash_b = SlashTransaction()
        slash_b._data.fee = 0
        slash_b._data.transaction_hash = b'sb'
        pen_a = PenalizeLivenessTransaction()
        pen_a._data.fee = 0
        pen_a._data.transaction_hash = b'pa'
        pen_a._data.master_addr = b'\x01' * 64
        pen_a._data.nonce = 3
        pen_b = PenalizeLivenessTransaction()
        pen_b._data.fee = 0
        pen_b._data.transaction_hash = b'pb'
        pen_b._data.master_addr = b'\x01' * 64
        pen_b._data.nonce = 3
        with patch.object(config.user, 'transaction_minimum_fee', 0):
            self.assertTrue(pool.add_tx_to_pool(slash_a, 1, 1))
            self.assertTrue(pool.add_tx_to_pool(slash_b, 1, 1))
            self.assertTrue(pool.add_tx_to_pool(pen_a, 1, 1))
            self.assertFalse(pool.add_tx_to_pool(pen_b, 1, 1))
            normal = _make_tx(txhash=b'normal', fee=10,
                              addr_from=b'\x01' * 64, nonce=3)
            self.assertTrue(pool.add_tx_to_pool(normal, 1, 1))
        self.assertEqual(3, len(pool.transactions))
        hashes = [item[1].transaction.txhash for item in pool.transactions]
        self.assertIn(b'normal', hashes)
        self.assertNotIn(b'pa', hashes)


class TestP2PSecurityAndAPIFixes(TestCase):
    def test_misbehavior_score_persists_across_reconnect_from_same_ip(self):
        manager = P2PPeerManager.__new__(P2PPeerManager)
        manager._banned_peer_ips = set()
        manager._misbehavior_by_ip = OrderedDict()
        manager.ban_channel = Mock()
        ch1 = SimpleNamespace(peer=SimpleNamespace(ip='9.9.9.9'),
                              misbehavior_score=0, last_misbehavior_time=0)
        ch2 = SimpleNamespace(peer=SimpleNamespace(ip='9.9.9.9'),
                              misbehavior_score=0, last_misbehavior_time=0)
        with patch('qsc.core.p2p.p2pPeerManager.ntp.getTime', return_value=1000), \
                patch.object(config.user, 'peer_misbehavior_limit', 100):
            manager.record_misbehavior(ch1, 60, 'first')
            manager.ban_channel.assert_not_called()
            manager.record_misbehavior(ch2, 50, 'reconnect')
        manager.ban_channel.assert_called_once_with(ch2)

    def test_same_height_fetch_is_rate_limited_per_ip(self):
        manager = P2PPeerManager.__new__(P2PPeerManager)
        manager._peer_node_status = {}
        manager._same_height_fetches = OrderedDict()
        factory = Mock()
        factory.get_last_block.return_value = SimpleNamespace(
            block_number=10, headerhash=b'\x01' * 32)
        factory._chain_manager.finalized_height.return_value = 9
        factory.is_block_present.return_value = False
        factory.fetch_single_block.return_value = True
        source = Mock(peer=SimpleNamespace(ip='2.2.2.2'), factory=factory)

        def msg(tip_byte):
            return qsclegacy_pb2.LegacyMessage(
                func_name=qsclegacy_pb2.LegacyMessage.CHAINSTATE,
                chainStateData=qsc_pb2.NodeChainState(
                    block_number=10,
                    finalized_height=10,
                    header_hash=bytes([tip_byte]) * 32,
                    cumulative_difficulty=b'\x00' * 31 + b'\x01',
                    version=config.dev.version,
                ))

        with patch('qsc.core.p2p.p2pPeerManager.ntp.getTime', return_value=1000):
            for idx in range(2, 7):
                manager.handle_chain_state(source, msg(idx))
        self.assertEqual(3, factory.fetch_single_block.call_count)

    def test_sfm_requests_are_rate_limited_per_ip(self):
        factory = Mock()
        factory._sfm_rate_windows = OrderedDict()
        factory.master_mr.get.return_value = b'payload'
        ch_a = Mock(peer=SimpleNamespace(ip='3.3.3.3'), factory=factory)
        ch_b = Mock(peer=SimpleNamespace(ip='4.4.4.4'), factory=factory)
        msg = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.SFM,
            mrData=qsclegacy_pb2.MRData(type=qsclegacy_pb2.LegacyMessage.TX,
                                        hash=b'\xaa' * 32))
        for _ in range(SFM_RATE_LIMIT_MAX_REQUESTS + 10):
            P2PTxManagement.handle_full_message_request(ch_a, msg)
        self.assertEqual(SFM_RATE_LIMIT_MAX_REQUESTS, ch_a.send.call_count)
        P2PTxManagement.handle_full_message_request(ch_b, msg)
        self.assertEqual(1, ch_b.send.call_count)

    def test_download_header_mismatches_is_bounded_and_resets_on_match(self):
        factory = P2PFactory.__new__(P2PFactory)
        factory._download_header_mismatches = OrderedDict(
            [('10.0.%d.%d' % (i // 256, i % 256), 1) for i in range(1024)])
        factory._block_download = SimpleNamespace(
            next_apply=1, end_block=2,
            receive=Mock(return_value=True),
            ready=Mock(return_value=[]),
            finished=True,
        )
        factory._target_node_header_hash = qsc_pb2.NodeHeaderHash(
            block_number=1, headerhashes=[b'\x11' * 32])
        source = Mock(peer=SimpleNamespace(ip='8.8.8.8'))
        factory._target_channel = source
        factory._qsc_node = Mock()
        factory._chain_manager = Mock(height=1)
        factory.is_syncing_finished = Mock(return_value=True)
        factory.block_processor = SimpleNamespace(last_pb_time=0)
        factory._apply_ready_blocks = Mock(return_value=True)
        factory._peer_height = Mock(return_value=1)

        bad_block = Mock(block_number=1, headerhash=b'\x22' * 32)
        good_block = Mock(block_number=1, headerhash=b'\x11' * 32)
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=1):
            factory.block_received(source, bad_block)
            self.assertLessEqual(len(factory._download_header_mismatches), 1024)
            self.assertEqual((1, 1), factory._download_header_mismatches['8.8.8.8'])
            factory.block_received(source, good_block)
        self.assertNotIn('8.8.8.8', factory._download_header_mismatches)

    def test_download_header_mismatches_expire_after_window(self):
        factory = P2PFactory.__new__(P2PFactory)
        factory._download_header_mismatches = OrderedDict()
        factory._block_download = SimpleNamespace(
            next_apply=1, end_block=2,
            receive=Mock(return_value=True),
            ready=Mock(return_value=[]),
            finished=True,
        )
        factory._target_node_header_hash = qsc_pb2.NodeHeaderHash(
            block_number=1, headerhashes=[b'\x11' * 32])
        source = Mock(peer=SimpleNamespace(ip='8.8.4.4'))
        factory._target_channel = source
        factory._qsc_node = Mock()
        factory._chain_manager = Mock(height=1)
        factory.is_syncing_finished = Mock(return_value=True)
        factory.block_processor = SimpleNamespace(last_pb_time=0)
        factory._apply_ready_blocks = Mock(return_value=True)
        factory._peer_height = Mock(return_value=1)
        bad_block = Mock(block_number=1, headerhash=b'\x22' * 32)
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=1000):
            factory.block_received(source, bad_block)
            factory.block_received(source, bad_block)
        factory._qsc_node.peer_manager.ban_channel.assert_not_called()
        later = 1000 + 601
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=later):
            factory.block_received(source, bad_block)
        factory._qsc_node.peer_manager.ban_channel.assert_not_called()
        self.assertEqual(1, factory._download_header_mismatches['8.8.4.4'][0])
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=later + 1):
            factory.block_received(source, bad_block)
            factory.block_received(source, bad_block)
        factory._qsc_node.peer_manager.ban_channel.assert_called_once_with(source)

    def test_load_or_create_identity_uses_0600_mode_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'p2p_identity.json')
            load_or_create_identity(path)
            self.assertTrue(os.path.exists(path))
            self.assertFalse(os.path.exists(path + '.tmp'))
            if os.name == 'posix':
                mode = stat.S_IMODE(os.stat(path).st_mode)
                self.assertEqual(0o600, mode)

    def test_bearer_auth_interceptor_constant_time_check(self):
        interceptor = BearerAuthInterceptor('secret-token')
        sentinel = object()
        continuation = Mock(return_value=sentinel)

        ok_details = SimpleNamespace(
            method='/qsc.AdminAPI/Foo',
            invocation_metadata=(('authorization', 'Bearer secret-token'),))
        self.assertIs(sentinel, interceptor.intercept_service(continuation, ok_details))

        health_details = SimpleNamespace(
            method='/grpc.health.v1.Health/Check',
            invocation_metadata=())
        self.assertIs(sentinel, interceptor.intercept_service(continuation, health_details))

        bad_details = SimpleNamespace(
            method='/qsc.AdminAPI/Foo',
            invocation_metadata=(('authorization', 'Bearer wrong-token'),))
        handler = interceptor.intercept_service(continuation, bad_details)
        self.assertIsNot(sentinel, handler)

    def test_base_service_sets_string_error_details(self):
        service = BaseService(SimpleNamespace(version='0.1.0'))
        context = Mock()
        with patch('builtins.open', side_effect=OSError('missing proto')):
            service.GetNodeInfo(SimpleNamespace(), context)
        context.set_details.assert_called_once()
        detail = context.set_details.call_args[0][0]
        self.assertIsInstance(detail, str)
        self.assertIn('missing proto', detail)
