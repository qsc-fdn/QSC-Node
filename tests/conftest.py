#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
    Dummy conftest.py for qsc.

    If you don't know what this is for, just leave it empty.
    Read more about conftest.py under:
    https://pytest.org/latest/plugins.html
"""

# noinspection PyUnresolvedReferences,PyPackageRequirements
import pytest  # noqa

@pytest.fixture(autouse=True)
def _legacy_tx_signing_for_existing_vectors():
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
