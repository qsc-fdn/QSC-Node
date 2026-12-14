# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import socket
from unittest import TestCase
import unittest
from unittest.mock import patch

from qsc.core import pos
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.qrlnode import QRLNode
from qsc.run_node import (DEFAULT_CHECKPOINTS, SEED_PEERS, SEED_TRUSTED,
                          is_public_address, node_config, public_ip)
from qsc.generated import qsc_pb2


class _Chain:
    """Minimal chain manager for the registry checks."""

    def __init__(self, registry=None, staked=0, slashed=False):
        self.registry = registry if registry is not None else qsc_pb2.ValidatorRegistry()
        self.staked = staked
        self.pos_state = None

    def get_validator_registry(self):
        return self.registry

    def get_staked_balance(self, address):
        return self.staked

    def set_pos_state(self, state):
        self.pos_state = state


class _Node:
    def __init__(self, chain):
        self._chain_manager = chain


def _registry(ip=b'', slashed=False):
    registry = qsc_pb2.ValidatorRegistry()
    entry = registry.entries.add()
    entry.address = b'\x01' * 32
    entry.public_key = b'\x02' * 32
    entry.algorithm = 'ml_dsa_44'
    entry.key_id = 'validator-x'
    entry.slashed = slashed
    entry.ip = ip
    return registry


def _packed(ip):
    family = socket.AF_INET6 if ':' in ip else socket.AF_INET
    return socket.inet_pton(family, ip)


class TestRegistryClaimTrust(TestCase):
    def _factory(self, chain):
        factory = P2PFactory.__new__(P2PFactory)
        factory._qsc_node = _Node(chain) if chain is not None else None
        return factory

    def test_claimed_and_bonded_is_trusted(self):
        chain = _Chain(_registry(_packed('203.0.113.9')), staked=pos.MIN_STAKE)
        self.assertTrue(self._factory(chain).pq_trusted_by_registry_claim('203.0.113.9'))

    def test_ipv6_claim_is_trusted(self):
        ip = '2001:db8::9'
        chain = _Chain(_registry(_packed(ip)), staked=pos.MIN_STAKE)
        self.assertTrue(self._factory(chain).pq_trusted_by_registry_claim(ip))

    def test_unclaimed_address_is_not_trusted(self):
        chain = _Chain(_registry(_packed('203.0.113.9')), staked=pos.MIN_STAKE)
        self.assertFalse(self._factory(chain).pq_trusted_by_registry_claim('203.0.113.10'))

    def test_attester_claim_without_stake_is_trusted(self):
        # A free attester holds no bond; its claimed address still names it.
        chain = _Chain(_registry(_packed('203.0.113.9')), staked=0)
        self.assertTrue(self._factory(chain).pq_trusted_by_registry_claim('203.0.113.9'))

    def test_deregistered_claim_is_not_trusted(self):
        registry = _registry(_packed('203.0.113.9'))
        registry.entries[0].deregistered_height = 100
        chain = _Chain(registry, staked=pos.MIN_STAKE)
        self.assertFalse(self._factory(chain).pq_trusted_by_registry_claim('203.0.113.9'))

    def test_slashed_claim_is_not_trusted(self):
        chain = _Chain(_registry(_packed('203.0.113.9'), slashed=True), staked=pos.MIN_STAKE)
        self.assertFalse(self._factory(chain).pq_trusted_by_registry_claim('203.0.113.9'))

    def test_no_chain_manager_is_not_trusted(self):
        self.assertFalse(self._factory(None).pq_trusted_by_registry_claim('203.0.113.9'))

    def test_bad_address_is_not_trusted(self):
        chain = _Chain(_registry(_packed('203.0.113.9')), staked=pos.MIN_STAKE)
        self.assertFalse(self._factory(chain).pq_trusted_by_registry_claim('not-an-ip'))


class TestFinalityWithoutKeyring(TestCase):
    def _node(self, chain):
        node = QRLNode.__new__(QRLNode)
        node._chain_manager = chain
        node._finality_keyring = {}
        node._finality_key = None
        node._block_processor = None
        node._p2pfactory = None
        return node

    def test_manager_starts_from_registry(self):
        node = self._node(_Chain(_registry(_packed('203.0.113.9')), staked=pos.MIN_STAKE))
        node._init_finality_manager()
        self.assertIsNotNone(node.finality_manager)
        self.assertEqual(node.finality_manager.threshold, 1)

    def test_empty_registry_keeps_finality_off(self):
        node = self._node(_Chain())
        node._init_finality_manager()
        self.assertIsNone(getattr(node, 'finality_manager', None))

    def test_no_chain_manager_keeps_finality_off(self):
        node = self._node(None)
        node._init_finality_manager()
        self.assertIsNone(getattr(node, 'finality_manager', None))


class TestPublicAddress(unittest.TestCase):
    def test_public_addresses(self):
        self.assertTrue(is_public_address('8.8.8.8'))
        self.assertTrue(is_public_address('2606:4700::1111'))

    def test_private_and_invalid_addresses(self):
        for text in ('10.0.0.1', '192.168.1.5', '127.0.0.1', 'not-an-ip', ''):
            self.assertFalse(is_public_address(text), text)

    def test_override_wins(self):
        with patch.dict(os.environ, {'QSC_PUBLIC_IP': '93.184.216.34'}):
            self.assertEqual(public_ip(), '93.184.216.34')

    def test_echo_service_is_used_behind_nat(self):
        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, _limit):
                return b'93.184.216.34\n'
        env = {key: value for key, value in os.environ.items() if key != 'QSC_PUBLIC_IP'}
        with patch.dict(os.environ, env, clear=True), \
                patch('qsc.run_node.socket.socket') as socket_factory, \
                patch('qsc.run_node.urllib.request.urlopen', return_value=_Response()):
            socket_factory.return_value.connect.side_effect = OSError
            self.assertEqual(public_ip(), '93.184.216.34')

    def test_no_address_found(self):
        env = {key: value for key, value in os.environ.items() if key != 'QSC_PUBLIC_IP'}
        with patch.dict(os.environ, env, clear=True), \
                patch('qsc.run_node.socket.socket') as socket_factory, \
                patch('qsc.run_node.urllib.request.urlopen', side_effect=OSError):
            socket_factory.return_value.connect.side_effect = OSError
            self.assertEqual(public_ip(), '')


class TestJoinDefaults(TestCase):
    def _config(self, **kwargs):
        return node_config('attester', 'attester-1', '/tmp/k.json', '', ['p:1'],
                           19501, 19509, 'Qaddr', **kwargs)

    def test_default_config_uses_seeds_trust_and_checkpoint(self):
        config = self._config(default_peers=True)
        self.assertEqual(config['peer_list'], ['p:1'])
        self.assertTrue(config['p2p_pq_trust_registry_claims'])
        self.assertTrue(config['p2p_pq_require_trusted'])
        self.assertEqual(sorted(config['p2p_pq_trusted_identities']), sorted(SEED_TRUSTED))
        self.assertEqual(config['manifest_checkpoints'], [dict(item) for item in DEFAULT_CHECKPOINTS])

    def test_explicit_peers_skip_mainnet_defaults(self):
        config = self._config(default_peers=False)
        self.assertNotIn('manifest_checkpoints', config)
        self.assertNotIn('p2p_pq_trusted_identities', config)
        self.assertNotIn('p2p_pq_require_trusted', config)
        self.assertTrue(config['p2p_pq_trust_registry_claims'])

    def test_seed_peers_are_reachable_addresses(self):
        self.assertTrue(SEED_PEERS)
        for peer in SEED_PEERS:
            host, port = peer.rsplit(':', 1)
            self.assertTrue(is_public_address(host))
            self.assertEqual(int(port), 19001)
        for fingerprint in SEED_TRUSTED:
            self.assertEqual(len(fingerprint), 64)

    def test_a_second_run_without_name_reuses_the_key_and_home(self):
        import tempfile
        from qsc import run_node
        with tempfile.TemporaryDirectory() as base:
            args = run_node.build_parser().parse_args(
                ['--role', 'validator', '--no-start'])
            with patch.dict(os.environ, {'QSC_NET_DIR': base}):
                self.assertEqual(0, run_node.run(args))
                home = os.path.join(base, 'validator-1')
                key_path = os.path.join(home, 'validator-1.json')
                with open(key_path) as key_file:
                    first_key = key_file.read()
                self.assertEqual(0, run_node.run(args))
                self.assertFalse(os.path.exists(os.path.join(base, 'validator-2')))
                with open(key_path) as key_file:
                    self.assertEqual(first_key, key_file.read())
