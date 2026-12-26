# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import traceback
from collections import OrderedDict
import os
from statistics import variance, mean
import threading

import grpc
from limits import RateLimitItemPerSecond
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

from qsc.crypto.qrllib_compat import hstr2bin
from qsc.crypto.misc import address_from_pk

from qsc.core import config, pos
from qsc.core.AddressState import AddressState
from qsc.core.misc import logger
from qsc.core.qrlnode import QRLNode
from qsc.core.txs.Transaction import Transaction, CODEMAP
from qsc.crypto.misc import address_is_well_formed
from qsc.generated import qsc_pb2
from qsc.generated.qsc_pb2_grpc import PublicAPIServicer
from qsc.services.grpcHelper import GrpcExceptionWrapper


class PublicAPIService(PublicAPIServicer):
    MAX_REQUEST_QUANTITY = 100
    MAX_SNAPSHOT_PAGE_SIZE = 1000

    # TODO: Separate the Service from the node model
    def __init__(self, qrlnode: QRLNode):
        self.qrlnode = qrlnode
        self._rate_storage = MemoryStorage()
        self._rate_limiter = MovingWindowRateLimiter(self._rate_storage)
        self._tx_rate_ips = OrderedDict()
        self._ots_rate_ips = OrderedDict()
        self._block_rate_ips = OrderedDict()
        self._snapshot_rate_ips = OrderedDict()
        self._rate_limiter_lock = threading.Lock()

    @staticmethod
    def _peer_ip(context) -> str:
        try:
            return context.peer().rsplit(':', 1)[0]
        except Exception:
            return 'unknown'

    def _rate_limit_ok(self, namespace, store, peer_ip, limit, window, max_ips):
        if limit <= 0 or max_ips <= 0:
            return False
        item = RateLimitItemPerSecond(limit, max(1, window))
        with self._rate_limiter_lock:
            if peer_ip not in store:
                if len(store) >= max_ips:
                    expired = [ip for ip in store if self._rate_storage.get_expiry(
                        item.key_for(namespace, ip)) <= 0]
                    for ip in expired:
                        store.pop(ip, None)
                if len(store) >= max_ips:
                    old_ip, _ = store.popitem(last=False)
                    self._rate_storage.clear(item.key_for(namespace, old_ip))
                store[peer_ip] = None
            store.move_to_end(peer_ip)
            return self._rate_limiter.hit(item, namespace, peer_ip)

    def _check_and_update_tx_rate_limit(self, peer_ip: str) -> bool:
        return self._rate_limit_ok('tx', self._tx_rate_ips, peer_ip,
                                   config.user.public_api_tx_push_rate_limit,
                                   config.user.public_api_tx_push_rate_limit_window,
                                   config.user.public_api_tx_push_rate_limit_max_ips)

    def _check_and_update_ots_rate_limit(self, peer_ip: str) -> bool:
        return self._rate_limit_ok('ots', self._ots_rate_ips, peer_ip,
                                   config.user.public_api_ots_rate_limit,
                                   config.user.public_api_ots_rate_limit_window,
                                   config.user.public_api_ots_rate_limit_max_ips)

    def _check_large_response_rate_limit(self, namespace, store, context,
                                         limit, window, max_ips) -> bool:
        if context is None:
            return True
        return self._rate_limit_ok(namespace, store, self._peer_ip(context),
                                   limit, window, max_ips)

    @staticmethod
    def _page_size(requested: int) -> int:
        return min(max(1, int(requested)), PublicAPIService.MAX_REQUEST_QUANTITY)

    def _block_rate_limited(self, context) -> bool:
        return not self._check_large_response_rate_limit(
            'block', self._block_rate_ips, context,
            config.user.public_api_block_rate_limit,
            config.user.public_api_block_rate_limit_window,
            config.user.public_api_block_rate_limit_max_ips)

    def _snapshot_rate_limited(self, context) -> bool:
        return not self._check_large_response_rate_limit(
            'snapshot', self._snapshot_rate_ips, context,
            config.user.public_api_snapshot_rate_limit,
            config.user.public_api_snapshot_rate_limit_window,
            config.user.public_api_snapshot_rate_limit_max_ips)

    @GrpcExceptionWrapper(qsc_pb2.GetAddressFromPKResp)
    def GetAddressFromPK(self, request: qsc_pb2.GetAddressFromPKReq, context) -> qsc_pb2.GetAddressFromPKResp:
        return qsc_pb2.GetAddressFromPKResp(address=address_from_pk(request.pk))

    @GrpcExceptionWrapper(qsc_pb2.GetPeersStatResp)
    def GetPeersStat(self, request: qsc_pb2.GetPeersStatReq, context) -> qsc_pb2.GetPeersStatResp:
        peers_stat_resp = qsc_pb2.GetPeersStatResp()
        peers_stat = self.qrlnode.get_peers_stat()

        for stat in peers_stat:
            peers_stat_resp.peers_stat.extend([stat])

        return peers_stat_resp

    @GrpcExceptionWrapper(qsc_pb2.IsSlaveResp)
    def IsSlave(self, request: qsc_pb2.IsSlaveReq, context) -> qsc_pb2.IsSlaveResp:
        return qsc_pb2.IsSlaveResp(result=self.qrlnode.is_slave(request.master_address, request.slave_pk))

    @GrpcExceptionWrapper(qsc_pb2.GetNodeStateResp)
    def GetNodeState(self, request: qsc_pb2.GetNodeStateReq, context) -> qsc_pb2.GetNodeStateResp:
        return qsc_pb2.GetNodeStateResp(info=self.qrlnode.get_node_info())


    def GetFinalityCertificate(self, request: qsc_pb2.GetFinalityCertificateReq,
                               context) -> qsc_pb2.GetFinalityCertificateResp:
        certificate = self.qrlnode.get_finality_certificate(request.height)
        return qsc_pb2.GetFinalityCertificateResp(
            finalized_height=certificate['finalized_height'],
            block_number=certificate['block_number'],
            header_hash=certificate['header_hash'],
            state_root=certificate['state_root'])


    @GrpcExceptionWrapper(qsc_pb2.GetStakingInfoResp)
    def GetStakingInfo(self, request: qsc_pb2.GetStakingInfoReq,
                       context) -> qsc_pb2.GetStakingInfoResp:
        info = self.qrlnode.get_staking_info(request.address)
        height = int(self.qrlnode.block_height) + 1
        return qsc_pb2.GetStakingInfoResp(
            address=bytes(request.address),
            min_stake=int(pos.min_stake_at(height)),
            unbonding_blocks=int(config.dev.stake_unbonding_blocks),
            activation_height=int(config.dev.stake_activation_height),
            finalized_height=info['finalized_height'],
            activated=info['activated'],
            staked_balance=info['staked_balance'],
            unbonding_balance=info['unbonding_balance'],
            unbonding_height=info['unbonding_height'],
            pending_reward=info['pending_reward'],
            missed_proposals=int(info.get('missed_proposals', 0)),
            liveness_window_blocks=int(info.get('liveness_window_blocks', 0)),
            delegated_in=int(info.get('delegated_in', 0)),
            delegated_out=int(info.get('delegated_out', 0)))

    @GrpcExceptionWrapper(qsc_pb2.GetKnownPeersResp)
    def GetKnownPeers(self, request: qsc_pb2.GetKnownPeersReq, context) -> qsc_pb2.GetKnownPeersResp:
        response = qsc_pb2.GetKnownPeersResp()
        response.node_info.CopyFrom(self.qrlnode.get_node_info())
        response.known_peers.extend([qsc_pb2.Peer(ip=p) for p in self.qrlnode.peer_manager.known_peer_addresses])

        return response

    @GrpcExceptionWrapper(qsc_pb2.GetStatsResp)
    def GetStats(self, request: qsc_pb2.GetStatsReq, context) -> qsc_pb2.GetStatsResp:
        response = qsc_pb2.GetStatsResp()
        response.node_info.CopyFrom(self.qrlnode.get_node_info())

        response.epoch = self.qrlnode.epoch
        response.uptime_network = self.qrlnode.uptime_network
        response.block_last_reward = self.qrlnode.block_last_reward
        response.coins_total_supply = int(self.qrlnode.coin_supply_max)
        response.coins_emitted = int(self.qrlnode.coin_supply)

        response.block_time_mean = 0
        response.block_time_sd = 0

        if request.include_timeseries:
            tmp = list(self.qrlnode.get_block_timeseries(config.dev.block_timeseries_size))
            response.block_timeseries.extend(tmp)
            if len(tmp) > 2:
                vals = [v.time_last for v in tmp[1:]]
                response.block_time_mean = int(mean(vals))
                response.block_time_sd = int(variance(vals) ** 0.5)
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetChainStatsResp)
    def GetChainStats(self, request: qsc_pb2.GetChainStatsReq, context) -> qsc_pb2.GetChainStatsResp:
        response = qsc_pb2.GetChainStatsResp()
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return response
        for (path, dirs, files) in os.walk(config.user.data_dir + "/state"):
            for f in files:
                filename = os.path.join(path, f)
                try:
                    response.state_size += os.path.getsize(filename)
                except OSError:
                    # LevelDB compacts and removes table files while this walk is
                    # in progress; a file that vanished is not an error and must
                    # not fail the whole request.
                    continue

        response.state_size_mb = str(response.state_size / (1024 * 1024))
        response.state_size_gb = str(response.state_size / (1024 * 1024 * 1024))
        return response

    @GrpcExceptionWrapper(qsc_pb2.ParseAddressResp)
    def ParseAddress(self, request: qsc_pb2.ParseAddressReq, context) -> qsc_pb2.ParseAddressResp:
        response = qsc_pb2.ParseAddressResp()
        response.is_valid = address_is_well_formed(request.address)
        if len(request.address) == 64:
            response.desc.hash_function = 'SHA2-256'
            response.desc.signature_scheme = 'PQC'
            response.desc.tree_height = 0
            response.desc.signatures = 0
            response.desc.address_format = 'SHA2-512'
            return response
        # Legacy descriptor addresses are no longer supported; return validity only.
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetAddressStateResp)
    def GetAddressState(self, request: qsc_pb2.GetAddressStateReq, context) -> qsc_pb2.GetAddressStateResp:
        address_state = self.qrlnode.get_address_state(request.address,
                                                       request.exclude_ots_bitfield,
                                                       request.exclude_transaction_hashes)
        return qsc_pb2.GetAddressStateResp(state=address_state.pbdata)

    @GrpcExceptionWrapper(qsc_pb2.GetOptimizedAddressStateResp)
    def GetOptimizedAddressState(self,
                                 request: qsc_pb2.GetAddressStateReq,
                                 context) -> qsc_pb2.GetOptimizedAddressStateResp:
        address_state = self.qrlnode.get_optimized_address_state(request.address)
        return qsc_pb2.GetOptimizedAddressStateResp(state=address_state.pbdata)

    @GrpcExceptionWrapper(qsc_pb2.GetMultiSigAddressStateResp)
    def GetMultiSigAddressState(self,
                                request: qsc_pb2.GetMultiSigAddressStateReq,
                                context) -> qsc_pb2.GetMultiSigAddressStateResp:
        multi_sig_address_state = self.qrlnode.get_multi_sig_address_state(request.address)
        if multi_sig_address_state is None:
            return qsc_pb2.GetMultiSigAddressStateResp()
        return qsc_pb2.GetMultiSigAddressStateResp(state=multi_sig_address_state.pbdata)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def TransferCoins(self, request: qsc_pb2.TransferCoinsReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] TransferCoins")
        tx = self.qrlnode.create_send_tx(addrs_to=request.addresses_to,
                                         amounts=request.amounts,
                                         message_data=request.message_data,
                                         fee=request.fee,
                                         public_key=request.xmss_pk,
                                         master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.PushTransactionResp)
    def PushTransaction(self, request: qsc_pb2.PushTransactionReq, context) -> qsc_pb2.PushTransactionResp:
        logger.debug("[PublicAPI] PushTransaction")
        answer = qsc_pb2.PushTransactionResp()

        peer_ip = self._peer_ip(context)
        if not self._check_and_update_tx_rate_limit(peer_ip):
            answer.error_description = 'rate limit exceeded'
            answer.error_code = qsc_pb2.PushTransactionResp.VALIDATION_FAILED
            return answer

        try:
            tx = Transaction.from_pbdata(request.transaction_signed)
            tx.update_txhash()

            if not tx.validate_size():
                answer.error_description = 'transaction size is too long'
                answer.error_code = qsc_pb2.PushTransactionResp.VALIDATION_FAILED
            elif not tx.validate(verify_signature=True):
                # Not always the signature: validate() also covers the
                # envelope version and per-type field rules (e.g. a 64-byte
                # secret_hash before the keccak512 fork). Surface the actual
                # reason instead of mislabelling every failure as a bad
                # signature.
                answer.error_description = (
                    tx.validation_error or 'signature validation failed for transaction')
                answer.error_code = qsc_pb2.PushTransactionResp.VALIDATION_FAILED
            elif not self.qrlnode.validate_send_tx(tx):
                # State validation used to happen only asynchronously in the
                # tx processor, after this call had already reported
                # SUBMITTED: an invalid timelock claim/refund (wrong secret,
                # double claim, early refund, late claim) was silently
                # dropped and the client waited out its confirmation timeout
                # holding the sender nonce. Validate against the next block
                # now and refuse with the reason. This is the same check the
                # processor runs (check_nonce=False), so nothing that would
                # have entered the pool is refused here; the per-IP rate
                # limit above bounds the extra work.
                # Name the height: some refusals are 'too early' (claim
                # before unlock, refund before its window) and the same
                # signed transaction may be resubmitted later, while others
                # (wrong secret, settled lock) will never become valid.
                answer.error_description = (
                    '%s (not valid at next block height %d)'
                    % (tx.validation_error or 'transaction failed state validation',
                       int(self.qrlnode.block_height) + 1))
                answer.error_code = qsc_pb2.PushTransactionResp.VALIDATION_FAILED
            else:
                accepted = self.qrlnode.submit_send_tx(tx)
                if accepted is False:
                    answer.error_description = 'transaction rejected by the pool'
                    answer.error_code = qsc_pb2.PushTransactionResp.ERROR
                else:
                    answer.error_code = qsc_pb2.PushTransactionResp.SUBMITTED
                    answer.tx_hash = tx.txhash

        except Exception as e:
            # Log the detail server-side; returning a traceback to an anonymous
            # caller discloses internal paths and library versions.
            logger.warning('PushTransaction failed: %s', e)
            logger.debug('PushTransaction traceback: %s', traceback.format_exc())
            answer.error_description = 'malformed transaction'
            answer.error_code = qsc_pb2.PushTransactionResp.ERROR

        return answer

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetMultiSigCreateTxn(self, request: qsc_pb2.MultiSigCreateTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetMultiSigCreateTxnReq")
        tx = self.qrlnode.create_multi_sig_txn(signatories=request.signatories,
                                               weights=request.weights,
                                               threshold=request.threshold,
                                               fee=request.fee,
                                               public_key=request.xmss_pk,
                                               master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetMultiSigSpendTxn(self, request: qsc_pb2.MultiSigSpendTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetMultiSigSpendTxnReq")
        tx = self.qrlnode.create_multi_sig_spend_txn(multi_sig_address=request.multi_sig_address,
                                                     addrs_to=request.addrs_to,
                                                     amounts=request.amounts,
                                                     expiry_block_number=request.expiry_block_number,
                                                     fee=request.fee,
                                                     public_key=request.xmss_pk,
                                                     master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetMultiSigVoteTxn(self, request: qsc_pb2.MultiSigVoteTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetMultiSigSpendTxnReq")
        tx = self.qrlnode.create_multi_sig_vote_txn(shared_key=request.shared_key,
                                                    unvote=request.unvote,
                                                    fee=request.fee,
                                                    public_key=request.xmss_pk,
                                                    master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetMessageTxn(self, request: qsc_pb2.MessageTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetMessageTxn")
        tx = self.qrlnode.create_message_txn(message_hash=request.message,
                                             addr_to=request.addr_to,
                                             fee=request.fee,
                                             public_key=request.xmss_pk,
                                             master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetTokenTxn(self, request: qsc_pb2.TokenTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetTokenTxn")
        tx = self.qrlnode.create_token_txn(symbol=request.symbol,
                                           name=request.name,
                                           owner=request.owner,
                                           decimals=request.decimals,
                                           initial_balances=request.initial_balances,
                                           fee=request.fee,
                                           public_key=request.xmss_pk,
                                           master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetTransferTokenTxn(self, request: qsc_pb2.TransferTokenTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetTransferTokenTxn")
        bin_token_txhash = bytes(hstr2bin(request.token_txhash.decode()))
        tx = self.qrlnode.create_transfer_token_txn(addrs_to=request.addresses_to,
                                                    token_txhash=bin_token_txhash,
                                                    amounts=request.amounts,
                                                    fee=request.fee,
                                                    public_key=request.xmss_pk,
                                                    master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetSlaveTxn(self, request: qsc_pb2.SlaveTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetSlaveTxn")
        tx = self.qrlnode.create_slave_tx(slave_pks=request.slave_pks,
                                          access_types=request.access_types,
                                          fee=request.fee,
                                          public_key=request.xmss_pk,
                                          master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.TransferCoinsResp)
    def GetLatticeTxn(self, request: qsc_pb2.LatticeTxnReq, context) -> qsc_pb2.TransferCoinsResp:
        logger.debug("[PublicAPI] GetLatticeTxn")
        tx = self.qrlnode.create_lattice_tx(pk1=request.pk1,
                                            pk2=request.pk2,
                                            pk3=request.pk3,
                                            fee=request.fee,
                                            public_key=request.xmss_pk,
                                            master_addr=request.master_addr)

        extended_transaction_unsigned = qsc_pb2.TransactionExtended(tx=tx.pbdata,
                                                                    addr_from=tx.addr_from,
                                                                    size=tx.size)
        return qsc_pb2.TransferCoinsResp(extended_transaction_unsigned=extended_transaction_unsigned)

    @GrpcExceptionWrapper(qsc_pb2.GetObjectResp)
    def GetObject(self, request: qsc_pb2.GetObjectReq, context) -> qsc_pb2.GetObjectResp:
        logger.debug("[PublicAPI] GetObject")
        answer = qsc_pb2.GetObjectResp()
        answer.found = False
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return answer

        # FIXME: We need a unified way to access and validate data.
        query = bytes(request.query)  # query will be as a string, if Q is detected convert, etc.

        try:
            if AddressState.address_is_valid(query):
                if self.qrlnode.get_address_is_used(query):
                    address_state = self.qrlnode.get_optimized_address_state(query)
                    if address_state is not None:
                        answer.found = True
                        answer.address_state.CopyFrom(address_state.pbdata)
                        return answer
        except ValueError:
            pass

        transaction_block_number = self.qrlnode.get_transaction(query)
        transaction = None
        blockheader = None
        if transaction_block_number:
            transaction, block_number = transaction_block_number
            answer.found = True
            block = self.qrlnode.get_block_from_index(block_number)
            blockheader = block.blockheader.pbdata
            timestamp = block.blockheader.timestamp
        else:
            transaction_timestamp = self.qrlnode.get_unconfirmed_transaction(query)
            if transaction_timestamp:
                transaction, timestamp = transaction_timestamp
                answer.found = True

        if transaction:
            txextended = qsc_pb2.TransactionExtended(header=blockheader,
                                                     tx=transaction.pbdata,
                                                     addr_from=transaction.addr_from,
                                                     size=transaction.size,
                                                     timestamp_seconds=timestamp)
            answer.transaction.CopyFrom(txextended)
            return answer

        # NOTE: This is temporary, indexes are accepted for blocks
        try:
            block = self.qrlnode.get_block_from_hash(query)
            if block is None or (block.block_number == 0 and block.prev_headerhash != config.user.genesis_prev_headerhash):
                query_str = query.decode()
                query_index = int(query_str)
                block = self.qrlnode.get_block_from_index(query_index)
                if not block:
                    return answer

            answer.found = True
            block_extended = qsc_pb2.BlockExtended()
            block_extended.header.CopyFrom(block.blockheader.pbdata)
            block_extended.size = block.size
            for transaction in block.transactions:
                tx = Transaction.from_pbdata(transaction)
                extended_tx = qsc_pb2.TransactionExtended(tx=transaction,
                                                          addr_from=tx.addr_from,
                                                          size=tx.size,
                                                          timestamp_seconds=block.blockheader.timestamp)
                block_extended.extended_transactions.extend([extended_tx])
            answer.block_extended.CopyFrom(block_extended)
            return answer
        except Exception:
            pass

        return answer

    @GrpcExceptionWrapper(qsc_pb2.GetPolicyResp)
    def GetPolicy(self, request: qsc_pb2.GetPolicyReq, context) -> qsc_pb2.GetPolicyResp:
        """Read-only view of the committed policy record (governance §6).

        An absent record is reported as ``present=false`` with an empty record:
        the compiled defaults are in force, and that is not an error.
        """
        height = int(getattr(request, 'height', 0) or 0)
        response = qsc_pb2.GetPolicyResp()
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return response
        if height:
            response.height = height
            record = self.qrlnode.get_policy_at(height)
        else:
            response.height = self.qrlnode.block_height
            record = self.qrlnode.get_policy()
        if record.revision or len(record.active) or len(record.scheduled):
            response.present = True
            response.policy.CopyFrom(record)
        from qsc.core import policy as policy_module, pos
        response.rule_in_force.CopyFrom(
            policy_module.record_rule(record, int(pos.min_stake_at(response.height)),
                                      height=int(response.height)))
        return response

    def GetLatestData(self, request: qsc_pb2.GetLatestDataReq, context) -> qsc_pb2.GetLatestDataResp:
        logger.debug("[PublicAPI] GetLatestData")
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return qsc_pb2.GetLatestDataResp()
        response = qsc_pb2.GetLatestDataResp()

        all_requested = request.filter == qsc_pb2.GetLatestDataReq.ALL
        quantity = min(request.quantity, self.MAX_REQUEST_QUANTITY)

        if all_requested or request.filter == qsc_pb2.GetLatestDataReq.BLOCKHEADERS:
            result = []
            for blk in self.qrlnode.get_latest_blocks(offset=request.offset, count=quantity):
                transaction_count = qsc_pb2.TransactionCount()
                for tx in blk.transactions:
                    transaction_count.count[CODEMAP[tx.WhichOneof('transactionType')]] += 1

                result.append(qsc_pb2.BlockHeaderExtended(header=blk.blockheader.pbdata,
                                                          transaction_count=transaction_count))
            response.blockheaders.extend(result)

        if all_requested or request.filter == qsc_pb2.GetLatestDataReq.TRANSACTIONS:
            result = []
            for tx in self.qrlnode.get_latest_transactions(offset=request.offset, count=quantity):
                # FIXME: Improve this once we have a proper database schema
                block_index = self.qrlnode.get_blockidx_from_txhash(tx.txhash)
                block = self.qrlnode.get_block_from_index(block_index)
                header = None
                if block:
                    header = block.blockheader.pbdata
                txextended = qsc_pb2.TransactionExtended(header=header,
                                                         tx=tx.pbdata,
                                                         addr_from=tx.addr_from,
                                                         size=tx.size)
                result.append(txextended)

            response.transactions.extend(result)

        if all_requested or request.filter == qsc_pb2.GetLatestDataReq.TRANSACTIONS_UNCONFIRMED:
            result = []
            for tx_info in self.qrlnode.get_latest_transactions_unconfirmed(offset=request.offset, count=quantity):
                tx = tx_info.transaction
                txextended = qsc_pb2.TransactionExtended(header=None,
                                                         tx=tx.pbdata,
                                                         addr_from=tx.addr_from,
                                                         size=tx.size,
                                                         timestamp_seconds=tx_info.timestamp)
                result.append(txextended)
            response.transactions_unconfirmed.extend(result)

        return response

    # Obsolete
    # @GrpcExceptionWrapper(qsc_pb2.GetTransactionsByAddressResp)
    # def GetTransactionsByAddress(self,
    #                              request: qsc_pb2.GetTransactionsByAddressReq,
    #                              context) -> qsc_pb2.GetTransactionsByAddressResp:
    #     logger.debug("[PublicAPI] GetTransactionsByAddress")
    #     response = qsc_pb2.GetTransactionsByAddressResp()
    #     mini_transactions, balance = self.qrlnode.get_transactions_by_address(request.address)
    #     response.mini_transactions.extend(mini_transactions)
    #     response.balance = balance
    #     return response

    @GrpcExceptionWrapper(qsc_pb2.GetMiniTransactionsByAddressResp)
    def GetMiniTransactionsByAddress(self,
                                     request: qsc_pb2.GetMiniTransactionsByAddressReq,
                                     context) -> qsc_pb2.GetMiniTransactionsByAddressResp:
        logger.debug("[PublicAPI] GetTransactionsByAddress")
        return self.qrlnode.get_mini_transactions_by_address(request.address,
                                                             self._page_size(request.item_per_page),
                                                             request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetTransactionsByAddressResp)
    def GetTransactionsByAddress(self,
                                 request: qsc_pb2.GetTransactionsByAddressReq,
                                 context) -> qsc_pb2.GetTransactionsByAddressResp:
        logger.debug("[PublicAPI] GetTransactionsByAddress")
        return self.qrlnode.get_transactions_by_address(request.address,
                                                        self._page_size(request.item_per_page),
                                                        request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetTokensByAddressResp)
    def GetTokensByAddress(self,
                           request: qsc_pb2.GetTransactionsByAddressReq,
                           context) -> qsc_pb2.GetTokensByAddressResp:
        logger.debug("[PublicAPI] GetTokensByAddress")
        return self.qrlnode.get_tokens_by_address(request.address,
                                                  self._page_size(request.item_per_page),
                                                  request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetSlavesByAddressResp)
    def GetSlavesByAddress(self,
                           request: qsc_pb2.GetTransactionsByAddressReq,
                           context) -> qsc_pb2.GetSlavesByAddressResp:
        logger.debug("[PublicAPI] GetSlavesByAddress")
        return self.qrlnode.get_slaves_by_address(request.address,
                                                  self._page_size(request.item_per_page),
                                                  request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetLatticePKsByAddressResp)
    def GetLatticePKsByAddress(self,
                               request: qsc_pb2.GetTransactionsByAddressReq,
                               context) -> qsc_pb2.GetLatticePKsByAddressResp:
        logger.debug("[PublicAPI] GetLatticePKsByAddress")
        return self.qrlnode.get_lattice_pks_by_address(request.address,
                                                       self._page_size(request.item_per_page),
                                                       request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetMultiSigAddressesByAddressResp)
    def GetMultiSigAddressesByAddress(self,
                                      request: qsc_pb2.GetTransactionsByAddressReq,
                                      context) -> qsc_pb2.GetMultiSigAddressesByAddressResp:
        logger.debug("[PublicAPI] GetMultiSigAddressesByAddress")
        return self.qrlnode.get_multi_sig_addresses_by_address(request.address,
                                                               self._page_size(request.item_per_page),
                                                               request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetMultiSigSpendTxsByAddressResp)
    def GetMultiSigSpendTxsByAddress(self,
                                     request: qsc_pb2.GetMultiSigSpendTxsByAddressReq,
                                     context) -> qsc_pb2.GetMultiSigSpendTxsByAddressResp:
        logger.debug("[PublicAPI] GetMultiSigSpendTxsByAddress")
        return self.qrlnode.get_multi_sig_spend_txs_by_address(request.address,
                                                               self._page_size(request.item_per_page),
                                                               request.page_number,
                                                               request.filter_type)

    @GrpcExceptionWrapper(qsc_pb2.GetInboxMessagesByAddressResp)
    def GetInboxMessagesByAddress(self,
                                  request: qsc_pb2.GetTransactionsByAddressReq,
                                  context) -> qsc_pb2.GetInboxMessagesByAddressResp:
        logger.debug("[PublicAPI] GetInboxMessagesByAddress")
        return self.qrlnode.get_inbox_messages_by_address(request.address,
                                                          self._page_size(request.item_per_page),
                                                          request.page_number)

    @GrpcExceptionWrapper(qsc_pb2.GetVoteStatsResp)
    def GetVoteStats(self,
                     request: qsc_pb2.GetVoteStatsReq,
                     context) -> qsc_pb2.GetVoteStatsResp:
        logger.debug("[PublicAPI] GetVoteStats")
        return self.qrlnode.get_vote_stats(request.multi_sig_spend_tx_hash)

    @GrpcExceptionWrapper(qsc_pb2.GetTransactionResp)
    def GetTransaction(self, request: qsc_pb2.GetTransactionReq, context) -> qsc_pb2.GetTransactionResp:
        logger.debug("[PublicAPI] GetTransaction")
        response = qsc_pb2.GetTransactionResp()
        tx_blocknumber = self.qrlnode.get_transaction(request.tx_hash)
        if tx_blocknumber:
            response.tx.MergeFrom(tx_blocknumber[0].pbdata)
            response.confirmations = self.qrlnode.block_height - tx_blocknumber[1] + 1
            response.block_number = tx_blocknumber[1]
            response.block_header_hash = self.qrlnode.get_block_header_hash_by_number(tx_blocknumber[1])
        else:
            tx_timestamp = self.qrlnode.get_unconfirmed_transaction(request.tx_hash)
            if tx_timestamp:
                response.tx.MergeFrom(tx_timestamp[0].pbdata)
                response.confirmations = 0

        return response

    @GrpcExceptionWrapper(qsc_pb2.GetBalanceResp)
    def GetBalance(self, request: qsc_pb2.GetBalanceReq, context) -> qsc_pb2.GetBalanceResp:
        logger.debug("[PublicAPI] GetBalance")
        address_state = self.qrlnode.get_optimized_address_state(request.address)
        response = qsc_pb2.GetBalanceResp(balance=address_state.balance)
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetAccountProofResp)
    def GetAccountProof(self, request: qsc_pb2.GetAccountProofReq, context) -> qsc_pb2.GetAccountProofResp:
        logger.debug("[PublicAPI] GetAccountProof")
        response = qsc_pb2.GetAccountProofResp()
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return response
        if not request.address:
            if context is not None:
                context.set_code(grpc.StatusCode.INVALID_ARGUMENT)
                context.set_details('address is required')
            return response

        proof = self.qrlnode.get_account_proof(request.address, request.header_hash)
        if proof.get('error') == 'block_not_found':
            if context is not None:
                context.set_code(grpc.StatusCode.NOT_FOUND)
                context.set_details('block not found')
            return response
        if proof.get('error') == 'state_tree_unavailable':
            if context is not None:
                context.set_code(grpc.StatusCode.UNAVAILABLE)
                context.set_details('state tree is not available')
            return response
        if proof.get('error') == 'proof_not_available':
            if context is not None:
                context.set_code(grpc.StatusCode.NOT_FOUND)
                context.set_details('state proof is not available for this block')
            return response

        response.found = proof['found']
        response.address = proof['address']
        response.header_hash = proof['header_hash']
        response.block_number = proof['block_number']
        response.state_root = proof['state_root']
        if proof['value'] is not None:
            response.value = proof['value']
        response.siblings.extend(proof['siblings'])
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetStateSnapshotResp)
    def GetStateSnapshot(self, request: qsc_pb2.GetStateSnapshotReq, context) -> qsc_pb2.GetStateSnapshotResp:
        logger.debug("[PublicAPI] GetStateSnapshot")
        if self._snapshot_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return qsc_pb2.GetStateSnapshotResp()
        page = self.qrlnode.get_state_snapshot_page(
            request.header_hash, request.after,
            min(request.limit or 100, self.MAX_SNAPSHOT_PAGE_SIZE))
        if page is None:
            if context is not None:
                context.set_code(grpc.StatusCode.NOT_FOUND)
                context.set_details('snapshot is not available for this block')
            return qsc_pb2.GetStateSnapshotResp()

        response = qsc_pb2.GetStateSnapshotResp()
        response.header_hash = page['header_hash']
        response.block_number = page['block_number']
        response.state_root = page['state_root']
        response.total_coin_supply = page['total_coin_supply']
        for account in page['accounts']:
            item = response.accounts.add()
            item.address = bytes.fromhex(account['address'])
            item.value = bytes.fromhex(account['value'])
            for key, value in account['raw']:
                entry = item.raw.add()
                entry.key = bytes.fromhex(key)
                entry.value = bytes.fromhex(value)
        response.next_after = page['next_after']
        response.done = page['done']
        if page.get('validator_registry'):
            response.validator_registry = bytes.fromhex(page['validator_registry'])
        if page.get('policy'):
            response.policy = bytes.fromhex(page['policy'])
        if page.get('delegation_book'):
            response.delegation_book = bytes.fromhex(page['delegation_book'])
        if page.get('timelock_set'):
            response.timelock_set = bytes.fromhex(page['timelock_set'])
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetTotalBalanceResp)
    def GetTotalBalance(self, request: qsc_pb2.GetTotalBalanceReq, context) -> qsc_pb2.GetTotalBalanceResp:
        logger.debug("[PublicAPI] GetTotalBalance")
        response = qsc_pb2.GetBalanceResp(balance=0)

        for address in list(request.addresses)[:self.MAX_REQUEST_QUANTITY]:
            address_state = self.qrlnode.get_optimized_address_state(address)
            response.balance += address_state.balance

        return response

    @GrpcExceptionWrapper(qsc_pb2.GetOTSResp)
    def GetOTS(self, request: qsc_pb2.GetOTSReq, context) -> qsc_pb2.GetOTSResp:
        logger.debug("[PublicAPI] GetOTS")

        # The signature-derived fallback scans the whole address history, so
        # rate-limit this unauthenticated endpoint to avoid turning that into a
        # cheap DoS vector.
        if not self._check_and_update_ots_rate_limit(self._peer_ip(context)):
            context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
            context.set_details('rate limit exceeded')
            return qsc_pb2.GetOTSResp()

        if len(request.address) == 64:
            # Stateless PQ address: there is no OTS index.
            return qsc_pb2.GetOTSResp()

        ots_bitfield_by_page, next_unused_ots_index, unused_ots_index_found = \
            self.qrlnode.get_ots(request.address,
                                 request.page_from,
                                 request.page_count,
                                 request.unused_ots_index_from)

        if next_unused_ots_index is None:
            # Fall back to deriving the index from signatures already committed
            # to the chain so a wallet restored from a seed can reconcile the
            # OTS state it has consumed.
            next_unused_ots_index = self.qrlnode.get_OTS_from_signatures(request.address)

        # Node-level enforcement: never advertise a reserved key as the next
        # normal OTS index. The top config.user.reserved_ots_keys keys are kept
        # for the final "transfer all" sweep, which computes the index itself.
        limit = self.qrlnode.normal_ots_index_limit(request.address)
        if next_unused_ots_index is not None and limit is not None and next_unused_ots_index >= limit:
            next_unused_ots_index = None
            unused_ots_index_found = False

        response = qsc_pb2.GetOTSResp(ots_bitfield_by_page=ots_bitfield_by_page,
                                      next_unused_ots_index=next_unused_ots_index,
                                      unused_ots_index_found=unused_ots_index_found)
        return response

    @GrpcExceptionWrapper(qsc_pb2.GetHeightResp)
    def GetHeight(self, request: qsc_pb2.GetHeightReq, context) -> qsc_pb2.GetHeightResp:
        logger.debug("[PublicAPI] GetHeight")
        return qsc_pb2.GetHeightResp(height=self.qrlnode.block_height)

    @GrpcExceptionWrapper(qsc_pb2.GetBlockResp)
    def GetBlock(self, request: qsc_pb2.GetBlockReq, context) -> qsc_pb2.GetBlockResp:
        logger.debug("[PublicAPI] GetBlock")
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return qsc_pb2.GetBlockResp()
        block = self.qrlnode.get_block_from_hash(request.header_hash)
        if block:
            return qsc_pb2.GetBlockResp(block=block.pbdata)
        return qsc_pb2.GetBlockResp()

    @GrpcExceptionWrapper(qsc_pb2.GetBlockByNumberResp)
    def GetBlockByNumber(self, request: qsc_pb2.GetBlockByNumberReq, context) -> qsc_pb2.GetBlockByNumberResp:
        logger.debug("[PublicAPI] GetBlockFromNumber")
        if self._block_rate_limited(context):
            if context is not None:
                context.set_code(grpc.StatusCode.RESOURCE_EXHAUSTED)
                context.set_details('rate limit exceeded')
            return qsc_pb2.GetBlockByNumberResp()
        block = self.qrlnode.get_block_from_index(request.block_number)
        if block:
            return qsc_pb2.GetBlockByNumberResp(block=block.pbdata)
        return qsc_pb2.GetBlockByNumberResp()
