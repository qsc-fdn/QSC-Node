# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Node-side handling of the signed network manifest.

Fetch (file or HTTPS) -> verify -> keep last-known-good -> apply only
whitelisted operational values. Consensus/immutable sections are never applied;
they are reported (with the activation height) for the scheduled upgrade.

The cache stores both the manifest and its sequence, so a stale or rolled-back
manifest cannot be replayed after a restart.
"""
import json
import os
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from qsc import network_manifest as nm
from qsc.core import config
from qsc.core.misc import logger
from qsc.core.misc.fileutils import atomic_write

CACHE_FILENAME = 'network_manifest.json'
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 15


class _HttpsOnlyRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme != 'https':
            raise nm.ManifestError('refusing non-HTTPS redirect: %s' % newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


class ManifestManager:
    def __init__(self, source, keyring, threshold, network_id, expected_immutable,
                 qsc_dir, clock_skew_seconds=nm.DEFAULT_CLOCK_SKEW_SECONDS):
        if not source:
            raise ValueError('a manifest source is required')
        if not qsc_dir:
            raise ValueError('a qsc directory is required')
        self.source = source
        self.keyring = keyring
        self.threshold = threshold
        self.network_id = network_id
        self.expected_immutable = expected_immutable
        self.clock_skew_seconds = clock_skew_seconds
        self.cache_path = os.path.join(qsc_dir, CACHE_FILENAME)

    @classmethod
    def from_keyring_file(cls, source, keyring_path, threshold, network_id,
                          expected_immutable, qsc_dir):
        with open(keyring_path) as f:
            keyring = json.load(f)
        if not isinstance(keyring, dict) or not keyring:
            raise ValueError('manifest keyring must be a non-empty object')
        return cls(source, keyring, threshold, network_id, expected_immutable, qsc_dir)

    def last_sequence(self):
        cached = self._load_cache()
        if not cached:
            return None
        try:
            return int(cached.get('sequence'))
        except (TypeError, ValueError):
            return None

    def check(self):
        """Verify and report; do not apply or persist."""
        return self.refresh(apply=False)

    def refresh(self, apply=True):
        cached = self._load_cache()
        cached_sequence = self.last_sequence()
        cached_payload = None
        if cached and isinstance(cached.get('manifest'), dict):
            cached_payload = cached['manifest'].get('payload')

        try:
            envelope = json.loads(self._fetch())
            result = self._verify(envelope, cached_sequence)
            # Validate before persisting/applying so a signed-but-malformed
            # payload cannot take the node down after the sequence advances.
            values = {}
            changed = nm.apply_operational(values, envelope.get('payload', {}))
        except nm.ManifestError as exc:
            return self._fallback(cached, str(exc), apply=apply, fatal=True)
        except OSError as exc:
            return self._fallback(cached, '%s: %s' % (type(exc).__name__, exc), apply=apply, fatal=False)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return self._fallback(cached, 'malformed manifest: %s: %s' % (type(exc).__name__, exc),
                                  apply=apply, fatal=True)

        changes = None
        if cached_payload is not None:
            changes = nm.classify_changes(cached_payload, envelope.get('payload', {}))
        report = self._report(result, 'applied' if apply else 'verified', 'remote', changes=changes)
        if apply:
            try:
                self._persist(envelope, result['manifest_hash'])
            except OSError as exc:
                return self._fallback(cached, 'could not cache manifest: %s' % exc,
                                      apply=apply, fatal=False)
            self._commit(result, values)
            report['operational'] = sorted(changed)
        return report

    def _fetch(self) -> bytes:
        scheme = urlparse(self.source).scheme
        if scheme == 'http':
            raise nm.ManifestError('manifest URL must use https')
        if scheme == 'https':
            request = Request(self.source, headers={'User-Agent': 'qsc-node'})
            opener = build_opener(_HttpsOnlyRedirectHandler())
            with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
                data = response.read(MAX_MANIFEST_BYTES + 1)
        else:
            with open(self.source, 'rb') as f:
                data = f.read(MAX_MANIFEST_BYTES + 1)
        if len(data) > MAX_MANIFEST_BYTES:
            raise nm.ManifestError('manifest exceeds %d bytes' % MAX_MANIFEST_BYTES)
        return data

    def _verify(self, envelope, last_sequence):
        return nm.verify_manifest(envelope, self.keyring, self.threshold,
                                  expected_network_id=self.network_id,
                                  expected_immutable=self.expected_immutable,
                                  last_sequence=last_sequence,
                                  clock_skew_seconds=self.clock_skew_seconds)

    def _load_cache(self):
        try:
            with open(self.cache_path) as f:
                cached = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(cached, dict) or not isinstance(cached.get('manifest'), dict):
            return None
        return cached

    def _persist(self, envelope, digest):
        payload = {
            'manifest': envelope,
            'sequence': envelope['sequence'],
            'manifest_hash': digest.hex(),
            'fetched_at': _utc_now_iso(),
        }
        atomic_write(self.cache_path, json.dumps(payload, sort_keys=True).encode('utf-8'))

    def _commit(self, result, values):
        if 'seeds' in values:
            merged = list(config.user.peer_list)
            for seed in values['seeds']:
                if seed not in merged:
                    merged.append(seed)
            config.user.peer_list = merged
        for key in ('update_channel', 'checkpoints', 'api_endpoints'):
            if key in values:
                setattr(config.user, 'manifest_' + key, values[key])

        config.user.manifest_sequence = result['envelope']['sequence']
        config.user.manifest_hash = result['manifest_hash'].hex()
        config.user.manifest_signers = sorted(result['signers'])
        config.user.manifest_next_activation = result['consensus'].get('activation_height')

    def _fallback(self, cached, error, apply, fatal):
        if cached is None:
            return self._error(error, fatal)
        try:
            result = self._verify(cached['manifest'], None)
            values = {}
            changed = nm.apply_operational(values, cached['manifest'].get('payload', {}))
        except Exception as cache_error:
            return self._error('%s; cached manifest is also invalid: %s' % (error, cache_error),
                               fatal=False)

        report = self._report(result, 'cached', 'cache', error=error)
        if apply:
            # The cache is already on disk; failure to rewrite it must not
            # prevent using it.
            try:
                self._persist(cached['manifest'], result['manifest_hash'])
            except OSError:
                pass
            self._commit(result, values)
            report['operational'] = sorted(changed)
        return report

    def _report(self, result, status, source, error=None, changes=None):
        consensus = result['consensus'] if result else {}
        return {
            'status': status,
            'fatal': False,
            'source': source,
            'sequence': result['envelope']['sequence'] if result else None,
            'signers': sorted(result['signers']) if result else [],
            'manifest_hash': result['manifest_hash'].hex() if result else None,
            'operational': sorted(result['operational']) if result else [],
            'consensus': consensus,
            'activation_height': consensus.get('activation_height') if isinstance(consensus, dict) else None,
            'error': error,
            'changes': changes,
        }

    @staticmethod
    def _error(message, fatal):
        return {
            'status': 'error',
            'fatal': fatal,
            'source': None,
            'sequence': None,
            'signers': [],
            'manifest_hash': None,
            'operational': [],
            'consensus': {},
            'activation_height': None,
            'error': message,
            'changes': None,
        }


def format_report(report: dict) -> str:
    lines = ['network manifest: %s (source: %s)' % (report['status'], report['source'] or 'none')]
    if report['sequence'] is not None:
        lines.append('  sequence: %s, signers: %s' %
                     (report['sequence'], ', '.join(report['signers']) or 'none'))
        lines.append('  manifest hash: %s' % report['manifest_hash'])
    if report['activation_height'] is not None:
        lines.append('  next activation height: %s' % report['activation_height'])
    if report['operational']:
        lines.append('  operational keys: %s' % ', '.join(report['operational']))
    if report['changes']:
        for section in nm.SECTIONS:
            entries = report['changes'].get(section) or []
            if entries:
                lines.append('  %s changes: %s' %
                             (section, ', '.join(entry['key'] for entry in entries)))
    if report['error']:
        lines.append('  error: %s' % report['error'])
    return '\n'.join(lines)


def log_report(report: dict):
    if report['status'] == 'error':
        level = logger.error
    elif report['error']:
        level = logger.warning
    else:
        level = logger.info
    for line in format_report(report).splitlines():
        level(line)
