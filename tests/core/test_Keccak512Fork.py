# coding=utf-8
from unittest import TestCase

import base64
import hashlib
import tempfile
import os

from qsc.crypto.AESHelper import AESHelper, MAGIC, MAGIC_V2
from qsc.crypto import misc as crypto_misc
from qsc.crypto.misc import (certificate_digest, hash_for_height, keccak512,
                             merkle_tx_hash, sha256)
from qsc.core.state_tree import address_key
from qsc.crypto.address import keccak_512
from qsc.core import config, finality, pos, timelock
from qsc.core.BlockHeader import BlockHeader
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_alice_key, get_bob_key


class _Signer(object):
    scheme = 'ml_dsa_44'

    def __init__(self):
        self.message = None

    def sign(self, message):
        self.message = bytes(message)
        return b'\x01' * 16


class TestHashHelpers(TestCase):
    def test_height_selects_the_hash(self):
        self.assertEqual(sha256(b'data'), hash_for_height(b'data', 3099))
        self.assertEqual(keccak512(b'data'), hash_for_height(b'data', 3200))
        self.assertEqual(64, len(keccak512(b'data')))
        self.assertEqual(32, len(address_key(b'addr', height=3099)))
        self.assertEqual(64, len(address_key(b'addr', height=3200)))

    def test_merkle_root_switches_at_the_fork(self):
        ids = [b'\x01' * 32, b'\x02' * 32]
        self.assertEqual(32, len(merkle_tx_hash(ids, height=3099)))
        self.assertEqual(64, len(merkle_tx_hash(ids, height=3200)))
        self.assertEqual(32, len(certificate_digest(b'cert', height=3099)))
        self.assertEqual(64, len(certificate_digest(b'cert', height=3200)))


class TestHeaderAtFork(TestCase):
    def test_versions_digests_and_parent_link(self):
        old = BlockHeader.create(config.dev, 3099, bytes(32), 1_700_000_000,
                                 bytes(32), 0, None, None)
        self.assertEqual(BlockHeader.HEADER_VERSION, old.version)
        self.assertEqual(32, len(old.headerhash))
        new = BlockHeader.create(config.dev, 3200, old.headerhash, old.timestamp,
                                 bytes(64), 0, None, None)
        self.assertEqual(BlockHeader.HEADER_VERSION_KECCAK512, new.version)
        self.assertEqual(64, len(new.headerhash))
        self.assertEqual(64, len(new.state_root))
        self.assertEqual(64, len(new.tx_merkle_root))


class TestTransactionAtFork(TestCase):
    def _tx(self):
        alice = get_alice_key(4)
        bob = get_bob_key(4)
        return TransferTransaction.create([bob.address], [1], None, 1, alice.pk)

    def test_signing_height_sets_version_and_hash_length(self):
        old_tx = self._tx()
        old_tx.sign(_Signer(), height=3099)
        self.assertEqual(1, old_tx.version)
        self.assertEqual(32, len(old_tx.txhash))
        new_tx = self._tx()
        signer = _Signer()
        new_tx.sign(signer, height=3200)
        self.assertEqual(2, new_tx.version)
        self.assertEqual(64, len(new_tx.txhash))
        self.assertEqual(64, len(signer.message))
        self.assertFalse(new_tx.validate(False, height=3099))
        self.assertTrue(new_tx.validate(False, height=3200))


class TestStateTreeAtFork(TestCase):
    def test_sparse_and_content_addressed_trees_use_64_bytes(self):
        from qsc.core.State import State
        from qsc.core.state_tree import ContentAddressedStateTree, SparseMerkleTree
        from tests.misc.helper import set_qrl_dir

        tree = SparseMerkleTree(height=3200)
        key = address_key(b'account', height=3200)
        tree.update(key, b'value')
        self.assertEqual(64, len(tree.root))
        proof = tree.prove(key)
        self.assertTrue(SparseMerkleTree.verify_proof(proof['key'], proof['value'],
                                                      proof['siblings'], tree.root))
        with set_qrl_dir('no_data'):
            state = State()
            cat = ContentAddressedStateTree(state._db, height=3200)
            cat.update(key, b'value')
            root = cat.root
            self.assertEqual(64, len(root))
            p = cat.prove(key)
            self.assertEqual(b'value', p['value'])
            self.assertTrue(SparseMerkleTree.verify_proof(key, b'value', p['siblings'], root))

    def test_state_root_rebuilds_with_new_scheme(self):
        from qsc.core import state_commitment as sc
        from qsc.core.OptimizedAddressState import OptimizedAddressState
        address = b'\x22' * 64
        state = OptimizedAddressState.get_default(address)
        address2 = b'\x33' * 64
        state2 = OptimizedAddressState.get_default(address2)
        old_root = sc.state_root({address: state, address2: state2}, height=3099)
        new_root = sc.state_root({address: state, address2: state2}, height=3200)
        self.assertEqual(32, len(old_root))
        self.assertEqual(64, len(new_root))
        self.assertNotEqual(old_root, new_root)

    def test_reserved_addresses_are_64_bytes_at_fork(self):
        from qsc.core import delegation, policy, validator_registry
        self.assertEqual(32, len(validator_registry.registry_address_at(3099)))
        self.assertEqual(64, len(validator_registry.registry_address_at(3200)))
        self.assertEqual(64, len(policy.policy_address_at(3200)))
        self.assertEqual(64, len(delegation.delegation_book_address_at(3200)))


class TestFinalityAtFork(TestCase):
    def test_committee_draw_uses_64_byte_seed(self):
        keyring = {'v%d' % i: {} for i in range(101)}
        weights = {'v%d' % i: 1000 for i in range(101)}
        draws = finality.committee_draws(keyring, weights, 3200, b'\x01' * 64)
        self.assertEqual(100, sum(draws.values()))
        with self.assertRaises(finality.FinalityError):
            finality.committee_draws(keyring, weights, 3200, b'\x01' * 32)
        self.assertIsNotNone(finality.committee_draws(
            keyring, weights, 3099, b'\x01' * 32))

    def test_certificate_id_is_keccak_at_fork(self):
        cert = {'height': 3200, 'headerhash': b'\x05' * 64,
                'signers': [{'key_id': 'v1', 'signature': b'\x08' * 8}]}
        self.assertEqual(128, len(finality.certificate_id(cert)))
        old = {'height': 3099, 'headerhash': b'\x05' * 32,
               'signers': [{'key_id': 'v1', 'signature': b'\x08' * 8}]}
        self.assertEqual(64, len(finality.certificate_id(old)))


class TestWalletEncryptionAtFork(TestCase):
    def test_new_payload_is_v3_and_old_v2_still_decrypts(self):
        helper = AESHelper('passphrase')
        payload = helper.encrypt(b'secret')
        raw = base64.standard_b64decode(payload.encode())
        self.assertTrue(raw.startswith(MAGIC))
        self.assertEqual(b'secret', helper.decrypt(payload))

        salt = b'\x02' * 16
        nonce = b'\x03' * 12
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = helper._derive(salt)
        old_raw = MAGIC_V2 + salt + nonce + AESGCM(key).encrypt(nonce, b'old v2', MAGIC_V2)
        old_payload = base64.standard_b64encode(old_raw).decode()
        self.assertEqual(b'old v2', helper.decrypt(old_payload))


class TestManifestAndReleaseAtFork(TestCase):
    def test_manifest_payload_hash_is_64_and_legacy_hash_still_verifies(self):
        from datetime import datetime, timezone
        from qsc import network_manifest as nm
        payload = {nm.OPERATIONAL: {'update_channel': 'https://example.test/updates'}}
        envelope = nm.make_envelope(payload, 'qsc-test', 1, '2026-01-01T00:00:00Z',
                                    '2027-01-01T00:00:00Z', '0.1.0')
        self.assertEqual(64, len(nm.payload_hash(payload)))
        self.assertEqual(64, len(bytes.fromhex(envelope['payload_hash'])))
        public_key, secret_key = nm.generate_signing_key('ed25519')
        keyring = {'k1': {'algorithm': 'ed25519', 'public_key': public_key.hex()}}
        envelope['signatures'] = [{'key_id': 'k1', 'algorithm': 'ed25519',
                                   'signature': nm.sign_envelope(envelope, 'ed25519', secret_key).hex()}]
        self.assertIn('operational', nm.verify_manifest(
            envelope, keyring, 1, now=datetime(2026, 6, 1, tzinfo=timezone.utc)))

        legacy = dict(envelope)
        legacy['payload_hash'] = nm.legacy_payload_hash(payload).hex()
        legacy['signatures'] = [{'key_id': 'k1', 'algorithm': 'ed25519',
                                 'signature': nm.sign_envelope(legacy, 'ed25519', secret_key).hex()}]
        self.assertIn('operational', nm.verify_manifest(
            legacy, keyring, 1, now=datetime(2026, 6, 1, tzinfo=timezone.utc)))

    def test_release_artifact_uses_keccak_and_accepts_legacy_sha256(self):
        from qsc.core import release_verifier as rv
        handle, path = tempfile.mkstemp(prefix='qsc-k-release-')
        os.close(handle)
        try:
            data = b'release bytes'
            with open(path, 'wb') as f:
                f.write(data)
            new_artifact = rv.artifact_entry(path, 'new.bin')
            self.assertEqual(128, len(new_artifact['keccak512']))
            self.assertEqual(new_artifact['keccak512'], rv.verify_artifact(path, new_artifact))
            old_artifact = {'name': 'old.bin', 'size': len(data),
                            'sha256': hashlib.sha256(data).hexdigest()}
            rv._validate_artifacts([old_artifact])
            self.assertEqual(old_artifact['sha256'], rv.verify_artifact(path, old_artifact))
        finally:
            os.unlink(path)


class TestChainManagerForkBoundary(TestCase):
    def test_block_before_and_at_fork(self):
        from qsc.core.Block import Block
        from qsc.core.ChainManager import ChainManager
        from qsc.core.GenesisBlock import GenesisBlock
        from qsc.core.State import State
        from tests.misc.helper import set_qrl_dir

        old_height = pos.KECCAK512_ACTIVATION_HEIGHT
        old_crypto_height = crypto_misc.KECCAK512_ACTIVATION_HEIGHT
        pos.KECCAK512_ACTIVATION_HEIGHT = 2
        crypto_misc.KECCAK512_ACTIVATION_HEIGHT = 2
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(manager.load(genesis))
                alice = get_alice_key(4)
                block_one = Block.create(config.dev, 1, genesis.headerhash,
                                         genesis.timestamp, [], alice.address, None, None)
                root_one = manager.compute_block_state_root(block_one)
                self.assertEqual(32, len(root_one))
                block_one.set_state_root(config.dev, root_one)
                self.assertTrue(manager.add_block(block_one, check_admission=False))

                block_two = Block.create(config.dev, 2, block_one.headerhash,
                                         block_one.timestamp, [], alice.address, None, None)
                self.assertEqual(BlockHeader.HEADER_VERSION_KECCAK512,
                                 block_two.blockheader.version)
                self.assertEqual(64, len(block_two.blockheader.tx_merkle_root))
                root_two = manager.compute_block_state_root(block_two)
                self.assertEqual(64, len(root_two))
                block_two.set_state_root(config.dev, root_two)
                self.assertEqual(64, len(block_two.headerhash))
                self.assertTrue(manager.add_block(block_two, check_admission=False))
                self.assertEqual(2, manager.height)
                self.assertTrue(manager._state_tree.keccak)
                self.assertEqual(root_two, manager._state_tree.root)

                old_proof = manager._state_tree.prove_at(
                    root_one, address_key(alice.address, height=1))
                self.assertIsNotNone(old_proof['value'])
                new_proof = manager._state_tree.prove_at(
                    root_two, address_key(alice.address, height=2))
                self.assertIsNotNone(new_proof['value'])
                self.assertEqual(64, len(new_proof['siblings'][0]))

                block_three = Block.create(config.dev, 3, block_two.headerhash,
                                           block_two.timestamp, [], alice.address, None, None)
                root_three = manager.compute_block_state_root(block_three)
                self.assertEqual(64, len(root_three))
                block_three.set_state_root(config.dev, root_three)
                self.assertTrue(manager.add_block(block_three, check_admission=False))
                self.assertEqual(3, manager.height)
        finally:
            pos.KECCAK512_ACTIVATION_HEIGHT = old_height
            crypto_misc.KECCAK512_ACTIVATION_HEIGHT = old_crypto_height
            GenesisBlock.instance = None
