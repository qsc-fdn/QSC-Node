from unittest import TestCase


from qsc.core.State import State
from qsc.core.misc import logger
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from tests.misc.helper import get_alice_xmss, get_bob_xmss, set_qrl_dir

logger.initialize_default()


class TestMultiSigCreate(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestMultiSigCreate, self).__init__(*args, **kwargs)
        with set_qrl_dir('no_data'):
            self.state = State()

        self.alice = get_alice_xmss()
        self.bob = get_bob_xmss()
        self.random = get_alice_xmss(4)
        self.random_signer = get_bob_xmss(4)
        self.signatories = [self.alice.address, self.bob.address, self.random.address]
        self.weights = [20, 30, 10]
        self.threshold = 30








    def test_apply_multi_sig_create_txn2(self):
        """
        Features Tested
        - Multi Sig Create txn with duplicate signatories

        Expectation
        - It should result into custom validation error throwing ValueError exception
        :return:
        """
        addresses_state = {
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
            self.bob.address: OptimizedAddressState.get_default(self.bob.address),
            self.random.address: OptimizedAddressState.get_default(self.random.address),
            self.random_signer.address: OptimizedAddressState.get_default(self.random_signer.address),
        }
        addresses_state[self.random_signer.address].pbdata.balance = 200
        modified_signatories = list(self.signatories)
        modified_weights = list(self.weights)

        # Appending bob as signatory second time
        modified_signatories.append(self.bob.address)
        modified_weights.append(2)

        tx = None
        with self.assertRaises(ValueError):
            tx = MultiSigCreate.create(modified_signatories,
                                       modified_weights,
                                       self.threshold,
                                       1,
                                       self.random_signer.pk)
        self.assertIsNone(tx)



