# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.qrlnode import QRLNode
from qsc.core.state_snapshot import fetch_snapshot, verify_snapshot
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService
from tests.misc.helper import get_alice_xmss, set_qrl_dir


class TestStateSnapshotAPI(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def test_paged_snapshot_and_client(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))

                qrlnode = QRLNode(mining_address=b'')
                qrlnode.set_chain_manager(chain_manager)
                service = PublicAPIService(qrlnode)

                accounts = []
                after = b''
                pages = 0
                meta = None
                while True:
                    response = service.GetStateSnapshot(
                        qsc_pb2.GetStateSnapshotReq(after=after, limit=2), context=None)
                    pages += 1
                    current = (response.header_hash, response.block_number,
                               response.state_root, response.total_coin_supply)
                    if meta is None:
                        meta = current
                    self.assertEqual(meta, current)
                    for account in response.accounts:
                        accounts.append({
                            'address': bytes(account.address).hex(),
                            'value': bytes(account.value).hex(),
                            'raw': [[bytes(kv.key).hex(), bytes(kv.value).hex()]
                                    for kv in account.raw],
                        })
                    if response.done:
                        break
                    self.assertTrue(response.next_after)
                    after = response.next_after

                self.assertGreater(pages, 1)
                snapshot = {
                    'version': 1,
                    'header_hash': meta[0].hex(),
                    'block_number': meta[1],
                    'state_root': meta[2].hex(),
                    'total_coin_supply': meta[3],
                    'accounts': accounts,
                }
                self.assertEqual(meta[2], verify_snapshot(snapshot))

                fetched = fetch_snapshot(lambda req: service.GetStateSnapshot(req, None),
                                         page_size=3)
                self.assertEqual(snapshot['state_root'], fetched['state_root'])
                self.assertEqual(len(accounts), len(fetched['accounts']))
        finally:
            GenesisBlock.instance = None


    def test_checkpoint_snapshot_is_archived_and_served(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)

                block_one = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                         [], alice.address, None, None)
                block_one.set_state_root(config.dev,
                                         chain_manager.compute_block_state_root(block_one))
                config.user.manifest_checkpoints = [
                    {'height': 1, 'hash': block_one.headerhash.hex()}]
                self.assertTrue(chain_manager.add_block(block_one))

                archive = os.path.join(config.user.qsc_dir, 'state_snapshots', '1.json.zst')
                self.assertTrue(os.path.isfile(archive))

                block_two = Block.create(config.dev, 2, block_one.headerhash, block_one.timestamp,
                                         [], alice.address, None, None)
                block_two.set_state_root(config.dev,
                                         chain_manager.compute_block_state_root(block_two))
                self.assertTrue(chain_manager.add_block(block_two))

                qrlnode = QRLNode(mining_address=b'')
                qrlnode.set_chain_manager(chain_manager)
                service = PublicAPIService(qrlnode)

                accounts = []
                after = b''
                meta = None
                while True:
                    response = service.GetStateSnapshot(
                        qsc_pb2.GetStateSnapshotReq(header_hash=block_one.headerhash,
                                                    after=after, limit=2), context=None)
                    current = (response.header_hash, response.block_number,
                               response.state_root, response.total_coin_supply)
                    if meta is None:
                        meta = current
                    self.assertEqual(meta, current)
                    for account in response.accounts:
                        accounts.append({
                            'address': bytes(account.address).hex(),
                            'value': bytes(account.value).hex(),
                            'raw': [[bytes(kv.key).hex(), bytes(kv.value).hex()]
                                    for kv in account.raw],
                        })
                    if response.done:
                        break
                    after = response.next_after

                self.assertEqual(block_one.headerhash, meta[0])
                self.assertEqual(block_one.blockheader.state_root, meta[2])
                snapshot = {
                    'version': 1,
                    'header_hash': meta[0].hex(),
                    'block_number': meta[1],
                    'state_root': meta[2].hex(),
                    'total_coin_supply': meta[3],
                    'accounts': accounts,
                }
                self.assertEqual(meta[2], verify_snapshot(snapshot))
        finally:
            GenesisBlock.instance = None
