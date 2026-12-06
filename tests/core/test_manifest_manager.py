# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import copy
import json
import os
import shutil
import tempfile
from unittest import TestCase
from unittest.mock import patch

from qsc import network_manifest as nm
from qsc.core import config
from qsc.core.manifest_manager import CACHE_FILENAME, ManifestManager, format_report

GENESIS = 'ab' * 32
PAYLOAD = {
    nm.IMMUTABLE: {'genesis_header_hash': GENESIS, 'address_format': 'qrl2-64'},
    nm.CONSENSUS: {'activation_height': 1000},
    nm.OPERATIONAL: {'seeds': ['1.2.3.4']},
}
EXPECTED_IMMUTABLE = {'genesis_header_hash': GENESIS, 'address_format': 'qrl2-64'}


def make_signed(payload, sequence=1, valid_from='2026-01-01T00:00:00Z',
                valid_until='2030-01-01T00:00:00Z', network='qsc-mainnet'):
    public_key, secret_key = nm.generate_signing_key('ed25519')
    return sign_with(payload, public_key, secret_key, sequence, valid_from, valid_until, network)


def sign_with(payload, public_key, secret_key, sequence=1, valid_from='2026-01-01T00:00:00Z',
              valid_until='2030-01-01T00:00:00Z', network='qsc-mainnet'):
    envelope = nm.make_envelope(copy.deepcopy(payload), network, sequence, valid_from, valid_until, '1.2.0')
    envelope['signatures'] = [{
        'key_id': 'test',
        'algorithm': 'ed25519',
        'signature': nm.sign_envelope(envelope, 'ed25519', secret_key).hex(),
    }]
    keyring = {'test': {'algorithm': 'ed25519', 'public_key': public_key.hex()}}
    return envelope, keyring


class TestManifestManager(TestCase):
    def setUp(self):
        self.qsc_dir = tempfile.mkdtemp(prefix='qsc-manifest-test-')
        self.source = os.path.join(self.qsc_dir, 'manifest.json')
        self._peer_list = list(config.user.peer_list)
        config.user.peer_list = []

    def tearDown(self):
        shutil.rmtree(self.qsc_dir, ignore_errors=True)
        config.user.peer_list = self._peer_list
        for name in ('manifest_sequence', 'manifest_hash', 'manifest_signers',
                     'manifest_next_activation', 'manifest_update_channel',
                     'manifest_checkpoints', 'manifest_api_endpoints'):
            if hasattr(config.user, name):
                delattr(config.user, name)

    def _write(self, envelope):
        with open(self.source, 'w') as f:
            json.dump(envelope, f)

    def _manager(self, keyring, threshold=1, source=None):
        return ManifestManager(source=source or self.source, keyring=keyring,
                               threshold=threshold, network_id='qsc-mainnet',
                               expected_immutable=EXPECTED_IMMUTABLE, qsc_dir=self.qsc_dir)

    def test_check_verifies_without_applying(self):
        envelope, keyring = make_signed(PAYLOAD)
        self._write(envelope)
        report = self._manager(keyring).check()
        self.assertEqual('verified', report['status'])
        self.assertEqual(1, report['sequence'])
        self.assertEqual([], config.user.peer_list)
        self.assertFalse(os.path.exists(os.path.join(self.qsc_dir, CACHE_FILENAME)))

    def test_refresh_applies_operational_and_caches(self):
        envelope, keyring = make_signed(PAYLOAD)
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('applied', report['status'])
        self.assertEqual(['1.2.3.4'], config.user.peer_list)
        self.assertEqual(1, config.user.manifest_sequence)
        self.assertTrue(os.path.exists(os.path.join(self.qsc_dir, CACHE_FILENAME)))

    def test_stale_remote_falls_back_to_cache(self):
        envelope, keyring = make_signed(PAYLOAD)
        self._write(envelope)
        manager = self._manager(keyring)
        manager.refresh()

        # Same sequence with a different seed is ignored (rollback/freeze).
        stale, _ = make_signed({**PAYLOAD, nm.OPERATIONAL: {'seeds': ['9.9.9.9']}}, sequence=1)
        self._write(stale)
        report = manager.refresh()
        self.assertEqual('cached', report['status'])
        self.assertIn('stale', report['error'])
        self.assertEqual(['1.2.3.4'], config.user.peer_list)
        self.assertNotIn('9.9.9.9', config.user.peer_list)

    def test_new_sequence_is_applied(self):
        public_key, secret_key = nm.generate_signing_key('ed25519')
        envelope, keyring = sign_with(PAYLOAD, public_key, secret_key, sequence=1)
        self._write(envelope)
        manager = self._manager(keyring)
        manager.refresh()

        updated, _ = sign_with({**PAYLOAD, nm.OPERATIONAL: {'seeds': ['5.6.7.8']}},
                               public_key, secret_key, sequence=2)
        self._write(updated)
        report = manager.refresh()
        self.assertEqual('applied', report['status'])
        self.assertEqual(2, config.user.manifest_sequence)
        self.assertIn('5.6.7.8', config.user.peer_list)

    def test_invalid_signature_is_fatal_without_cache(self):
        envelope, keyring = make_signed(PAYLOAD)
        envelope['payload'][nm.OPERATIONAL]['seeds'] = ['evil']
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertIn('payload_hash', report['error'])

    def test_unreachable_source_is_not_fatal(self):
        report = self._manager({}, source=os.path.join(self.qsc_dir, 'missing.json')).refresh()
        self.assertEqual('error', report['status'])
        self.assertFalse(report['fatal'])

    def test_expired_manifest_is_fatal(self):
        envelope, keyring = make_signed(PAYLOAD, valid_from='2000-01-01T00:00:00Z',
                                        valid_until='2001-01-01T00:00:00Z')
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertIn('expired', report['error'])

    def test_consensus_changes_are_reported_not_applied(self):
        envelope, keyring = make_signed(PAYLOAD, sequence=2)
        self._write(envelope)
        manager = self._manager(keyring)
        report = manager.check()
        self.assertEqual('verified', report['status'])
        self.assertEqual(1000, report['activation_height'])
        self.assertFalse(hasattr(config.user, 'manifest_next_activation'))

    def test_immutable_mismatch_is_fatal(self):
        wrong = {nm.IMMUTABLE: {'genesis_header_hash': 'cd' * 32, 'address_format': 'qrl2-64'},
                 nm.CONSENSUS: {}, nm.OPERATIONAL: {}}
        envelope, keyring = make_signed(wrong)
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertIn('immutable', report['error'])

    def test_report_is_human_readable(self):
        envelope, keyring = make_signed(PAYLOAD)
        self._write(envelope)
        text = format_report(self._manager(keyring).check())
        self.assertIn('network manifest: verified', text)
        self.assertIn('sequence: 1', text)


    def test_malformed_manifest_is_a_clean_error(self):
        envelope, keyring = make_signed(PAYLOAD)
        envelope['signatures'] = [None]
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertIn('signature', report['error'].lower())

    def test_http_source_is_rejected(self):
        report = self._manager({}, source='http://example.invalid/manifest.json').refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertIn('https', report['error'])

    def test_cache_write_failure_does_not_apply(self):
        envelope, keyring = make_signed(PAYLOAD)
        self._write(envelope)
        with patch('qsc.core.manifest_manager.atomic_write', side_effect=OSError('disk full')):
            report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertFalse(report['fatal'])
        self.assertEqual([], config.user.peer_list)

    def test_invalid_checkpoints_are_rejected(self):
        payload = copy.deepcopy(PAYLOAD)
        payload[nm.OPERATIONAL] = {'checkpoints': [{'height': 1, 'hash': 'zz'}]}
        envelope, keyring = make_signed(payload)
        self._write(envelope)
        report = self._manager(keyring).refresh()
        self.assertEqual('error', report['status'])
        self.assertTrue(report['fatal'])
        self.assertFalse(hasattr(config.user, 'manifest_checkpoints'))
