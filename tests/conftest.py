#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
    Dummy conftest.py for qsc.

    If you don't know what this is for, just leave it empty.
    Read more about conftest.py under:
    https://pytest.org/latest/plugins.html
"""

# noinspection PyUnresolvedReferences,PyPackageRequirements
import os
import shutil
import tempfile

import pytest  # noqa


@pytest.fixture(autouse=True, scope='session')
def _packaged_genesis_fixture():
    """Tests supply the genesis block; release builds ship none.

    The production path bootstraps block 0 from a peer, which a hermetic test
    run cannot do, so the packaged mainnet genesis is pointed at the checked-in
    fixture for the duration of the session. The data directory is redirected to
    an empty temporary one too: otherwise a developer's own ``~/.qsc`` genesis
    decides whether the suite loads a block at all.
    """
    from qsc.core import GenesisBlock as genesis_block_module
    from qsc.core import config

    fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'data', 'core', 'genesis.yml')
    original = genesis_block_module._packaged_path

    def patched(package_directory, network_type):
        if network_type == 'mainnet':
            return fixture
        return original(package_directory, network_type)

    genesis_block_module._packaged_path = patched
    home_dir = tempfile.mkdtemp(prefix='qsc-test-home-')
    previous_qsc_dir = config.user.qsc_dir
    config.user.qsc_dir = home_dir
    try:
        yield
    finally:
        config.user.qsc_dir = previous_qsc_dir
        genesis_block_module._packaged_path = original
        shutil.rmtree(home_dir, ignore_errors=True)


@pytest.fixture(autouse=True)
def _legacy_tx_signing_for_existing_vectors():
    """Existing transaction test vectors predate the signing-domain change."""
    from qsc.core import config
    previous = getattr(config.user, 'tx_signing_domain_enabled', True)
    config.user.tx_signing_domain_enabled = False
    yield
    config.user.tx_signing_domain_enabled = previous





@pytest.fixture(autouse=True)
def _disable_tail_emission_for_existing_vectors():
    from qsc.core import config

    original_create = config.DevConfig.create

    def _create_without_tail(*args, **kwargs):
        dev_config = original_create(*args, **kwargs)
        dev_config.pbdata.chain.tail_emission_rate = 0
        return dev_config

    previous = config.dev.pbdata.chain.tail_emission_rate
    config.dev.pbdata.chain.tail_emission_rate = 0
    config.DevConfig.create = staticmethod(_create_without_tail)
    try:
        yield
    finally:
        config.DevConfig.create = staticmethod(original_create)
        config.dev.pbdata.chain.tail_emission_rate = previous
