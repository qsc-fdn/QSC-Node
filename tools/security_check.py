#!/usr/bin/env python3
"""Check node deployment hygiene without starting the node."""
import argparse
import json
import os
import stat

from qsc.core import config
from qsc.core.config import ConfigError
from qsc.core.security import validate_api_security, warn_if_mixed_p2p


def check_file_permissions(qsc_dir):
    issues = []
    for name in ('genesis_keys.json', 'p2p_identity.json', 'wallet.json', 'walletd.json'):
        path = os.path.join(qsc_dir, name)
        if not os.path.isfile(path) or os.name == 'nt':
            continue
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            issues.append('%s has unsafe mode %04o (expected 0600)' % (path, mode))
    return issues


def check_premine_key_layout(qsc_dir):
    """Premine keys belong one per file, never all in one file.

    A single file that can sign as the treasury and every founder is a single
    theft or a single leaked backup away from moving the whole premine, which is
    exactly what happened once already.
    """
    issues = []
    for name in ('genesis_keys.json', 'testnet_genesis_keys.json'):
        path = os.path.join(qsc_dir, name)
        if os.path.isfile(path):
            try:
                with open(path) as f:
                    data = json.load(f)
            except (OSError, ValueError) as error:
                issues.append('%s is not readable JSON: %s' % (path, error))
                data = {}
            records = [data.get('treasury') or {}] + list(data.get('founders') or [])
            if any('sk' in record or 'secret_key' in record
                   for record in records if isinstance(record, dict)):
                issues.append('%s holds the secret keys of the whole premine; split it '
                              'into one file per key (mode 0600)' % path)
        secrets_dir = path + '.d'
        if os.name == 'nt' or not os.path.isdir(secrets_dir):
            continue
        mode = stat.S_IMODE(os.stat(secrets_dir).st_mode)
        if mode & 0o077:
            issues.append('%s has unsafe mode %04o (expected 0700)' % (secrets_dir, mode))
        for entry in sorted(os.listdir(secrets_dir)):
            file_path = os.path.join(secrets_dir, entry)
            if not os.path.isfile(file_path):
                continue
            file_mode = stat.S_IMODE(os.stat(file_path).st_mode)
            if file_mode & 0o077:
                issues.append('%s has unsafe mode %04o (expected 0600)' % (file_path, file_mode))
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qscdir', default=os.path.expanduser('~/.qsc'))
    args = parser.parse_args(argv)
    qsc_dir = os.path.expanduser(args.qscdir)
    config.user.qsc_dir = qsc_dir
    try:
        config.user.load_yaml(config.user.config_path)
    except ConfigError as exc:
        print('FAIL configuration: %s' % exc)
        return 1

    errors = (validate_api_security(config.user) + check_file_permissions(qsc_dir) +
              check_premine_key_layout(qsc_dir))
    warnings = warn_if_mixed_p2p(config.user)
    for warning in warnings:
        print('WARN %s' % warning)
    for error in errors:
        print('FAIL %s' % error)
    if errors:
        return 1
    print('OK deployment security checks passed for %s' % qsc_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
