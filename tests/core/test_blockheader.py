# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

import unittest.mock as mock
from unittest.mock import Mock
from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.BlockHeader import BlockHeader
from qsc.crypto.misc import sha256

logger.initialize_default()


@mock.patch('qsc.core.misc.ntp.getTime', return_value=1728271370)
class TestBlockHeader(TestCase):
    def setUp(self):
        with mock.patch('qsc.core.misc.ntp.getTime', return_value=1728271370) as time_mock:
            self.block_header = BlockHeader.create(config.dev,
                                                   1,
                                                   sha256(b'prev'),
                                                   time_mock.return_value,
                                                   sha256(b'txs'),
                                                   10,
                                                   0,
                                                   None)

        self.fee_reward = 10
        self.coinbase_amount = self.block_header.block_reward + self.fee_reward

        # this variable is for validate_parent_child_relation()
        self.m_parent_block = Mock(
            name='mock Parent Block',
            block_number=self.block_header.block_number - 1,
            headerhash=self.block_header.prev_headerhash,
            timestamp=self.block_header.timestamp - 1
        )

    def test_create(self, time_mock):
        b = BlockHeader.create(dev_config=config.dev, blocknumber=1, prev_headerhash=b'headerhash',
                               prev_timestamp=10, hashedtransactions=b'some_data', fee_reward=1,
                               seed_height=0, seed_hash=None)
        self.assertIsNotNone(b)

        b = BlockHeader.create(dev_config=config.dev, blocknumber=1, prev_headerhash=b'headerhash',
                               prev_timestamp=10, hashedtransactions=b'some_data', fee_reward=1,
                               seed_height=0, seed_hash=None)

    def test_create_fails_when_prev_timestamp_is_negative(self, time_mock):
        # The only way to get it to fail in this mode is to pass a negative timestamp. Which should never happen IRL.
        time_mock.return_value = 0
        b = BlockHeader.create(config.dev, 1, sha256(b'prev'), -10, sha256(b'txs'), 10, seed_height=0, seed_hash=None)
        self.assertIsNone(b)

    def test_create_uses_prev_timestamp_when_genesis_block(self, time_mock):
        genesis = BlockHeader.create(config.dev, 0, sha256(b'Random Scifi Book Title'),
                                     time_mock.return_value, sha256(b'txs'), 10, 0, None)
        self.assertEqual(genesis.timestamp, time_mock.return_value)

    def test_block_reward_calc_genesis_is_total_coin_supply(self, time_mock):
        genesis = BlockHeader.create(config.dev, 0, sha256(b'Random Scifi Book Title'),
                                     time_mock.return_value, sha256(b'txs'), 10, 0, None)
        self.assertEqual(config.dev.supplied_coins, genesis.block_reward)

    def test_init(self, time_mock):
        block_header = BlockHeader()
        self.assertIsNotNone(block_header)  # just to avoid warnings

    def test_init2(self, time_mock):
        self.assertIsNotNone(self.block_header)  # just to avoid warnings

    def test_hash(self, time_mock):
        header_hash = self.block_header.generate_headerhash(config.dev)

        self.assertEqual('8e24e4595fc4287931fc1015a19aa3fbf6c72d1810b4aef04cd535ae96e264ce', bin2hstr(header_hash))

        self.assertEqual(bin2hstr(header_hash), bin2hstr(self.block_header.headerhash))

        self.assertEqual(32, len(self.block_header.headerhash))

        self.assertEqual(BlockHeader.HEADER_VERSION, self.block_header.version)

    def test_round_is_committed(self, time_mock):
        # The round used to ride in extra_nonce, which the header hash did not
        # cover. It is a header field in the preimage now, so two rounds at one
        # height are two different blocks.
        self.block_header.update_header_hash(config.dev, 3)

        header_hash = self.block_header.generate_headerhash(config.dev)

        self.assertEqual('bd9bd13fe1aee03c7108c8206b8450bde014365a99931d71b52e66f98f12eeac',
                         bin2hstr(header_hash))
        self.assertEqual(3, self.block_header.round_number)
        self.assertEqual(bin2hstr(header_hash), bin2hstr(self.block_header.headerhash))
        self.assertEqual(32, len(self.block_header.headerhash))

    def test_validate_pass(self, time_mock):
        with mock.patch('qsc.core.BlockHeader.user_config.genesis_timestamp', 0):
            result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                                self.block_header.tx_merkle_root, config.dev)
        self.assertTrue(result)

    def test_validate_fail_timestamp_checks(self, time_mock):
        # The Block's timestamp is too far in the future
        time_mock.return_value = 10  # set our current_time way backwards
        result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                            self.block_header.tx_merkle_root, config.dev)
        self.assertFalse(result)
        time_mock.return_value = 1728271370

        # Block came out before Genesis block?!
        self.block_header._data.timestamp_seconds = 0
        result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                            self.block_header.tx_merkle_root, config.dev)
        self.assertFalse(result)
        self.block_header._data.timestamp_seconds = 1728271370

    def test_validate_fail_headerhash(self, time_mock):
        # BlockHeader recalculates the headerhash. If the recalculation is different...
        with mock.patch('qsc.core.BlockHeader.BlockHeader.generate_headerhash', return_value=b'nonsense'):
            result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                                self.block_header.tx_merkle_root, config.dev)
            self.assertFalse(result)

    def test_validate_fail_rewards_and_wrong_merkleroot(self, time_mock):
        # Recalculates the expected block_reward for this block_number. If the recalculation is different...
        with mock.patch('qsc.core.BlockHeader.BlockHeader.block_reward_calc', return_value=0):
            result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                                self.block_header.tx_merkle_root, config.dev)
            self.assertFalse(result)

        # The function above says that the fee_reward should be 3, but the BlockHeader thought it was 10
        result = self.block_header.validate(3, self.block_header.block_reward + 3,
                                            self.block_header.tx_merkle_root, config.dev)
        self.assertFalse(result)

        # coinbase_amount should be BlockHeader.block_reward + BlockHeader.fee_reward
        result = self.block_header.validate(self.fee_reward, self.block_header.block_reward + 5,
                                            self.block_header.tx_merkle_root, config.dev)
        self.assertFalse(result)

        # The function above says that the Merkle root should be something else
        result = self.block_header.validate(self.fee_reward, self.coinbase_amount,
                                            b'some other merkle root', config.dev)
        self.assertFalse(result)

    def test_validate_parent_child_relation(self, time_mock):
        # Verifies that a Block is the parent of this Block.
        # If we pass it a None, it should return False.
        result = self.block_header.validate_parent_child_relation(None)
        self.assertFalse(result)

    def test_validate_parent_child_relation_pass(self, time_mock):
        result = self.block_header.validate_parent_child_relation(self.m_parent_block)
        self.assertTrue(result)

    def test_validate_parent_child_relation_parent_block_number_must_be_smaller_by_1(self, time_mock):
        # The Parent Block.block_number must be smaller by 1
        self.m_parent_block.block_number = self.block_header.block_number - 2
        result = self.block_header.validate_parent_child_relation(self.m_parent_block)
        self.assertFalse(result)

    def test_validate_parent_child_relation_parent_headerhash_is_prev_headerhash(self, time_mock):
        # The Parent Block's headerhash must be the BlockHeader.prev_headerhash
        self.m_parent_block.headerhash = b'something else totally'
        result = self.block_header.validate_parent_child_relation(self.m_parent_block)
        self.assertFalse(result)

    def test_validate_parent_child_relation_parent_block_must_be_older(self, time_mock):
        self.m_parent_block.timestamp = self.block_header.timestamp + 10
        result = self.block_header.validate_parent_child_relation(self.m_parent_block)
        self.assertFalse(result)

    def test_update_merkle_root(self, time_mock):
        # update_merkle_root() changes the BlockHeader's merkle root and
        # recalculates the block hash, keeping the round it was proposed in.
        self.block_header.update_header_hash(config.dev, 2)
        old_hash = self.block_header.headerhash

        self.block_header.update_merkle_root(config.dev, b'new merkle root')

        self.assertEqual(2, self.block_header.round_number)
        self.assertNotEqual(old_hash, self.block_header.headerhash)
        self.assertEqual(bin2hstr(self.block_header.generate_headerhash(config.dev)),
                         bin2hstr(self.block_header.headerhash))
