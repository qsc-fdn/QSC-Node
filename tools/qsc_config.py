# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Reference tooling for the signed network manifest.

    qsc-config verify manifest.json --keyring keyring.json --threshold 2 \
        --expected-immutable immutable.json --last-sequence 41

    qsc-config diff old.json new.json

    # Development only. Production manifests are signed in an offline
    # threshold ceremony with keys held in HSMs.
    qsc-config keygen --algorithm ed25519 --key-id alice --out alice.key.json
    qsc-config build --payload payload.json --network-id qsc-mainnet \
        --sequence 42 --issued-at 2026-10-24T00:00:00Z \
        --expires-at 2027-01-22T00:00:00Z --min-client-version 1.2.0 \
        --key alice.key.json --key bob.key.json --out manifest.json
"""
import argparse
import json
import os
import sys

from qsc import network_manifest as nm

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_json(path):
    with open(path) as f:
        return json.load(f)


def _write_json(path, value, force=False, mode=None):
    if os.path.exists(path) and not force:
        raise SystemExit('refusing to overwrite %s (use --force)' % path)
    import stat
    tmp = path + '.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, mode if mode is not None else 0o666)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2, sort_keys=True)
            f.write('\n')
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _default_key_id(path):
    """Name the key after its file, so a caller can leave --key-id out."""
    name = os.path.basename(path)
    for suffix in ('.json', '.key'):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
    return name or 'dev-key'


def _cmd_keygen(args):
    if os.path.abspath(args.out).startswith(REPO_ROOT + os.sep):
        raise SystemExit('refusing to write a secret key inside the repository')
    public_key, secret_key = nm.generate_signing_key(args.algorithm)
    key_id = (args.key_id or '').strip() or _default_key_id(args.out)
    _write_json(args.out, {
        'key_id': key_id,
        'algorithm': args.algorithm,
        'public_key': public_key.hex(),
        'secret_key': secret_key.hex(),
    }, args.force, mode=0o600)
    print('wrote %s (%s, mode 0600). Dev key only - never use for production.' %
          (args.out, args.algorithm))


def _cmd_build(args):
    payload = _load_json(args.payload)
    envelope = nm.make_envelope(payload, args.network_id, args.sequence,
                                args.issued_at, args.expires_at, args.min_client_version)
    signatures = []
    keyring = {}
    for path in args.key:
        key = _load_json(path)
        if 'secret_key' not in key:
            raise SystemExit('%s has no secret_key (keyring entries cannot sign)' % path)
        signature = nm.sign_envelope(envelope, key['algorithm'], bytes.fromhex(key['secret_key']))
        signatures.append({'key_id': key['key_id'], 'algorithm': key['algorithm'],
                           'signature': signature.hex()})
        keyring[key['key_id']] = {'algorithm': key['algorithm'], 'public_key': key['public_key']}
    envelope['signatures'] = sorted(signatures, key=lambda s: s['key_id'])
    nm.verify_manifest(envelope, keyring, len(keyring),
                       expected_network_id=args.network_id)
    _write_json(args.out, envelope, args.force)
    print('wrote %s (%d signature(s)). Dev signing only.' % (args.out, len(signatures)))


def _cmd_verify(args):
    envelope = _load_json(args.manifest)
    keyring = _load_json(args.keyring)
    expected_immutable = _load_json(args.expected_immutable) if args.expected_immutable else None
    result = nm.verify_manifest(envelope, keyring, args.threshold,
                                expected_network_id=args.network_id,
                                expected_immutable=expected_immutable,
                                last_sequence=args.last_sequence)
    print('network:      ', envelope['network_id'])
    print('sequence:     ', envelope['sequence'])
    print('valid until:  ', envelope['expires_at'])
    print('signers:      ', ', '.join(sorted(result['signers'])))
    print('manifest hash:', result['manifest_hash'].hex())
    print('operational:  ', ', '.join(sorted(result['operational'])) or '(none)')
    print('consensus:    ', ', '.join(sorted(result['consensus'])) or '(none)')
    print('OK')


def _cmd_show(args):
    envelope = _load_json(args.manifest)
    print('network:      ', envelope.get('network_id'))
    print('sequence:     ', envelope.get('sequence'))
    print('issued:       ', envelope.get('issued_at'))
    print('expires:      ', envelope.get('expires_at'))
    print('manifest hash:', nm.manifest_hash(envelope).hex())
    print('signatures:   ', len(envelope.get('signatures', [])))
    payload = envelope.get('payload', {})
    for section in nm.SECTIONS:
        print('\n[%s]' % section)
        print(json.dumps(payload.get(section, {}), indent=2, sort_keys=True))


def _cmd_diff(args):
    old = _load_json(args.old).get('payload', {})
    new = _load_json(args.new).get('payload', {})
    changes = nm.classify_changes(old, new)
    for section in nm.SECTIONS:
        if not changes[section]:
            continue
        print('[%s]' % section)
        for change in changes[section]:
            print('  %s: %r -> %r' % (change['key'], change['old'], change['new']))
    if not any(changes.values()):
        print('no changes')
        return 0
    if changes[nm.IMMUTABLE]:
        print('\nERROR: immutable changes require a new network, not a manifest update.')
        return 2
    if changes[nm.CONSENSUS]:
        print('\nNOTE: consensus changes take effect at their activation height only.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='qsc-config',
                                     description='Verify and manage signed QSC network manifests.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    verify = subparsers.add_parser('verify', help='verify signatures, freshness and locks')
    verify.add_argument('manifest')
    verify.add_argument('--keyring', required=True)
    verify.add_argument('--threshold', type=int, required=True)
    verify.add_argument('--network-id')
    verify.add_argument('--expected-immutable', help='JSON object of compiled immutable values')
    verify.add_argument('--last-sequence', type=int)
    verify.set_defaults(func=_cmd_verify)

    show = subparsers.add_parser('show', help='print a manifest (does not verify)')
    show.add_argument('manifest')
    show.set_defaults(func=_cmd_show)

    diff = subparsers.add_parser('diff', help='risk-grouped semantic diff')
    diff.add_argument('old')
    diff.add_argument('new')
    diff.set_defaults(func=_cmd_diff)

    keygen = subparsers.add_parser('keygen', help='generate a development signing key')
    keygen.add_argument('--algorithm', choices=nm.SIGNATURE_ALGORITHMS, default='ed25519')
    keygen.add_argument('--key-id', default='',
                        help='default: the output file name, without .key/.json')
    keygen.add_argument('--out', required=True)
    keygen.add_argument('--force', action='store_true')
    keygen.set_defaults(func=_cmd_keygen)

    build = subparsers.add_parser('build', help='build and sign a manifest (development)')
    build.add_argument('--payload', required=True)
    build.add_argument('--network-id', required=True)
    build.add_argument('--sequence', type=int, required=True)
    build.add_argument('--issued-at', required=True)
    build.add_argument('--expires-at', required=True)
    build.add_argument('--min-client-version', default='1.2.0')
    build.add_argument('--key', action='append', required=True)
    build.add_argument('--out', required=True)
    build.add_argument('--force', action='store_true')
    build.set_defaults(func=_cmd_build)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == '__main__':
    sys.exit(main())
