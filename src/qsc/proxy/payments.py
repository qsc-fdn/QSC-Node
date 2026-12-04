# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import simplejson as json
from qsc.crypto.qrllib_compat import bin2hstr, hstr2bin

from qsc.core import config
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2


def read_slaves(slaves_filename):
    with open(slaves_filename, 'r') as f:
        slave_data = json.load(f)
        slave_data[0] = bytes(hstr2bin(slave_data[0]))
        return slave_data


def set_unused_ots_key(public_stub, xmss, start=0):
    response = public_stub.GetOTS(request=qsc_pb2.GetOTSReq(address=xmss.address,
                                                            page_from=0,
                                                            page_count=0,
                                                            unused_ots_index_from=start))
    if response.unused_ots_index_found:
        xmss.set_ots_index(response.next_unused_ots_index)
        return True
    return False


def valid_payment_permission(public_stub, master_address, payment_xmss, json_slave_txn):
    response = public_stub.IsSlave(request=qsc_pb2.IsSlaveReq(master_address=master_address,
                                                              slave_pk=payment_xmss.pk))
    if response.result:
        return True

    tx = Transaction.from_json(json_slave_txn)
    public_stub.PushTransaction(request=qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata))
    return None


class PaymentService:
    """Payment-key rotation and transfer submission for the gRPC proxy."""

    def __init__(self, public_stub, payment_slaves):
        self.public_stub = public_stub
        self.slaves = payment_slaves
        self.payment_xmss = None

    def get_unused_xmss(self):
        master_address = self.slaves[0]
        if self.payment_xmss:
            if set_unused_ots_key(self.public_stub, self.payment_xmss,
                                  self.payment_xmss.ots_index):
                if valid_payment_permission(self.public_stub, master_address,
                                            self.payment_xmss, self.slaves[2]):
                    return self.payment_xmss
            else:
                self.payment_xmss = None

        if not self.payment_xmss:
            unused_ots_found = False
            for slave_seed in self.slaves[1]:
                raise NotImplementedError('XMSS-based payment slaves are no longer supported')
                if set_unused_ots_key(self.public_stub, xmss):
                    self.payment_xmss = xmss
                    unused_ots_found = True
                    break
            if not unused_ots_found:
                return None

        if not valid_payment_permission(self.public_stub, master_address,
                                        self.payment_xmss, self.slaves[2]):
            return None
        return self.payment_xmss

    def transfer(self, destinations, fee):
        if len(destinations) > config.dev.transaction_multi_output_limit:
            raise Exception('Payment Failed: Amount exceeds the allowed limit')

        addrs_to = []
        amounts = []
        for tx in destinations:
            addrs_to.append(bytes(hstr2bin(tx['address'][1:])))
            amounts.append(tx['amount'])

        xmss = self.get_unused_xmss()
        if not xmss:
            raise Exception('Payment Failed: No Unused Payment XMSS found')

        tx = TransferTransaction.create(addrs_to=addrs_to,
                                        amounts=amounts,
                                        message_data=None,
                                        fee=fee,
                                        xmss_pk=xmss.pk,
                                        master_addr=self.slaves[0])
        tx.sign(xmss)

        response = self.public_stub.PushTransaction(
            request=qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata))
        if response.error_code != 3:
            raise Exception('Transaction Submission Failed, Response Code: %s' %
                            response.error_code)
        return {'tx_hash': bin2hstr(tx.txhash)}
