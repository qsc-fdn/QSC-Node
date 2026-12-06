# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from contextlib import ExitStack
from unittest import TestCase

from unittest.mock import Mock, patch

from qsc.core import config
from qsc.core.AddressState import AddressState
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.Miner import Miner
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from tests.misc.helper import get_alice_xmss, get_bob_xmss, set_hard_fork_block_number, set_qrl_dir


class MultiSigExpiryTestCase(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(set_qrl_dir('no_data'))
        stack.enter_context(set_hard_fork_block_number(new_value=1))
        stack.enter_context(patch.object(config.user, 'stale_transaction_threshold', 2))
        stack.enter_context(patch('qsc.core.misc.ntp.getTime', return_value=1526830585))
        # These tests are about mempool expiry, not finality. A block carries a
        # quorum certificate for its parent from the certificate height, so pin
        # that rule out of the way rather than build a validator set here.
        stack.enter_context(patch('qsc.core.pos.CERTIFICATE_ACTIVATION_HEIGHT', 1_000_000))
        stack.enter_context(patch('qsc.core.pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT', 1_000_000))
        self.state = stack.enter_context(State())
        self.alice = get_alice_xmss(4)
        self.bob = get_bob_xmss(4)
        self.tip = 10

        sender = OptimizedAddressState.get_default(self.alice.address)
        sender.pbdata.balance = 1000
        multisig = MultiSigAddressState.create(creation_tx_hash=b'\x01' * 32,
                                               balance=1000,
                                               signatories=[self.alice.address],
                                               weights=[1],
                                               threshold=1,
                                               transaction_hash_count=0)
        self.multisig_address = multisig.address
        AddressState.put_addresses_state(self.state, {sender.address: sender, multisig.address: multisig})

        self.chain_manager = ChainManager(self.state)
        self.chain_manager.validate_state_root = False
        self.chain_manager._last_block = Mock(spec=Block, block_number=self.tip,
                                              headerhash=b'\x02' * 32, timestamp=1728271370)
        self.chain_manager.get_block_by_number = Mock(return_value=Block())
        self.chain_manager.get_block_size_limit = Mock(return_value=1000000)
        self.pool = self.chain_manager.tx_pool
        self.broadcast = Mock()
        self.pool.set_broadcast_tx(self.broadcast)

        self.miner = Miner(self.chain_manager, Mock(), self.bob.address)

    def make_spend(self, expiry, fee=1, nonce=1):
        tx = MultiSigSpend.create(multi_sig_address=self.multisig_address,
                                  addrs_to=[self.bob.address],
                                  amounts=[100],
                                  expiry_block_number=expiry,
                                  fee=fee,
                                  xmss_pk=self.alice.pk)
        # The nonce is part of the signed bytes, so it has to be set before
        # signing; changing it afterwards invalidates the transaction hash.
        tx.pbdata.nonce = nonce
        tx.sign(self.alice)
        return tx

    def mine_next_block(self):
        return self.miner.create_block(self.chain_manager.last_block, 0, self.pool, self.bob.address)

    def check_stale(self):
        self.pool.check_stale_txn(self.chain_manager.new_state_container,
                                  self.chain_manager.update_state_container,
                                  self.chain_manager.height)
