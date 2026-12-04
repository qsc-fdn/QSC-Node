# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.generated import qsc_pb2


def register_methods(dispatcher, clients, payments):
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
    def transfer(destinations, fee, mixin, unlock_time):
        return payments.transfer(destinations, fee)
