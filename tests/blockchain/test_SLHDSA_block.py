# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import chainid, config, pos
from qsc.core.Block import Block
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa
from tests.blockchain.MockedBlockchain import MockedBlockchain
from tests.misc.helper import get_bob_xmss


class TestSLHDSABlock(TestCase):
    def test_block_with_slhdsa_transaction(self):
        with MockedBlockchain.create(1) as mock_blockchain:
            chain_manager = mock_blockchain.qrlnode._chain_manager
            state = chain_manager._state

            alice = slhdsa.KeyPair.generate()
            bob = get_bob_xmss()

            alice_state = OptimizedAddressState.get_default(alice.address)
            alice_state.pbdata.balance = 1000
            bob_state = OptimizedAddressState.get_default(bob.address)
            OptimizedAddressState.put_optimized_addresses_state(
                state, {alice.address: alice_state, bob.address: bob_state})

            tx = TransferTransaction.create(addrs_to=[bob.address],
                                            amounts=[100],
                                            message_data=None,
                                            fee=1,
                                            xmss_pk=alice.pk)
            tx._data.nonce = 1
            tx.sign(alice)

            prev = chain_manager.last_block
            block = Block.create(dev_config=config.dev,
                                 block_number=prev.block_number + 1,
                                 prev_headerhash=prev.headerhash,
                                 prev_timestamp=prev.timestamp,
                                 transactions=[tx],
                                 miner_address=mock_blockchain.alice_xmss.address,
                                 seed_height=0,
                                 seed_hash=None)

            # Post-PoW a block carries a PoS proposer signature. This fixture
            # applies the block directly (without Block.validate), so the signer
            # is not checked against a registry here.
            proposer = slhdsa.KeyPair.generate('ml_dsa_44')

            block.pbdata.header.proposer_public_key = proposer.pk
            block.pbdata.header.proposer_algorithm = 'ml_dsa_44'
            block.pbdata.header.proposer_signature = pos.sign_header(
                {'algorithm': 'ml_dsa_44',
                 'public_key': proposer.pk,
                 'secret_key': proposer.sk},
                block.headerhash,
                chainid.signing_chain_id(block.block_number))

            self.assertTrue(mock_blockchain.add_block(block))

            alice_after = OptimizedAddressState.get_optimized_address_state(state, alice.address)
            bob_after = OptimizedAddressState.get_optimized_address_state(state, bob.address)
            self.assertEqual(1000 - 101, alice_after.balance)
            self.assertEqual(100, bob_after.balance)
            self.assertEqual(1, alice_after.nonce)
