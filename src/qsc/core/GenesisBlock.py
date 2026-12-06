# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os

import yaml
import simplejson as json
from google.protobuf.json_format import Parse

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.Singleton import Singleton
from qsc.core.misc import logger
from qsc.generated import qsc_pb2

# Genesis data is part of the network, not local configuration. Tests and
# benchmark fixtures may still load a small custom genesis, but only after
# explicitly opting in through this in-process switch.
_CUSTOM_GENESIS_ALLOWED = False


def _load_block_file(path):
    """Parse a genesis block file.

    The packaged mainnet genesis ships as a serialized ``qsc.Block``
    (``genesis.pb``) so the allocation and the bootstrap validator bonds are not
    distributed as human-readable data. YAML is still accepted for test
    fixtures, tools and a ``<qsc_dir>`` override.
    """
    block = qsc_pb2.Block()
    try:
        if path.endswith('.pb'):
            with open(path, 'rb') as f:
                block.ParseFromString(f.read())
        else:
            with open(path) as f:
                Parse(json.dumps(yaml.safe_load(f)), block)
    except Exception as exc:
        raise ValueError('cannot parse genesis file %s: %s' % (path, exc))
    return block


def _canonical_genesis(path):
    return _load_block_file(path).SerializeToString(deterministic=True)


def _packaged_path(package_directory, network_type):
    if network_type == 'testnet':
        return os.path.normpath(os.path.join(package_directory, '..', 'network',
                                             'testnet', 'genesis.yml'))
    return os.path.join(package_directory, 'genesis.pb')


class GenesisBlock(Block, metaclass=Singleton):
    @classmethod
    def allow_custom_genesis(cls, allowed=True):
        """Allow a qsc_dir genesis override (tests and benchmark fixtures only)."""
        global _CUSTOM_GENESIS_ALLOWED
        _CUSTOM_GENESIS_ALLOWED = bool(allowed)

    @classmethod
    def custom_genesis_allowed(cls):
        return _CUSTOM_GENESIS_ALLOWED

    def __init__(self):
        package_directory = os.path.dirname(os.path.abspath(__file__))
        # A ``<qsc_dir>/genesis.pb`` (serialized) takes precedence over the
        # legacy YAML name; both are operator/test overrides, not network data.
        user_pb_path = os.path.join(config.user.qsc_dir, 'genesis.pb')
        user_yaml_path = os.path.join(config.user.qsc_dir, 'genesis.yml')
        user_path = user_pb_path if os.path.isfile(user_pb_path) else user_yaml_path
        testnet_path = _packaged_path(package_directory, 'testnet')

        network_type = getattr(config.user, 'network_type', None)
        if network_type not in ('mainnet', 'testnet'):
            network_type = 'mainnet'
            # Tools that open an existing testnet data directory do not run
            # through main(), so infer the network from an unmodified genesis.
            if os.path.isfile(user_path) and os.path.isfile(testnet_path):
                if _canonical_genesis(user_path) == _canonical_genesis(testnet_path):
                    network_type = 'testnet'

        packaged_path = _packaged_path(package_directory, network_type)

        if not os.path.isfile(packaged_path) and not os.path.isfile(user_path):
            # Genesis data is not distributed with the node. Bootstrap it from a
            # peer; ``fetch_genesis_block`` authenticates the block against the
            # pinned hash and state root before anything is written.
            user_path = self._bootstrap_from_peers(network_type)

        if _CUSTOM_GENESIS_ALLOWED and os.path.isfile(user_path):
            genesis_path = user_path
            logger.warning('Using custom genesis %s (test/development only)', user_path)
        else:
            if os.path.isfile(user_path) and os.path.isfile(packaged_path):
                if _canonical_genesis(user_path) != _canonical_genesis(packaged_path):
                    raise ValueError(
                        'refusing to load a modified genesis file: %s does not match the '
                        'packaged %s genesis. Genesis data is fixed by the network; '
                        'remove or restore the file.' % (user_path, network_type))
            # Without a packaged genesis the cached/fetched copy in qsc_dir is
            # the block; the pinned hash below is what authenticates it.
            genesis_path = packaged_path if os.path.isfile(packaged_path) else user_path

        logger.info('-> genesis file: %s', genesis_path)
        super(GenesisBlock, self).__init__(_load_block_file(genesis_path))

        if not _CUSTOM_GENESIS_ALLOWED:
            expected = config.genesis_header_hashes.get(network_type)
            if expected is not None:
                stored = bytes(self.headerhash)
                computed = bytes(self.blockheader.generate_headerhash(config.dev))
                if stored != expected or computed != expected:
                    raise ValueError(
                        'refusing to start: %s genesis does not match the pinned release '
                        'hash (stored=%s computed=%s expected=%s)'
                        % (network_type, stored.hex(), computed.hex(), expected.hex()))

    @staticmethod
    def _bootstrap_from_peers(network_type: str) -> str:
        """Fetch block 0 from a peer, verify it and cache it in ``qsc_dir``."""
        from qsc.core.genesis_fetch import (GenesisFetchError, cache_genesis_block,
                                            fetch_genesis_block)

        if not getattr(config.user, 'genesis_from_peers', True):
            raise ValueError('no %s genesis available and genesis_from_peers is disabled; '
                             'provide <qsc_dir>/genesis.pb' % network_type)
        peers = list(getattr(config.user, 'genesis_peers', None) or
                     getattr(config.user, 'peer_list', None) or [])
        try:
            block = fetch_genesis_block(
                peers,
                timeout=float(getattr(config.user, 'genesis_fetch_timeout', 30.0)),
                network_type=network_type)
        except GenesisFetchError as exc:
            raise ValueError('cannot load the %s genesis: %s' % (network_type, exc))
        return cache_genesis_block(block, os.path.join(config.user.qsc_dir, 'genesis.pb'))

    @property
    def transactions(self):
        return self._data.transactions

    @property
    def genesis_balance(self):
        return self._data.genesis_balance
