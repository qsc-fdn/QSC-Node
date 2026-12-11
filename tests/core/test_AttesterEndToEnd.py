# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""End-to-end attester test on a real chain.

No mocks: a genesis with one bonded validator, proposer-signed blocks, a real
quorum certificate in every block from CERTIFICATE_ACTIVATION_HEIGHT, and an
attester that registers with no coin at all. The test checks that the attester's
vote is recorded, that the quorum still counts only bonded stake, and that the
next block's coinbase credits the attester's empty address.
"""
from unittest import TestCase

from qsc.core import chainid, config, finality, pos
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.genesis_state import compute_genesis_state_root
from qsc.core.misc.helper import parse_qaddress
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.Transaction import Transaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk, certificate_digest
from tests.misc.helper import set_qrl_dir

SHOR = int(config.dev.shor_per_quanta)


class TestAttesterEndToEnd(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()
        self._save_config()

        self.validator = slhdsa.KeyPair.generate('ml_dsa_44')
        self.pos_validators = [{
            'key_id': 'v0',
            'address': 'Q' + self.validator.address.hex(),
            'public_key': self.validator.pk.hex(),
            'algorithm': 'ml_dsa_44',
        }]
        config.user.pos_validators = self.pos_validators
        config.user.pos_enabled = True
        config.user.pos_activation_height = 0
        config.user.pos_signed_activation_height = 0
        config.user.pos_block_interval = 5
        config.user.pos_min_stake = pos.MIN_STAKE
        config.user.pos_attester_fraction = 2000
        config.user.deterministic_block_timestamp = True
        previous_lead = config.dev.block_lead_timestamp
        config.dev.block_lead_timestamp = 3600
        self.addCleanup(setattr, config.dev, 'block_lead_timestamp', previous_lead)

        self.state = State()
        self.chain_manager = ChainManager(self.state)
        self.genesis = self._build_genesis()
        self.assertTrue(self.chain_manager.load(self.genesis))
        # The real vote collector: votes go through on_vote, and the certificate
        # comes out of the same function the miner uses.
        self.finality_manager = finality.FinalityManager(self.chain_manager, {})

    def tearDown(self):
        for name, value in self._previous.items():
            setattr(config.user, name, value)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _save_config(self):
        names = ('pos_validators', 'pos_enabled', 'pos_activation_height',
                 'pos_signed_activation_height', 'pos_block_interval',
                 'pos_min_stake', 'pos_attester_fraction',
                 'deterministic_block_timestamp')
        self._previous = {name: getattr(config.user, name, None) for name in names}

    def _build_genesis(self):
        treasury = slhdsa.KeyPair.generate('ml_dsa_44')
        block = Block.create(config.dev, 0,
                             config.user.genesis_prev_headerhash,
                             config.user.genesis_timestamp,
                             [], treasury.address, None, None)
        block._data.ClearField('genesis_balance')
        max_supply = block._data.genesis_balance.add()
        max_supply.address = b'\x00' * 32
        max_supply.balance = int(config.dev.max_coin_supply * config.dev.shor_per_quanta)
        entry = block._data.genesis_balance.add()
        entry.address = parse_qaddress(self.pos_validators[0]['address'])
        entry.balance = pos.MIN_STAKE + SHOR
        entry.staked_balance = pos.MIN_STAKE
        block.set_state_root(config.dev, compute_genesis_state_root(block))
        return block

    def _sign(self, block):
        block.pbdata.header.proposer_public_key = self.validator.pk
        block.pbdata.header.proposer_signature = pos.sign_header(
            {'algorithm': 'ml_dsa_44', 'public_key': self.validator.pk,
             'secret_key': self.validator.sk},
            block.headerhash, chainid.signing_chain_id(block.block_number))

    def _certificate(self, parent, extra_votes=()):
        """Quorum certificate for ``parent``, as the child block must carry it."""
        if int(parent.block_number) + 1 < int(pos.CERTIFICATE_ACTIVATION_HEIGHT):
            return None
        votes = [finality.make_vote('v0', 'ml_dsa_44', self.validator.sk,
                                    parent.block_number, parent.headerhash)]
        votes.extend(extra_votes)
        for vote in votes:
            self.finality_manager.on_vote(vote)
        cert = self.finality_manager.certificate(parent.block_number,
                                                bytes(parent.headerhash))
        self.assertIsNotNone(cert)
        return finality.encode_certificate(cert)

    def _mine(self, parent, transactions=(), extra_votes=()):
        number = int(parent.block_number) + 1
        proposer = pos.proposer_for(self.chain_manager, number, parent.headerhash)
        self.assertIsNotNone(proposer)
        certificate = self._certificate(parent, extra_votes)
        reward_total = int(BlockHeader.block_reward_calc(
            number, config.dev, self.chain_manager.total_coin_supply))
        rewards = self.chain_manager.expected_coinbase_rewards(
            parent, reward_total, certificate or b'')
        block = Block.create(config.dev, number, parent.headerhash, parent.timestamp,
                             list(transactions), proposer.address, None, None,
                             base_fee=0, coinbase_rewards=rewards,
                             total_coin_supply=self.chain_manager.total_coin_supply)
        if certificate is not None:
            block.pbdata.pos_certificate = certificate
            block.pbdata.header.certificate_digest = certificate_digest(certificate)
        block.set_state_root(config.dev,
                             self.chain_manager.compute_block_state_root(block))
        self._sign(block)
        return block

    def test_zero_balance_attester_earns(self):
        attester = slhdsa.KeyPair.generate('ml_dsa_44')
        attester_address = address_from_pk(attester.pk)
        self.assertEqual(0, self.chain_manager.get_optimized_address_state(
            attester_address).balance)

        block = self._mine(self.genesis)
        self.assertTrue(block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(block))

        # The key holds no coin: registration must still pass and post nothing.
        # The bonded validator vouches for it, which is what lets a free key on
        # this chain exist at all.
        tx = RegisterValidatorTransaction.create(attester.pk, 'ml_dsa_44', 'att', 0,
                                                attester_only=True,
                                                voucher_key_id='v0')
        tx._data.nonce = 1
        tx.sign(attester)
        block = self._mine(block, transactions=[tx])
        self.assertTrue(block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(block))
        self.assertEqual(0, self.chain_manager.get_optimized_address_state(
            attester_address).balance)
        self.assertEqual(0, self.chain_manager.get_staked_balance_at(
            block.block_number, attester_address))

        # The attester signs the next block, and the child of that block pays it.
        signed = self._mine(block)
        self.assertTrue(signed.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(signed))
        vote = finality.make_vote('att', 'ml_dsa_44', attester.sk,
                                  signed.block_number, signed.headerhash)
        paid = self._mine(signed, extra_votes=[vote])
        self.assertTrue(paid.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(paid))

        coinbase = Transaction.from_pbdata(paid.transactions[0])
        entries = [entry for entry in coinbase.rewards
                   if entry[0] == attester_address]
        self.assertEqual(1, len(entries))
        _, amount, payout, stake = entries[0]
        self.assertGreater(amount, 0)
        # The share accrues in the pending pool: nothing is paid out and nothing
        # is staked below the bond. It is not spendable, so the balance stays 0.
        self.assertEqual((0, 0), (payout, stake))
        state = self.chain_manager.get_optimized_address_state(attester_address)
        self.assertEqual(0, state.balance)
        self.assertEqual(amount, state.pending_reward)
        self.assertEqual(0, state.staked_balance)
        pool = int(paid.blockheader.block_reward) * int(pos.ATTESTER_FRACTION_BPS) // 10000
        self.assertEqual(int(pos.attester_only_split(pool)[1]), amount)
        # The attester vote added no weight: the bonded set alone certifies.
        self.assertNotIn('att', self.chain_manager.certificate_signers(
            bytes(signed.prev_headerhash))[1])
