# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
TUF-style release metadata verification (compact reference).

A release document lists downloadable artifacts by size and Keccak-512 digest
(old SHA-256 metadata is still accepted) and is signed by a threshold of
release keys.
 The node downloads to a staging area,
verifies the metadata and then the artifact hashes; it never executes anything
it has not verified. Key roles are split: artifact/config signing keys must not
be the same as manifest signing keys (distinct offline keyrings).

This is deliberately smaller than full TUF (no delegated roles/snapshot
rotation); it encodes the properties that matter here: threshold signatures,
expiry, monotonic sequence, and hash-pinned artifacts.
"""
import hashlib
import os
import re

from Crypto.Hash import keccak

from qsc.crypto.misc import keccak512
from datetime import datetime, timedelta, timezone

from qsc.network_manifest import (DEFAULT_CLOCK_SKEW_SECONDS, ManifestError,
                                  canonical_json, sign_message, verify_threshold)

RELEASE_VERSION = 1
RELEASE_DOMAIN = b'QSC-RELEASE-V1'
RELEASE_FIELDS = ('release_version', 'sequence', 'published_at', 'expires_at', 'artifacts')
SHA256_HEX = re.compile(r'^[0-9a-fA-F]{64}$')
KECCAK512_HEX = re.compile(r'^[0-9a-fA-F]{128}$')
_CHUNK = 1024 * 1024


class ReleaseError(Exception):
    pass


def _signed_bytes(metadata: dict) -> bytes:
    return RELEASE_DOMAIN + canonical_json({field: metadata[field] for field in RELEASE_FIELDS})


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _validate_artifacts(artifacts):
    if not isinstance(artifacts, list) or not artifacts:
        raise ReleaseError('artifacts must be a non-empty list')
    names = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ReleaseError('artifact must be an object')
        name = artifact.get('name')
        digest_keccak = artifact.get('keccak512')
        digest_sha256 = artifact.get('sha256')
        size = artifact.get('size')
        if not isinstance(name, str) or not name or len(name) > 255:
            raise ReleaseError('artifact name must be a non-empty string of at most 255 characters')
        if ('/' in name or '\\' in name or name in ('.', '..')
                or any(ord(char) < 32 for char in name)):
            raise ReleaseError('unsafe artifact name: %r' % name)
        if name in names:
            raise ReleaseError('duplicate artifact name: %s' % name)
        if digest_keccak is None and digest_sha256 is None:
            raise ReleaseError('missing digest for %s' % name)
        if digest_keccak is not None and (not isinstance(digest_keccak, str)
                                          or not KECCAK512_HEX.match(digest_keccak)):
            raise ReleaseError('invalid keccak512 for %s' % name)
        if digest_sha256 is not None and (not isinstance(digest_sha256, str)
                                          or not SHA256_HEX.match(digest_sha256)):
            raise ReleaseError('invalid sha256 for %s' % name)
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ReleaseError('invalid size for %s' % name)
        names.add(name)


def make_release(sequence: int, published_at: str, expires_at: str, artifacts: list,
                 release_version: int = RELEASE_VERSION) -> dict:
    _validate_artifacts(artifacts)
    return {
        'release_version': release_version,
        'sequence': sequence,
        'published_at': published_at,
        'expires_at': expires_at,
        'artifacts': artifacts,
        'signatures': [],
    }


def artifact_entry(path: str, name: str = None) -> dict:
    digest = keccak.new(digest_bits=512)
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(_CHUNK), b''):
            digest.update(chunk)
    return {'name': name or os.path.basename(path),
            'keccak512': digest.hexdigest(),
            'size': os.path.getsize(path)}


def sign_release(metadata: dict, algorithm: str, secret_key: bytes) -> bytes:
    return sign_message(_signed_bytes(metadata), algorithm, secret_key)


def add_signature(metadata: dict, key_id: str, algorithm: str, secret_key: bytes):
    metadata.setdefault('signatures', []).append({
        'key_id': key_id,
        'algorithm': algorithm,
        'signature': sign_release(metadata, algorithm, secret_key).hex(),
    })


def verify_release(metadata: dict, keyring: dict, threshold: int,
                   min_sequence: int = None, now: datetime = None,
                   clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS) -> dict:
    if not isinstance(metadata, dict):
        raise ReleaseError('release metadata must be an object')
    missing = [field for field in RELEASE_FIELDS if field not in metadata]
    if missing:
        raise ReleaseError('missing fields: %s' % ', '.join(missing))
    if metadata['release_version'] != RELEASE_VERSION:
        raise ReleaseError('unsupported release_version: %s' % metadata['release_version'])
    if isinstance(metadata['sequence'], bool) or not isinstance(metadata['sequence'], int) \
            or metadata['sequence'] < 0:
        raise ReleaseError('sequence must be a non-negative integer')
    _validate_artifacts(metadata['artifacts'])
    if not isinstance(metadata.get('signatures'), list) or not metadata['signatures']:
        raise ReleaseError('signatures must be a non-empty list')

    now = now or datetime.now(timezone.utc)
    published_at = _parse_time(metadata['published_at'])
    expires_at = _parse_time(metadata['expires_at'])
    skew = timedelta(seconds=clock_skew_seconds)
    if expires_at <= published_at:
        raise ReleaseError('expires_at must be after published_at')
    if now < published_at - skew:
        raise ReleaseError('release metadata is not valid yet')
    if now > expires_at + skew:
        raise ReleaseError('release metadata has expired')
    if min_sequence is not None and metadata['sequence'] <= min_sequence:
        raise ReleaseError('stale release metadata: sequence %d <= last seen %d' %
                           (metadata['sequence'], min_sequence))

    try:
        signers = verify_threshold(_signed_bytes(metadata), metadata['signatures'],
                                   keyring, threshold)
    except ManifestError as exc:
        raise ReleaseError(str(exc))

    return {
        'metadata': metadata,
        'artifacts': {artifact['name']: artifact for artifact in metadata['artifacts']},
        'signers': signers,
        'release_hash': keccak512(canonical_json(metadata)).hex(),
    }


def verify_artifact(path: str, artifact: dict) -> str:
    expected_size = artifact.get('size')
    if not isinstance(expected_size, int) or os.path.getsize(path) != expected_size:
        raise ReleaseError('size mismatch for %s (expected %s, got %s)' %
                           (path, expected_size, os.path.getsize(path)))
    digest_keccak = keccak.new(digest_bits=512)
    digest_sha256 = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(_CHUNK), b''):
            digest_keccak.update(chunk)
            digest_sha256.update(chunk)
    actual_keccak = digest_keccak.hexdigest()
    actual_sha256 = digest_sha256.hexdigest()
    expected_keccak = artifact.get('keccak512')
    expected_sha256 = artifact.get('sha256')
    if expected_keccak is not None and actual_keccak != str(expected_keccak).lower():
        raise ReleaseError('keccak512 mismatch for %s (expected %s, got %s)' %
                           (path, expected_keccak, actual_keccak))
    if expected_keccak is None and expected_sha256 is not None and actual_sha256 != str(expected_sha256).lower():
        raise ReleaseError('sha256 mismatch for %s (expected %s, got %s)' %
                           (path, expected_sha256, actual_sha256))
    if expected_keccak is None and expected_sha256 is None:
        raise ReleaseError('missing digest for %s' % path)
    return actual_keccak if expected_keccak is not None else actual_sha256
