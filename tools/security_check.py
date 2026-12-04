#!/usr/bin/env python3
"""Check node deployment hygiene without starting the node."""
import argparse
import os
import stat

from qsc.core import config
from qsc.core.config import ConfigError
from qsc.core.security import validate_api_security, warn_if_mixed_p2p


def check_file_permissions(qsc_dir):
    issues = []
    for name in ('genesis_keys.json', 'p2p_identity.json', 'wallet.json'):
        path = os.path.join(qsc_dir, name)
        if not os.path.isfile(path) or os.name == 'nt':
            continue
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            issues.append('%s has unsafe mode %04o (expected 0600)' % (path, mode))
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qrldir', default=os.path.expanduser('~/.qsc'))
    args = parser.parse_args(argv)
    qsc_dir = os.path.expanduser(args.qrldir)
    config.user.qsc_dir = qsc_dir
    try:
        config.user.load_yaml(config.user.config_path)
    except ConfigError as exc:
        print('FAIL configuration: %s' % exc)
        return 1

    errors = validate_api_security(config.user) + check_file_permissions(qsc_dir)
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
