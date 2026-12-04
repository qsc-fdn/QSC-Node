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


def _canonical_genesis(path):
    with open(path) as f:
        return json.dumps(yaml.safe_load(f), sort_keys=True)


def _packaged_path(package_directory, network_type):
    if network_type == 'testnet':
        return os.path.normpath(os.path.join(package_directory, '..', 'network',
                                             'testnet', 'genesis.yml'))
    return os.path.join(package_directory, 'genesis.yml')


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
        user_path = os.path.join(config.user.qsc_dir, 'genesis.yml')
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

        if _CUSTOM_GENESIS_ALLOWED and os.path.isfile(user_path):
            genesis_path = user_path
            logger.warning('Using custom genesis %s (test/development only)', user_path)
        else:
            if os.path.isfile(user_path):
                if _canonical_genesis(user_path) != _canonical_genesis(packaged_path):
                    raise ValueError(
                        'refusing to load a modified genesis file: %s does not match the '
                        'packaged %s genesis. Genesis data is fixed by the network; '
                        'remove or restore the file.' % (user_path, network_type))
            genesis_path = packaged_path

        logger.info('-> genesis file: %s', genesis_path)
        with open(genesis_path) as f:
            genesisBlock_json = json.dumps(yaml.safe_load(f))

        tmp_block = qsc_pb2.Block()
        Parse(genesisBlock_json, tmp_block)
        super(GenesisBlock, self).__init__(tmp_block)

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

    @property
    def transactions(self):
        return self._data.transactions

    @property
    def genesis_balance(self):
        return self._data.genesis_balance
