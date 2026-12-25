# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import math
import os
from collections import OrderedDict, deque
from enum import Enum
from ipaddress import IPv4Address
from typing import Callable, Set, List

import simplejson as json
from qsc.core.uint256 import uint256_to_string

from qsc.core import config
from qsc.core.misc import logger, ntp
from qsc.core.misc.expiring_set import ExpiringSet
from qsc.core.notification.Observable import Observable
from qsc.core.notification.ObservableEvent import ObservableEvent
from qsc.core.p2p.IPMetadata import IPMetadata
from qsc.core.p2p.p2pObserver import P2PBaseObserver
from qsc.core.p2p.p2pprotocol import P2PProtocol
from qsc.generated import qsclegacy_pb2, qsc_pb2


class P2PPeerManager(P2PBaseObserver):
    class EventType(Enum):
        NO_PEERS = 1

    def __init__(self):
        super().__init__()
        self._ping_callLater = None
        self._disconnect_callLater = None
        self._channels = []

        self._peer_node_status = dict()

        self._known_peers = set()
        self.peers_path = os.path.join(config.user.data_dir,
                                       config.dev.peers_filename)

        self.banned_peers_filename = os.path.join(config.user.wallet_dir, config.dev.banned_peers_filename)
        self._banned_peer_ips = ExpiringSet(expiration_time=config.user.ban_minutes * 60,
                                            filename=self.banned_peers_filename)
        self._ignore_tx_from_ips = OrderedDict()  # key is ip, value is timestamp
        self._misbehavior_by_ip = OrderedDict()  # key is ip, value is (score, last_time)
        self._same_height_fetches = OrderedDict()  # key is ip, value is deque of timestamps

        self._observable = Observable(self)
        self._p2p_factory = None

    def register(self, message_type: EventType, func: Callable):
        self._observable.register(message_type, func)

    def set_p2p_factory(self, p2p_factory):
        self._p2p_factory = p2p_factory

    @property
    def known_peer_addresses(self):
        return self._known_peers

    def trusted_peer(self, channel: P2PProtocol):
        if self.is_banned(channel.peer):
            return False

        if channel.valid_message_count < config.dev.trust_min_msgcount:
            return False

        if channel.connection_time < config.dev.trust_min_conntime:
            return False

        return True

    @property
    def trusted_addresses(self):
        ip_public_port_set = set()
        for peer in self._p2p_factory.connections:
            if self.trusted_peer(peer) and peer.public_port != 0:
                ip_public_port_set.add(peer.ip_public_port)
        return ip_public_port_set

    @property
    def peer_node_status(self):
        return self._peer_node_status

    def load_known_peers(self) -> List[str]:
        known_peers = []
        try:
            logger.info('Loading known peers')
            with open(self.peers_path, 'r') as infile:
                known_peers = json.load(infile)
        except Exception:
            logger.info("Could not open known_peers list")

        return [IPMetadata.canonical_full_address(fa) for fa in known_peers]

    def save_known_peers(self, known_peers: List[str]):
        tmp = list(known_peers)[:3 * config.user.max_peers_limit]
        config.create_path(config.user.data_dir)
        with open(self.peers_path, 'w') as outfile:
            json.dump(tmp, outfile)

    def load_peer_addresses(self) -> None:
        known_peers = self.load_known_peers()
        self._known_peers = self.combine_peer_lists(known_peers, config.user.peer_list, )
        logger.info('Loaded known peers: %s', self._known_peers)
        self.save_known_peers(self._known_peers)

    def extend_known_peers(self, new_peer_addresses: set) -> None:
        new_addresses = set(new_peer_addresses) - self._known_peers

        if self._p2p_factory is not None:
            self._p2p_factory.connect_peer(new_addresses)

        self._known_peers |= set(new_peer_addresses)
        self.save_known_peers(list(self._known_peers))

    @staticmethod
    def combine_peer_lists(peer_ips, sender_full_addresses: List, check_global=False) -> Set[IPMetadata]:
        tmp_list = list(peer_ips)
        tmp_list.extend(sender_full_addresses)

        answer = set()
        for item in tmp_list:
            try:
                answer.add(IPMetadata.canonical_full_address(item, check_global))
            except:  # noqa
                logger.warning("Invalid Peer Address {}".format(item))

        return answer

    def get_better_chain(self, local_chain_state):
        """Return a peer with a better PoS chain.

        A peer is better when it has a higher finalized height, tie-broken by
        block height. PoS fork choice is LMD-GHOST; this is only the peer
        selection heuristic used to pick who to sync from.
        """
        best = (int(local_chain_state.finalized_height),
                int(local_chain_state.block_number))
        best_channel = None

        for channel in self._peer_node_status:
            node_chain_state = self._peer_node_status[channel]
            candidate = (int(node_chain_state.finalized_height),
                         int(node_chain_state.block_number))
            if candidate > best:
                best = candidate
                best_channel = channel
        logger.debug('Local chain (finalized=%d, height=%d), remote best (finalized=%d, height=%d)',
                     local_chain_state.finalized_height, local_chain_state.block_number,
                     best[0], best[1])
        return best_channel

    def insert_to_last_connected_peer(self, ip_public_port, connected_peer=False):
        known_peers = self.load_known_peers()
        connection_set = set()

        if self._p2p_factory is not None:
            # Prepare set of connected peers
            for conn in self._p2p_factory._peer_connections:
                connection_set.add(conn.ip_public_port)

        # Move the current peer to the last position of connected peers
        # or to the start position of disconnected peers
        try:
            index = 0
            if connected_peer:
                if ip_public_port in known_peers:
                    known_peers.remove(ip_public_port)
            else:
                index = known_peers.index(ip_public_port)
                del known_peers[index]

            while index < len(known_peers):
                if known_peers[index] not in connection_set:
                    break
                index += 1
            known_peers.insert(index, ip_public_port)
            self.save_known_peers(known_peers)
        except ValueError:
            pass

    def remove_channel(self, channel):
        self.insert_to_last_connected_peer(channel.ip_public_port)
        if channel in self._channels:
            self._channels.remove(channel)
        if channel in self._peer_node_status:
            del self._peer_node_status[channel]

    def new_channel(self, channel):
        self._channels.append(channel)
        self._peer_node_status[channel] = qsc_pb2.NodeChainState(block_number=0,
                                                                 header_hash=b'',
                                                                 cumulative_difficulty=b'\x00' * 32,
                                                                 timestamp=ntp.getTime())
        channel.register(qsclegacy_pb2.LegacyMessage.VE, self.handle_version)
        channel.register(qsclegacy_pb2.LegacyMessage.PL, self.handle_peer_list)
        channel.register(qsclegacy_pb2.LegacyMessage.CHAINSTATE, self.handle_chain_state)
        channel.register(qsclegacy_pb2.LegacyMessage.SYNC, self.handle_sync)
        channel.register(qsclegacy_pb2.LegacyMessage.P2P_ACK, self.handle_p2p_acknowledgement)

    def _get_version_compatibility(self, version) -> bool:
        # A peer running exactly this version is compatible by definition. Without
        # this, a homogeneous fleet past hard_fork_heights[0] judges every peer
        # incompatible, disconnects it and bans its IP -- which for a local cluster
        # (all peers on 127.0.0.1) takes the whole mesh down permanently.
        if version == config.dev.version:
            return True

        # Ignore compatibility test on Testnet
        if config.dev.hard_fork_heights == config.dev.testnet_hard_fork_heights:
            return True

        if not str(version or '').strip():
            return False

        if self._p2p_factory is None:
            return True
        if self._p2p_factory.chain_height >= config.dev.hard_fork_heights[0]:
            try:
                major_version = version.split(".")[0]
                if int(major_version) < 2:
                    return False
            except Exception:
                # Disabled warning as it is not required and could be annoying
                # if a peer with dirty version is trying to connect with the node
                # logger.warning("Exception while checking version for compatibility")
                return True

        if self._p2p_factory.chain_height >= config.dev.hard_fork_heights[1]:
            try:
                major_version = version.split(".")[0]
                if int(major_version) < 3:
                    return False
            except Exception:
                # Disabled warning as it is not required and could be annoying
                # if a peer with dirty version is trying to connect with the node
                # logger.warning("Exception while checking version for compatibility")
                return True

        hard_fork_2 = config.dev.hard_fork_heights[2] + config.dev.hard_fork_node_disconnect_delay[2]
        if self._p2p_factory.chain_height >= hard_fork_2:
            try:
                major_version = version.split(".")[0]
                if int(major_version) < 4:
                    return False
            except Exception:
                # Disabled warning as it is not required and could be annoying
                # if a peer with dirty version is trying to connect with the node
                # logger.warning("Exception while checking version for compatibility")
                return True

        return True

    def handle_version(self, source, message: qsclegacy_pb2.LegacyMessage):
        """
        Version
        If version is empty, it sends the version & genesis_prev_headerhash.
        Otherwise, processes the content of data.
        In case of mismatches, it disconnects from the peer
        """
        self._validate_message(message, qsclegacy_pb2.LegacyMessage.VE)

        if not message.veData.version:
            msg = qsclegacy_pb2.LegacyMessage(
                func_name=qsclegacy_pb2.LegacyMessage.VE,
                veData=qsclegacy_pb2.VEData(version=config.dev.version,
                                            genesis_prev_hash=config.user.genesis_prev_headerhash,
                                            rate_limit=config.user.peer_rate_limit,
                                            compact_blocks=True))

            source.send(msg)
            return

        logger.info('%s version: %s | genesis prev_headerhash %s',
                    source.peer.ip,
                    message.veData.version,
                    message.veData.genesis_prev_hash)

        if not self._get_version_compatibility(message.veData.version):
            logger.warning("Disconnecting from Peer %s running incompatible node version %s",
                           source.peer.ip,
                           message.veData.version)
            source.loseConnection()
            self.ban_channel(source)
            return

        source.rate_limit = min(config.user.peer_rate_limit, message.veData.rate_limit)
        source.supports_compact_blocks = bool(message.veData.compact_blocks)

        if message.veData.genesis_prev_hash != config.user.genesis_prev_headerhash:
            logger.warning('%s genesis_prev_headerhash mismatch', source.peer)
            logger.warning('Expected: %s', config.user.genesis_prev_headerhash)
            logger.warning('Found: %s', message.veData.genesis_prev_hash)
            source.loseConnection()
            self.ban_channel(source)

    def handle_peer_list(self, source, message: qsclegacy_pb2.LegacyMessage):
        if source._peer_list_already_handled:
            return

        source._peer_list_already_handled = True
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.PL)

        # Record the announced listening port before anything else can return:
        # it is the only way a dialled peer's configured ``ip:port`` becomes
        # recognisable in get_connected_peer_endpoints, and a node with peer
        # discovery off (or with nothing to announce) otherwise leaves it unset
        # and gets re-dialled by every peer on each monitor_connections tick.
        # Each of those redundant dials cost a full PQ handshake and made the
        # two ends keep closing each other's channels, which is how votes and
        # block broadcasts went missing.
        if not (0 < message.plData.public_port < 65536):
            # Invalid port: nothing else in the message can be trusted either.
            return
        source.set_public_port(message.plData.public_port)

        if not config.user.enable_peer_discovery:
            return

        if not message.plData.peer_ips:
            return

        self.insert_to_last_connected_peer(source.ip_public_port, True)

        sender_peer = IPMetadata(source.peer.ip, message.plData.public_port)

        # Check if peer list contains global ip, if it was sent by peer from a global ip address
        peer_ips = message.plData.peer_ips[:config.dev.max_peer_list_per_peer]
        new_peers = self.combine_peer_lists(peer_ips,
                                            [sender_peer.full_address],
                                            check_global=IPv4Address(source.peer.ip).is_global)

        logger.info('%s peers data received: %s', source.peer.ip, new_peers)
        if self._p2p_factory is not None:
            self._p2p_factory.add_new_peers_to_peer_q(new_peers)

    def handle_sync(self, source, message: qsclegacy_pb2.LegacyMessage):
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.SYNC)
        if message.syncData.state == '':
            if source.factory.synced:
                source.send_sync(synced=True)

    @staticmethod
    def send_node_chain_state(dest_channel, node_chain_state: qsc_pb2.NodeChainState):
        # FIXME: Not sure this belongs to peer management
        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.CHAINSTATE,
                                          chainStateData=node_chain_state)
        dest_channel.send(msg)

    def monitor_chain_state(self):
        # FIXME: Not sure this belongs to peer management
        current_timestamp = ntp.getTime()
        for channel in list(self._channels):
            if channel not in self._peer_node_status:
                channel.loseConnection()
                continue
            delta = current_timestamp - self._peer_node_status[channel].timestamp
            if delta > config.user.chain_state_timeout:
                del self._peer_node_status[channel]
                logger.debug('>>>> No State Update [%18s] %2.2f (TIMEOUT)', channel.peer, delta)
                channel.loseConnection()

    def broadcast_chain_state(self, node_chain_state: qsc_pb2.NodeChainState):
        # FIXME: Not sure this belongs to peer management
        # TODO: Verify/Disconnect problematic channels
        # Ping all channels
        for channel in list(self._channels):
            self.send_node_chain_state(channel, node_chain_state)

        self._observable.notify(ObservableEvent(self.EventType.NO_PEERS))

    def handle_chain_state(self, source, message: qsclegacy_pb2.LegacyMessage):
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.CHAINSTATE)

        message.chainStateData.timestamp = ntp.getTime()  # Receiving time

        try:
            uint256_to_string(message.chainStateData.cumulative_difficulty)
        except ValueError:
            logger.warning('Invalid Cumulative Difficulty sent by peer')
            source.loseConnection()
            return

        if not self._get_version_compatibility(message.chainStateData.version):
            logger.warning("Disconnecting from Peer %s running incompatible node version %s",
                           source.peer.ip,
                           message.chainStateData.version)
            source.loseConnection()
            return

        self._peer_node_status[source] = message.chainStateData

        # A peer can be a block or two ahead of us while reporting a *lower*
        # finalized height than ours: it built a block that never reached us
        # (e.g. we had it banned at that moment). get_better_chain() ranks by
        # finalized height first, so such a peer is not selected for syncing
        # and the missing block is never requested. Only the proposer that
        # pos.proposer_for() selects for that height may build it, so the chain
        # would stall for every node. Ask for the peer's recent header hashes
        # instead and let compare_and_sync fetch the gap.
        try:
            local_height = int(source.factory.get_last_block().block_number)
        except Exception:
            return
        peer_height = int(message.chainStateData.block_number)
        factory = getattr(source, 'factory', None)
        if peer_height == local_height and factory is not None:
            # Two valid blocks can exist at the same height after a short split.
            # The fork rule picks the higher hash when nothing at that height
            # is committed, so the lower side asks for the higher block. This
            # lets all validators move to the same block and vote on it.
            try:
                local_hash = bytes(factory.get_last_block().headerhash)
                tip_hash = bytes(message.chainStateData.header_hash)
            except Exception:
                local_hash, tip_hash = b'', b''
            local_finalized = int(factory._chain_manager.finalized_height())
            peer_finalized = int(message.chainStateData.finalized_height)
            wants_block = (tip_hash > local_hash or
                           peer_finalized >= peer_height or
                           peer_finalized > local_finalized)
            if (tip_hash and tip_hash != local_hash and wants_block
                    and len(tip_hash) in (32, 64)
                    and not factory.is_block_present(tip_hash)):
                fetches = getattr(self, '_same_height_fetches', None)
                if not isinstance(fetches, OrderedDict):
                    fetches = OrderedDict()
                    self._same_height_fetches = fetches
                now = ntp.getTime()
                peer_ip = getattr(getattr(source, 'peer', None), 'ip', '')
                bucket = fetches.get(peer_ip)
                if not isinstance(bucket, deque):
                    bucket = deque()
                    fetches[peer_ip] = bucket
                while bucket and now - bucket[0] >= 10:
                    bucket.popleft()
                fetches.move_to_end(peer_ip)
                while len(fetches) > 1024:
                    fetches.popitem(last=False)
                if len(bucket) >= 3:
                    return
                bucket.append(now)
                fetch_one = getattr(factory, 'fetch_single_block', None)
                if callable(fetch_one):
                    try:
                        if fetch_one(source, peer_height, tip_hash):
                            return
                    except Exception as exc:
                        logger.warning('Could not request competing block #%d from %s: %s',
                                       peer_height, source.peer, exc)
        if peer_height > local_height:
            # One block behind: the chain state already carries the peer's tip
            # hash. Fetch that block directly; this does not depend on the
            # wider header-hash window and cannot stall on a one-block gap.
            if peer_height == local_height + 1 and factory is not None:
                fetch_one = getattr(factory, 'fetch_single_block', None)
                tip_hash = bytes(message.chainStateData.header_hash)
                if callable(fetch_one) and len(tip_hash) in (32, 64):
                    try:
                        if fetch_one(source, peer_height, tip_hash):
                            return
                    except Exception as exc:
                        logger.warning('Could not request block #%d from %s: %s',
                                       peer_height, source.peer, exc)
            # A node far behind must not start a block-by-block download from
            # its tip: the header window a peer returns is only 2*reorg_limit
            # blocks, so the old trigger in compare_and_sync never saw a gap
            # large enough and a new node replayed the chain from block 1.
            # The chain state carries the peer's real height, so decide here.
            if factory is not None and factory._maybe_start_fast_sync(
                    source, peer_height):
                return
            source.send_get_headerhash_list(local_height)

    def handle_p2p_acknowledgement(self, source, message: qsclegacy_pb2.LegacyMessage):
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.P2P_ACK)

        source.bytes_sent -= message.p2pAckData.bytes_processed
        if source.bytes_sent < 0:
            logger.warning('Disconnecting Peer %s', source.peer)
            logger.warning('Reason: negative bytes_sent value')
            logger.warning('bytes_sent %s', source.bytes_sent)
            logger.warning('Ack bytes_processed %s', message.p2pAckData.bytes_processed)
            source.loseConnection()
            return

        source.send_next()

    ####################################################
    ####################################################
    ####################################################
    ####################################################
    def is_banned(self, peer: IPMetadata):
        return peer.ip in self._banned_peer_ips

    def ban_channel(self, channel: P2PProtocol):
        self._banned_peer_ips.add(channel.peer.ip)
        logger.warning('Banned %s', channel.peer.ip)
        channel.loseConnection()

    def record_misbehavior(self, channel: P2PProtocol, weight: int, reason: str):
        now = ntp.getTime()
        decay = config.user.peer_misbehavior_decay_seconds
        score = float(getattr(channel, 'misbehavior_score', 0))
        last = getattr(channel, 'last_misbehavior_time', 0)
        if last and decay > 0 and now > last:
            score *= math.pow(0.5, (now - last) / decay)
        peer_ip = getattr(getattr(channel, 'peer', None), 'ip', '')
        by_ip = getattr(self, '_misbehavior_by_ip', None)
        if not isinstance(by_ip, OrderedDict):
            by_ip = OrderedDict()
            self._misbehavior_by_ip = by_ip
        if peer_ip:
            ip_entry = by_ip.get(peer_ip)
            if ip_entry is not None:
                ip_score, ip_last = ip_entry
                if ip_last and decay > 0 and now > ip_last:
                    ip_score *= math.pow(0.5, (now - ip_last) / decay)
                score = max(score, float(ip_score))
        new_score = int(score) + weight
        channel.misbehavior_score = new_score
        channel.last_misbehavior_time = now
        if peer_ip:
            by_ip[peer_ip] = (float(new_score), now)
            by_ip.move_to_end(peer_ip)
            while len(by_ip) > 4096:
                by_ip.popitem(last=False)
        logger.warning('Peer %s misbehavior (%s, score %d/%d)',
                       channel.peer.ip, reason, channel.misbehavior_score,
                       config.user.peer_misbehavior_limit)
        if channel.misbehavior_score >= config.user.peer_misbehavior_limit:
            if peer_ip:
                by_ip.pop(peer_ip, None)
            self.ban_channel(channel)

    def add_channel_to_ignore_incoming_tx(self, channel: P2PProtocol):
        self._ignore_tx_from_ips[channel.peer.ip] = ntp.getTime() + config.user.ignore_tx_duration_seconds
        if len(self._ignore_tx_from_ips) > config.user.max_ignore_tx_ip_limit:
            self._ignore_tx_from_ips.popitem(last=False)
        logger.warning('Ignoring tx from %s till timestamp %d', channel.peer.ip, self._ignore_tx_from_ips[channel.peer.ip])

    def is_channel_in_ignore_incoming_tx(self, channel: P2PProtocol) -> bool:
        if channel.peer.ip in self._ignore_tx_from_ips:
            if ntp.getTime() < self._ignore_tx_from_ips[channel.peer.ip]:
                return True
            else:
                del self._ignore_tx_from_ips[channel.peer.ip]
        return False

    def get_peers_stat(self) -> list:
        peers_stat = []
        # Copying the list of keys, to avoid any change by other thread
        for source in list(self.peer_node_status.keys()):
            try:
                peer_stat = qsc_pb2.PeerStat(peer_ip=source.peer.ip.encode(),
                                             port=source.peer.port,
                                             node_chain_state=self.peer_node_status[source])
                peers_stat.append(peer_stat)
            except KeyError:
                # Ignore in case the key is deleted by other thread causing KeyError
                continue
        return peers_stat