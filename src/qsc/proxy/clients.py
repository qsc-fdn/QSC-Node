# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import config
from qsc.generated import qsc_pb2_grpc
from qsc.core.misc.grpc_config import channel


class GrpcClients:
    """Owns the outbound gRPC channels used by the JSON proxy."""

    def __init__(self, public_stub):
        self.public_stub = public_stub

    @classmethod
    def from_config(cls):
        public_channel = channel(
            '{}:{}'.format(config.user.public_api_host, config.user.public_api_port))
        return cls(qsc_pb2_grpc.PublicAPIStub(public_channel))
