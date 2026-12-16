# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import copy
import os
import tempfile
from datetime import datetime, timezone
from unittest import TestCase

from qsc import network_manifest as nm
from qsc.core import release_verifier as rv

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
PUBLISHED = '2026-01-01T00:00:00Z'
EXPIRES = '2027-01-01T00:00:00Z'


class TestReleaseVerifier(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='qsc-release-test-')
        self.artifact_path = os.path.join(self.tmp, 'qsc-node.tar.gz')
        with open(self.artifact_path, 'wb') as f:
            f.write(b'verified release payload')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _signed(self, sequence=1, algorithms=('ed25519', 'ml_dsa_44')):
        artifact = rv.artifact_entry(self.artifact_path, 'qsc-node.tar.gz')
        metadata = rv.make_release(sequence, PUBLISHED, EXPIRES, [artifact])
        keys = []
        keyring = {}
        for index, algorithm in enumerate(algorithms):
            public_key, secret_key = nm.generate_signing_key(algorithm)
            key_id = 'key-%d' % index
            keys.append(secret_key)
            keyring[key_id] = {'algorithm': algorithm, 'public_key': public_key.hex()}
            rv.add_signature(metadata, key_id, algorithm, secret_key)
        return metadata, keyring

    def test_verify_threshold_and_artifact(self):
        metadata, keyring = self._signed()
        result = rv.verify_release(metadata, keyring, 2, now=NOW)
        self.assertEqual({'key-0', 'key-1'}, result['signers'])
        self.assertIn('qsc-node.tar.gz', result['artifacts'])
        self.assertEqual(len(result['release_hash']), 128)
        self.assertEqual(rv.verify_artifact(self.artifact_path, result['artifacts']['qsc-node.tar.gz']),
                         result['artifacts']['qsc-node.tar.gz']['keccak512'])

    def test_insufficient_signatures(self):
        metadata, keyring = self._signed(algorithms=('ed25519',))
        with self.assertRaises(rv.ReleaseError):
            rv.verify_release(metadata, keyring, 2, now=NOW)

    def test_expired(self):
        metadata, keyring = self._signed()
        with self.assertRaises(rv.ReleaseError):
            rv.verify_release(metadata, keyring, 2,
                              now=datetime(2028, 1, 1, tzinfo=timezone.utc))

    def test_stale_sequence(self):
        metadata, keyring = self._signed(sequence=5)
        with self.assertRaises(rv.ReleaseError):
            rv.verify_release(metadata, keyring, 2, min_sequence=5, now=NOW)

    def test_tampered_artifacts_rejected(self):
        metadata, keyring = self._signed()
        tampered = copy.deepcopy(metadata)
        tampered['artifacts'][0]['keccak512'] = '00' * 64
        with self.assertRaises(rv.ReleaseError):
            rv.verify_release(tampered, keyring, 2, now=NOW)

    def test_artifact_mismatch(self):
        metadata, keyring = self._signed()
        result = rv.verify_release(metadata, keyring, 2, now=NOW)
        artifact = result['artifacts']['qsc-node.tar.gz']
        with open(self.artifact_path, 'wb') as f:
            f.write(b'tampered payload')
        if os.path.getsize(self.artifact_path) == artifact['size']:
            with self.assertRaises(rv.ReleaseError):
                rv.verify_artifact(self.artifact_path, artifact)
        with self.assertRaises(rv.ReleaseError):
            rv.verify_artifact(self.artifact_path, artifact)

    def test_duplicate_artifact_names_rejected(self):
        artifact = rv.artifact_entry(self.artifact_path, 'same')
        with self.assertRaises(rv.ReleaseError):
            rv.make_release(1, PUBLISHED, EXPIRES, [artifact, dict(artifact)])

    def test_unsafe_artifact_names_rejected(self):
        for name in ('../evil', 'a/b', 'a\\b', '.', '..', 'x' * 256):
            artifact = rv.artifact_entry(self.artifact_path, name)
            with self.assertRaises(rv.ReleaseError):
                rv.make_release(1, PUBLISHED, EXPIRES, [artifact])
