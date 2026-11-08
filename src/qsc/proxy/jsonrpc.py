# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from google.protobuf.json_format import MessageToJson
from pyqrllib.pyqrllib import hstr2bin

from qsc.core import config
from qsc.generated import qsc_pb2, qscmining_pb2


def register_methods(dispatcher, clients, payments):
    @dispatcher.add_method
    def getlastblockheader(height=0):
        request = qscmining_pb2.GetLastBlockHeaderReq(height=height)
        response = clients.mining_stub.GetLastBlockHeader(request=request, timeout=10)
        return {
            'block_header': {
                'difficulty': response.difficulty,
                'height': response.height,
                'timestamp': response.timestamp,
                'reward': response.reward,
                'hash': response.hash,
                'depth': response.depth,
            },
            'status': 'OK',
        }

    @dispatcher.add_method
    def getblockheaderbyheight(height):
        return getlastblockheader(height)

    @dispatcher.add_method
    def getblocktemplate(reserve_size, wallet_address):
        request = qscmining_pb2.GetBlockToMineReq(wallet_address=wallet_address.encode())
        response = clients.mining_stub.GetBlockToMine(request=request, timeout=10)
        return {
            'blocktemplate_blob': response.blocktemplate_blob,
            'difficulty': response.difficulty,
            'height': response.height,
            'reserved_offset': response.reserved_offset,
            'seed_hash': response.seed_hash,
            'status': 'OK',
        }

    @dispatcher.add_method
    def getbalance():
        response = clients.public_stub.GetOptimizedAddressState(
            request=qsc_pb2.GetAddressStateReq(address=payments.slaves[0]))
        return response.state.balance

    @dispatcher.add_method
    def getheight():
        response = clients.public_stub.GetHeight(request=qsc_pb2.GetHeightReq())
        return {'height': response.height}

    @dispatcher.add_method
    def submitblock(blob):
        request = qscmining_pb2.SubmitMinedBlockReq(blob=bytes(hstr2bin(blob)))
        response = clients.mining_stub.SubmitMinedBlock(request=request, timeout=10)
        if response.error:
            raise Exception
        return {'status': 'OK', 'error': 0}

    @dispatcher.add_method
    def getblockminingcompatible(height):
        request = qscmining_pb2.GetBlockMiningCompatibleReq(height=height)
        response = clients.mining_stub.GetBlockMiningCompatible(request=request, timeout=10)
        return MessageToJson(response, sort_keys=True)

    @dispatcher.add_method
    def transfer(destinations, fee, mixin, unlock_time):
        return payments.transfer(destinations, fee)
