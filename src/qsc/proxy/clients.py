# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import grpc

from qsc.core import config
from qsc.generated import qsc_pb2_grpc, qscmining_pb2_grpc


class GrpcClients:
    """Owns the outbound gRPC channels used by the JSON proxy."""

    def __init__(self, public_stub, mining_stub):
        self.public_stub = public_stub
        self.mining_stub = mining_stub

    @classmethod
    def from_config(cls):
        public_channel = grpc.insecure_channel(
            '{}:{}'.format(config.user.public_api_host, config.user.public_api_port),
            options=[('grpc.max_receive_message_length', 10485760)])
        mining_channel = grpc.insecure_channel(
            '{}:{}'.format(config.user.mining_api_host, config.user.mining_api_port))
        return cls(qsc_pb2_grpc.PublicAPIStub(public_channel),
                   qscmining_pb2_grpc.MiningAPIStub(mining_channel))
