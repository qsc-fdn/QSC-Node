# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""End-to-end PoS integration tests.

Boots an in-memory PoS chain from a genesis block whose validator registry is
seeded from ``pos_validators``, then exercises the full lifecycle: deterministic
proposer rotation, signed block production/validation, mid-chain validator
registration and the two-mode reward allocation.
"""
from unittest import TestCase
from unittest.mock import patch

from qsc.core import chainid, config, delegation, finality, pos
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.genesis_state import compute_genesis_state_root
from qsc.core.state_snapshot import export_snapshot, verify_snapshot
from qsc.core.timelock import find as timelock_record
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.CreateTimelockTransaction import CreateTimelockTransaction
from qsc.core.txs.DelegateTransaction import DelegateTransaction
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.core.misc.helper import parse_qaddress
from tests.misc.helper import set_qrl_dir

SHOR = int(config.dev.shor_per_quanta)


class TestPoSIntegration(TestCase):
    NUM_VALIDATORS = 3

    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()

        self._save_config()
        self.validator_keys = [slhdsa.KeyPair.generate('ml_dsa_44')
                               for _ in range(self.NUM_VALIDATORS)]
        # Funded but unregistered; test_mid_chain_validator_join registers it.
        self.joiner = slhdsa.KeyPair.generate('ml_dsa_44')
        self.pos_validators = [
            {'key_id': 'v%d' % i,
             'address': 'Q' + key.address.hex(),
             'public_key': key.pk.hex(),
             'algorithm': 'ml_dsa_44'}
            for i, key in enumerate(self.validator_keys)
        ]
        self.key_by_id = {v['key_id']: key
                          for v, key in zip(self.pos_validators, self.validator_keys)}

        config.user.pos_validators = self.pos_validators
        config.user.pos_enabled = True
        config.user.pos_activation_height = 0
        config.user.pos_signed_activation_height = 0
        config.user.pos_block_interval = 5
        config.user.pos_min_stake = pos.MIN_STAKE
        config.user.pos_attester_fraction = 2000
        # Many blocks are produced within one wall-clock second, so timestamps
        # must be derived from the parent instead of NTP.
        config.user.deterministic_block_timestamp = True
        previous_lead = config.dev.block_lead_timestamp
        config.dev.block_lead_timestamp = 3600
        self.addCleanup(setattr, config.dev, 'block_lead_timestamp', previous_lead)

        # These tests are about proposer selection, delegation, liveness and
        # timelocks, not finality. From the certificate height every block must
        # carry a quorum certificate for its parent, which needs a live bonded
        # set to vote; pin the rule out of the way and let
        # test_Hardening.TestFinalityCertificate cover certificates themselves.
        for name in ('CERTIFICATE_ACTIVATION_HEIGHT', 'CERTIFICATE_DIGEST_ACTIVATION_HEIGHT'):
            patcher = patch.object(pos, name, 1_000_000)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.state = State()
        self.chain_manager = ChainManager(self.state)
        self.genesis = self._build_genesis()
        self.assertTrue(self.chain_manager.load(self.genesis))

    def tearDown(self):
        self._restore_config()
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _save_config(self):
        self._prev = {
            'pos_validators': getattr(config.user, 'pos_validators', []),
            'pos_enabled': getattr(config.user, 'pos_enabled', False),
            'pos_activation_height': getattr(config.user, 'pos_activation_height', 0),
            'pos_signed_activation_height': getattr(config.user, 'pos_signed_activation_height', 0),
            'pos_block_interval': getattr(config.user, 'pos_block_interval', 60),
            'pos_min_stake': getattr(config.user, 'pos_min_stake', 0),
            'pos_attester_fraction': getattr(config.user, 'pos_attester_fraction', 0),
            'deterministic_block_timestamp': getattr(config.user, 'deterministic_block_timestamp', False),
        }

    def _restore_config(self):
        for key, value in self._prev.items():
            setattr(config.user, key, value)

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
        for validator in self.pos_validators + [
                {'address': 'Q' + self.joiner.address.hex()}]:
            entry = block._data.genesis_balance.add()
            entry.address = parse_qaddress(validator['address'])
            entry.balance = pos.MIN_STAKE + SHOR
            entry.staked_balance = pos.MIN_STAKE
        block.set_state_root(config.dev, compute_genesis_state_root(block))
        return block

    def _key_dict(self, key_id):
        key = self.key_by_id[key_id]
        return {'algorithm': 'ml_dsa_44', 'public_key': key.pk, 'secret_key': key.sk}

    def _chain_id(self, height=0):
        return chainid.signing_chain_id(height)

    def _sign(self, block, proposer):
        """Sign a block with the chain ID in force at its own height."""
        block.pbdata.header.proposer_public_key = proposer.public_key
        block.pbdata.header.proposer_signature = pos.sign_header(
            self._key_dict(proposer.key_id), block.headerhash,
            self._chain_id(block.block_number))

    def _coinbase_rewards(self, parent):
        """The protocol-defined reward split for the child of ``parent``."""
        reward_total = int(BlockHeader.block_reward_calc(
            parent.block_number + 1, config.dev,
            self.chain_manager.total_coin_supply))
        return self.chain_manager.expected_coinbase_rewards(parent, reward_total, b'')

    def test_delegation_adds_weight_and_pays_the_delegator(self):
        previous = pos.DELEGATION_ACTIVATION_HEIGHT
        pos.DELEGATION_ACTIVATION_HEIGHT = 0
        self.addCleanup(setattr, pos, 'DELEGATION_ACTIVATION_HEIGHT', previous)

        parent, _ = self._produce_block(1, self.genesis)
        validator = parse_qaddress(self.pos_validators[0]['address'])
        delegator = self.joiner
        self.assertEqual(0, len(self.chain_manager.get_delegation_book().entries))

        tx = DelegateTransaction.create(delegator.pk, validator, SHOR, 0)
        tx._data.nonce = 1
        tx.sign(delegator)
        block = self._produce_block_with_txs(2, parent, [tx])
        self.assertTrue(block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(block))

        # The book is committed: it is readable at the block's own state root,
        # which is what makes the weight and the split reproducible.
        book = self.chain_manager.get_delegation_book_at_hash(block.headerhash)
        self.assertEqual(SHOR, delegation.amount_of(book, delegator.address, validator))
        # The joiner was pre-staked at genesis; the delegation is added to it.
        self.assertEqual(pos.MIN_STAKE + SHOR,
                         self.chain_manager.get_staked_balance_at_hash(
                             block.headerhash, delegator.address))

        validators = pos.validators_from_registry(
            self.chain_manager, block.block_number, min_stake=pos.MIN_STAKE,
            parent_hash=block.headerhash)
        self.assertEqual(pos.MIN_STAKE + SHOR,
                         [v for v in validators if v.address == validator][0].stake)

        rewards = self._coinbase_rewards(block)
        self.assertIn(delegator.address, [entry[0] for entry in rewards])
        # Producing the child re-derives the same split from committed state and
        # rejects the block if any node would compute it differently.
        child, _ = self._produce_block(3, block)
        self.assertIn(delegator.address,
                      [bytes(entry.address) for entry in
                       Transaction.from_pbdata(child.transactions[0])._data.coinbase.rewards])

        # A checkpoint snapshot must carry the book leaf, or a node bootstrapping
        # from it would rebuild a different state root.
        snapshot = export_snapshot(self.state, child)
        self.assertIn('delegation_book', snapshot)
        self.assertEqual(bytes(child.blockheader.state_root),
                         verify_snapshot(snapshot))

    def test_liveness_penalty_burns_the_offenders_own_stake(self):
        previous_rounds = pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT
        previous_penalty = pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT
        pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT = 0
        pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT = 0
        self.addCleanup(setattr, pos, 'PROPOSAL_ROUND_ACTIVATION_HEIGHT', previous_rounds)
        self.addCleanup(setattr, pos, 'LIVENESS_PENALTY_ACTIVATION_HEIGHT', previous_penalty)

        parent, _ = self._produce_block(1, self.genesis)
        height = 2
        scheduled = pos.proposer_for(self.chain_manager, height, parent.headerhash, 0)
        fallback = None
        for round_number in range(1, pos.MAX_PROPOSAL_ROUND + 1):
            candidate = pos.proposer_for(self.chain_manager, height, parent.headerhash,
                                         round_number)
            if candidate is not None and candidate.key_id != scheduled.key_id:
                fallback = (candidate, round_number)
                break
        self.assertIsNotNone(fallback)
        fallback, round_number = fallback

        block = Block.create(config.dev, height, parent.headerhash, parent.timestamp,
                             [], fallback.address, None, None, base_fee=0,
                             coinbase_rewards=self._coinbase_rewards(parent),
                             total_coin_supply=self.chain_manager.total_coin_supply)
        block.pbdata.header.round = round_number
        block.set_state_root(config.dev, self.chain_manager.compute_block_state_root(block))
        self._sign(block, fallback)
        block.pbdata.header.proposer_signature = pos.sign_header(
            self._key_dict(fallback.key_id), block.headerhash,
            self._chain_id(height), round_number)
        self.assertTrue(self.chain_manager.add_block(block))

        missed = pos.missed_proposals(self.chain_manager, scheduled.address,
                                     tip_hash=block.headerhash)
        self.assertEqual(1, missed)
        burned = pos.liveness_penalty(
            missed, self.chain_manager.get_staked_balance_at_hash(block.headerhash,
                                                                  scheduled.address))
        reporter = self.validator_keys[0]
        tx = PenalizeLivenessTransaction.create(
            reporter.pk, scheduled.address, missed, burned, 0, 0)
        tx._data.nonce = 1
        tx.sign(reporter)

        penalized = self._produce_block_with_txs(3, block, [tx])
        self.assertTrue(penalized.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(penalized))
        self.assertEqual(pos.MIN_STAKE - burned,
                         self.chain_manager.get_staked_balance_at_hash(
                             penalized.headerhash, scheduled.address))

        # The same window may not be charged twice: the registry marker moved.
        again = PenalizeLivenessTransaction.create(
            reporter.pk, scheduled.address, missed, burned, 0,
            self.chain_manager.get_block(penalized.headerhash).block_number - 1)
        again._data.nonce = 2
        again.sign(reporter)
        rejected = self._produce_block_with_txs(4, penalized, [again])
        self.assertFalse(rejected.validate(self.chain_manager, {}))

    def test_timelock_locks_then_releases_to_the_beneficiary(self):
        previous = pos.TIMELOCK_ACTIVATION_HEIGHT
        pos.TIMELOCK_ACTIVATION_HEIGHT = 0
        self.addCleanup(setattr, pos, 'TIMELOCK_ACTIVATION_HEIGHT', previous)

        parent, _ = self._produce_block(1, self.genesis)
        sender = self.validator_keys[0]
        beneficiary = self.joiner
        amount = SHOR // 2
        # The lock must open after the block that creates it.
        create = CreateTimelockTransaction.create(
            sender.pk, beneficiary.address, amount, 3, 6)
        create._data.nonce = 1
        create.sign(sender)

        locked = self._produce_block_with_txs(2, parent, [create])
        self.assertTrue(locked.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(locked))

        record = timelock_record(self.chain_manager.get_timelock_set(), create.txhash)
        self.assertIsNotNone(record)
        self.assertEqual(amount, record.amount)
        self.assertEqual(amount, self.chain_manager.get_optimized_address_state(
            bytes(record.escrow)).balance)

        parent, _ = self._produce_block(3, locked)
        claim = ClaimTimelockTransaction.create(beneficiary.pk, create.txhash, record)
        claim._data.nonce = 1
        claim.sign(beneficiary)
        claimed = self._produce_block_with_txs(4, parent, [claim])
        self.assertTrue(claimed.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(claimed))

        self.assertIsNone(timelock_record(self.chain_manager.get_timelock_set(),
                                          create.txhash))
        self.assertEqual(0, self.chain_manager.get_optimized_address_state(
            bytes(record.escrow)).balance)
        self.assertEqual(pos.MIN_STAKE + amount + SHOR,
                         self.chain_manager.get_optimized_address_state(
                             beneficiary.address).balance)

    def _produce_block(self, block_number, parent):
        proposer = pos.proposer_for(self.chain_manager, block_number,
                                    parent.headerhash)
        self.assertIsNotNone(proposer)
        block = Block.create(config.dev, block_number, parent.headerhash,
                             parent.timestamp, [], proposer.address, None, None,
                             base_fee=0,
                             coinbase_rewards=self._coinbase_rewards(parent),
                             total_coin_supply=self.chain_manager.total_coin_supply)
        block.set_state_root(config.dev,
                             self.chain_manager.compute_block_state_root(block))
        self._sign(block, proposer)
        self.assertTrue(block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(block))
        return block, proposer

    def _produce_block_with_txs(self, block_number, parent, transactions):
        proposer = pos.proposer_for(self.chain_manager, block_number,
                                    parent.headerhash)
        self.assertIsNotNone(proposer)
        block = Block.create(config.dev, block_number, parent.headerhash,
                             parent.timestamp, transactions, proposer.address,
                             None, None, base_fee=0,
                             coinbase_rewards=self._coinbase_rewards(parent),
                             total_coin_supply=self.chain_manager.total_coin_supply)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self._sign(block, proposer)
        return block

    def test_genesis_seeds_registry(self):
        registry = self.chain_manager.get_validator_registry()
        self.assertEqual(self.NUM_VALIDATORS, len(registry.entries))
        addresses = {bytes(entry.address) for entry in registry.entries}
        for validator in self.pos_validators:
            self.assertIn(parse_qaddress(validator['address']), addresses)

    def test_genesis_prestake_is_locked_from_transfers(self):
        # Validators are pre-staked at genesis with balance=11 QSC and
        # staked_balance=10 QSC. A 15 QSC transfer fits within balance+stake
        # (21 QSC) but exceeds the spendable balance (11 QSC), so the locked
        # stake must not cover the shortfall and the block is rejected.
        sender = self.validator_keys[0]
        recipient = self.validator_keys[1]
        transfer = TransferTransaction.create(addrs_to=[recipient.address],
                                              amounts=[15 * SHOR],
                                              message_data=None, fee=0,
                                              xmss_pk=sender.pk)
        transfer.sign(sender)
        block = self._produce_block_with_txs(1, self.genesis, [transfer])
        self.assertFalse(self.chain_manager.add_block(block))

    def test_liveness_counts_a_missed_round_zero_slot(self):
        parent = self.genesis
        parent, _ = self._produce_block(1, parent)
        for validator in self.pos_validators:
            self.assertEqual(0, pos.missed_proposals(
                self.chain_manager, parse_qaddress(validator['address']), window=8))

        # Proposal rounds only exist from their activation height; lower it so
        # a round-1 block is a valid block for this test.
        previous = pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT
        pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT = 0
        self.addCleanup(setattr, pos, 'PROPOSAL_ROUND_ACTIVATION_HEIGHT', previous)

        height = 2
        scheduled = pos.proposer_for(self.chain_manager, height, parent.headerhash, 0)
        fallback = None
        for round_number in range(1, pos.MAX_PROPOSAL_ROUND + 1):
            candidate = pos.proposer_for(self.chain_manager, height,
                                         parent.headerhash, round_number)
            if candidate is not None and candidate.key_id != scheduled.key_id:
                fallback = (candidate, round_number)
                break
        self.assertIsNotNone(fallback, 'no round moves the slot to another validator')
        fallback, round_number = fallback

        block = Block.create(config.dev, height, parent.headerhash, parent.timestamp,
                             [], fallback.address, None, None, base_fee=0,
                             coinbase_rewards=self._coinbase_rewards(parent),
                             total_coin_supply=self.chain_manager.total_coin_supply)
        block.pbdata.header.round = round_number
        block.set_state_root(config.dev,
                             self.chain_manager.compute_block_state_root(block))
        block.pbdata.header.proposer_public_key = fallback.public_key
        block.pbdata.header.proposer_signature = pos.sign_header(
            self._key_dict(fallback.key_id), block.headerhash,
            self._chain_id(height), round_number)

        self.assertTrue(block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(block))
        # The validator that held the slot is counted; the one that filled it is not.
        self.assertEqual(1, pos.missed_proposals(self.chain_manager,
                                                 scheduled.address, window=8))
        self.assertEqual(0, pos.missed_proposals(self.chain_manager,
                                                 fallback.address, window=8))

    def test_proposer_selection_is_deterministic_and_stake_weighted(self):
        parent = self.genesis
        seen = []
        for height in range(1, 25):
            expected = pos.proposer_for(self.chain_manager, height,
                                        parent.headerhash)
            block, proposer = self._produce_block(height, parent)
            self.assertEqual(expected.key_id, proposer.key_id)
            seen.append(proposer.key_id)
            parent = block
        # Every bonded, registered validator is eligible under stake weighting.
        self.assertEqual({'v0', 'v1', 'v2'}, set(seen))
        self.assertEqual(24, self.chain_manager.height)

    def test_snapshot_export_includes_registry(self):
        parent = self.genesis
        for height in range(1, 4):
            block, _ = self._produce_block(height, parent)
            parent = block

        from qsc.core.state_snapshot import export_snapshot, verify_snapshot
        snapshot = export_snapshot(self.state, parent)
        self.assertIn('validator_registry', snapshot)
        self.assertEqual(bytes(parent.blockheader.state_root), verify_snapshot(snapshot))

    def test_block_reward_mints_supply_exactly_once(self):
        before = self.chain_manager.total_coin_supply
        block, _ = self._produce_block(1, self.genesis)
        self.assertEqual(before + int(block.blockheader.block_reward),
                         self.chain_manager.total_coin_supply)

    def test_coinbase_must_pay_the_protocol_distribution(self):
        parent = self.genesis
        proposer = pos.proposer_for(self.chain_manager, 1, parent.headerhash)
        block = Block.create(config.dev, 1, parent.headerhash, parent.timestamp,
                             [], proposer.address, None, None, base_fee=0,
                             coinbase_rewards=[],
                             total_coin_supply=self.chain_manager.total_coin_supply)
        block.set_state_root(config.dev,
                             self.chain_manager.compute_block_state_root(block))
        self._sign(block, proposer)
        # Paying the whole reward to the proposer would divert the attester pool.
        self.assertFalse(self.chain_manager.validate_coinbase_rewards(block, parent, 0))
        self.assertFalse(block.validate(self.chain_manager, {}))

    def test_wrong_proposer_is_rejected(self):
        parent = self.genesis
        expected = pos.proposer_for(self.chain_manager, 1, parent.headerhash)
        wrong_index = (int(expected.key_id[1:]) + 1) % self.NUM_VALIDATORS
        wrong = self.pos_validators[wrong_index]
        block = Block.create(config.dev, 1, parent.headerhash, parent.timestamp,
                             [], parse_qaddress(wrong['address']), None, None,
                             base_fee=0)
        block.set_state_root(config.dev,
                             self.chain_manager.compute_block_state_root(block))
        block.pbdata.header.proposer_public_key = bytes.fromhex(wrong['public_key'])
        block.pbdata.header.proposer_signature = pos.sign_header(
            self._key_dict(wrong['key_id']), block.headerhash, self._chain_id())
        self.assertFalse(block.validate(self.chain_manager, {}))

    def test_mid_chain_validator_join(self):
        parent = self.genesis
        for height in range(1, self.NUM_VALIDATORS + 1):
            block, _ = self._produce_block(height, parent)
            parent = block

        joiner = self.joiner
        self.key_by_id['v9'] = joiner
        tx = RegisterValidatorTransaction.create(joiner.pk, 'ml_dsa_44', 'v9', 0)
        tx._data.nonce = 1
        tx.sign(joiner)

        join_height = self.NUM_VALIDATORS + 1
        proposer = pos.proposer_for(self.chain_manager, join_height,
                                    parent.headerhash)
        join_block = Block.create(config.dev, join_height, parent.headerhash,
                                  parent.timestamp, [tx], proposer.address,
                                  None, None, base_fee=0,
                                  coinbase_rewards=self._coinbase_rewards(parent),
                                  total_coin_supply=self.chain_manager.total_coin_supply)
        join_block.set_state_root(config.dev,
                                  self.chain_manager.compute_block_state_root(join_block))
        self._sign(join_block, proposer)
        self.assertTrue(join_block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(join_block))

        registry = self.chain_manager.get_validator_registry()
        self.assertEqual(self.NUM_VALIDATORS + 1, len(registry.entries))
        self.assertIn(address_from_pk(joiner.pk),
                      {bytes(entry.address) for entry in registry.entries})

        # Produce the next round of blocks; the new validator must appear.
        producers = []
        parent = join_block
        for height in range(join_height + 1, join_height + 41):
            block, proposer = self._produce_block(height, parent)
            producers.append(proposer.key_id)
            parent = block
        self.assertIn('v9', producers)

    def test_zero_balance_attester_registers_and_is_paid(self):
        """The bootstrapping case: no coin, no bond, and still earns."""
        parent = self.genesis
        for height in range(1, self.NUM_VALIDATORS + 1):
            block, _ = self._produce_block(height, parent)
            parent = block

        attester = slhdsa.KeyPair.generate('ml_dsa_44')
        attester_address = address_from_pk(attester.pk)
        # The genesis funds no address for this key: the sender has no balance
        # and no staked balance at all.
        self.assertEqual(0, self.chain_manager.get_optimized_address_state(
            attester_address).balance)

        # A bonded validator of this chain vouches for the free key: the first
        # slot of a voucher needs no coin.
        tx = RegisterValidatorTransaction.create(attester.pk, 'ml_dsa_44', 'att', 0,
                                                attester_only=True,
                                                voucher_key_id='v0')
        tx._data.nonce = 1
        tx.sign(attester)

        join_height = self.NUM_VALIDATORS + 1
        proposer = pos.proposer_for(self.chain_manager, join_height, parent.headerhash)
        join_block = Block.create(config.dev, join_height, parent.headerhash,
                                  parent.timestamp, [tx], proposer.address,
                                  None, None, base_fee=0,
                                  coinbase_rewards=self._coinbase_rewards(parent),
                                  total_coin_supply=self.chain_manager.total_coin_supply)
        join_block.set_state_root(config.dev,
                                  self.chain_manager.compute_block_state_root(join_block))
        self._sign(join_block, proposer)
        self.assertTrue(join_block.validate(self.chain_manager, {}))
        self.assertTrue(self.chain_manager.add_block(join_block))

        registry = self.chain_manager.get_validator_registry()
        self.assertIn(attester_address,
                      {bytes(entry.address) for entry in registry.entries})
        self.assertEqual(0, self.chain_manager.get_staked_balance_at(
            join_height, attester_address))

        # A key can sign from the block after the one that registered it, so the
        # attester signs the join block's child. The block after that pays it:
        # its vote is one certificate entry and carries no quorum weight.
        signed_height = join_height + 1
        signed_block, _ = self._produce_block(signed_height, join_block)
        votes = [finality.make_vote(v['key_id'], 'ml_dsa_44',
                                    self.key_by_id[v['key_id']].sk,
                                    signed_height, signed_block.headerhash)
                 for v in self.pos_validators]
        votes.append(finality.make_vote('att', 'ml_dsa_44', attester.sk,
                                        signed_height, signed_block.headerhash))
        keyring, weights = self.chain_manager.certificate_signers(
            signed_block.prev_headerhash)
        self.assertIn('att', keyring)
        self.assertNotIn('att', weights)
        cert = finality.build_certificate(signed_height, signed_block.headerhash, votes,
                                          keyring, weights=weights)
        self.assertIn('att', [entry['key_id'] for entry in cert['attesters']])

        reward_total = int(BlockHeader.block_reward_calc(
            signed_height + 1, config.dev, self.chain_manager.total_coin_supply))
        pool = reward_total * pos.ATTESTER_FRACTION_BPS // 10000
        _, attester_slice = pos.attester_only_split(pool)
        rewards = self.chain_manager.expected_coinbase_rewards(
            signed_block, reward_total, finality.encode_certificate(cert))
        paid = {address: (amount, payout, stake)
                for address, amount, payout, stake in rewards}
        # The share accrues in the pending pool; it is not paid out or staked
        # until the pool reaches the bond.
        self.assertEqual((attester_slice, 0, 0), paid.get(attester_address))
        # The slice comes out of the pool, not out of the proposer's part: the
        # bonded split and the attester slice still add up to the whole pool.
        self.assertEqual(pool, sum(entry[1] for entry in rewards))


class TestPoSCheckpointBootstrap(TestCase):
    """Fast-sync checkpoint bootstrap preserves the PoS validator registry."""

    NUM_VALIDATORS = 2

    def setUp(self):
        self._prev = {
            'pos_validators': getattr(config.user, 'pos_validators', []),
            'pos_enabled': getattr(config.user, 'pos_enabled', False),
            'pos_activation_height': getattr(config.user, 'pos_activation_height', 0),
            'pos_signed_activation_height': getattr(config.user, 'pos_signed_activation_height', 0),
            'pos_min_stake': getattr(config.user, 'pos_min_stake', 0),
            'pos_attester_fraction': getattr(config.user, 'pos_attester_fraction', 0),
            'deterministic_block_timestamp': getattr(config.user, 'deterministic_block_timestamp', False),
        }

    def tearDown(self):
        for key, value in self._prev.items():
            setattr(config.user, key, value)
        GenesisBlock.instance = None

    def _config(self, keys, validators):
        config.user.pos_validators = validators
        config.user.pos_enabled = True
        config.user.pos_activation_height = 0
        config.user.pos_signed_activation_height = 0
        config.user.pos_min_stake = pos.MIN_STAKE
        config.user.pos_attester_fraction = 2000

    def test_bootstrap_preserves_registry(self):
        GenesisBlock.instance = None
        try:
            block_one = None
            snapshot = None
            record = None
            keys = None
            validators = None

            with set_qrl_dir('no_data'):
                keys = [slhdsa.KeyPair.generate('ml_dsa_44')
                        for _ in range(self.NUM_VALIDATORS)]
                validators = [{'key_id': 'v%d' % i,
                               'address': 'Q' + k.address.hex(),
                               'public_key': k.pk.hex(),
                               'algorithm': 'ml_dsa_44'}
                              for i, k in enumerate(keys)]
                self._config(keys, validators)

                state = State()
                chain_manager = ChainManager(state)
                treasury = slhdsa.KeyPair.generate('ml_dsa_44')
                genesis = Block.create(config.dev, 0,
                                       config.user.genesis_prev_headerhash,
                                       config.user.genesis_timestamp,
                                       [], treasury.address, None, None)
                genesis._data.ClearField('genesis_balance')
                max_supply = genesis._data.genesis_balance.add()
                max_supply.address = b'\x00' * 32
                max_supply.balance = int(config.dev.max_coin_supply * SHOR)
                for validator in validators:
                    entry = genesis._data.genesis_balance.add()
                    entry.address = parse_qaddress(validator['address'])
                    entry.balance = pos.MIN_STAKE + SHOR
                    entry.staked_balance = pos.MIN_STAKE
                genesis.set_state_root(config.dev, compute_genesis_state_root(genesis))
                self.assertTrue(chain_manager.load(genesis))

                proposer = pos.proposer_for(chain_manager, 1, genesis.headerhash)
                block_one = Block.create(config.dev, 1, genesis.headerhash,
                                         genesis.timestamp, [], proposer.address,
                                         None, None, base_fee=0)
                block_one.set_state_root(config.dev, chain_manager.compute_block_state_root(block_one))
                block_one.pbdata.header.proposer_public_key = proposer.public_key
                block_one.pbdata.header.proposer_signature = pos.sign_header(
                    {'algorithm': 'ml_dsa_44',
                     'public_key': keys[int(proposer.key_id[1:])].pk,
                     'secret_key': keys[int(proposer.key_id[1:])].sk},
                    block_one.headerhash,
                    chainid.signing_chain_id(block_one.block_number))
                self.assertTrue(chain_manager.add_block(block_one))

                snapshot = export_snapshot(state, block_one)
                # PoS checkpoint needs only {height, hash} - no difficulty metadata.
                record = {'hash': block_one.headerhash}
                self.assertIn('validator_registry', snapshot)

            GenesisBlock.instance = None
            with set_qrl_dir('no_data'):
                self._config(keys, validators)
                fresh = State()
                bootstrapped = ChainManager(fresh)
                self.assertTrue(bootstrapped.bootstrap_from_checkpoint(
                    block_one, snapshot, record, prior_blocks=None))
                self.assertEqual(1, bootstrapped.height)
                registry = bootstrapped.get_validator_registry()
                self.assertEqual(self.NUM_VALIDATORS, len(registry.entries))
        finally:
            GenesisBlock.instance = None
