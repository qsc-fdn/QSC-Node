# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Signed network manifest: the small, verifiable document that may be hosted on
an untrusted cloud server and fetched by nodes.

Design rules encoded here:

* ``immutable`` values (genesis hash, address format) are identities: a
  mismatch is fatal, never applied.
* ``consensus`` values (signature schemes, activation heights, block limits)
  are *announcements*; they are not merged into a running node. Enforcement is
  by block height in software that already supports the change.
* ``operational`` values (seeds, checkpoints, update channel) are the only
  fields applied live, and only from a whitelist.
* A manifest is valid only with a fresh, monotonic sequence and >= threshold
  valid signatures over a domain-separated canonical encoding.

See ``docs/network-config.rst`` for the operational process.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from qsc.crypto import slhdsa
from qsc.crypto.misc import keccak512

MANIFEST_VERSION = 1
DOMAIN = b'QSC-NETWORK-MANIFEST-V1'
ENVELOPE_FIELDS = ('manifest_version', 'network_id', 'sequence', 'issued_at',
                   'expires_at', 'min_client_version', 'payload', 'payload_hash')
SIGNATURE_ALGORITHMS = slhdsa.SUPPORTED_ALGORITHMS

IMMUTABLE = 'immutable'
CONSENSUS = 'consensus'
OPERATIONAL = 'operational'
SECTIONS = (IMMUTABLE, CONSENSUS, OPERATIONAL)

# Only these operational keys may ever be applied to a running node.
OPERATIONAL_KEYS = frozenset({
    'seeds',
    'checkpoints',
    'update_channel',
    'api_endpoints',
})

MAX_SEEDS = 256
MAX_CHECKPOINTS = 10000
MAX_API_ENDPOINTS = 64
MAX_OPERATIONAL_STRING = 255

DEFAULT_CLOCK_SKEW_SECONDS = 300


class ManifestError(Exception):
    pass


def canonical_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False).encode('utf-8')


def payload_hash(payload: dict) -> bytes:
    return keccak512(canonical_json(payload))


def legacy_payload_hash(payload: dict) -> bytes:
    """Old SHA-256 payload hash, accepted when verifying existing manifests."""
    return hashlib.sha256(canonical_json(payload)).digest()


def signed_bytes(envelope: dict) -> bytes:
    unsigned = {field: envelope[field] for field in ENVELOPE_FIELDS}
    return DOMAIN + canonical_json(unsigned)


def manifest_hash(envelope: dict) -> bytes:
    """Stable Keccak-512 hash for gossip/transparency logs (covers signatures too)."""
    return keccak512(canonical_json(envelope))


def make_envelope(payload: dict,
                  network_id: str,
                  sequence: int,
                  issued_at: str,
                  expires_at: str,
                  min_client_version: str,
                  manifest_version: int = MANIFEST_VERSION) -> dict:
    if not isinstance(payload, dict):
        raise ManifestError('payload must be an object')
    for section in SECTIONS:
        if section in payload and not isinstance(payload[section], dict):
            raise ManifestError('%s must be an object' % section)
    envelope = {
        'manifest_version': manifest_version,
        'network_id': network_id,
        'sequence': sequence,
        'issued_at': issued_at,
        'expires_at': expires_at,
        'min_client_version': min_client_version,
        'payload': payload,
        'payload_hash': payload_hash(payload).hex(),
    }
    return envelope


def sign_message(message: bytes, algorithm: str, secret_key: bytes) -> bytes:
    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(bytes(secret_key)).sign(bytes(message))
    if algorithm in slhdsa.SCHEMES:
        return bytes(slhdsa.SCHEMES[algorithm].sign(bytes(secret_key), bytes(message)))
    raise ManifestError('unsupported signature algorithm: %s' % algorithm)


def sign_envelope(envelope: dict, algorithm: str, secret_key: bytes) -> bytes:
    return sign_message(signed_bytes(envelope), algorithm, secret_key)


def generate_signing_key(algorithm: str):
    """Return ``(public_key, secret_key)`` bytes. Development/tooling helper."""
    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        private = Ed25519PrivateKey.generate()
        secret = private.private_bytes(encoding=serialization.Encoding.Raw,
                                       format=serialization.PrivateFormat.Raw,
                                       encryption_algorithm=serialization.NoEncryption())
        public = private.public_key().public_bytes(encoding=serialization.Encoding.Raw,
                                                   format=serialization.PublicFormat.Raw)
        return public, secret
    if algorithm in slhdsa.SCHEMES:
        return slhdsa.generate_keypair(algorithm)
    raise ManifestError('unsupported signature algorithm: %s' % algorithm)


def verify_threshold(message: bytes, signatures: list, keyring: dict, threshold: int) -> set:
    """Verify a threshold of distinct, valid signatures over ``message``."""
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
        raise ManifestError('threshold must be >= 1')
    if not isinstance(signatures, list):
        raise ManifestError('signatures must be a list')
    if not isinstance(keyring, dict):
        raise ManifestError('keyring must be an object')

    signers = set()
    for signature in signatures:
        if not isinstance(signature, dict):
            raise ManifestError('signature entry must be an object')
        key_id = signature.get('key_id')
        algorithm = signature.get('algorithm')
        if not isinstance(key_id, str) or not key_id:
            raise ManifestError('signature key_id must be a non-empty string')
        if not isinstance(algorithm, str) or algorithm not in SIGNATURE_ALGORITHMS:
            raise ManifestError('unsupported signature algorithm: %r' % (algorithm,))
        signing_key = keyring.get(key_id)
        if not isinstance(signing_key, dict):
            raise ManifestError('unknown signing key: %s' % key_id)
        if signing_key.get('algorithm') != algorithm:
            raise ManifestError('algorithm mismatch for key %s' % key_id)
        if key_id in signers:
            raise ManifestError('duplicate signature from key %s' % key_id)
        public_hex = signing_key.get('public_key')
        signature_hex = signature.get('signature')
        if not isinstance(public_hex, str) or not isinstance(signature_hex, str):
            raise ManifestError('public key and signature must be hex strings for key %s' % key_id)
        try:
            public_key = bytes.fromhex(public_hex)
            signature_bytes = bytes.fromhex(signature_hex)
        except ValueError:
            raise ManifestError('invalid hex for key %s' % key_id)
        if not _verify_one(algorithm, public_key, message, signature_bytes):
            raise ManifestError('invalid signature from key %s' % key_id)
        signers.add(key_id)

    if len(signers) < threshold:
        raise ManifestError('insufficient signatures: %d < %d' % (len(signers), threshold))
    return signers


def _verify_one(algorithm: str, public_key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        if algorithm == 'ed25519':
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        if algorithm in slhdsa.SCHEMES:
            result = slhdsa.SCHEMES[algorithm].verify(public_key, message, signature)
            return bool(result)
    except Exception:
        return False
    return False


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _validate_structure(envelope: dict):
    missing = [field for field in ENVELOPE_FIELDS if field not in envelope]
    if missing:
        raise ManifestError('missing fields: %s' % ', '.join(missing))
    if envelope['manifest_version'] != MANIFEST_VERSION:
        raise ManifestError('unsupported manifest_version: %s' % envelope['manifest_version'])
    if not isinstance(envelope['sequence'], int) or envelope['sequence'] < 0:
        raise ManifestError('sequence must be a non-negative integer')
    if not isinstance(envelope['network_id'], str) or not envelope['network_id']:
        raise ManifestError('network_id must be a non-empty string')
    payload = envelope['payload']
    if not isinstance(payload, dict):
        raise ManifestError('payload must be an object')
    for section in SECTIONS:
        if section in payload and not isinstance(payload[section], dict):
            raise ManifestError('%s must be an object' % section)
    if not isinstance(envelope['payload_hash'], str):
        raise ManifestError('payload_hash must be a string')
    if not isinstance(envelope['issued_at'], str) or not isinstance(envelope['expires_at'], str):
        raise ManifestError('issued_at and expires_at must be strings')
    expected_hashes = {payload_hash(payload).hex(), legacy_payload_hash(payload).hex()}
    if envelope['payload_hash'].lower() not in expected_hashes:
        raise ManifestError('payload_hash does not match payload')
    if not isinstance(envelope.get('signatures'), list) or not envelope['signatures']:
        raise ManifestError('signatures must be a non-empty list')


def verify_manifest(envelope: dict,
                    keyring: dict,
                    threshold: int,
                    expected_network_id: str = None,
                    expected_immutable: dict = None,
                    last_sequence: int = None,
                    now: datetime = None,
                    clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS) -> dict:
    """
    Verify a manifest and return ``{'envelope', 'operational', 'consensus',
    'immutable', 'manifest_hash', 'signers', 'changed'}``.

    Consensus/immutable sections are returned for scheduled activation only;
    they are never applied here. Raises :class:`ManifestError` on any failure.
    """
    _validate_structure(envelope)
    if not isinstance(threshold, int) or threshold < 1:
        raise ManifestError('threshold must be >= 1')

    if expected_network_id is not None and envelope['network_id'] != expected_network_id:
        raise ManifestError('network_id mismatch: expected %s, got %s' %
                            (expected_network_id, envelope['network_id']))

    payload = envelope['payload']
    immutable = payload.get(IMMUTABLE, {})
    if expected_immutable is not None:
        for key, value in expected_immutable.items():
            if immutable.get(key) != value:
                raise ManifestError('immutable mismatch for %s: expected %r, got %r' %
                                    (key, value, immutable.get(key)))
        unknown = set(immutable) - set(expected_immutable)
        if unknown:
            raise ManifestError('unknown immutable keys: %s' % ', '.join(sorted(unknown)))

    now = now or datetime.now(timezone.utc)
    try:
        issued_at = _parse_time(envelope['issued_at'])
        expires_at = _parse_time(envelope['expires_at'])
    except ValueError:
        raise ManifestError('invalid issued_at or expires_at')
    skew = timedelta(seconds=clock_skew_seconds)
    if expires_at <= issued_at:
        raise ManifestError('expires_at must be after issued_at')
    if now < issued_at - skew:
        raise ManifestError('manifest is not valid yet')
    if now > expires_at + skew:
        raise ManifestError('manifest has expired')

    if last_sequence is not None and envelope['sequence'] <= last_sequence:
        raise ManifestError('stale manifest: sequence %d <= last seen %d' %
                            (envelope['sequence'], last_sequence))

    signers = verify_threshold(signed_bytes(envelope), envelope['signatures'],
                               keyring, threshold)

    return {
        'envelope': envelope,
        'immutable': dict(immutable),
        'consensus': dict(payload.get(CONSENSUS, {})),
        'operational': dict(payload.get(OPERATIONAL, {})),
        'signers': signers,
        'manifest_hash': manifest_hash(envelope),
    }


def classify_changes(old_payload: dict, new_payload: dict) -> dict:
    """Group semantic changes by risk: immutable / consensus / operational."""
    changes = {section: [] for section in SECTIONS}
    for section in SECTIONS:
        old_section = old_payload.get(section, {}) or {}
        new_section = new_payload.get(section, {}) or {}
        for key in sorted(set(old_section) | set(new_section)):
            if old_section.get(key) != new_section.get(key):
                changes[section].append({'key': key,
                                         'old': old_section.get(key),
                                         'new': new_section.get(key)})
    return changes


def has_protocol_changes(changes: dict) -> bool:
    return bool(changes.get(IMMUTABLE) or changes.get(CONSENSUS))


def _validate_operational_value(key: str, value):
    if key == 'seeds':
        if not isinstance(value, list) or len(value) > MAX_SEEDS:
            raise ManifestError('seeds must be a list of at most %d entries' % MAX_SEEDS)
        for seed in value:
            if not isinstance(seed, str) or not seed or len(seed) > MAX_OPERATIONAL_STRING:
                raise ManifestError('invalid seed entry')
            if any(ch.isspace() for ch in seed):
                raise ManifestError('seed entries must not contain whitespace')
    elif key == 'checkpoints':
        if not isinstance(value, list) or len(value) > MAX_CHECKPOINTS:
            raise ManifestError('checkpoints must be a list of at most %d entries' % MAX_CHECKPOINTS)
        from qsc.core.checkpoints import CheckpointError, parse_checkpoint_records
        try:
            parse_checkpoint_records(value)
        except CheckpointError as exc:
            raise ManifestError('invalid checkpoints: %s' % exc)
    elif key == 'update_channel':
        if not isinstance(value, str) or not value.startswith('https://') or len(value) > 2048:
            raise ManifestError('update_channel must be an https:// URL')
    elif key == 'api_endpoints':
        if isinstance(value, dict):
            if len(value) > MAX_API_ENDPOINTS:
                raise ManifestError('too many api_endpoints')
            for name, endpoint in value.items():
                if not isinstance(name, str) or not isinstance(endpoint, str) or not endpoint:
                    raise ManifestError('invalid api_endpoints entry')
        elif isinstance(value, list):
            if len(value) > MAX_API_ENDPOINTS:
                raise ManifestError('too many api_endpoints')
            for endpoint in value:
                if not isinstance(endpoint, str) or not endpoint:
                    raise ManifestError('invalid api_endpoints entry')
        else:
            raise ManifestError('api_endpoints must be an object or list')
    return value


def apply_operational(runtime_config: dict, payload: dict) -> dict:
    """
    Apply only whitelisted operational keys to ``runtime_config``.

    A key that appears in the immutable or consensus sections is locked and
    cannot be overridden operationally. Returns the set of changed keys.
    """
    if not isinstance(payload, dict):
        raise ManifestError('payload must be an object')
    operational = payload.get(OPERATIONAL, {}) or {}
    immutable = payload.get(IMMUTABLE, {}) or {}
    consensus = payload.get(CONSENSUS, {}) or {}
    if not isinstance(operational, dict) or not isinstance(immutable, dict) \
            or not isinstance(consensus, dict):
        raise ManifestError('manifest sections must be objects')
    locked = set(immutable) | set(consensus)
    changed = {}
    for key, value in operational.items():
        if key not in OPERATIONAL_KEYS:
            raise ManifestError('operational key not allowed: %s' % key)
        if key in locked:
            raise ManifestError('key is locked by a protocol section: %s' % key)
        value = _validate_operational_value(key, value)
        runtime_config[key] = value
        changed[key] = value
    return changed
