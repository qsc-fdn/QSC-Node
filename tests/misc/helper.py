# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import contextlib
import os
import shutil
import tempfile
import time
from copy import deepcopy

import simplejson as json
import unittest.mock as mock
from functools import lru_cache
from qsc.crypto.qrllib_compat import bin2hstr, hstr2bin
from qsc.core.uint256 import string_to_uint256

from qsc.core import config
from qsc.core.misc.db import close_open_dbs_under
from qsc.core.Block import Block
from qsc.core.BlockMetadata import BlockMetadata
from qsc.core.ChainManager import ChainManager
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.crypto.slhdsa import KeyPair as SLHDSAKey
from qsc.generated import qsc_pb2


def replacement_getTime():
    return int(time.time())


@contextlib.contextmanager
def set_default_balance_size(new_value=100 * int(config.dev.shor_per_quanta)):
    old_value = config.dev.default_account_balance
    try:
        config.dev.default_account_balance = new_value
        yield
    finally:
        config.dev.default_account_balance = old_value


@contextlib.contextmanager
def set_hard_fork_block_number(hard_fork_index=0, new_value=1):
    old_value = config.dev.hard_fork_heights[hard_fork_index]
    try:
        config.dev.hard_fork_heights[hard_fork_index] = new_value
        yield
    finally:
        config.dev.hard_fork_heights[hard_fork_index] = old_value


@contextlib.contextmanager
def set_wallet_dir(wallet_name):
    dst_dir = tempfile.mkdtemp()
    prev_val = config.user.wallet_dir
    try:
        test_path = os.path.dirname(os.path.abspath(__file__))
        src_dir = os.path.join(test_path, "..", "data", wallet_name)
        shutil.rmtree(dst_dir)
        shutil.copytree(src_dir, dst_dir)
        config.user.wallet_dir = dst_dir
        yield dst_dir
    finally:
        shutil.rmtree(dst_dir)
        config.user.wallet_dir = prev_val


@contextlib.contextmanager
def set_qsc_dir(data_name):
    dst_dir = tempfile.mkdtemp()
    prev_val = config.user.qsc_dir
    prev_custom_genesis = GenesisBlock.custom_genesis_allowed()
    GenesisBlock.allow_custom_genesis(True)
    try:
        test_path = os.path.dirname(os.path.abspath(__file__))
        data_dir = os.path.join(test_path, "..", "data")
        src_dir = os.path.join(data_dir, data_name)
        shutil.rmtree(dst_dir)
        shutil.copytree(src_dir, dst_dir)
        shutil.copy(os.path.join(data_dir, 'core', 'genesis.yml'), dst_dir)
        shutil.copy(os.path.join(data_dir, 'core', 'config.yml'), dst_dir)
        config.user.qsc_dir = dst_dir
        yield dst_dir
    finally:
        # Close any database still open under the temporary folder before
        # deleting it. On Windows an open file blocks removal; on other systems
        # the delete would silently leave the database pointing at removed files.
        close_open_dbs_under(dst_dir)
        shutil.rmtree(dst_dir, ignore_errors=True)
        config.user.qsc_dir = prev_val
        GenesisBlock.allow_custom_genesis(prev_custom_genesis)


def setup_qsc_dir_without_ctx(data_name):
    """Setup QRL directory without automatic cleanup. Returns (dst_dir, prev_val)"""
    dst_dir = tempfile.mkdtemp()
    prev_val = config.user.qsc_dir

    test_path = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(test_path, "..", "data")
    src_dir = os.path.join(data_dir, data_name)
    shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)
    shutil.copy(os.path.join(data_dir, 'core', 'genesis.yml'), dst_dir)
    shutil.copy(os.path.join(data_dir, 'core', 'config.yml'), dst_dir)
    config.user.qsc_dir = dst_dir
    GenesisBlock.allow_custom_genesis(True)

    return dst_dir, prev_val


def cleanup_qsc_dir(dst_dir, prev_val):
    """Cleanup QRL directory created by setup_qsc_dir"""
    close_open_dbs_under(dst_dir)
    shutil.rmtree(dst_dir)
    config.user.qsc_dir = prev_val
    GenesisBlock.allow_custom_genesis(False)


def get_genesis_with_only_coin_base_txn(coin_base_reward_addr, dev_config):
    g = GenesisBlock()

    coin_base_tx = Transaction.from_pbdata(g.transactions[0])
    coin_base_tx.update_mining_address(coin_base_reward_addr)

    # Remove all other transaction except CoinBase txn
    del g.transactions[:]

    g.pbdata.transactions.extend([coin_base_tx.pbdata])
    g.blockheader.generate_headerhash(dev_config)

    return g


def read_data_file(filename):
    test_path = os.path.dirname(os.path.abspath(__file__))
    src_file = os.path.join(test_path, "..", "data", filename)
    with open(src_file, 'r') as f:
        return f.read()


@contextlib.contextmanager
def mocked_genesis():
    custom_genesis_block = deepcopy(GenesisBlock())
    with mock.patch('qsc.core.GenesisBlock.GenesisBlock.instance'):
        GenesisBlock.instance = custom_genesis_block
        yield custom_genesis_block


@contextlib.contextmanager
def clean_genesis():
    data_name = "no_data"
    dst_dir = tempfile.mkdtemp()
    prev_val = config.user.qsc_dir
    try:
        GenesisBlock.instance = None
        test_path = os.path.dirname(os.path.abspath(__file__))
        src_dir = os.path.join(test_path, "..", "data", data_name)
        shutil.rmtree(dst_dir)
        shutil.copytree(src_dir, dst_dir)
        config.user.qsc_dir = dst_dir
        _ = GenesisBlock()  # noqa
        config.user.qsc_dir = prev_val
        config.user = config.UserConfig(True)
        yield
    finally:
        close_open_dbs_under(dst_dir)
        shutil.rmtree(dst_dir)
        GenesisBlock.instance = None
        config.user.qsc_dir = prev_val


@lru_cache(maxsize=None)
def _cached_key(tag):
    # ML-DSA keygen is not seed-deterministic; cache per tag so repeated calls
    # inside a test return the same key/address.
    return SLHDSAKey.generate('ml_dsa_44')


def get_some_address(idx=0) -> bytes:
    return _cached_key('some:%d' % idx).address


# Token holder paid by token tx 7e94193f...22f1 in mainnet block 1796388. Its
# descriptor byte 0 is 0x0c (hash function 0xC). qrllib 1.2.8-1.3.1 rejected it,
# stalling every fresh sync at that block (theQRL/QRL#1816).
MAINNET_UNKNOWN_HASH_FN_ADDRESS = bytes(hstr2bin('0c0d00e3acde5fa627b3c0f2d723108c265f16b9'
                                                 '667a19d811b3c99ac329028ec8abf52fc5cca6'))


def get_alice_key(height=6):
    return _cached_key('alice')


def get_bob_key(height=6):
    return _cached_key('bob')


def get_slave_key():
    return _cached_key('slave')


def get_random_key(height=6):
    return SLHDSAKey.generate('ml_dsa_44')


def get_token_transaction(key1, key2, amount1=400000000, amount2=200000000, fee=1) -> TokenTransaction:
    initial_balances = list()
    initial_balances.append(qsc_pb2.AddressAmount(address=key1.address,
                                                  amount=amount1))
    initial_balances.append(qsc_pb2.AddressAmount(address=key2.address,
                                                  amount=amount2))

    tx = TokenTransaction.create(symbol=b'QRL',
                                 name=b'Quantum Resistant Ledger',
                                 owner=key1.address,
                                 decimals=4,
                                 initial_balances=initial_balances,
                                 fee=fee,
                                 public_key=key1.pk)
    tx.sign(key1)
    return tx


def destroy_state():
    try:
        db_path = os.path.join(config.user.data_dir, config.dev.db_name)
        shutil.rmtree(db_path)
    except FileNotFoundError:
        pass


def get_slaves(alice_ots_index, txn_nonce):
    # [master_address: bytes, slave_seeds: list, slave_txn: json]

    slave_key = get_slave_key()
    alice_key = get_alice_key()

    alice_key.set_ots_index(alice_ots_index)
    slave_txn = SlaveTransaction.create([slave_key.pk],
                                        [1],
                                        0,
                                        alice_key.pk)
    slave_txn._data.nonce = txn_nonce
    slave_txn.sign(alice_key)

    slave_data = json.loads(json.dumps([bin2hstr(alice_key.address), [slave_key.extended_seed], slave_txn.to_json()]))
    slave_data[0] = bytes(hstr2bin(slave_data[0]))
    return slave_data


def get_random_master():
    random_master = get_random_key()
    slave_data = json.loads(json.dumps([bin2hstr(random_master.address), [random_master.extended_seed], None]))
    slave_data[0] = bytes(hstr2bin(slave_data[0]))
    return slave_data


def gen_blocks(block_count, state, miner_address):
    blocks = []
    block = None
    with mock.patch('qsc.core.misc.ntp.getTime') as time_mock:
        time_mock.return_value = 1728271370
        addresses_state = dict()
        for i in range(0, block_count):
            if i == 0:
                block = GenesisBlock()
                for genesis_balance in GenesisBlock().genesis_balance:
                    bytes_addr = genesis_balance.address
                    addresses_state[bytes_addr] = OptimizedAddressState.get_default(bytes_addr)
                    addresses_state[bytes_addr]._data.balance = genesis_balance.balance
            else:
                block = Block.create(dev_config=config.dev,
                                     block_number=i,
                                     prev_headerhash=block.headerhash,
                                     prev_timestamp=block.timestamp,
                                     transactions=[],
                                     miner_address=miner_address,
                                     seed_height=None,
                                     seed_hash=None)
                addresses_set = ChainManager.set_affected_address(block)
                coin_base_tx = Transaction.from_pbdata(block.transactions[0])
                coin_base_tx.set_affected_address(addresses_set)

                chain_manager = ChainManager(state)
                state_container = chain_manager.new_state_container(addresses_set,
                                                                    block.block_number,
                                                                    False,
                                                                    None)
                coin_base_tx.apply(state, state_container)

                for tx_idx in range(1, len(block.transactions)):
                    tx = Transaction.from_pbdata(block.transactions[tx_idx])
                    if not chain_manager.update_state_container(tx, state_container):
                        return False
                    tx.apply(state, state_container)

                block.update_header_hash(config.dev)
            blocks.append(block)

            metadata = BlockMetadata()
            metadata.set_block_difficulty(string_to_uint256('256'))
            BlockMetadata.put_block_metadata(state, block.headerhash, metadata, None)

            Block.put_block(state, block, None)
            bm = qsc_pb2.BlockNumberMapping(headerhash=block.headerhash,
                                            prev_headerhash=block.prev_headerhash)

            Block.put_block_number_mapping(state, block.block_number, bm, None)
            state.update_mainchain_height(block.block_number, None)
            OptimizedAddressState.put_optimized_addresses_state(state, addresses_state)

    return blocks