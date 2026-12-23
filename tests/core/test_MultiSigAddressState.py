# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.crypto.qrllib_compat import hstr2bin
from unittest import TestCase

from qsc.core.misc import logger
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from qsc.core.State import State
from tests.misc.helper import set_qsc_dir, get_bob_key, get_alice_key, get_random_key

logger.initialize_default()


class TestMultiSigAddressState(TestCase):
    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    def test_generate_multi_sig_address(self):
        creation_tx_hash = bytes(hstr2bin("5a4c37ef7e5b7cc5a2a58ab730269ed8"
                                          "f4cbf08a005dc3508e31465535e1d6bb"))
        address = MultiSigAddressState.generate_multi_sig_address(creation_tx_hash)
        expected_address = bytes(hstr2bin("1100003674370317e1cac0ca13f896ab5b6472a"
                                          "261ba0d2b2961d3adba1b9060f6e8f7fe2088fb"))
        self.assertEqual(address, expected_address)
        self.assertFalse(OptimizedAddressState.address_is_valid(address))

    def test_address_is_valid(self):
        address = bytes(hstr2bin("110000000000000000000000000000000000000"
                                 "000000000000000000000000000000000000000"))
        self.assertFalse(OptimizedAddressState.address_is_valid(address))

    def test_get_multi_sig_address_state_by_address(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()
        random_key = get_random_key()

        signatories = [alice_key.address, bob_key.address]
        weights = [20, 20]
        threshold = 21
        multi_sig_tx = MultiSigCreate.create(signatories,
                                             weights,
                                             threshold,
                                             0,
                                             random_key.pk)
        multi_sig_tx.sign(random_key)
        multi_sig_address_state = MultiSigAddressState.get_default(multi_sig_tx.txhash,
                                                                   signatories,
                                                                   weights,
                                                                   threshold)
        AddressState.put_address_state(self.state, multi_sig_address_state)
        multi_sig_address_state2 = MultiSigAddressState.get_multi_sig_address_state_by_address(
            self.state._db,
            MultiSigAddressState.generate_multi_sig_address(multi_sig_tx.txhash))

        self.assertEqual(multi_sig_address_state.pbdata, multi_sig_address_state2.pbdata)

    def test_put_multi_sig_addresses_state(self):
        alice_key = get_alice_key()
        bob_key = get_bob_key()
        random_key = get_random_key()

        signatories = [alice_key.address, bob_key.address]
        weights = [20, 20]
        threshold = 21
        multi_sig_tx = MultiSigCreate.create(signatories,
                                             weights,
                                             threshold,
                                             0,
                                             random_key.pk)
        multi_sig_tx.sign(random_key)
        multi_sig_address_state = MultiSigAddressState.get_default(multi_sig_tx.txhash,
                                                                   signatories,
                                                                   weights,
                                                                   threshold)

        multi_sig_addresses_state = {multi_sig_address_state.address: multi_sig_address_state}
        AddressState.put_addresses_state(self.state, multi_sig_addresses_state)

        multi_sig_address_state2 = MultiSigAddressState.get_multi_sig_address_state_by_address(
            self.state._db,
            MultiSigAddressState.generate_multi_sig_address(multi_sig_tx.txhash))
        self.assertEqual(multi_sig_address_state.pbdata, multi_sig_address_state2.pbdata)