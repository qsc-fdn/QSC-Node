# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from collections import OrderedDict
import itertools
import os
import random
import socket

from qsc.crypto.qrllib_compat import bin2hstr
from qsc.core.uint256 import uint256_to_string
from twisted.internet import reactor
from twisted.internet.protocol import ServerFactory

from qsc.core import config, pos
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.ESyncState import ESyncState
from qsc.core import fast_sync
from qsc.core.state_snapshot import SNAPSHOT_SUFFIX
from qsc.core.messagereceipt import MessageReceipt
from qsc.core.misc import ntp, logger
from qsc.core.node import SyncState
from qsc.core.p2p.block_download import BlockDownloadWindow
from qsc.core.p2p.compact_block import build_compact
from qsc.core.p2p.pq_handshake import identity_fingerprint, load_or_create_identity
from qsc.core.p2p.p2pprotocol import P2PProtocol
from qsc.core.p2p.IPMetadata import IPMetadata
from qsc.core.processors.TxnProcessor import TxnProcessor
from qsc.core.TransactionPool import is_zero_fee_protocol_transaction
from qsc.generated import qsclegacy_pb2, qsc_pb2

DOWNLOAD_HEADER_MISMATCH_WINDOW_SECONDS = 600

p2p_msg_priority = {
            qsclegacy_pb2.LegacyMessage.VE: 0,
            qsclegacy_pb2.LegacyMessage.PL: 0,
            qsclegacy_pb2.LegacyMessage.PONG: 0,

            ######################
            qsclegacy_pb2.LegacyMessage.MR: 2,
            qsclegacy_pb2.LegacyMessage.SFM: 1,

            qsclegacy_pb2.LegacyMessage.BK: 1,
            qsclegacy_pb2.LegacyMessage.CB: 1,
            qsclegacy_pb2.LegacyMessage.FV: 1,
            qsclegacy_pb2.LegacyMessage.FB: 0,
            qsclegacy_pb2.LegacyMessage.PB: 0,
            qsclegacy_pb2.LegacyMessage.BH: 1,

            ############################
            qsclegacy_pb2.LegacyMessage.TX: 1,
            qsclegacy_pb2.LegacyMessage.MT: 1,
            qsclegacy_pb2.LegacyMessage.TK: 1,
            qsclegacy_pb2.LegacyMessage.TT: 1,
            qsclegacy_pb2.LegacyMessage.LT: 1,
            qsclegacy_pb2.LegacyMessage.SL: 1,

            qsclegacy_pb2.LegacyMessage.EPH: 3,

            qsclegacy_pb2.LegacyMessage.SYNC: 0,
            qsclegacy_pb2.LegacyMessage.CHAINSTATE: 0,
            qsclegacy_pb2.LegacyMessage.HEADERHASHES: 1,
            qsclegacy_pb2.LegacyMessage.P2P_ACK: 0,

            qsclegacy_pb2.LegacyMessage.MC: 1,
            qsclegacy_pb2.LegacyMessage.MS: 1,
            qsclegacy_pb2.LegacyMessage.MV: 1,
            qsclegacy_pb2.LegacyMessage.FINALITY: 1,
            qsclegacy_pb2.LegacyMessage.PQH: 1,
            qsclegacy_pb2.LegacyMessage.PQHA: 1,
        }


class P2PFactory(ServerFactory):
    protocol = P2PProtocol

    def __init__(self,
                 chain_manager: ChainManager,
                 sync_state: SyncState,
                 qsc_node):
        self.master_mr = MessageReceipt()
        self.block_processor = None
        self.sync_state = sync_state

        self._ntp = ntp
        self._qsc_node = qsc_node
        self._chain_manager = chain_manager
        self._chain_manager.set_broadcast_tx(self.broadcast_tx)

        self._syncing_enabled = False
        self._target_channel = None
        self._sync_last_progress = 0.0
        self._target_node_header_hash = None
        self._block_download = None
        self._fast_sync_in_progress = False
        self._fast_sync_failed_peers = set()
        self._fast_sync_candidates = OrderedDict()
        self._live_download = False
        self._pending_fork_rollback = None
        self._download_header_mismatches = OrderedDict()

        self._genesis_processed = False
        self._peer_connections = []
        self._secured_peers = {}
        self._txn_processor_running = False

        self.peer_blockheight = dict()

        reactor.callLater(config.user.monitor_connections_interval,
                          self.monitor_connections)

        self.p2p_msg_priority = p2p_msg_priority

        # Maintains the list of ips in the queue that can be tried to form a new p2p connection
        self._peer_q = []

        self.pq_identity = None
        self._pq_identity_loaded = False
        self.pq_pins = dict(getattr(config.user, 'p2p_pq_pins', {}) or {})
        # Identity-level trust anchor. Address pins only cover outbound dials
        # (an inbound peer's full address is its ephemeral source port), so the
        # authenticated set is keyed by the peer's own Falcon fingerprint.
        self.pq_trusted_identities = {str(fingerprint).lower()
                                       for fingerprint in
                                       (getattr(config.user, 'p2p_pq_trusted_identities', None) or [])}
        self.pq_require_trusted = bool(
            getattr(config.user, 'p2p_pq_require_trusted', False))

    def pq_trusted_by_registry_claim(self, peer_ip) -> bool:
        """Whether a peer's address is claimed on chain by a registered node.

        Every registry entry (a bonded validator or a free attester) may claim
        one public P2P address, and the registry keeps one active entry per
        address. A peer that connects from the claimed address is therefore
        the node the chain already knows, and needs no pinned fingerprint.
        The claim authenticates the connection only: a vote still counts by
        stake, so an attester still carries zero weight. A node behind NAT
        claims no address and still needs a pinned identity.
        """
        node = getattr(self, '_qsc_node', None)
        chain_manager = getattr(node, '_chain_manager', None) if node is not None else None
        if chain_manager is None:
            return False
        try:
            text = str(peer_ip)
            family = socket.AF_INET6 if ':' in text else socket.AF_INET
            packed = socket.inet_pton(family, text)
        except (OSError, ValueError):
            return False
        from qsc.core.validator_registry import find_by_ip
        try:
            entry = find_by_ip(chain_manager.get_validator_registry(), packed)
            if entry is None or bool(getattr(entry, 'slashed', False)):
                return False
            return True
        except Exception:
            return False

    def get_pq_identity(self):
        if self._pq_identity_loaded:
            return self.pq_identity
        self._pq_identity_loaded = True
        if not getattr(config.user, 'p2p_pq_enabled', False):
            return None
        try:
            identity_path = (getattr(config.user, 'p2p_pq_identity_path', None) or
                             os.path.join(config.user.qsc_dir, 'p2p_identity.json'))
            self.pq_identity = load_or_create_identity(os.path.expanduser(identity_path))
            logger.info('P2P Falcon identity: %s',
                        identity_fingerprint(self.pq_identity['public_key']))
        except Exception as exc:
            logger.error('Could not load P2P post-quantum identity: %s', exc)
            if getattr(config.user, 'p2p_pq_required', False):
                raise
        return self.pq_identity

    def add_new_peers_to_peer_q(self, peer_list):
        """
        Checks ip must not already be in the _peer_q and
        connection has not already been established from that ip and port
        before adding the new set of peer into _peer_q
        """
        if len(self._peer_q) >= config.user.peer_q_size:
            return

        available = min(config.dev.max_peer_list_per_peer, config.user.peer_q_size - len(self._peer_q))

        peer_set = set(itertools.islice(set(peer_list), available))
        for peer_conn in self._peer_connections:
            ip_port = peer_conn.peer.full_address
            if ip_port in peer_set:
                peer_set.remove(ip_port)

        for ip_port in self._peer_q:
            if ip_port in peer_set:
                peer_set.remove(ip_port)

        self._peer_q.extend(peer_set)

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################

    def get_random_peer(self):
        # FIXME: Used a named tuple to improve readability?
        # FIXME: This probably can go the peerManager
        max_cumulative_difficulty = 0
        for addr_remote in self.peer_blockheight:
            max_cumulative_difficulty = max(max_cumulative_difficulty, self.peer_blockheight[addr_remote][2])

        best_connection_ids = []
        for addr_remote in self.peer_blockheight:
            if self.peer_blockheight[addr_remote][2] == max_cumulative_difficulty:
                best_connection_ids.append(addr_remote)

        selected_peer_connections = []
        for addr_remote in best_connection_ids:
            for peer_conn in self._peer_connections:
                if peer_conn.peer.full_address == addr_remote:
                    selected_peer_connections.append(peer_conn)

        if len(selected_peer_connections) == 0 or max_cumulative_difficulty == 0:
            return None

        return random.sample(selected_peer_connections, 1)[0]

    def update_peer_blockheight(self, addr_remote, block_number, headerhash, cumulative_difficulty):
        # FIXME: Use a named tuple to improve readability?
        self.peer_blockheight[addr_remote] = [block_number, headerhash, int(uint256_to_string(cumulative_difficulty))]

    def request_peer_blockheight(self):
        for peer in self._peer_connections:
            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.BH,
                                              bhData=qsc_pb2.BlockHeightData(block_number=0))
            peer.send(msg)

    def randomize_block_fetch(self):
        """Kick normal sync by asking a random connected peer for its headers."""
        peers = [peer for peer in self._peer_connections if peer is not None]
        if not peers:
            return False
        random.shuffle(peers)
        height = int(self._chain_manager.height)
        for peer in peers:
            try:
                peer.send_get_headerhash_list(height)
            except Exception as exc:
                logger.debug('Could not request headers from %s: %s', peer.peer, exc)
                continue
            return True
        return False

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################

    @property
    def num_connections(self):
        return len(self._peer_connections)

    @property
    def connections(self):
        return list(self._peer_connections)

    @property
    def synced(self):
        return self.block_processor.sync_state.state == ESyncState.synced

    @property
    def reached_conn_limit(self):
        return len(self._peer_connections) >= config.user.max_peers_limit

    def get_connected_peer_addrs(self):
        return set([peer.peer.full_address for peer in self._peer_connections])

    def get_connected_peer_endpoints(self):
        """Every address a connected peer is reachable on.

        peer.full_address carries the inbound socket's ephemeral source port, so
        a peer that dialled us never matches its configured host:public_port in
        peer_list. Including the announced listening address keeps
        monitor_connections from re-dialling a peer it is already connected to on
        every tick, where each redundant handshake competed with the healthy
        channel and kept replacing it.
        """
        endpoints = set()
        for peer in self._peer_connections:
            endpoints.add(peer.peer.full_address)
            if peer.public_port:
                endpoints.add(peer.ip_public_port)
        return endpoints

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################

    @property
    def chain_height(self):
        return self._chain_manager.height

    @property
    def last_block(self):
        return self.get_last_block()

    def get_last_block(self):
        return self._chain_manager.last_block

    def get_headerhashes(self, start_blocknumber):
        return self._chain_manager.get_headerhashes(start_blocknumber)

    def get_cumulative_difficulty(self):
        return self._chain_manager.get_cumulative_difficulty()

    def get_block_by_number(self, block_number):
        return self._chain_manager.get_block_by_number(block_number)

    def is_block_present(self, header_hash: bytes) -> bool:
        if not self._chain_manager.get_block(header_hash):
            if header_hash not in self.block_processor.future_blocks:
                return False

        return True

    def block_received(self, source, block: Block):
        self.block_processor.last_pb_time = ntp.getTime()
        logger.info('>>> Received Block #%d %s', block.block_number, bin2hstr(block.headerhash))

        if source != self._target_channel:
            if self._target_channel is None:
                logger.warning('Received block and target channel is None')
            else:
                logger.warning('Received block from unexpected peer')
                logger.warning('Expected peer: %s', self._target_channel.peer)
                logger.warning('Found peer: %s', source.peer)
            return

        window = self._block_download
        if window is None or not (window.next_apply <= block.block_number <= window.end_block):
            logger.warning('Did not match the download window')
            self._qsc_node.peer_manager.ban_channel(source)
            return

        target_start_blocknumber = self._target_node_header_hash.block_number
        expected_headerhash = self._target_node_header_hash.headerhashes[
            block.block_number - target_start_blocknumber]
        if block.headerhash != expected_headerhash:
            logger.warning('Did not match headerhash')
            logger.warning('Expected headerhash %s', expected_headerhash)
            logger.warning('Found headerhash %s', block.headerhash)
            peer_ip = getattr(getattr(source, 'peer', None), 'ip', '')
            mismatches = self._download_header_mismatches
            if not isinstance(mismatches, OrderedDict):
                mismatches = OrderedDict(mismatches)
                self._download_header_mismatches = mismatches
            now = int(ntp.getTime())
            entry = mismatches.get(peer_ip)
            if entry is None:
                prior, first_seen = 0, now
            else:
                try:
                    prior, first_seen = int(entry[0]), int(entry[1])
                except (TypeError, ValueError, IndexError):
                    prior, first_seen = int(entry or 0), now
                if now - first_seen > DOWNLOAD_HEADER_MISMATCH_WINDOW_SECONDS:
                    prior, first_seen = 0, now
            count = prior + 1
            mismatches[peer_ip] = (count, first_seen)
            mismatches.move_to_end(peer_ip)
            while len(mismatches) > 1024:
                mismatches.popitem(last=False)
            self.is_syncing_finished(force_finish=True)
            if count >= 3:
                mismatches.pop(peer_ip, None)
                self._qsc_node.peer_manager.ban_channel(source)
            else:
                try:
                    source.send_get_headerhash_list(int(self._chain_manager.height))
                except Exception:
                    pass
            return

        peer_ip = getattr(getattr(source, 'peer', None), 'ip', '')
        if peer_ip and isinstance(getattr(self, '_download_header_mismatches', None), dict):
            self._download_header_mismatches.pop(peer_ip, None)

        if not window.receive(block.block_number, block):
            logger.warning('Duplicate or out-of-window block #%s', block.block_number)
            self._qsc_node.peer_manager.ban_channel(source)
            return

        self._resync_probe_sent = False
        if not self._apply_ready_blocks(
                source, window.ready(),
                live=getattr(self, '_live_download', False)):
            if self._resync_probe_sent:
                self._resync_probe_sent = False
                return
            source.loseConnection()
            return

        try:
            reactor.download_monitor.cancel()
        except Exception as e:
            logger.warning("PB: %s", e)

        if window.finished:
            channel = self._target_channel
            self.is_syncing_finished()
            height = self._chain_manager.height
            if (channel is not None and isinstance(height, int)
                    and self._peer_height(channel) > height):
                # Continue streaming the next header-hash inventory chunk
                # immediately instead of waiting for the 30s chain-state monitor.
                channel.send_get_headerhash_list(height)
            return
        if self.is_syncing_finished():
            return

        self.peer_fetch_block()

    def _apply_ready_blocks(self, source, ready_blocks, live=False) -> bool:
        """Validate and apply contiguous downloaded blocks, rolling back last."""
        rolled_back_to = None
        removed_old = []
        applied_blocks = []
        for ready_block in ready_blocks:
            if self._chain_manager.get_block_is_duplicate(ready_block):
                # Another peer already delivered this block by gossip. The
                # download window advanced when ready() popped it, so skip it
                # without a validation failure or a sync reset.
                logger.debug('Ignoring duplicate block #%s during sync',
                             ready_block.block_number)
                continue
            if live:
                stale_proposal = getattr(self._chain_manager,
                                         'is_stale_proposal_block', None)
                if (callable(stale_proposal)
                        and stale_proposal(ready_block) is True):
                    logger.warning('Dropping stale proposal for #%s %s',
                                   ready_block.block_number,
                                   bin2hstr(ready_block.headerhash))
                    self.is_syncing_finished(force_finish=True)
                    return False
            missing_parent = self._chain_manager.get_block(
                ready_block.prev_headerhash) is None
            # Full validate() below checks admission + economics against
            # the tip only when the block extends it; a side-branch block
            # gets the narrower parent check, so only the former may skip
            # add_block's duplicate passes.
            tip = getattr(self._chain_manager, 'last_block', None)
            tip_hash = getattr(tip, 'headerhash', None)
            extends_tip = (isinstance(tip_hash, (bytes, bytearray))
                           and isinstance(ready_block.prev_headerhash,
                                          (bytes, bytearray))
                           and bytes(ready_block.prev_headerhash)
                           == bytes(tip_hash))
            if not ready_block.validate(self._chain_manager, self.block_processor.future_blocks):
                logger.warning('Syncing Failed: Block Validation Failed (resetting sync)')
                self._restore_after_failed_rollback(rolled_back_to, removed_old)
                self.is_syncing_finished(force_finish=True)
                if missing_parent:
                    # The block extends a branch we do not have (a one-block
                    # sync can be this: the peer tip's parent is not our tip).
                    # Ask for a header window back to the reorg limit so the
                    # fork point is found instead of dropping the honest peer.
                    height = int(self._chain_manager.height or 0)
                    probe_start = max(0, height - int(config.dev.reorg_limit))
                    try:
                        # send_get_headerhash_list() subtracts the reorg limit
                        # itself, so pass the current height, not probe_start.
                        source.send_get_headerhash_list(height)
                        self._resync_probe_sent = True
                    except Exception as exc:
                        logger.debug('Could not request fork headers from %s: %s',
                                     source.peer, exc)
                return False
            pending = self._pending_fork_rollback
            if (pending is not None
                    and bytes(ready_block.prev_headerhash) == bytes(pending)
                    and bytes(self._chain_manager.last_block.headerhash) != bytes(pending)):
                # A competing block has passed header and economic validation;
                # only now is it safe to drop our unfinalized blocks.
                removed, ok = self._chain_manager.rollback_to_block(bytes(pending))
                if not ok:
                    logger.warning('Refusing to roll back to fork point for %s', source.peer)
                    self.is_syncing_finished(force_finish=True)
                    return False
                logger.info('Rolled back %d unfinalized block(s) after validating %s',
                            len(removed), source.peer)
                rolled_back_to = bytes(pending)
                removed_old = list(removed or [])
                self._pending_fork_rollback = None
            if self._chain_manager.add_block(
                    ready_block, check_stale=False,
                    prevalidated=extends_tip):
                self._sync_last_progress = ntp.getTime()
                applied_blocks.append(ready_block)
                if self._chain_manager.last_block.headerhash == ready_block.headerhash:
                    self.block_processor.suspend_mining_timestamp = ntp.getTime() + config.dev.sync_delay_mining
            else:
                logger.warning('Failed to Add Block (resetting sync)')
                self._restore_after_failed_rollback(rolled_back_to, removed_old)
                self.is_syncing_finished(force_finish=True)
                return False
        # Finality acts only after the whole ready batch is applied. A later
        # block in this batch may still fail and force the old chain to be put
        # back; signing a vote or finalizing the abandoned branch first would
        # leave finality state that no chain restore can undo.
        finality_manager = getattr(self._qsc_node, 'finality_manager', None)
        if finality_manager is not None:
            for ready_block in applied_blocks:
                finality_manager.note_block(ready_block)
                finality_manager.vote_tip(ready_block)
        return True

    def _restore_after_failed_rollback(self, fork_hash, removed_old) -> None:
        """Put the removed canonical path back after a failed competing branch."""
        if not fork_hash or not removed_old:
            return
        try:
            rollback = getattr(self._chain_manager, 'rollback_to_block', None)
            if callable(rollback):
                _, rolled_back = rollback(bytes(fork_hash))
                if not rolled_back:
                    logger.warning('Could not roll back the competing branch; '
                                   'old chain restore skipped')
                    return
            restore = getattr(self._chain_manager, 'restore_removed_chain', None)
            if callable(restore):
                if restore(list(removed_old)):
                    logger.info('Restored %d block(s) of the old chain after failed sync',
                                len(removed_old))
                else:
                    logger.warning('Could not restore the old chain after failed sync')
        except Exception as exc:
            logger.warning('Old chain restore failed: %s', exc)

    def is_syncing(self) -> bool:
        return self._syncing_enabled

    def _peer_height(self, channel) -> int:
        info = self.peer_blockheight.get(channel.peer.full_address)
        return int(info[0]) if info else 0

    def is_syncing_finished(self, force_finish=False):
        if force_finish or (self._block_download is not None and self._block_download.finished):
            self._block_download = None
            self._target_node_header_hash = None
            self._target_channel = None
            self._syncing_enabled = False
            self._live_download = False
            self._pending_fork_rollback = None
            return True

        return False

    def peer_fetch_block(self, retry=0):
        if not self._syncing_enabled or self._block_download is None:
            return
        if retry >= 5:
            logger.warning('Sync retry limit reached for %s; abandoning this download',
                           self._target_channel.peer)
            self.is_syncing_finished(force_finish=True)
            return

        channel = self._target_channel
        if channel is None:
            # The peer we were downloading from went away. Without this the
            # window keeps its outstanding numbers, the retry timer below dies
            # with the failed send, and _syncing_enabled stays true for good:
            # every later chain comparison is ignored and the node stops syncing.
            logger.warning('Block download target disappeared; abandoning the download')
            self.is_syncing_finished(force_finish=True)
            return

        window = self._block_download
        node_header_hash = self._target_node_header_hash
        start = node_header_hash.block_number
        numbers = sorted(window.outstanding) if retry else window.requests()
        for number in numbers:
            expected = node_header_hash.headerhashes[number - start]
            if self._chain_manager.get_block(expected) is not None:
                window.skip(number)
            else:
                channel.send_fetch_block(number)

        ready_blocks = window.ready()
        if ready_blocks and not self._apply_ready_blocks(
                channel, ready_blocks,
                live=getattr(self, '_live_download', False)):
            channel.loseConnection()
            return
        if window.finished:
            self.is_syncing_finished()
            return
        if self.is_syncing_finished():
            return

        try:
            reactor.download_monitor.cancel()
        except Exception as e:
            logger.warning("PB: %s", e)
        reactor.download_monitor = reactor.callLater(100, self.peer_fetch_block, retry + 1)

    def fetch_single_block(self, source_peer, block_number, headerhash) -> bool:
        """Fetch the one block that follows our tip, by its header hash.

        A node exactly one block behind already knows the peer tip hash from
        the peer's chain-state message. Asking for that block directly closes
        the gap without waiting for a wider header-hash window.
        """
        if self._fast_sync_in_progress:
            return False
        if self._syncing_enabled:
            stalled = (ntp.getTime() - self._sync_last_progress) > config.user.block_download_stall_seconds
            if not stalled:
                return False
            self.is_syncing_finished(force_finish=True)
        last_block = self.get_last_block()
        if last_block is None:
            return False
        same_height = (int(block_number) == int(last_block.block_number) and
                       bytes(headerhash) != bytes(last_block.headerhash))
        if not same_height and int(block_number) != int(last_block.block_number) + 1:
            return False
        expected_len = (64 if int(block_number) >= int(pos.KECCAK512_ACTIVATION_HEIGHT)
                        else 32)
        if len(bytes(headerhash)) != expected_len:
            return False
        self._target_channel = source_peer
        self._target_node_header_hash = qsc_pb2.NodeHeaderHash(
            block_number=int(block_number), headerhashes=[bytes(headerhash)])
        self._block_download = BlockDownloadWindow(
            int(block_number), int(block_number), config.user.block_download_window,
            getattr(config.user, 'block_download_max_buffered_bytes', 0))
        self._live_download = True
        self._syncing_enabled = True
        self._sync_last_progress = ntp.getTime()
        self.peer_fetch_block()
        return True

    def compare_and_sync(self, source_peer, node_header_hash: qsc_pb2.NodeHeaderHash):
        if self._syncing_enabled:
            stalled = (ntp.getTime() - self._sync_last_progress) > config.user.block_download_stall_seconds
            if not stalled:
                logger.info('>> Ignoring compare_and_sync Syncing Enabled')
                return
            logger.warning('Block download applied nothing for %ds; restarting it with %s',
                           int(ntp.getTime() - self._sync_last_progress), source_peer.peer)
            self.is_syncing_finished(force_finish=True)
        if self._fast_sync_in_progress:
            logger.info('>> Ignoring compare_and_sync Syncing Enabled')
            return
        last_block = self.get_last_block()
        node_last_block_number = node_header_hash.block_number + len(node_header_hash.headerhashes) - 1
        last_block_number = min(last_block.block_number, node_last_block_number)
        if last_block_number < node_header_hash.block_number:
            return
        fork_block_number = last_block.block_number + 1
        fork_found = False
        for i in range(last_block_number, node_header_hash.block_number - 1, -1):
            block = self._chain_manager.get_block_by_number(i)
            if block:
                if block.headerhash == node_header_hash.headerhashes[i - node_header_hash.block_number]:
                    break
            fork_block_number = i
            fork_found = True

        # A header answer that starts at our own tip hides the common ancestor
        # of a deeper fork: every header in it is on the peer branch. Ask once
        # for a window back to the reorg limit so the real fork point is found
        # before a rollback or a block download starts.
        if (fork_found and fork_block_number == node_header_hash.block_number
                and node_header_hash.block_number >= last_block.block_number
                and node_header_hash.block_number > 0
                and int(config.dev.reorg_limit) > 0):
            probe_start = max(0, int(node_header_hash.block_number)
                              - int(config.dev.reorg_limit))
            if probe_start < int(node_header_hash.block_number):
                logger.info('Fork starts below our tip #%d; requesting headers from #%d',
                            node_header_hash.block_number, probe_start)
                # send_get_headerhash_list() subtracts the reorg limit itself,
                # so pass the unadjusted start height.
                source_peer.send_get_headerhash_list(int(node_header_hash.block_number))
                return

        if fork_found or (last_block.block_number < node_last_block_number):
            if self._maybe_start_fast_sync(source_peer, node_last_block_number):
                return
            # Do not roll back on the peer's header-hash claim alone: any
            # unauthenticated peer could then force the node to drop blocks.
            # Remember the fork point and roll back only after the first
            # competing block passes validation in _apply_ready_blocks.
            if fork_block_number <= last_block.block_number \
                    and node_last_block_number > last_block.block_number:
                parent_block = self._chain_manager.get_block_by_number(fork_block_number - 1)
                if parent_block is None:
                    logger.warning('No local block at #%d to roll back to', fork_block_number - 1)
                    return
                self._pending_fork_rollback = bytes(parent_block.headerhash)
            self._target_channel = source_peer
            self._target_node_header_hash = node_header_hash
            self._block_download = BlockDownloadWindow(
                fork_block_number, node_last_block_number, config.user.block_download_window,
                getattr(config.user, 'block_download_max_buffered_bytes', 0))
            self._live_download = False
            self._syncing_enabled = True
            self._sync_last_progress = ntp.getTime()
            self.peer_fetch_block()

    def _fast_sync_candidate_map(self):
        candidates = getattr(self, '_fast_sync_candidates', None)
        if not isinstance(candidates, dict):
            candidates = OrderedDict()
            self._fast_sync_candidates = candidates
        return candidates

    def _maybe_start_fast_sync(self, source_peer, peer_height: int) -> bool:
        if not getattr(config.user, 'fast_sync_enabled', False):
            return False
        candidates = self._fast_sync_candidate_map()
        # Bootstrap needs an empty state DB: once a block is applied the
        # snapshot import cannot run, so only a node at height 0 tries it.
        if int(self._chain_manager.height) > 0:
            return False
        gap = peer_height - self._chain_manager.height
        if gap <= int(getattr(config.user, 'fast_sync_threshold_blocks', 0)):
            return False
        checkpoint = fast_sync.checkpoint_for_height(peer_height)
        if checkpoint is None:
            return bool(self._fast_sync_in_progress or candidates)
        height, record = checkpoint
        peer_key = self._fast_sync_peer_key(source_peer)
        if (peer_key, int(height)) in self._fast_sync_failed_peers:
            return bool(self._fast_sync_in_progress or candidates)
        if self._chain_manager.get_block_by_number(height) is not None:
            return bool(self._fast_sync_in_progress)
        # Remember this peer even while another peer is downloading: if that
        # attempt fails, the next attempt uses this peer instead of falling
        # back to a block-by-block replay from height 0.
        candidates[(peer_key, int(height))] = (source_peer, int(peer_height), record)
        while len(candidates) > 8:
            candidates.popitem(last=False)
        if self._fast_sync_in_progress:
            return True
        # A header-list download from height 0 holds no blocks yet. Drop it so
        # the checkpoint snapshot gets its turn before slow block replay.
        if self._syncing_enabled:
            self.is_syncing_finished(force_finish=True)
        return self._start_next_fast_sync()

    def _start_next_fast_sync(self) -> bool:
        candidates = self._fast_sync_candidate_map()
        if self._fast_sync_in_progress or not candidates:
            return False
        try:
            (peer_key, height), (source_peer, peer_height, record) = candidates.popitem(last=True)
        except KeyError:
            return False
        server = fast_sync.fast_sync_server(source_peer.peer.ip)
        self._fast_sync_in_progress = True
        logger.info('Fast sync from %s at checkpoint #%d (%d blocks behind)',
                    server, height, peer_height - self._chain_manager.height)
        reactor.callInThread(self._run_fast_sync, source_peer, server, height, record)
        return True

    def _run_fast_sync(self, source_peer, server, height, record):
        import tempfile
        path = None
        try:
            temp_dir = os.path.join(config.user.data_dir, 'fast_sync')
            os.makedirs(temp_dir, exist_ok=True)
            fd, path = tempfile.mkstemp(
                dir=temp_dir, prefix='qsc-fastsync-', suffix=SNAPSHOT_SUFFIX)
            os.close(fd)
            block, snapshot_path, prior = fast_sync.fetch_checkpoint_to_file(
                server, height, path, record=record)
            reactor.callFromThread(self._apply_fast_sync, source_peer,
                                   block, snapshot_path, record, prior, height)
        except Exception as exc:
            if path is not None:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            logger.warning('Fast sync from %s failed: %s', server, exc)
            reactor.callFromThread(self._fast_sync_failed, source_peer, height)

    def _apply_fast_sync(self, source_peer, block, snapshot, record, prior, height=None):
        self._fast_sync_in_progress = False
        is_file = isinstance(snapshot, (str, bytes, os.PathLike))
        try:
            if is_file:
                fast_sync.apply_checkpoint_file(
                    self._chain_manager, block, os.fspath(snapshot), record, prior)
            else:
                fast_sync.apply_checkpoint(self._chain_manager, block, snapshot, record, prior)
            logger.info('Fast sync complete at block #%d', block.block_number)
        except Exception as exc:
            logger.warning('Fast sync apply failed, falling back to full sync: %s', exc)
            if height is not None:
                self._fast_sync_failed_peers.add((self._fast_sync_peer_key(source_peer), int(height)))
            self._fall_back_to_full_sync(source_peer)
            return
        finally:
            if is_file:
                try:
                    os.unlink(snapshot)
                except OSError:
                    pass
        candidates = getattr(self, '_fast_sync_candidates', None)
        if isinstance(candidates, dict):
            candidates.clear()
        height = self._chain_manager.height
        if height < self._peer_height(source_peer):
            source_peer.send_get_headerhash_list(height)

    def _fall_back_to_full_sync(self, source_peer):
        try:
            height = int(self._chain_manager.height)
            source_peer.send_get_headerhash_list(height)
        except Exception:
            pass

    def _fast_sync_peer_key(self, source_peer):
        peer = getattr(source_peer, 'peer', None)
        ip = getattr(peer, 'ip', None) if peer is not None else None
        return str(ip if ip else peer)

    def _fast_sync_failed(self, source_peer, height=None):
        self._fast_sync_in_progress = False
        if height is not None:
            peer_key = self._fast_sync_peer_key(source_peer)
            self._fast_sync_failed_peers.add((peer_key, int(height)))
            self._fast_sync_candidate_map().pop((peer_key, int(height)), None)
            while len(self._fast_sync_failed_peers) > 1024:
                self._fast_sync_failed_peers.pop()
        # Try the next peer that offered a snapshot before giving up on fast
        # sync and replaying blocks from height 0.
        if not self._start_next_fast_sync():
            self._fall_back_to_full_sync(source_peer)

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################
    ###################################################

    def request_full_message(self, mr_data: qsclegacy_pb2.MRData):
        """
        Request Full Message
        This function request for the full message against,
        the Message Receipt received.
        :return:
        """

        # FIXME: Again, breaking encapsulation
        # FIXME: Huge amount of lookups in dictionaries
        msg_hash = mr_data.hash

        if msg_hash in self.master_mr._hash_msg:
            self.master_mr.remove_msg_hash_from_requested_hash(msg_hash)
            return

        message_request = self.master_mr.get_msg_request(msg_hash)
        if message_request is None:
            return

        peers_list = message_request.peers_connection_list
        for peer in peers_list:
            if peer in message_request.already_requested_peers:
                continue
            message_request.already_requested_peers.append(peer)

            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.SFM,
                                              mrData=qsclegacy_pb2.MRData(hash=mr_data.hash, type=mr_data.type))

            peer.send(msg)

            call_later_obj = reactor.callLater(config.dev.message_receipt_timeout,
                                               self.request_full_message,
                                               mr_data)

            message_request.callLater = call_later_obj
            return

        # If execution reach to this line, then it means no peer was able to provide
        # Full message for this hash thus the hash has to be deleted.
        # Moreover, negative points could be added to the peers, for this behavior
        self.master_mr.remove_msg_hash_from_requested_hash(msg_hash)

    ##############################################
    ##############################################
    ##############################################
    ##############################################

    def reset_processor_flag(self, _):
        self._txn_processor_running = False

    def reset_processor_flag_with_err(self, msg):
        logger.error('Exception in txn task')
        logger.error('%s', msg)
        self._txn_processor_running = False

    def add_unprocessed_txn(self, tx, ip) -> bool:
        if (tx.fee < config.user.transaction_minimum_fee
                and not is_zero_fee_protocol_transaction(tx)):
            logger.info("Dropping Txn %s", bin2hstr(tx.txhash))
            logger.info("Reason: Fee %s is below threshold fee %s", tx.fee, config.user.transaction_minimum_fee)
            return False

        if not self._chain_manager.tx_pool.update_pending_tx_pool(tx, ip):
            return False

        if not self._txn_processor_running:
            try:
                txn_processor = TxnProcessor(chain_manager=self._chain_manager,
                                             transaction_pool_obj=self._chain_manager.tx_pool,
                                             broadcast_tx=self.broadcast_tx)

                self._txn_processor_running = True
                task_defer = TxnProcessor.create_cooperate(txn_processor).whenDone()
                task_defer.addCallback(self.reset_processor_flag) \
                    .addErrback(self.reset_processor_flag_with_err)
            except Exception as e:
                logger.warning("exception while trying to run the txn_processor %s", e)
                self._txn_processor_running = False

        return True

    ##############################################
    ##############################################
    ##############################################
    ##############################################

    def broadcast_tx(self, tx):
        logger.info('<<<Transmitting TX: %s', bin2hstr(tx.txhash))
        legacy_type = getattr(tx, 'legacy_type', None)
        if not isinstance(legacy_type, int) or legacy_type not in self.p2p_msg_priority:
            raise ValueError('Invalid Transaction Type')
        self.register_and_broadcast(legacy_type, tx.get_message_hash(), tx.pbdata)

    def broadcast_block(self, block: Block):
        """Announce a compact block to capable peers, full block otherwise."""
        data = qsclegacy_pb2.MRData()
        stake_selector = block.transactions[0].master_addr
        if not isinstance(stake_selector, bytes):
            stake_selector = b''
        data.stake_selector = stake_selector
        data.block_number = block.block_number
        data.prev_headerhash = bytes(block.prev_headerhash)

        self.master_mr.register(qsclegacy_pb2.LegacyMessage.BK, block.headerhash, block.pbdata)
        compact = None
        # A compact block cannot carry the finality certificate the body holds
        # from the certificate activation, so those blocks go out in full rather
        # than costing a peer a round trip and a misbehaviour score for a relay
        # the format cannot express.
        if block.block_number < pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT:
            try:
                compact = build_compact(block)
                self.master_mr.register(qsclegacy_pb2.LegacyMessage.CB, compact.hash, compact)
            except Exception as exc:
                logger.warning('Could not build compact block for #%s: %s', block.block_number, exc)
                compact = None

        full_request = self.master_mr.get_msg_request(block.headerhash)
        full_ignore = set(full_request.peers_connection_list) if full_request else set()
        compact_request = self.master_mr.get_msg_request(compact.hash) if compact is not None else None
        compact_ignore = set(compact_request.peers_connection_list) if compact_request else set()

        for peer in self._peer_connections:
            if compact is not None and getattr(peer, 'supports_compact_blocks', False):
                if peer in compact_ignore:
                    continue
                mr_data = qsclegacy_pb2.MRData(hash=compact.hash,
                                               type=qsclegacy_pb2.LegacyMessage.CB,
                                               stake_selector=data.stake_selector,
                                               block_number=data.block_number,
                                               prev_headerhash=data.prev_headerhash,
                                               reveal_hash=b'')
            else:
                if peer in full_ignore:
                    continue
                mr_data = qsclegacy_pb2.MRData(hash=block.headerhash,
                                               type=qsclegacy_pb2.LegacyMessage.BK,
                                               stake_selector=data.stake_selector,
                                               block_number=data.block_number,
                                               prev_headerhash=data.prev_headerhash,
                                               reveal_hash=b'')
            peer.send(qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.MR,
                                                  mrData=mr_data))

    def register_and_broadcast(self, msg_type, msg_hash: bytes, pbdata, data=None):
        self.master_mr.register(msg_type, msg_hash, pbdata)
        self.broadcast(msg_type, msg_hash, data)

    def broadcast(self, msg_type, msg_hash: bytes, mr_data=None):
        """
        Broadcast
        This function sends the Message Receipt to all connected peers.
        :return:
        """
        ignore_peers = []
        message_request = self.master_mr.get_msg_request(msg_hash)
        if message_request:
            ignore_peers = message_request.peers_connection_list

        if not mr_data:
            mr_data = qsclegacy_pb2.MRData()

        mr_data.hash = msg_hash
        mr_data.type = msg_type
        data = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.MR,
                                           mrData=mr_data)

        for peer in self._peer_connections:
            if peer not in ignore_peers:
                peer.send(data)

    def broadcast_finality_vote(self, vote, ignore_peer=None):
        message = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.FV,
                                              fvData=vote)
        for peer in self._peer_connections:
            if peer is ignore_peer:
                continue
            peer.send(message)

    def broadcast_get_synced_state(self):
        # Request all peers to update their synced status
        for peer in self._peer_connections:
            peer.send_sync()

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    # Event handlers / Comms related

    def start_listening(self):
        reactor.listenTCP(config.user.p2p_local_port, self)

    def clientConnectionLost(self, connector, reason):  # noqa
        logger.debug('connection lost: %s', reason)

    def clientConnectionFailed(self, connector, reason):
        logger.debug('connection failed: %s', reason)

    def startedConnecting(self, connector):
        logger.debug('Started connecting: %s', connector)


    def register_secure_connection(self, channel, fingerprint, connection_key,
                                   preferred=True):
        """Register a completed PQ channel, resolving duplicates per identity.

        ``preferred`` marks the duplicate both ends should keep: the one where
        the identity with the smaller fingerprint holds the client role. Both
        ends derive the same answer, so the pair converges on one channel.
        Comparing per-handshake connection keys alone did not: the key is a hash
        of that handshake, so a fresh dial could evict a healthy channel at
        random and the two ends thrashed.
        """
        existing = self._secured_peers.get(fingerprint)
        if existing is not None and existing[0] is channel:
            self._secured_peers[fingerprint] = (channel, connection_key, existing[2])
            return True
        if existing is not None and existing[0] not in self._peer_connections:
            del self._secured_peers[fingerprint]
            existing = None
        if existing is None:
            self._secured_peers[fingerprint] = (channel, connection_key, preferred)
            return True
        if preferred != existing[2]:
            keep_new = preferred
        else:
            # Same role on both: fall back to the shared handshake hash, which
            # both ends compute identically.
            keep_new = connection_key < existing[1]
        if keep_new:
            logger.info('Replacing duplicate P2P connection from %s', channel.peer)
            self._secured_peers[fingerprint] = (channel, connection_key, preferred)
            existing[0].loseConnection()
            return True
        logger.info('Closing duplicate P2P connection from %s', channel.peer)
        channel.loseConnection()
        return False

    def unregister_secure_connection(self, channel):
        for fingerprint, (secured_channel, _, _) in list(self._secured_peers.items()):
            if secured_channel is channel:
                del self._secured_peers[fingerprint]

    def add_connection(self, conn_protocol) -> bool:
        # TODO: Most of this can go peer manager
        if self._qsc_node.peer_manager.is_banned(conn_protocol.peer):
            return False

        redundancy_count = 0
        for conn in self._peer_connections:
            if conn.peer.ip == conn_protocol.peer.ip:
                redundancy_count += 1

        if config.user.max_redundant_connections >= 0:
            if redundancy_count >= config.user.max_redundant_connections:
                logger.info('Redundant Limit. Disconnecting client %s', conn_protocol.peer)
                return False

        if self.reached_conn_limit:
            # FIXME: Should we stop listening to avoid unnecessary load due to many connections?
            logger.info('Peer limit hit. Disconnecting client %s', conn_protocol.peer)
            return False

        # Remove your own ip address from the connection
        if conn_protocol.peer.ip == conn_protocol.host.ip and conn_protocol.peer.port == config.user.p2p_public_port:
            peer_list = [p for p in self._qsc_node.peer_manager.known_peer_addresses if p != conn_protocol.peer.full_address]
            self._qsc_node.peer_manager.extend_known_peers(peer_list)
            return False

        self._peer_connections.append(conn_protocol)

        logger.debug('>>> new connection: %s ', conn_protocol.peer)
        return True

    def remove_connection(self, conn_protocol):
        if conn_protocol in self._peer_connections:
            self._peer_connections.remove(conn_protocol)
        if conn_protocol is self._target_channel:
            logger.warning('Download target disconnected; abandoning block download')
            self.is_syncing_finished(force_finish=True)
        self.unregister_secure_connection(conn_protocol)

        if conn_protocol.peer.full_address in self.peer_blockheight:
            del self.peer_blockheight[conn_protocol.peer.full_address]

        self.master_mr.remove_peer(conn_protocol)

    def monitor_connections(self):
        reactor.callLater(config.user.monitor_connections_interval, self.monitor_connections)

        if len(self._peer_connections) == 0:
            logger.warning('No Connected Peer Found')
            known_peers = self._qsc_node.peer_manager.load_known_peers()
            self._peer_q.extend(known_peers)

        connected_peers_set = self.get_connected_peer_endpoints()

        for peer_item in config.user.peer_list:
            peer_metadata = IPMetadata.from_full_address(peer_item)
            if peer_metadata.full_address in self._peer_q:
                self._peer_q.remove(peer_metadata.full_address)
            if peer_metadata.full_address not in connected_peers_set:
                self.connect_peer([peer_metadata.full_address])

        if len(self._peer_connections) >= config.user.max_peers_limit:
            return

        if len(self._peer_q) == 0:
            return

        peer_address_list = []
        max_length = min(10, config.user.max_peers_limit)
        while len(self._peer_q) > 0 and len(peer_address_list) != max_length:
            peer_address_list.append(self._peer_q.pop(0))

        self.connect_peer(peer_address_list)

    def connect_peer(self, full_address_list):
        for full_address in full_address_list:
            try:
                addr = IPMetadata.from_full_address(full_address)

                connected_peers = self.get_connected_peer_endpoints()
                should_connect = addr.full_address not in connected_peers

                if should_connect:
                    reactor.connectTCP(addr.ip, addr.port, self)

            except Exception as e:
                logger.warning("Could not connect to %s - %s", full_address, str(e))
