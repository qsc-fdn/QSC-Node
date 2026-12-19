# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Reference verifier for TUF-style release metadata.

    qsc-release verify release.json --keyring release_keys.json --threshold 2 \
        --last-sequence 4
    qsc-release check-artifact release.json --keyring release_keys.json \
        --threshold 2 --name qsc-node-1.3.0.tar.gz --file ./qsc-node-1.3.0.tar.gz

    # Development only; production signs offline with HSM-held keys.
    qsc-release build --sequence 5 --published-at ... --expires-at ... \
        --artifact qsc-node-1.3.0.tar.gz=dist/qsc-node-1.3.0.tar.gz \
        --key dev1.key.json --key dev2.key.json --out release.json
"""
import argparse
import json
import os
import sys

from qsc.core import release_verifier as rv


def _load_json(path):
    with open(path) as f:
        return json.load(f)


def _write_json(path, value, force=False):
    if os.path.exists(path) and not force:
        raise SystemExit('refusing to overwrite %s (use --force)' % path)
    with open(path, 'w') as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write('\n')


def _keyring(keys):
    return {key['key_id']: {'algorithm': key['algorithm'], 'public_key': key['public_key']}
            for key in keys}


def _cmd_build(args):
    artifacts = []
    for spec in args.artifact:
        if '=' not in spec:
            raise SystemExit('--artifact must be NAME=PATH, got %r' % spec)
        name, path = spec.split('=', 1)
        artifacts.append(rv.artifact_entry(path, name))
    metadata = rv.make_release(args.sequence, args.published_at, args.expires_at, artifacts)

    keys = [_load_json(path) for path in args.key]
    for key in keys:
        rv.add_signature(metadata, key['key_id'], key['algorithm'], bytes.fromhex(key['secret_key']))
    metadata['signatures'].sort(key=lambda signature: signature['key_id'])
    rv.verify_release(metadata, _keyring(keys), len(keys))
    _write_json(args.out, metadata, args.force)
    print('wrote %s (%d artifact(s), %d signature(s)). Dev signing only.' %
          (args.out, len(artifacts), len(keys)))


def _cmd_verify(args):
    metadata = _load_json(args.release)
    result = rv.verify_release(metadata, _load_json(args.keyring), args.threshold,
                               min_sequence=args.last_sequence)
    print('sequence:     ', metadata['sequence'])
    print('expires:      ', metadata['expires_at'])
    print('signers:      ', ', '.join(sorted(result['signers'])))
    print('release hash: ', result['release_hash'])
    for name, artifact in sorted(result['artifacts'].items()):
        digest_label = 'sha256' if 'sha256' in artifact else (
            'keccak512' if 'keccak512' in artifact else 'digest')
        print('artifact:     ', name, artifact['size'],
              artifact.get('sha256', artifact.get('keccak512', '')))
    print('OK')


def _cmd_check_artifact(args):
    metadata = _load_json(args.release)
    verify_result = rv.verify_release(metadata, _load_json(args.keyring), args.threshold,
                                      min_sequence=args.last_sequence)
    if args.name not in verify_result['artifacts']:
        raise SystemExit('artifact %r is not listed in the release metadata' % args.name)
    entry = verify_result['artifacts'][args.name]
    actual = rv.verify_artifact(args.file, entry)
    label = 'sha256' if 'sha256' in entry else ('keccak512' if 'keccak512' in entry else 'digest')
    print('%s: size and %s verified (%s)' % (args.file, label, actual))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='qsc-release',
                                     description='Verify TUF-style QSC release metadata.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    verify = subparsers.add_parser('verify', help='verify signatures, freshness and artifacts list')
    verify.add_argument('release')
    verify.add_argument('--keyring', required=True)
    verify.add_argument('--threshold', type=int, required=True)
    verify.add_argument('--last-sequence', type=int)
    verify.set_defaults(func=_cmd_verify)

    check = subparsers.add_parser('check-artifact', help='verify a downloaded artifact')
    check.add_argument('release')
    check.add_argument('--keyring', required=True)
    check.add_argument('--threshold', type=int, required=True)
    check.add_argument('--last-sequence', type=int)
    check.add_argument('--name', required=True)
    check.add_argument('--file', required=True)
    check.set_defaults(func=_cmd_check_artifact)

    build = subparsers.add_parser('build', help='build and sign release metadata (development)')
    build.add_argument('--sequence', type=int, required=True)
    build.add_argument('--published-at', required=True)
    build.add_argument('--expires-at', required=True)
    build.add_argument('--artifact', action='append', required=True, help='NAME=PATH')
    build.add_argument('--key', action='append', required=True)
    build.add_argument('--out', required=True)
    build.add_argument('--force', action='store_true')
    build.set_defaults(func=_cmd_build)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == '__main__':
    sys.exit(main())
