import random
import time
from collections import OrderedDict, deque

from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core import config
from qsc.core.ESyncState import ESyncState
from qsc.core.txs.Transaction import Transaction
from qsc.core.messagereceipt import MessageReceipt
from qsc.core.misc import logger, ntp
from qsc.core.p2p.p2pObserver import P2PBaseObserver
from qsc.crypto.slhdsa import is_slhdsa_pk, validate_signature_shape as slhdsa_validate_signature_shape
from qsc.generated import qsclegacy_pb2


SFM_RATE_LIMIT_MAX_REQUESTS = 60
SFM_RATE_LIMIT_WINDOW_SECONDS = 10.0
SFM_RATE_LIMIT_MAX_PEERS = 1024


class P2PTxManagement(P2PBaseObserver):
    def __init__(self):
        super().__init__()

    def new_channel(self, channel):
        channel.register(qsclegacy_pb2.LegacyMessage.MR, self.handle_message_received)
        channel.register(qsclegacy_pb2.LegacyMessage.SFM, self.handle_full_message_request)

        channel.register(qsclegacy_pb2.LegacyMessage.TX, self.handle_tx)
        channel.register(qsclegacy_pb2.LegacyMessage.TK, self.handle_token_transaction)
        channel.register(qsclegacy_pb2.LegacyMessage.TT, self.handle_transfer_token_transaction)
        channel.register(qsclegacy_pb2.LegacyMessage.MT, self.handle_message_transaction)
        channel.register(qsclegacy_pb2.LegacyMessage.LT, self.handle_lattice)
        channel.register(qsclegacy_pb2.LegacyMessage.SL, self.handle_slave)
        channel.register(qsclegacy_pb2.LegacyMessage.MC, self.handle_multi_sig_create)
        channel.register(qsclegacy_pb2.LegacyMessage.MS, self.handle_multi_sig_spend)
        channel.register(qsclegacy_pb2.LegacyMessage.MV, self.handle_multi_sig_vote)
        channel.register(qsclegacy_pb2.LegacyMessage.FINALITY, self.handle_finality_transaction)

    @staticmethod
    def handle_message_received(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Message Receipt
        This function accepts message receipt from peer,
        checks if the message hash already been received or not.
        In case its a already received message, it is ignored.
        Otherwise the request is made to get the full message.
        :return:
        """
        mr_data = message.mrData
        msg_hash = mr_data.hash

        # FIXME: Separate into respective message handlers

        if mr_data.type not in MessageReceipt.allowed_types:
            return

        if (mr_data.type in (qsclegacy_pb2.LegacyMessage.TX,
                             qsclegacy_pb2.LegacyMessage.FINALITY)
                and source.factory.sync_state.state != ESyncState.synced):
            return

        if mr_data.type in (qsclegacy_pb2.LegacyMessage.TX,
                            qsclegacy_pb2.LegacyMessage.FINALITY):
            if ntp.getTime() < source.factory.block_processor.suspend_mining_timestamp:
                return

            if source.factory._chain_manager.tx_pool.is_full_pending_transaction_pool():
                logger.warning('TX pool size full, incoming tx dropped. mr hash: %s', bin2hstr(msg_hash))
                return

        if mr_data.type in (qsclegacy_pb2.LegacyMessage.BK, qsclegacy_pb2.LegacyMessage.CB):
            if mr_data.block_number > source.factory.chain_height + config.dev.max_margin_block_number:
                logger.debug('Skipping block #%s as beyond lead limit', mr_data.block_number)
                return
            if mr_data.block_number < source.factory.chain_height - config.dev.min_margin_block_number:
                logger.debug('Skipping block #%s as beyond the limit', mr_data.block_number)
                return

            if not source.factory.is_block_present(mr_data.prev_headerhash):
                logger.debug('Skipping block #%s as prev_headerhash not found', mr_data.block_number)
                return

        if source.factory.master_mr.contains(msg_hash, mr_data.type):
            return

        source.factory.master_mr.add_peer(msg_hash, mr_data.type, source, mr_data)

        if source.factory.master_mr.is_callLater_active(msg_hash):  # Ignore if already requested
            return

        source.factory.request_full_message(mr_data)

    @staticmethod
    def _allow_sfm_request(source) -> bool:
        factory = getattr(source, 'factory', None)
        if factory is None:
            return True
        windows = getattr(factory, '_sfm_rate_windows', None)
        if not isinstance(windows, OrderedDict):
            windows = OrderedDict()
            try:
                factory._sfm_rate_windows = windows
            except Exception:
                return True
        peer_ip = getattr(getattr(source, 'peer', None), 'ip', '') or id(source)
        now = time.monotonic()
        cutoff = now - SFM_RATE_LIMIT_WINDOW_SECONDS
        bucket = windows.get(peer_ip)
        if not isinstance(bucket, deque):
            bucket = deque()
            windows[peer_ip] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        windows.move_to_end(peer_ip)
        while len(windows) > SFM_RATE_LIMIT_MAX_PEERS:
            windows.popitem(last=False)
        if len(bucket) >= SFM_RATE_LIMIT_MAX_REQUESTS:
            return False
        bucket.append(now)
        return True

    @staticmethod
    def handle_full_message_request(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Send Full Message
        This function serves the request made for the full message.
        :return:
        """
        if not P2PTxManagement._allow_sfm_request(source):
            logger.debug('Dropping rate-limited SFM request from %s',
                         getattr(source, 'peer', 'unknown'))
            return
        msg = source.factory.master_mr.get(message.mrData.type, message.mrData.hash)
        if msg is not None:
            source.send(msg)

    ###################################################
    ###################################################
    ###################################################
    ###################################################

    @staticmethod
    def handle_tx(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Transaction
        Executed whenever a new TX type message is received.
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.TX,
                                                     message=message,
                                                     sub_message=message.txData,
                                                     tx_type_str="transfer_tx")

    @staticmethod
    def handle_message_transaction(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Message Transaction
        This function processes whenever a Transaction having
        subtype MESSAGE is received.
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.MT,
                                                     message=message,
                                                     sub_message=message.mtData,
                                                     tx_type_str="message_txn")

    @staticmethod
    def handle_token_transaction(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Token Transaction
        This function processes whenever a Transaction having
        subtype TOKEN is received.
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.TK,
                                                     message=message,
                                                     sub_message=message.tkData,
                                                     tx_type_str="token_txn")

    @staticmethod
    def handle_transfer_token_transaction(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Transfer Token Transaction
        This function processes whenever a Transaction having
        subtype TRANSFERTOKEN is received.
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.TT,
                                                     message=message,
                                                     sub_message=message.ttData,
                                                     tx_type_str="transfer_token_txn")

    @staticmethod
    def handle_lattice(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Receives Lattice Public Key Transaction
        :param source:
        :param message:
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.LT,
                                                     message=message,
                                                     sub_message=message.ltData,
                                                     tx_type_str="lattice_public_key")

    @staticmethod
    def handle_slave(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Receives Slave Transaction
        :param source:
        :param message:
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.SL,
                                                     message=message,
                                                     sub_message=message.slData,
                                                     tx_type_str="slave_txn")

    @staticmethod
    def handle_multi_sig_create(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Handles Multi Sig Transaction
        :param source:
        :param message:
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.MC,
                                                     message=message,
                                                     sub_message=message.mcData,
                                                     tx_type_str="multi_sig_create")

    @staticmethod
    def handle_multi_sig_spend(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Handles Multi Sig Transaction
        :param source:
        :param message:
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.MS,
                                                     message=message,
                                                     sub_message=message.msData,
                                                     tx_type_str="multi_sig_spend")

    @staticmethod
    def handle_multi_sig_vote(source, message: qsclegacy_pb2.LegacyMessage):
        """
        Handles Multi Sig Transaction
        :param source:
        :param message:
        :return:
        """
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.MV,
                                                     message=message,
                                                     sub_message=message.mvData,
                                                     tx_type_str="multi_sig_vote")

    @staticmethod
    def _process_tx(source, tx: Transaction):
        if tx.txhash != tx.generate_txhash():
            source.factory._qsc_node.peer_manager.add_channel_to_ignore_incoming_tx(source)
            return False

        if random.random() < config.user.chance_trigger_tx_validation_before_pending_pool:  # 0.1 = 10% chance to trigger
            if not source.factory._chain_manager.validate_all(tx, check_nonce=False):
                source.factory._qsc_node.peer_manager.add_channel_to_ignore_incoming_tx(source)
                return False

        if source.factory.master_mr.isRequested(tx.txhash, source):
            source.factory.add_unprocessed_txn(tx, source.peer.ip)

        return True

    @staticmethod
    def handle_finality_transaction(source, message: qsclegacy_pb2.LegacyMessage):
        P2PTxManagement._process_incoming_tx_message(source=source,
                                                     msg_type=qsclegacy_pb2.LegacyMessage.FINALITY,
                                                     message=message,
                                                     sub_message=message.finalityData,
                                                     tx_type_str="finality_tx")

    @staticmethod
    def _process_incoming_tx_message(source, msg_type, message, sub_message, tx_type_str: str):
        if source.factory._qsc_node.peer_manager.is_channel_in_ignore_incoming_tx(source):
            return

        try:
            P2PBaseObserver._validate_message(message, msg_type)
        except Exception as e:
            logger.error('%s txn rejected - validate_message failed - closing connection', tx_type_str)
            logger.exception(e)
            source.loseConnection()
            return

        try:
            tx = Transaction.from_pbdata(sub_message)
            if not tx.validate_size():
                logger.error('%s txn rejected - invalid tx size - closing connection', tx_type_str)
                source.loseConnection()
                return
            if tx.pbdata.WhichOneof('transactionType') != 'slash':
                if not (is_slhdsa_pk(tx.PK)
                        and slhdsa_validate_signature_shape(tx.signature, tx.PK)):
                    logger.error('%s txn rejected - failed to verify - closing connection', tx_type_str)
                    source.loseConnection()
                    return
        except Exception as e:
            logger.error('%s txn rejected - unable to decode serialised data - closing connection', tx_type_str)
            logger.exception(e)
            source.loseConnection()
            return

        P2PTxManagement._process_tx(source, tx)