from unittest import TestCase

from unittest.mock import Mock

from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.ChainManager import ChainManager
from tests.misc.helper import get_alice_xmss, get_bob_xmss, set_qrl_dir

logger.initialize_default()


class TestTransferTokenTransactionStateChanges(TestCase):
    def setUp(self):
        with set_qrl_dir('no_data'):
            self.state = State()

        self.alice = get_alice_xmss()
        self.bob = get_bob_xmss()

        alice_address_state = OptimizedAddressState.get_default(self.alice.address)
        alice_address_state.pbdata.balance = 100
        self.addresses_state = {
            self.alice.address: alice_address_state,
            self.bob.address: OptimizedAddressState.get_default(self.bob.address)
        }

        self.params = {
            "token_txhash": b'0' * 32,
            "addrs_to": [self.bob.address],
            "amounts": [100],
            "fee": 1,
            "xmss_pk": self.alice.pk
        }

        self.unused_chain_manager_mock = Mock(autospec=ChainManager, name='unused ChainManager')







