# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import copy
from datetime import datetime, timezone
from unittest import TestCase

from qsc import network_manifest as nm

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
ISSUED = '2026-01-01T00:00:00Z'
EXPIRES = '2027-01-01T00:00:00Z'


def make_key(algorithm, key_id):
    public_key, secret_key = nm.generate_signing_key(algorithm)
    return {'key_id': key_id, 'algorithm': algorithm,
            'public_key': public_key.hex(), 'secret_key': secret_key.hex()}


def keyring_of(keys):
    return {k['key_id']: {'algorithm': k['algorithm'], 'public_key': k['public_key']}
            for k in keys}


def signed(payload, keys, sequence=1, network_id='qsc-testnet'):
    envelope = nm.make_envelope(payload, network_id, sequence, ISSUED, EXPIRES, '1.2.0')
    envelope['signatures'] = [
        {'key_id': k['key_id'], 'algorithm': k['algorithm'],
         'signature': nm.sign_envelope(envelope, k['algorithm'], bytes.fromhex(k['secret_key'])).hex()}
        for k in keys
    ]
    return envelope


PAYLOAD = {
    nm.IMMUTABLE: {'genesis_header_hash': 'ab' * 32, 'address_format': 'qrl2-64'},
    nm.CONSENSUS: {'signature_schemes': ['ml_dsa_44', 'slh_dsa_sha2_256s'],
                   'activation_height': 1000},
    nm.OPERATIONAL: {'seeds': ['1.2.3.4'], 'update_channel': 'https://updates.example/qsc'},
}


class TestNetworkManifest(TestCase):
    def test_canonical_and_hash_stable(self):
        self.assertEqual(nm.canonical_json({'b': 1, 'a': 2}), nm.canonical_json({'a': 2, 'b': 1}))
        self.assertEqual(nm.payload_hash(PAYLOAD), nm.payload_hash(dict(PAYLOAD)))

    def test_threshold_hybrid_signatures(self):
        keys = [make_key('ed25519', 'classical'), make_key('ml_dsa_44', 'pq')]
        envelope = signed(PAYLOAD, keys)
        result = nm.verify_manifest(envelope, keyring_of(keys), 2,
                                    expected_network_id='qsc-testnet',
                                    expected_immutable=PAYLOAD[nm.IMMUTABLE],
                                    now=NOW)
        self.assertEqual({'classical', 'pq'}, result['signers'])
        self.assertEqual(PAYLOAD[nm.OPERATIONAL], result['operational'])
        self.assertEqual(len(result['manifest_hash']), 32)

    def test_insufficient_signatures(self):
        keys = [make_key('ed25519', 'classical'), make_key('ml_dsa_44', 'pq')]
        envelope = signed(PAYLOAD, keys[:1])
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 2, now=NOW)

    def test_rollback_rejected(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys, sequence=7)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1, last_sequence=7, now=NOW)

    def test_expired_rejected(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1,
                               now=datetime(2028, 1, 1, tzinfo=timezone.utc))

    def test_network_id_mismatch(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1,
                               expected_network_id='qsc-mainnet', now=NOW)

    def test_immutable_mismatch_and_unknown_key(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1,
                               expected_immutable={'genesis_header_hash': 'cd' * 32}, now=NOW)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1,
                               expected_immutable={'genesis_header_hash': 'ab' * 32}, now=NOW)

    def test_tampered_payload_rejected(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        envelope['payload'][nm.OPERATIONAL]['seeds'] = ['evil.example']
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1, now=NOW)

    def test_duplicate_signature_rejected(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        envelope['signatures'].append(dict(envelope['signatures'][0]))
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1, now=NOW)

    def test_classify_changes(self):
        new_payload = {
            nm.IMMUTABLE: dict(PAYLOAD[nm.IMMUTABLE]),
            nm.CONSENSUS: {'activation_height': 2000},
            nm.OPERATIONAL: {'seeds': ['5.6.7.8']},
        }
        changes = nm.classify_changes(PAYLOAD, new_payload)
        self.assertEqual(['activation_height', 'signature_schemes'],
                         [c['key'] for c in changes[nm.CONSENSUS]])
        self.assertEqual(['seeds', 'update_channel'],
                         [c['key'] for c in changes[nm.OPERATIONAL]])
        self.assertEqual([], changes[nm.IMMUTABLE])
        self.assertTrue(nm.has_protocol_changes(changes))

    def test_apply_operational_whitelist_and_locked(self):
        runtime = {}
        changed = nm.apply_operational(runtime, PAYLOAD)
        self.assertEqual(['seeds', 'update_channel'], sorted(changed))
        self.assertEqual(['1.2.3.4'], runtime['seeds'])

        with self.assertRaises(nm.ManifestError):
            nm.apply_operational({}, {nm.OPERATIONAL: {'rpc_password': 'x'}})
        with self.assertRaises(nm.ManifestError):
            nm.apply_operational({}, {nm.IMMUTABLE: {'genesis_header_hash': 'x'},
                                      nm.OPERATIONAL: {'genesis_header_hash': 'x'}})


class TestManifestHardening(TestCase):
    def test_operational_values_are_validated(self):
        bad = [
            {'seeds': '1.2.3.4'},
            {'seeds': [123]},
            {'seeds': ['x'] * (nm.MAX_SEEDS + 1)},
            {'update_channel': 'http://insecure.example'},
            {'checkpoints': [{'height': 1, 'hash': 'zz'}]},
            {'api_endpoints': 'not-a-list'},
        ]
        for operational in bad:
            with self.assertRaises(nm.ManifestError):
                nm.apply_operational({}, {nm.OPERATIONAL: operational})

    def test_malformed_signature_entries_raise_manifest_error(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        for bad_signatures in ([None],
                               [{'key_id': 'k'}],
                               [{'key_id': 'k', 'algorithm': 'ed25519', 'signature': 'zz'}]):
            broken = copy.deepcopy(envelope)
            broken['signatures'] = bad_signatures
            with self.assertRaises(nm.ManifestError):
                nm.verify_manifest(broken, keyring_of(keys), 1, now=NOW)

    def test_invalid_dates_raise_manifest_error(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        envelope['issued_at'] = 'not-a-date'
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), 1, now=NOW)

    def test_threshold_type_is_checked(self):
        keys = [make_key('ed25519', 'k')]
        envelope = signed(PAYLOAD, keys)
        with self.assertRaises(nm.ManifestError):
            nm.verify_manifest(envelope, keyring_of(keys), True, now=NOW)
