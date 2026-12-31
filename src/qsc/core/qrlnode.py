# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from decimal import Decimal
from typing import Optional, List, Iterator, Tuple

from qsc.crypto.qrllib_compat import bin2hstr
from qsc.crypto.misc import address_from_pk
from twisted.internet import reactor

from qsc.core import config
from qsc.core import pos
from qsc.core.AddressState import AddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.ESyncState import ESyncState
from qsc.core.finality import FinalityManager
from qsc.core.state_commitment import address_key
from qsc.core import delegation
from qsc.core.validator_registry import find_by_address
from qsc.core.state_snapshot import (read_snapshot_file, snapshot_page,
                                     snapshot_page_from_dict, snapshot_path)
from qsc.core.metrics import render_metrics
from qsc.core.misc import ntp
from qsc.core.misc.logger import logger
from qsc.core.node import BlockProcessor, SyncState
from qsc.core.p2p.p2pChainManager import P2PChainManager
from qsc.core.p2p.p2pPeerManager import P2PPeerManager
from qsc.core.p2p.p2pTxManagement import P2PTxManagement
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from qsc.core.txs.multisig.MultiSigVote import MultiSigVote
from qsc.core.txs.LatticeTransaction import LatticeTransaction
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2


class QRLNode:
    def __init__(self, mining_address: bytes):
        self.start_time = ntp.getTime()
        self._sync_state = SyncState()

        self.peer_manager = P2PPeerManager()
        self.peer_manager.load_peer_addresses()

        self.p2pchain_manager = P2PChainManager()

        self.tx_manager = P2PTxManagement()

        self._chain_manager = None  # FIXME: REMOVE. This is temporary
        self._p2pfactory = None  # FIXME: REMOVE. This is temporary

        self._block_processor = None

        self.mining_address = mining_address

        self.finality_manager = None
        self._finality_keyring = {}
        self._finality_key = None

        reactor.callLater(10, self.monitor_chain_state)

    ####################################################
    ####################################################
    ####################################################
    ####################################################

    @property
    def version(self):
        return config.dev.version

    @property
    def sync_state(self) -> SyncState:
        return self._sync_state

    @property
    def state(self):
        if self._p2pfactory is None:
            return ESyncState.unknown.value
        # FIXME
        return self._p2pfactory.sync_state.state.value

    @property
    def num_connections(self):
        if self._p2pfactory is None:
            return 0
        return self._p2pfactory.num_connections

    @property
    def num_known_peers(self):
        return len(self.peer_manager.known_peer_addresses)

    @property
    def uptime(self):
        return ntp.getTime() - self.start_time

    @property
    def block_height(self):
        return self._chain_manager.height

    @property
    def epoch(self):
        if not self._chain_manager.last_block:
            return 0
        return self._chain_manager.last_block.block_number // config.dev.blocks_per_epoch

    @property
    def uptime_network(self):
        block_one = self._chain_manager.get_block_by_number(1)
        network_uptime = 0
        if block_one:
            network_uptime = ntp.getTime() - block_one.timestamp
        return network_uptime

    @property
    def block_last_reward(self):
        if not self._chain_manager.last_block:
            return 0

        return self._chain_manager.last_block.block_reward

    @property
    def block_time_mean(self):
        block = self._chain_manager.last_block

        prev_block_metadata = self._chain_manager.get_block_metadata(block.prev_headerhash)
        if prev_block_metadata is None:
            return config.dev.block_timing_in_seconds

        movavg = self._chain_manager.get_measurement(config.dev,
                                                     block.timestamp,
                                                     block.prev_headerhash,
                                                     prev_block_metadata)
        return movavg

    @property
    def block_time_sd(self):
        # FIXME: Keep a moving var
        return 0

    @property
    def coin_supply(self):
        # FIXME: Keep a moving var
        return self._chain_manager.total_coin_supply

    @property
    def coin_supply_max(self):
        # FIXME: Keep a moving var
        return config.dev.max_coin_supply

    ####################################################
    ####################################################
    ####################################################
    ####################################################

    def get_peers_stat(self) -> list:
        return self.peer_manager.get_peers_stat()

    ####################################################
    ####################################################
    ####################################################
    ####################################################

    def monitor_chain_state(self):
        try:
            self._monitor_chain_state_once()
        except Exception as exc:
            logger.warning('Chain-state monitor failed: %s', exc)
        reactor.callLater(config.user.chain_state_broadcast_period, self.monitor_chain_state)

    def _monitor_chain_state_once(self):
        self.peer_manager.monitor_chain_state()

        last_block = self._chain_manager.last_block
        block_metadata = self._chain_manager.get_block_metadata(last_block.headerhash)
        node_chain_state = qsc_pb2.NodeChainState(block_number=last_block.block_number,
                                                  header_hash=last_block.headerhash,
                                                  cumulative_difficulty=bytes(block_metadata.cumulative_difficulty),
                                                  version=config.dev.version,
                                                  timestamp=ntp.getTime(),
                                                  finalized_height=self._chain_manager.finalized_height())

        if self.finality_manager is not None and self.sync_state.state == ESyncState.synced:
            try:
                self.finality_manager.vote_tip(last_block)
            except Exception as exc:
                logger.warning('Could not broadcast finality vote: %s', exc)
            if self._p2pfactory is not None:
                try:
                    locked_block = self.finality_manager.unfinalized_locked_block()
                    if locked_block is not None:
                        key = (int(locked_block.block_number),
                               int(self.finality_manager._vote_round(locked_block)))
                        if key != getattr(self, '_locked_block_round', None):
                            self._locked_block_round = key
                            self._p2pfactory.broadcast_block(locked_block)
                except Exception as exc:
                    logger.warning('Could not rebroadcast locked block: %s', exc)
        self._resubmit_persisted_slash()

        if self._p2pfactory is not None:
            self._p2pfactory.request_peer_blockheight()
        self.peer_manager.broadcast_chain_state(node_chain_state=node_chain_state)
        channel = self.peer_manager.get_better_chain(node_chain_state)
        logger.debug('Got better chain %s', channel)
        if channel:
            logger.debug('Connection id >> %s', channel.peer)
            channel.send_get_headerhash_list(self._chain_manager.height)

    # FIXME: REMOVE. This is temporary
    def set_chain_manager(self, chain_manager: ChainManager):
        self._chain_manager = chain_manager
        self._init_finality_manager()

    def set_finality_keyring(self, keyring: dict):
        self._finality_keyring = dict(keyring or {})
        self._init_finality_manager()

    def set_finality_key(self, key: dict):
        self._finality_key = key
        if self.finality_manager is not None:
            self.finality_manager.set_key(key)
        else:
            self._init_finality_manager()

    def _init_finality_manager(self):
        if self._chain_manager is None:
            return
        keyring = self._finality_keyring
        if not keyring:
            # A keyring file is optional. The on-chain registry names the keys
            # that may vote, and FinalityManager weights them by bonded stake,
            # so a validator that only registers needs no local keyring file.
            keyring = FinalityManager._registry_keyring(self._chain_manager)
            if not keyring:
                return
            self._finality_keyring = keyring
        self.finality_manager = FinalityManager(self._chain_manager,
                                                keyring,
                                                self._finality_key)
        self.finality_manager.set_broadcast(self.broadcast_finality_vote)
        self.finality_manager.set_on_equivocation(self._submit_slash_evidence)
        self._chain_manager.set_pos_state(self.finality_manager.pos_state)
        setter = getattr(self._chain_manager, 'set_precommit_support', None)
        if callable(setter):
            setter(self.finality_manager.precommit_support)
        setter = getattr(self._chain_manager, 'set_prevote_support', None)
        if callable(setter):
            setter(self.finality_manager.prevote_support)
        self._wire_certificate_provider()

    def broadcast_finality_vote(self, vote):
        if self._p2pfactory is not None:
            self._p2pfactory.broadcast_finality_vote(vote)

    def _submit_slash_evidence(self, first_vote, conflicting_vote):
        entry = self._finality_keyring.get(first_vote.key_id)
        if not isinstance(entry, dict):
            return
        from qsc.crypto.misc import address_from_pk
        stake_address = address_from_pk(bytes.fromhex(entry['public_key']))
        staked = self._chain_manager.get_staked_balance(stake_address)
        unbonding = self._chain_manager.get_unbonding_balance(stake_address)
        if staked + unbonding == 0:
            return
        unbonding_height = self._chain_manager.get_unbonding_height(stake_address)
        tx = SlashTransaction.create(bytes.fromhex(entry['public_key']),
                                     first_vote.algorithm,
                                     first_vote.height,
                                     first_vote.headerhash, first_vote.signature,
                                     conflicting_vote.headerhash,
                                     conflicting_vote.signature,
                                     staked, unbonding, unbonding_height, fee=0)
        if self._p2pfactory is not None:
            self._p2pfactory.add_unprocessed_txn(tx, '127.0.0.1')

    def _resubmit_persisted_slash(self):
        if self._p2pfactory is None or self._chain_manager is None:
            return
        for evidence in self._chain_manager.get_slash_evidence():
            entry = self._finality_keyring.get(evidence.get('key_id'))
            if not isinstance(entry, dict):
                continue
            try:
                from qsc.crypto.misc import address_from_pk
                public_key = bytes.fromhex(entry['public_key'])
                stake_address = address_from_pk(public_key)
                staked = self._chain_manager.get_staked_balance(stake_address)
                unbonding = self._chain_manager.get_unbonding_balance(stake_address)
                unbonding_height = self._chain_manager.get_unbonding_height(stake_address)
                if staked + unbonding == 0:
                    continue
                tx = SlashTransaction.create(
                    public_key, evidence['algorithm'], int(evidence['height']),
                    bytes.fromhex(evidence['hash_a']), bytes.fromhex(evidence['signature_a']),
                    bytes.fromhex(evidence['hash_b']), bytes.fromhex(evidence['signature_b']),
                    staked, unbonding, unbonding_height, fee=0)
                self._p2pfactory.add_unprocessed_txn(tx, '127.0.0.1')
            except Exception as exc:
                logger.warning('Could not resubmit slashing evidence: %s', exc)

    ####################################################
    ####################################################
    ####################################################
    ####################################################


    def get_metrics(self) -> str:
        height = 0
        finalized = 0
        base_fee = 0
        tx_pool = 0
        try:
            last_block = self._chain_manager.last_block
            height = last_block.block_number
            base_fee = int(last_block.blockheader.base_fee)
            finalized = self._chain_manager.finalized_height()
            tx_pool = len(self._chain_manager.tx_pool.get_pending_transactions())
        except Exception:
            pass
        sync_state = getattr(getattr(self._sync_state, 'state', None), 'name', 'unknown').lower()
        equivocations = 0
        if self.finality_manager is not None:
            equivocations = len(self.finality_manager._equivocated)
        return render_metrics((
            ('qsc_block_height', 'Current mainchain height', height, {}),
            ('qsc_finalized_height', 'Highest finalized height', finalized, {}),
            ('qsc_peer_count', 'Connected peers', self.num_connections, {}),
            ('qsc_known_peers', 'Known peer addresses', self.num_known_peers, {}),
            ('qsc_tx_pool', 'Transactions in the merged pool', tx_pool, {}),
            ('qsc_base_fee_shor', 'Current per-byte base fee in shor', base_fee, {}),
            ('qsc_uptime_seconds', 'Node uptime in seconds', int(self.uptime), {}),
            ('qsc_finality_equivocations', 'Validators excluded for equivocation', equivocations, {}),
            ('qsc_synced', '1 when the node reports synced', 1 if sync_state == 'synced' else 0, {}),
            ('qsc_sync_state', 'Current sync state', 1, {'sync': sync_state}),
        ))

    def _wire_certificate_provider(self):
        """Let the miner commit the quorum certificate for the parent block."""
        miner = getattr(self._block_processor, 'miner', None)
        if miner is None or self.finality_manager is None:
            return
        miner.set_certificate_provider(self.finality_manager.certificate)

    def start_block_processing(self):
        self._block_processor = BlockProcessor(chain_manager=self._chain_manager,
                        p2p_factory=self._p2pfactory,
                        sync_state=self._sync_state,
                        time_provider=ntp,
                        mining_address=self.mining_address)

        self._wire_certificate_provider()
        self._confirm_loaded_tip()
        self._warn_min_stake_cutover()
        self._block_processor.start()

    def _warn_min_stake_cutover(self):
        """Warn when a live validator is below the 100,000 QSC cutover floor."""
        if self._chain_manager is None:
            return
        activation = int(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT)
        height = int(self._chain_manager.height)
        if height >= activation:
            return
        try:
            short = pos.cutover_shortfall(
                self._chain_manager, height + 1,
                min_stake=int(pos.MIN_STAKE_100K))
        except Exception:
            return
        if short:
            logger.warning('Minimum stake cutover at #%d: %d active validator(s) '
                           'are below 100,000 QSC: %s', activation, len(short),
                           ', '.join('%s=%d shor' % (key_id, int(stake))
                                     for key_id, _address, stake in short))

    def _confirm_loaded_tip(self):
        """Sign our own chain tip so a restart can propose on top of it.

        The certificate for the tip is committed by the next block's header,
        but votes for already-finalized heights are dropped on receipt. Without
        this a restarted validator has a finalized tip and no certificate for
        it, and the chain stalls until a peer hands it votes it cannot accept.
        """
        if self.finality_manager is None or self._chain_manager is None:
            return
        try:
            self.finality_manager.confirm_loaded_tip(self._chain_manager.last_block)
        except Exception as exc:
            logger.warning('Could not sign the loaded chain tip: %s', exc)

    def start_listening(self):
        self._p2pfactory = P2PFactory(chain_manager=self._chain_manager,
                                      sync_state=self.sync_state,
                                      qsc_node=self)  # FIXME: Try to avoid cyclic references
        self.peer_manager.set_p2p_factory(self._p2pfactory)
        self._p2pfactory.start_listening()

    ####################################################
    ####################################################
    ####################################################
    ####################################################

    @staticmethod
    def validate_amount(amount_str: str) -> bool:
        # FIXME: Refactored code. Review Decimal usage all over the code
        try:
            Decimal(amount_str)
        except Exception:
            return False
        return True

    ####################################################
    ####################################################
    ####################################################
    ####################################################

    @staticmethod
    def create_multi_sig_txn(signatories: list,
                             weights: list,
                             threshold: int,
                             fee: int,
                             public_key: bytes,
                             master_addr: bytes):
        return MultiSigCreate.create(signatories=signatories,
                                     weights=weights,
                                     threshold=threshold,
                                     fee=fee,
                                     public_key=public_key,
                                     master_addr=master_addr)

    @staticmethod
    def create_multi_sig_spend_txn(multi_sig_address: bytes,
                                   addrs_to: list,
                                   amounts: list,
                                   expiry_block_number: int,
                                   fee: int,
                                   public_key: bytes,
                                   master_addr: bytes):
        return MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                    addrs_to=addrs_to,
                                    amounts=amounts,
                                    expiry_block_number=expiry_block_number,
                                    fee=fee,
                                    public_key=public_key,
                                    master_addr=master_addr)

    @staticmethod
    def create_multi_sig_vote_txn(shared_key: bytes,
                                  unvote: bool,
                                  fee: int,
                                  public_key: bytes,
                                  master_addr: bytes):
        return MultiSigVote.create(shared_key=shared_key,
                                   unvote=unvote,
                                   fee=fee,
                                   public_key=public_key,
                                   master_addr=master_addr)

    @staticmethod
    def create_message_txn(message_hash: bytes,
                           addr_to: bytes,
                           fee: int,
                           public_key: bytes,
                           master_addr: bytes):
        return MessageTransaction.create(message_hash=message_hash,
                                         addr_to=addr_to,
                                         fee=fee,
                                         public_key=public_key,
                                         master_addr=master_addr)

    @staticmethod
    def create_token_txn(symbol: bytes,
                         name: bytes,
                         owner: bytes,
                         decimals: int,
                         initial_balances,
                         fee: int,
                         public_key: bytes,
                         master_addr: bytes):
        return TokenTransaction.create(symbol,
                                       name,
                                       owner,
                                       decimals,
                                       initial_balances,
                                       fee,
                                       public_key,
                                       master_addr)

    @staticmethod
    def create_transfer_token_txn(addrs_to: list,
                                  token_txhash: bytes,
                                  amounts: list,
                                  fee: int,
                                  public_key: bytes,
                                  master_addr: bytes):
        return TransferTokenTransaction.create(token_txhash,
                                               addrs_to,
                                               amounts,
                                               fee,
                                               public_key,
                                               master_addr)

    def create_send_tx(self,
                       addrs_to: list,
                       amounts: list,
                       message_data: bytes,
                       fee: int,
                       public_key: bytes,
                       master_addr: bytes) -> TransferTransaction:
        addr_from = self.get_addr_from(public_key, master_addr)
        balance = self._chain_manager.get_address_balance(addr_from)
        if sum(amounts) + fee > balance:
            raise ValueError("Not enough funds in the source address")

        return TransferTransaction.create(addrs_to=addrs_to,
                                          amounts=amounts,
                                          message_data=message_data,
                                          fee=fee,
                                          public_key=public_key,
                                          master_addr=master_addr)

    @staticmethod
    def create_slave_tx(slave_pks: list,
                        access_types: list,
                        fee: int,
                        public_key: bytes,
                        master_addr: bytes) -> SlaveTransaction:
        return SlaveTransaction.create(slave_pks=slave_pks,
                                       access_types=access_types,
                                       fee=fee,
                                       public_key=public_key,
                                       master_addr=master_addr)

    @staticmethod
    def create_lattice_tx(pk1: bytes,
                          pk2: bytes,
                          pk3: bytes,
                          fee: int,
                          public_key: bytes,
                          master_addr: bytes) -> LatticeTransaction:
        return LatticeTransaction.create(pk1=pk1,
                                         pk2=pk2,
                                         pk3=pk3,
                                         fee=fee,
                                         public_key=public_key,
                                         master_addr=master_addr)

    def validate_send_tx(self, tx) -> bool:
        """State-validate a transaction against the next block, synchronously.

        This is exactly the check TxnProcessor runs before a pending
        transaction enters the validated pool (``check_nonce=False``: the
        miner binds/orders nonces, and a future-nonce transaction must not be
        refused here). Running it at submission lets PushTransaction tell the
        sender immediately that e.g. a timelock claim has the wrong secret,
        instead of reporting SUBMITTED and silently dropping the transaction
        in the processor, which left clients waiting out a confirmation
        timeout and holding the sender nonce. Mempool policy only: block
        validity is unchanged, and the processor/miner still re-validate.
        """
        if tx is None:
            raise ValueError("The transaction was empty")
        return self._chain_manager.validate_all(tx, check_nonce=False)

    # FIXME: Rename this appropriately
    def submit_send_tx(self, tx) -> bool:
        if tx is None:
            raise ValueError("The transaction was empty")

        if self._chain_manager.tx_pool.is_full_pending_transaction_pool():
            raise ValueError("Pending Transaction Pool is full")

        return self._p2pfactory.add_unprocessed_txn(tx, ip=None)  # TODO (cyyber): Replace None with IP made API request

    @staticmethod
    def get_addr_from(public_key, master_addr):
        if master_addr:
            return master_addr

        return address_from_pk(public_key)

    def get_address_is_used(self, address: bytes) -> bool:
        if not OptimizedAddressState.address_is_valid(address):
            raise ValueError("Invalid Address")

        return self._chain_manager.get_address_is_used(address)

    def get_address_state(self,
                          address: bytes,
                          exclude_ots_bitfield: bool = False,
                          exclude_transaction_hashes: bool = False) -> AddressState:
        if address != config.dev.coinbase_address and not AddressState.address_is_valid(address):
            raise ValueError("Invalid Address")

        address_state = self._chain_manager.get_address_state(address,
                                                              exclude_ots_bitfield,
                                                              exclude_transaction_hashes)

        return address_state

    def get_optimized_address_state(self, address: bytes) -> OptimizedAddressState:
        if address != config.dev.coinbase_address and not OptimizedAddressState.address_is_valid(address):
            raise ValueError("Invalid Address")

        address_state = self._chain_manager.get_optimized_address_state(address)

        return address_state

    def get_multi_sig_address_state(self, address: bytes) -> MultiSigAddressState:
        if not MultiSigAddressState.address_is_valid(address):
            raise ValueError("Invalid Address")

        multi_sig_address_state = self._chain_manager.get_multi_sig_address_state(address)

        return multi_sig_address_state

    def normal_ots_index_limit(self, address: bytes) -> Optional[int]:
        """
        Highest OTS index the node will hand out for a normal transaction.

        The top ``config.RESERVED_OTS_KEYS`` keys of each address are kept
        in reserve for the final "transfer all" sweep, so the node must not
        advertise them as the next unused index. Returns ``None`` for an invalid
        address.
        """
        if not OptimizedAddressState.address_is_valid(address):
            return None
        if len(address) == 64:
            # Stateless SLH-DSA address: no OTS index limit.
            return None
        number_signatures = 2 ** OptimizedAddressState.get_height_from_address(address)
        return max(0, number_signatures - config.RESERVED_OTS_KEYS)

    def get_ots(self,
                address: bytes,
                page_from: int,
                page_count: int,
                unused_ots_index_from: int) -> (list, Optional[int], bool):
        #print(f'-> [qrlnode] get_ots')
        if not OptimizedAddressState.address_is_valid(address):
            return None, None, None

        if len(address) == 64:
            # Stateless SLH-DSA address: no OTS index/bitfield.
            return [], None, False

        # Read the bitfield pages and the next-unused index as a single
        # consistent snapshot under the chain lock (block application, which
        # advances the OTS bitfield, holds the same lock).
        with self._chain_manager.lock:
            max_bitfield = 2 ** OptimizedAddressState.get_height_from_address(address)
            max_pages = (max_bitfield // config.dev.ots_tracking_per_page) + 1
            page_from = min(page_from, max_pages)
            max_pages = min(page_from + page_count - 1, max_pages)

            bitfields = list()
            for page in range(page_from, max_pages + 1):
                bitfield = self._chain_manager.get_bitfield(address, page)
                bitfields.append(qsc_pb2.OTSBitfieldByPage(ots_bitfield=bitfield, page_number=page))

            unused_ots_index = self._chain_manager.get_unused_ots_index2(address, unused_ots_index_from)

            # Never hand out a reserved key for normal use: once only the
            # reserve is left, report "no unused index" so clients must use an
            # explicit transfer-all sweep with the reserved key.
            reserved_from = max_bitfield - config.RESERVED_OTS_KEYS
            if unused_ots_index is not None and unused_ots_index >= reserved_from:
                unused_ots_index = None

            unused_ots_index_found = unused_ots_index is not None

        return bitfields, unused_ots_index, unused_ots_index_found

    def is_slave(self, master_address: bytes, slave_pk: bytes):
        return self._chain_manager.is_slave(master_address, slave_pk)

    def get_all_address_state(self) -> list:
        return self._chain_manager.get_all_address_state()

    def _load_transaction_hashes(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.transaction_hash_count() - item_per_page * page_number)
        end_item_index = min(address_state.transaction_hash_count(), start_item_index + item_per_page)

        transaction_hashes = self._chain_manager.get_transaction_hashes(address,
                                                                        start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        transaction_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            transaction_hashes.extend(self._chain_manager.get_transaction_hashes(address,
                                                                                 actual_start_item_index))
        return transaction_hashes[:item_per_page][-1::-1]

    def _load_multi_sig_spend_txn_hashes(self,
                                         address: bytes,
                                         item_per_page: int,
                                         page_number: int,
                                         mode: int) -> list:
        if OptimizedAddressState.address_is_valid(address):
            address_state = self._chain_manager.get_optimized_address_state(address)
        elif MultiSigAddressState.address_is_valid(address):
            address_state = self._chain_manager.get_multi_sig_address_state(address)
        else:
            return []

        start_item_index = max(0, address_state.multi_sig_spend_count() - item_per_page * page_number)
        end_item_index = min(address_state.multi_sig_spend_count(), start_item_index + item_per_page)

        if mode > 0:
            start_item_index = 0
            end_item_index = address_state.multi_sig_spend_count()

        transaction_hashes = self._chain_manager.get_multi_sig_spend_txn_hashes(address,
                                                                                start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        multi_sig_spend_txn_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index and len(multi_sig_spend_txn_hashes) < item_per_page:
            actual_start_item_index += config.dev.data_per_page
            multi_sig_spend_txn_hashes.extend(self._chain_manager.get_multi_sig_spend_txn_hashes(address,
                                                                                                 actual_start_item_index))
        return multi_sig_spend_txn_hashes[:item_per_page][-1::-1]

    def _load_token_transaction_hashes(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.tokens_count() - item_per_page * page_number)
        end_item_index = min(address_state.tokens_count(), start_item_index + item_per_page)

        transaction_hashes = self._chain_manager.get_token_transaction_hashes(address,
                                                                              start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        token_transaction_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            token_transaction_hashes.extend(self._chain_manager.get_token_transaction_hashes(address,
                                                                                             actual_start_item_index))
        return token_transaction_hashes[:item_per_page][-1::-1]

    def _load_slave_transaction_hashes(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.slaves_count() - item_per_page * page_number)
        end_item_index = min(address_state.slaves_count(), start_item_index + item_per_page)

        if start_item_index < 0:
            return []

        transaction_hashes = self._chain_manager.get_slave_transaction_hashes(address,
                                                                              start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        token_transaction_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            token_transaction_hashes.extend(self._chain_manager.get_slave_transaction_hashes(address,
                                                                                             actual_start_item_index))
        return token_transaction_hashes[:item_per_page][-1::-1]

    def _load_lattice_pks_transaction_hashes(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.lattice_pk_count() - item_per_page * page_number)
        end_item_index = min(address_state.lattice_pk_count(), start_item_index + item_per_page)

        transaction_hashes = self._chain_manager.get_lattice_pks_transaction_hashes(address,
                                                                                    start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        lattice_pks_transaction_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            lattice_pks_transaction_hashes.extend(self._chain_manager.get_lattice_pks_transaction_hashes(address,
                                                                                                         actual_start_item_index))
        return lattice_pks_transaction_hashes[:item_per_page][-1::-1]

    def _load_multi_sig_addresses(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.multi_sig_address_count() - item_per_page * page_number)
        end_item_index = min(address_state.multi_sig_address_count(), start_item_index + item_per_page)

        multi_sig_addresses = self._chain_manager.get_multi_sig_addresses(address,
                                                                          start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        multi_sig_addresses = multi_sig_addresses[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            multi_sig_addresses.extend(self._chain_manager.get_multi_sig_addresses(address,
                                                                                   actual_start_item_index))
        return multi_sig_addresses[:item_per_page][-1::-1]

    def _load_inbox_message_transaction_hashes(self, address: bytes, item_per_page: int, page_number: int) -> list:
        address_state = self._chain_manager.get_optimized_address_state(address)
        start_item_index = max(0, address_state.inbox_message_count() - item_per_page * page_number)
        end_item_index = min(address_state.inbox_message_count(), start_item_index + item_per_page)

        transaction_hashes = self._chain_manager.get_inbox_message_transaction_hashes(address,
                                                                                      start_item_index)
        actual_start_item_index = (start_item_index // config.dev.data_per_page) * config.dev.data_per_page
        inbox_message_transaction_hashes = transaction_hashes[start_item_index - actual_start_item_index:]
        while actual_start_item_index < end_item_index:
            actual_start_item_index += config.dev.data_per_page
            inbox_message_transaction_hashes.extend(self._chain_manager.get_inbox_message_transaction_hashes(address,
                                                                                                             actual_start_item_index))
        return inbox_message_transaction_hashes[:item_per_page][-1::-1]

    def get_mini_transactions_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page == 0:
            return None
        mini_transactions = []
        transaction_hashes = self._load_transaction_hashes(address, item_per_page, page_number)
        response = qsc_pb2.GetMiniTransactionsByAddressResp()
        for tx_hash in transaction_hashes:
            mini_transaction = qsc_pb2.MiniTransaction()
            mini_transaction.transaction_hash = bin2hstr(tx_hash)
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, _ = metadata
            amount = 0
            if tx.addr_from == address:
                amount -= tx.fee
            if isinstance(tx, TransferTransaction):
                if tx.addr_from == address:
                    amount -= tx.total_amount
                try:
                    for i in range(len(tx.addrs_to)):
                        if tx.addrs_to[i] == address:
                            amount += tx.amounts[i]
                except ValueError:
                    pass
            elif isinstance(tx, CoinBase):
                if tx.addr_to == address:
                    amount += tx.amount
            elif isinstance(tx, MultiSigSpend):
                try:
                    for i in range(len(tx.addrs_to)):
                        if tx.addrs_to[i] == address:
                            amount += tx.amounts[i]
                except ValueError:
                    pass

            if amount < 0:
                mini_transaction.out = True
            mini_transaction.amount = abs(amount)
            mini_transactions.append(mini_transaction)

        response.mini_transactions.extend(mini_transactions)
        response.balance = self._chain_manager.get_address_balance(address)
        return response

    def get_transactions_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page == 0:
            return None
        transaction_hashes = self._load_transaction_hashes(address,
                                                           item_per_page,
                                                           page_number)

        response = qsc_pb2.GetTransactionsByAddressResp()
        for tx_hash in transaction_hashes:
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, block_number = metadata
            b = self.get_block_from_index(block_number)
            transaction_detail = qsc_pb2.GetTransactionResp(tx=tx.pbdata,
                                                            confirmations=self.block_height - block_number + 1,
                                                            block_number=block_number,
                                                            block_header_hash=b.headerhash,
                                                            timestamp=b.timestamp,
                                                            addr_from=tx.addr_from)
            response.transactions_detail.extend([transaction_detail])

        return response

    def get_OTS_from_signatures(self, address: bytes) -> Optional[int]:
        """
        Derive the next unused OTS index for an address from the signatures of
        the transactions it has signed, on the chain and in the transaction pool.

        Every legacy signature encodes the OTS index in its first four bytes, so
        the index can be recovered directly from the signature bytes,
        independently of the (paginated) on-chain OTS bitfield. This is useful to
        reconcile an address (e.g. a wallet restored from a seed that has no
        local OTS state) against what has already been consumed.

        Returns ``max(ots_index) + 1`` over the address's signed transactions,
        or ``None`` when the address has not signed any transaction.

        Concurrency: the transaction-hash list is snapshotted under the chain
        lock (a cheap read), while the immutable committed transactions are
        scanned outside it, so a large scan cannot stall block application; the
        snapshot is retried if the chain tip moves underneath it.
        Submitted-but-unmined transactions are additionally taken from the
        transaction pool (its own lock) so a just-submitted transfer is not
        missed.

        The pool is node-local, so this is a best-effort guard: it still cannot
        be used on its own to allocate an OTS index while transactions may be
        submitted concurrently (that could reuse a one-time key). It is meant to
        reconcile an address together with the wallet's own OTS accounting.
        """

        def ots_index_of(tx) -> Optional[int]:
            if tx is None or isinstance(tx, CoinBase):
                return None
            try:
                if address_from_pk(tx.PK) != address:
                    return None
            except Exception:
                return None
            try:
                return tx.ots_key
            except Exception:
                return None

        max_ots_index = -1

        def snapshot_hashes():
            # Cheap part under the chain lock: the committed transaction-hash
            # list and the current tip. The expensive part (loading/decoding each
            # transaction) runs outside the lock.
            with self._chain_manager.lock:
                address_state = self._chain_manager.get_optimized_address_state(address)
                transaction_hash_count = address_state.transaction_hash_count()

                hashes = []
                start_item_index = 0
                while start_item_index < transaction_hash_count:
                    page = self._chain_manager.get_transaction_hashes(address, start_item_index)
                    if not page:
                        break
                    hashes.extend(page)
                    start_item_index += config.dev.data_per_page

                last_block = self._chain_manager.last_block
                tip = last_block.headerhash if last_block is not None else None
            return hashes, tip

        def scan(hashes) -> int:
            found = -1
            for tx_hash in hashes:
                metadata = self._chain_manager.get_tx_metadata(tx_hash)
                if not metadata:
                    continue
                ots_index = ots_index_of(metadata[0])
                if ots_index is not None and ots_index > found:
                    found = ots_index
            return found

        # 1. Transactions already committed on-chain.
        #
        # Committed transactions are immutable, so scanning them does not need
        # the chain lock. Holding it for the whole O(n) scan would stall block
        # application - and this path is reachable from the unauthenticated
        # GetOTS endpoint, so a large address could be used to DoS the node.
        # Instead, take a cheap snapshot under the lock and re-snapshot if the
        # chain moved underneath us, keeping the view consistent.
        for _ in range(3):
            hashes, tip = snapshot_hashes()
            max_ots_index = scan(hashes)
            with self._chain_manager.lock:
                last_block = self._chain_manager.last_block
                if (last_block.headerhash if last_block is not None else None) == tip:
                    break

        # 2. Submitted-but-unmined transactions (best effort, node-local).
        pending_ots_index = self._chain_manager.tx_pool.get_pending_ots_index(address)
        if pending_ots_index is not None and pending_ots_index > max_ots_index:
            max_ots_index = pending_ots_index

        if max_ots_index < 0:
            return None

        return max_ots_index + 1

    def get_multi_sig_spend_txs_by_address(self,
                                           address: bytes,
                                           item_per_page: int,
                                           page_number: int,
                                           filter_type: int):
        # filter_type = 0 |  No Filter (default)
        # filter_type = 1 |  Executed Only (All executed are considered to be expired)
        # filter_type = 2 |  Non Executed
        # filter_type = 3 |  Expired
        # filter_type = 4 |  Non Expired
        # filter_type = 5 |  Non Executed & Expired
        # filter_type = 6 |  Non Executed & Non Expired

        if item_per_page == 0:
            return None

        transaction_hashes = self._load_multi_sig_spend_txn_hashes(address,
                                                                   item_per_page,
                                                                   page_number,
                                                                   filter_type)

        response = qsc_pb2.GetMultiSigSpendTxsByAddressResp()

        for tx_hash in transaction_hashes:
            if filter_type in (1, 2, 5, 6):
                vote_stats = self._chain_manager.get_vote_stats(tx_hash)
                if filter_type == 1 and not vote_stats.executed:
                    continue
                if filter_type in (2, 5, 6) and vote_stats.executed:
                    continue
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, block_number = metadata

            current_block_number = self._chain_manager.height

            is_expired = tx.expiry_block_number <= current_block_number
            if filter_type in (4, 6):
                if is_expired:
                    continue

            if filter_type in (3, 5):
                if not is_expired:
                    continue

            b = self.get_block_from_index(block_number)
            transaction_detail = qsc_pb2.GetTransactionResp(tx=tx.pbdata,
                                                            confirmations=self.block_height - block_number + 1,
                                                            block_number=block_number,
                                                            block_header_hash=b.headerhash,
                                                            timestamp=b.timestamp,
                                                            addr_from=tx.addr_from)
            response.transactions_detail.extend([transaction_detail])

        return response

    def get_vote_stats(self, multi_sig_spend_tx_hash: bytes):
        vote_stats = self._chain_manager.get_vote_stats(multi_sig_spend_tx_hash)
        return qsc_pb2.GetVoteStatsResp(vote_stats=vote_stats.pbdata)

    def get_inbox_messages_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page == 0:
            return None
        transaction_hashes = self._load_inbox_message_transaction_hashes(address,
                                                                         item_per_page,
                                                                         page_number)

        response = qsc_pb2.GetTransactionsByAddressResp()
        for tx_hash in transaction_hashes:
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, block_number = metadata
            b = self.get_block_from_index(block_number)
            transaction_detail = qsc_pb2.GetTransactionResp(tx=tx.pbdata,
                                                            confirmations=self.block_height - block_number + 1,
                                                            block_number=block_number,
                                                            block_header_hash=b.headerhash,
                                                            timestamp=b.timestamp,
                                                            addr_from=tx.addr_from)
            response.transactions_detail.extend([transaction_detail])

        return response

    def get_tokens_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page == 0:
            return None
        token_hashes = self._load_token_transaction_hashes(address, item_per_page, page_number)

        response = qsc_pb2.GetTokensByAddressResp()
        for tx_hash in token_hashes:
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, _ = metadata
            token_balance = self._chain_manager.get_token(address, tx.txhash)
            transaction_detail = qsc_pb2.TokenDetail(token_txhash=tx.txhash,
                                                     name=tx.name,
                                                     symbol=tx.symbol,
                                                     balance=token_balance.balance)
            response.tokens_detail.extend([transaction_detail])

        return response

    def get_slaves_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page > config.dev.data_per_page or item_per_page == 0:
            return None
        slave_hashes = self._load_slave_transaction_hashes(address, item_per_page, page_number)

        response = qsc_pb2.GetSlavesByAddressResp()
        for tx_hash in slave_hashes:
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, _ = metadata
            for index in range(0, len(tx.slave_pks)):
                transaction_detail = qsc_pb2.SlaveDetail(slave_address=address_from_pk(tx.slave_pks[index]),
                                                         access_type=tx.access_types[index])
                response.slaves_detail.extend([transaction_detail])

        return response

    def get_lattice_pks_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page > config.dev.data_per_page or item_per_page == 0:
            return None
        lattice_pk_hashes = self._load_lattice_pks_transaction_hashes(address, item_per_page, page_number)

        response = qsc_pb2.GetLatticePKsByAddressResp()
        for tx_hash in lattice_pk_hashes:
            metadata = self._chain_manager.get_tx_metadata(tx_hash)
            if metadata is None:
                continue
            tx, _ = metadata
            transaction_detail = qsc_pb2.LatticePKsDetail(pk1=tx.pk1,
                                                          pk2=tx.pk2,
                                                          pk3=tx.pk3,
                                                          tx_hash=tx_hash)
            response.lattice_pks_detail.extend([transaction_detail])

        return response

    def get_multi_sig_addresses_by_address(self, address: bytes, item_per_page: int, page_number: int):
        if item_per_page > config.dev.data_per_page or item_per_page == 0:
            return None
        multi_sig_addresses = self._load_multi_sig_addresses(address,
                                                             item_per_page,
                                                             page_number)

        response = qsc_pb2.GetMultiSigAddressesByAddressResp()
        for multi_sig_address in multi_sig_addresses:
            multi_sig_detail = qsc_pb2.MultiSigDetail(
                address=multi_sig_address,
                balance=self._chain_manager.get_multi_sig_address_state(multi_sig_address).balance,
            )
            response.multi_sig_detail.extend([multi_sig_detail])

        return response

    def get_transaction(self, query_hash: bytes):
        """
        This method returns an object that matches the query hash
        """
        # FIXME: At some point, all objects in DB will indexed by a hash
        # TODO: Search tx hash
        # FIXME: We dont need searches, etc.. getting a protobuf indexed by hash from DB should be enough
        # FIXME: This is just a workaround to provide functionality
        result = self._chain_manager.get_tx_metadata(query_hash)
        return result

    def get_block_header_hash_by_number(self, query_block_number: int):
        return self._chain_manager.get_block_header_hash_by_number(query_block_number)

    def get_unconfirmed_transaction(self, query_hash: bytes):
        result = self._chain_manager.get_unconfirmed_transaction(query_hash)
        return result

    def get_block_last(self) -> Optional[Block]:
        """
        This method returns an object that matches the query hash
        """
        return self._chain_manager.last_block

    def get_block_from_hash(self, query_hash: bytes) -> Optional[Block]:
        """
        This method returns an object that matches the query hash
        """
        return self._chain_manager.get_block(query_hash)

    def get_block_from_index(self, index: int) -> Block:
        """
        This method returns an object that matches the query hash
        """
        return self._chain_manager.get_block_by_number(index)

    def get_blockidx_from_txhash(self, transaction_hash):
        result = self._chain_manager.get_tx_metadata(transaction_hash)
        if result:
            return result[1]
        return None

    def get_latest_blocks(self, offset, count) -> List[Block]:
        answer = []
        end = self.block_height - offset
        start = max(0, end - count + 1)
        for blk_idx in range(start, end + 1):
            answer.append(self._chain_manager.get_block_by_number(blk_idx))

        return answer

    def get_latest_transactions(self, offset, count):
        answer = []
        skipped = 0
        for tx in self._chain_manager.get_last_transactions():
            if skipped >= offset:
                answer.append(tx)
                if len(answer) >= count:
                    break
            else:
                skipped += 1

        return answer

    def get_latest_transactions_unconfirmed(self, offset, count):
        answer = []
        skipped = 0
        for tx_set in self._chain_manager.tx_pool.transactions:
            if skipped >= offset:
                answer.append(tx_set[1])
                if len(answer) >= count:
                    break
            else:
                skipped += 1
        return answer

    def get_node_info(self) -> qsc_pb2.NodeInfo:
        info = qsc_pb2.NodeInfo()
        info.version = self.version
        info.state = self.state
        info.num_connections = self.num_connections
        info.num_known_peers = self.num_known_peers
        info.uptime = self.uptime
        info.block_height = self.block_height
        info.block_last_hash = self._chain_manager.last_block.headerhash
        info.network_id = config.user.genesis_prev_headerhash
        if self._chain_manager is not None:
            finalized = self._chain_manager.finalized_height()
            if isinstance(finalized, int):
                info.finalized_height = finalized
            base_fee = self._chain_manager.last_block.blockheader.base_fee
            if isinstance(base_fee, int):
                info.base_fee = base_fee
        return info

    def get_block_timeseries(self, block_count) -> Iterator[qsc_pb2.BlockDataPoint]:
        result = []

        if self.block_height <= 0:
            return result

        block = self._chain_manager.last_block
        if block is None:
            return result

        headerhash_current = block.headerhash
        while len(result) < block_count:
            data_point = self._chain_manager.get_block_datapoint(headerhash_current)

            if data_point is None:
                break

            result.append(data_point)
            headerhash_current = data_point.header_hash_prev

        return reversed(result)

    def get_finality_certificate(self, height=0):
        chain_manager = self._chain_manager
        finalized = chain_manager.finalized_height()
        height = int(height) if height else finalized
        result = {'finalized_height': finalized, 'block_number': 0,
                  'header_hash': b'', 'state_root': b''}
        if height <= 0 or height > finalized:
            return result
        block = chain_manager.get_block_by_number(height)
        if block is None:
            return result
        result.update(block_number=height,
                      header_hash=bytes(block.headerhash),
                      state_root=bytes(block.blockheader.state_root))
        return result

    def get_policy(self):
        """Committed governance policy record (empty = compiled defaults)."""
        return self._chain_manager.get_policy()

    def get_policy_at(self, height: int = 0):
        """Policy record as committed at ``height`` (0 = the tip)."""
        if not height or int(height) >= self.block_height:
            return self.get_policy()
        return self._chain_manager.get_policy_at(int(height))

    def get_staking_info(self, address=b''):
        chain_manager = self._chain_manager
        result = {
            'finalized_height': chain_manager.finalized_height(),
            'height': chain_manager.height,
            'activated': chain_manager.height >= config.dev.stake_activation_height,
            'staked_balance': 0,
            'unbonding_balance': 0,
            'unbonding_height': 0,
            'pending_reward': 0,
            'delegated_in': 0,
            'delegated_out': 0,
        }
        result['liveness_window_blocks'] = int(pos.LIVENESS_WINDOW_BLOCKS)
        if address:
            address_state = chain_manager.get_optimized_address_state(bytes(address))
            result.update(staked_balance=int(address_state.staked_balance),
                          unbonding_balance=int(address_state.unbonding_balance),
                          unbonding_height=int(address_state.unbonding_height),
                          pending_reward=int(address_state.pending_reward))
            # Only a registered validator can hold a proposal slot, and the walk
            # over headers is not free, so skip it for ordinary accounts. A
            # registry that cannot be read yet is treated as "not a validator":
            # reporting staking info must not fail because of it.
            try:
                entry = find_by_address(chain_manager.get_validator_registry(),
                                        bytes(address))
            except Exception:
                entry = None
            result['missed_proposals'] = (
                pos.missed_proposals(chain_manager, bytes(address))
                if entry is not None else 0)
            try:
                book = chain_manager.get_delegation_book()
                result['delegated_in'] = delegation.delegated_in(book, bytes(address))
                result['delegated_out'] = delegation.delegated_out(book, bytes(address))
            except Exception:
                result['delegated_in'] = 0
                result['delegated_out'] = 0
        return result

    def get_account_proof(self, address, header_hash=None):
        chain_manager = self._chain_manager
        if header_hash:
            block = chain_manager.get_block(bytes(header_hash))
        else:
            block = chain_manager.last_block
        if block is None:
            return {'error': 'block_not_found'}
        tree = chain_manager._state_tree
        if tree is None:
            return {'error': 'state_tree_unavailable'}
        try:
            height = int(block.block_number)
            proof = tree.prove_at(block.blockheader.state_root,
                                  address_key(bytes(address), height=height))
        except (KeyError, ValueError):
            return {'error': 'proof_not_available'}
        return {
            'found': proof['value'] is not None,
            'address': bytes(address),
            'header_hash': block.headerhash,
            'block_number': block.block_number,
            'state_root': block.blockheader.state_root,
            'value': proof['value'],
            'siblings': proof['siblings'],
        }

    def get_state_snapshot_page(self, header_hash=None, after=b'', limit=100):
        chain_manager = self._chain_manager
        tip = chain_manager.last_block
        limit = min(max(int(limit), 1), 1000)
        if header_hash and bytes(header_hash) != tip.headerhash:
            block = chain_manager.get_block(bytes(header_hash))
            archived = None
            if block is not None:
                path = snapshot_path(config.user.qsc_dir, block.block_number)
                try:
                    archived = read_snapshot_file(path)
                except (OSError, ValueError):
                    archived = None
            if archived is None or archived.get('header_hash') != bytes(header_hash).hex():
                return None
            return snapshot_page_from_dict(archived, bytes(after), limit)
        return snapshot_page(chain_manager._state, tip, bytes(after), limit)


    def get_blockheader_and_metadata(self, block_number=0) -> Tuple:
        return self._chain_manager.get_blockheader_and_metadata(block_number)
