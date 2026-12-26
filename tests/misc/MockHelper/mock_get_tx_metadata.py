# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from qsc.core.txs.Transaction import Transaction


class GetTXMetadata:
    def __init__(self):
        self.data = dict()

    def register_tx_metadata(self, tx: Transaction, block_number: int):
        self.data[tx.txhash] = [tx, block_number]

    def get_tx_metadata(self, _, txhash):
        if txhash in self.data:
            return self.data[txhash]

        return None

    def remove_txhash(self, txhash):
        del self.data[txhash]