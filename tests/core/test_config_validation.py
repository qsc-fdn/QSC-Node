# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

import yaml

from qsc.core import config
from qsc.core.config import ConfigError, validate_config_values


class TestConfigValidation(TestCase):
    def setUp(self):
        self.defaults = dict(config.user.__dict__)

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config_values({'unknown_setting': 1}, self.defaults)

    def test_wrong_boolean_type_is_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config_values({'mining_enabled': 'sometimes'}, self.defaults)

    def test_numeric_string_is_coerced(self):
        result = validate_config_values({'public_api_port': '19009'}, self.defaults)
        self.assertEqual(19009, result['public_api_port'])

    def test_port_range_is_validated(self):
        with self.assertRaises(ConfigError):
            validate_config_values({'public_api_port': 70000}, self.defaults)

    def test_peer_hostname_is_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config_values({'peer_list': ['seed.example.net:19001']}, self.defaults)

    def test_peer_ip_and_port_are_accepted(self):
        result = validate_config_values({'peer_list': ['203.0.113.10:19001', '198.51.100.11']},
                                        self.defaults)
        self.assertEqual(2, len(result['peer_list']))

    def test_pq_required_requires_pq_enabled(self):
        with self.assertRaises(ConfigError):
            validate_config_values({'p2p_pq_enabled': False, 'p2p_pq_required': True},
                                   self.defaults)

    def test_pq_transport_is_required_by_default(self):
        self.assertTrue(self.defaults['p2p_pq_enabled'])
        self.assertTrue(self.defaults['p2p_pq_required'])

    def test_empty_mappings_and_lists_are_normalized(self):
        result = validate_config_values({'p2p_pq_pins': None, 'peer_list': None}, self.defaults)
        self.assertEqual({}, result['p2p_pq_pins'])
        self.assertEqual([], result['peer_list'])

    def test_testnet_and_production_examples_validate(self):
        for path in ('src/qsc/network/testnet/config.yml',
                     'deploy/config.production.yml'):
            with open(path) as f:
                data = yaml.safe_load(f)
            validate_config_values(data, self.defaults)
