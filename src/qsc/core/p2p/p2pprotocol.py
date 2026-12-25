# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import struct
from queue import PriorityQueue
from typing import Callable, Optional

from google.protobuf.json_format import MessageToJson
from qsc.crypto.qrllib_compat import bin2hstr
from twisted.internet import reactor
from twisted.internet.protocol import Protocol, connectionDone

from qsc.core import config
from qsc.core.OutgoingMessage import OutgoingMessage
from qsc.core.misc import logger, ntp
from qsc.core.p2p.IPMetadata import IPMetadata
from qsc.core.p2p.p2pObservable import P2PObservable
from qsc.core.p2p.pq_handshake import (PQChannel, PQHandshake, PQHandshakeError,
                                       PQHandshakeStaleError, identity_fingerprint,
                                       identity_fingerprint_legacy)
from qsc.generated import qsclegacy_pb2, qsc_pb2

OUT_FACTOR = 0.9
IN_FACTOR = 2.2


# Rename to p2p channel
class P2PProtocol(Protocol):
    def __init__(self):
        self._buffer = bytes()

        # Need to use composition instead of inheritance here
        self._observable = P2PObservable(self)

        self.last_rate_limit_update = 0
        self.rate_limit = config.user.peer_rate_limit
        self.in_counter = 0
        self.out_counter = 0

        self.bytes_sent = 0
        self.outgoing_queue = PriorityQueue(maxsize=config.user.p2p_q_size)

        self._connected_at = ntp.getTime()
        self._valid_message_count = 0

        self._public_port = 0

        self._peer_list_already_handled = False
        self.supports_compact_blocks = False
        self.misbehavior_score = 0
        self.last_misbehavior_time = 0

        self._pq_handshake = None
        self._pq_channel = None
        self._pq_pending = False
        self._pq_secure = False
        self._pq_deferred = []
        self._pq_deferred_bytes = 0
        self._pq_encrypted_buffer = b''
        self._pq_timer = None

    @property
    def peer(self):
        return IPMetadata(self.transport.getPeer().host, self.transport.getPeer().port)

    @property
    def host(self):
        return IPMetadata(self.transport.getHost().host, self.transport.getHost().port)

    @property
    def public_port(self):
        return self._public_port

    @property
    def ip_public_port(self):
        return "{}:{}".format(self.transport.getPeer().host, self._public_port)

    @property
    def connected_at(self):
        return self._connected_at

    @property
    def valid_message_count(self):
        return self._valid_message_count

    @property
    def connection_time(self):
        return ntp.getTime() - self._connected_at

    @property
    def peer_manager(self):
        # FIXME: this is breaking encapsulation
        return self.factory._qsc_node.peer_manager

    @property
    def p2pchain_manager(self):
        # FIXME: this is breaking encapsulation
        return self.factory._qsc_node.p2pchain_manager

    @property
    def tx_manager(self):
        # FIXME: this is breaking encapsulation
        return self.factory._qsc_node.tx_manager

    def set_public_port(self, public_port):
        self._public_port = public_port

    def register(self, message_type, func: Callable):
        self._observable.register(message_type, func)

    def connectionMade(self):
        if self.factory.add_connection(self):
            self.peer_manager.new_channel(self)
            self.p2pchain_manager.new_channel(self)
            self.tx_manager.new_channel(self)

            self._pq_start()
        else:
            self.loseConnection()

    def connectionLost(self, reason=connectionDone):
        if self._pq_timer is not None and self._pq_timer.active():
            self._pq_timer.cancel()
        logger.debug('%s disconnected. remainder connected: %d', self.peer, self.factory.num_connections)

        self.factory.remove_connection(self)
        if self.peer_manager:
            self.peer_manager.remove_channel(self)

    def dataReceived(self, data: bytes) -> None:
        if (len(self._buffer) + len(self._pq_encrypted_buffer) + len(data) >
                config.dev.max_bytes_out + config.dev.reserved_quota):
            logger.warning('Disconnecting peer %s', self.peer)
            logger.warning('Buffer Size %s', len(self._buffer) + len(self._pq_encrypted_buffer))
            logger.warning('Incoming Data Size %s', len(data))
            self._buffer = b''
            self._pq_encrypted_buffer = b''
            self.loseConnection()
            return

        if self._pq_secure and self._pq_channel is None:
            # A duplicate channel is refused registration before it has a
            # PQChannel and is closed by the factory, but frames already in
            # flight still arrive. Drop them: they are ciphertext, so parsing
            # them as plaintext would also be wrong. Same state send_next
            # expects, which drops the outgoing message instead of failing.
            self._pq_encrypted_buffer = b''
            return

        if self._pq_secure:
            try:
                frames, self._pq_encrypted_buffer = self._pq_channel.decrypt_frames(
                    self._pq_encrypted_buffer + data)
            except PQHandshakeError as exc:
                logger.warning('P2P encrypted frame rejected from %s: %s', self.peer, exc)
                self.peer_manager.ban_channel(self)
                return
            for frame in frames:
                self._buffer += frame
        else:
            self._buffer += data

        read_bytes = [0]

        msg = None
        for msg in self._parse_buffer(read_bytes):
            self.update_counters()
            self.in_counter += 1
            if self.in_counter > self.rate_limit * IN_FACTOR:
                logger.warning("Rate Limit hit by %s %s", self.peer.ip, self.peer.port)
                self.peer_manager.ban_channel(self)
                return

            if self._valid_message_count < config.dev.trust_min_msgcount * 2:
                # Avoid overflows
                self._valid_message_count += 1

            if msg.func_name in (qsclegacy_pb2.LegacyMessage.PQH,
                                 qsclegacy_pb2.LegacyMessage.PQHA):
                self._handle_pq_message(msg)
                if self._pq_secure:
                    if self._buffer:
                        self._pq_encrypted_buffer = self._buffer + self._pq_encrypted_buffer
                        self._buffer = b''
                    break
                continue
            if self._pq_pending:
                # Bound the pre-authentication queue by both count and bytes:
                # an unauthenticated peer must not be able to grow memory.
                size = msg.ByteSize()
                self._pq_deferred_bytes += size
                max_count = max(32, int(getattr(config.dev, 'trust_min_msgcount', 10)) * 4)
                max_bytes = int(getattr(config.dev, 'max_bytes_out', 1024 * 1024))
                if (len(self._pq_deferred) >= max_count
                        or self._pq_deferred_bytes > max_bytes):
                    logger.warning('Deferred PQ message limit hit by %s', self.peer)
                    self.peer_manager.ban_channel(self)
                    return
                self._pq_deferred.append(msg)
                continue

            self._observable.notify(msg)

        if (msg is not None and read_bytes[0] and
                msg.func_name not in (qsclegacy_pb2.LegacyMessage.P2P_ACK,
                                      qsclegacy_pb2.LegacyMessage.PQH,
                                      qsclegacy_pb2.LegacyMessage.PQHA)):
            p2p_ack = qsc_pb2.P2PAcknowledgement(bytes_processed=read_bytes[0])
            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.P2P_ACK,
                                              p2pAckData=p2p_ack)
            self.send(msg)

        if self._pq_secure and len(self._pq_encrypted_buffer) >= 4:
            frame_length = struct.unpack('>L', self._pq_encrypted_buffer[:4])[0]
            if frame_length > 0 and len(self._pq_encrypted_buffer) >= 4 + frame_length:
                self.dataReceived(b'')

    def update_counters(self):
        time_diff = ntp.getTime() - self.last_rate_limit_update
        if time_diff > 60:
            self.out_counter = 0
            self.in_counter = 0
            self.last_rate_limit_update = ntp.getTime()
            return

    def _pq_start(self):
        try:
            identity = self.factory.get_pq_identity()
        except Exception as exc:
            logger.warning('Could not load PQ P2P identity for %s: %s', self.peer, exc)
            if getattr(config.user, 'p2p_pq_required', False):
                self.peer_manager.ban_channel(self)
            else:
                self._finish_pq(False)
            return
        if not isinstance(identity, dict) or not getattr(config.user, 'p2p_pq_enabled', False):
            if getattr(config.user, 'p2p_pq_required', False):
                logger.warning('PQ P2P is required but no identity is available')
                self.peer_manager.ban_channel(self)
            else:
                self._finish_pq(False)
            return
        try:
            pins = getattr(self.factory, 'pq_pins', {}) or {}
            pinned = pins.get(self.peer.ip, pins.get(self.peer.full_address))
            expected = bytes.fromhex(pinned) if pinned else None
            self._pq_handshake = PQHandshake(identity, expected)
            self._pq_pending = True
            self._send_pq_message(qsclegacy_pb2.LegacyMessage.PQH,
                                  self._pq_handshake.make_hello())
            timeout = float(getattr(config.user, 'p2p_pq_handshake_timeout', 2.0))
            self._pq_timer = reactor.callLater(timeout, self._pq_fallback)
        except Exception as exc:
            logger.warning('Could not start PQ P2P handshake with %s: %s', self.peer, exc)
            if getattr(config.user, 'p2p_pq_required', False):
                self.peer_manager.ban_channel(self)
            else:
                self._finish_pq(False)

    def _pq_fallback(self):
        if not self._pq_pending:
            return
        if getattr(config.user, 'p2p_pq_required', False):
            # A timeout is not evidence of misbehavior: the peer may simply
            # still be starting up, and its handshake can only complete once
            # its process is serving. Drop the connection and let it retry
            # instead of banning it for ban_minutes, which used to lock a
            # restarted peer out of the mesh long after it came back.
            logger.warning('Peer %s did not negotiate PQ P2P in time; disconnecting', self.peer)
            self.loseConnection()
            return
        logger.info('Peer %s does not support PQ P2P; using plaintext fallback', self.peer)
        self._finish_pq(False)

    def _finish_pq(self, secure: bool):
        if not self._pq_pending:
            if secure:
                return
            self.send_peer_list()
            self.send_version_request()
            self.send_next()
            return
        self._pq_pending = False
        if self._pq_timer is not None and self._pq_timer.active():
            self._pq_timer.cancel()
        self._pq_timer = None
        if secure:
            # The transcript is signed by the Falcon key it carries, which makes
            # the channel tamper-evident but, on its own, authenticates nothing:
            # an on-path attacker can terminate the handshake on both sides and
            # relay. The trust anchor is an explicit set of known peer
            # fingerprints; without one, say so instead of implying the channel
            # is authenticated.
            fingerprint = identity_fingerprint(
                bytes(self._pq_handshake._peer_hello.falcon_pk)).lower()
            trusted = getattr(self.factory, 'pq_trusted_identities', None)
            if not isinstance(trusted, (set, frozenset, list, tuple)):
                trusted = set()
            else:
                trusted = {str(entry).lower() for entry in trusted}
            legacy_fingerprint = identity_fingerprint_legacy(
                bytes(self._pq_handshake._peer_hello.falcon_pk)).lower()
            if trusted and fingerprint not in trusted and legacy_fingerprint not in trusted:
                require = getattr(self.factory, 'pq_require_trusted', False)
                # A cloud node registers the address it serves on, so a peer
                # that connects from a claimed address is a node the chain
                # already knows. Letting it in means a new validator needs no
                # edit on the peers that already run.
                claimed = bool(
                    require
                    and getattr(config.user, 'p2p_pq_trust_registry_claims', False)
                    and self.factory.pq_trusted_by_registry_claim(self.peer.ip))
                if require and not claimed:
                    logger.warning('Rejecting peer %s: PQ identity %s is not trusted',
                                   self.peer, fingerprint)
                    self.loseConnection()
                    return
                if claimed:
                    logger.info('Accepting peer %s: PQ identity %s is claimed on '
                                'chain by a registered node', self.peer, fingerprint)
                else:
                    logger.warning('Peer %s presented an untrusted PQ identity %s: '
                                   'encrypted, not authenticated', self.peer, fingerprint)
            elif not trusted:
                logger.warning('PQ identity of %s is unauthenticated: no trusted '
                               'identities are configured', self.peer)
        # Marked secure before registration on purpose: register_secure_connection
        # refuses the duplicate it is about to close, and the channel must not
        # fall back to parsing the remaining ciphertext as plaintext frames.
        self._pq_secure = bool(secure)
        if self._pq_secure:
            fingerprint = identity_fingerprint(
                bytes(self._pq_handshake._peer_hello.falcon_pk))
            if not self.factory.register_secure_connection(
                    self, fingerprint, self._pq_handshake.connection_key(),
                    preferred=self._preferred_duplicate(fingerprint)):
                return
            self._pq_channel = PQChannel(self._pq_handshake._send_key,
                                         self._pq_handshake._receive_key,
                                         self._pq_handshake.is_client)
            self._pq_deferred.clear()
            self._pq_deferred_bytes = 0
            logger.info('PQ P2P handshake complete with %s (Falcon-1024/ML-KEM-1024)', self.peer)
        else:
            deferred = self._pq_deferred
            self._pq_deferred = []
            self._pq_deferred_bytes = 0
            for message in deferred:
                self._observable.notify(message)
        self.send_peer_list()
        self.send_version_request()
        self.send_finality_vote()
        self.send_next()

    def send_finality_vote(self):
        """Give a fresh channel our finality vote for the current tip.

        Votes are gossiped when they are cast, so a peer that was banned or
        restarted at that moment never receives one, and a block can stay a
        vote short of quorum with the chain unable to propose its successor.
        Sending the stored message is safe: it is the vote already signed for
        that height and hash, and receivers dedupe on the signature.
        """
        node = getattr(self.factory, '_qsc_node', None)
        finality = getattr(node, 'finality_manager', None)
        if finality is None:
            return
        try:
            votes = finality.rebroadcastable_votes()
            if not votes:
                # Nothing signed yet (a node that has just started): vote for the
                # tip we hold. vote_tip is a no-op once this height is voted on.
                finality.vote_tip(self.factory.last_block)
                votes = finality.rebroadcastable_votes()
            votes = list(votes)
        except TypeError:
            return
        for vote in votes:
            self.send(qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.FV,
                                                  fvData=vote))

    def _preferred_duplicate(self, peer_fingerprint: str) -> bool:
        """Whether this channel is the duplicate both ends should keep.

        Both ends agree on which side holds the client role (the smaller
        handshake nonce), so they also agree that a channel where the identity
        with the smaller fingerprint is the client wins. Without a shared
        preference each end keeps its own duplicate and drops the other's,
        leaving the pair thrashing.
        """
        local = identity_fingerprint(bytes(self._pq_handshake._hello.falcon_pk))
        return (local < peer_fingerprint) == bool(self._pq_handshake.is_client)

    def _send_pq_message(self, func_name, payload):
        if func_name == qsclegacy_pb2.LegacyMessage.PQH:
            message = qsclegacy_pb2.LegacyMessage(func_name=func_name, pqHello=payload)
        else:
            message = qsclegacy_pb2.LegacyMessage(func_name=func_name, pqHelloAck=payload)
        data = self._wrap_message(message)
        if data:
            self.bytes_sent += len(data)
            self.transport.write(data)

    def _handle_pq_message(self, message):
        if not self._pq_pending or self._pq_secure:
            return
        try:
            if message.func_name == qsclegacy_pb2.LegacyMessage.PQH:
                ack = self._pq_handshake.process_hello(message.pqHello)
                if ack is not None:
                    self._send_pq_message(qsclegacy_pb2.LegacyMessage.PQHA, ack)
                if self._pq_handshake.complete:
                    self._finish_pq(True)
            else:
                self._pq_handshake.process_ack(message.pqHelloAck)
                self._finish_pq(True)
        except PQHandshakeStaleError as exc:
            logger.warning('Stale PQ P2P handshake from %s: %s', self.peer, exc)
            self._pq_pending = False
            if self._pq_timer is not None and self._pq_timer.active():
                self._pq_timer.cancel()
            self._pq_timer = None
            self.loseConnection()
        except PQHandshakeError as exc:
            logger.warning('PQ P2P handshake rejected from %s: %s', self.peer, exc)
            self.peer_manager.ban_channel(self)

    def send_next(self):
        self.update_counters()
        if self._pq_pending:
            return
        if self.out_counter >= self.rate_limit * OUT_FACTOR:
            return

        if self.bytes_sent < config.dev.max_bytes_out:
            outgoing_bytes = self.get_bytes_from_q()

            if outgoing_bytes:
                self.bytes_sent += len(outgoing_bytes)
                if self._pq_secure:
                    if self._pq_channel is None:
                        logger.debug('Dropping outgoing message on a closed secure connection: %s', self.peer)
                        return
                    outgoing_bytes = self._pq_channel.encrypt(outgoing_bytes)
                self.transport.write(outgoing_bytes)

    def get_bytes_from_q(self):
        outgoing_bytes = b''
        while not self.outgoing_queue.empty():
            outgoing_msg = self.outgoing_queue.get()[2]
            if not outgoing_msg.is_expired():
                wrapped_message = self._wrap_message(outgoing_msg.message)
                if wrapped_message is not None:
                    if len(wrapped_message) + len(outgoing_bytes) > config.dev.max_bytes_out:
                        self.outgoing_queue.put((outgoing_msg.priority, outgoing_msg.timestamp, outgoing_msg))
                        break
                    outgoing_bytes += wrapped_message

                    self.out_counter += 1
                    if self.out_counter >= self.rate_limit * OUT_FACTOR:
                        break

        return outgoing_bytes

    def send(self, message: qsclegacy_pb2.LegacyMessage):
        priority = self.factory.p2p_msg_priority[message.func_name]
        outgoing_msg = OutgoingMessage(priority, message)
        if self.outgoing_queue.full():
            logger.info("Outgoing Queue Full: Skipping Message Type %s", message.WhichOneof('data'))
            return
        self.outgoing_queue.put((outgoing_msg.priority, outgoing_msg.timestamp, outgoing_msg))
        self.send_next()

    def loseConnection(self):
        self.transport.loseConnection()

    ###################################################
    ###################################################
    ###################################################
    ###################################################
    # Low-level serialization/connections/etc
    # FIXME: This is a temporary refactoring, it will be completely replaced before release

    @staticmethod
    def _wrap_message(protobuf_obj) -> Optional[bytes]:
        """
        Receives a protobuf object and encodes it as (length)(data)
        :return: the encoded message
        :rtype: bytes
        >>> veData = qsclegacy_pb2.VEData(version="version", genesis_prev_hash=b'genesis_hash')
        >>> msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.VE, veData=veData)
        >>> bin2hstr(P2PProtocol._wrap_message(msg))
        '000000191a170a0776657273696f6e120c67656e657369735f68617368'

                msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.PL,
                                          plData=qsclegacy_pb2.PLData(peer_ips=trusted_peers,
                                                                      public_port=config.user.p2p_public_port))

        >>> plData = qsclegacy_pb2.PLData(peer_ips=[])
        >>> msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.PL, plData=plData)
        >>> bin2hstr(P2PProtocol._wrap_message(msg))
        '0000000408012200'
        """
        data = protobuf_obj.SerializeToString()
        if len(data) == 0:
            logger.debug("Skipping message. Zero bytes. %s", MessageToJson(protobuf_obj, sort_keys=True))
            return None

        str_data_len = struct.pack('>L', len(data))
        return str_data_len + data

    def _parse_buffer(self, total_read):
        # FIXME: This parsing/wire protocol needs to be replaced
        """
        >>> from qsc.crypto.qrllib_compat import hstr2bin
        >>> p=P2PProtocol()
        >>> p._buffer = bytes(hstr2bin('000000191a170a0776657273696f6e120c67656e657369735f68617368'+ \
                                       '000000191a170a0776657273696f6e120c67656e657369735f68617368'))
        >>> messages = p._parse_buffer([0])
        >>> len(list(messages))
        2
        """

        chunk_size = 0

        while self._buffer:
            if len(self._buffer) < 5:
                # Buffer is still incomplete as it doesn't have message size
                return

            try:
                chunk_size_raw = self._buffer[:4]
                chunk_size = struct.unpack('>L', chunk_size_raw)[0]  # is m length encoded correctly?

                if chunk_size <= 0:
                    logger.debug("<X< %s", bin2hstr(self._buffer))
                    raise Exception("Invalid chunk size <= 0")

                if chunk_size > config.dev.message_buffer_size:
                    raise Exception("Invalid chunk size > message_buffer_size")

                if len(self._buffer) - 4 < chunk_size:  # 4 bytes includes chunk_size_raw
                    return

                message_raw = self._buffer[4:4 + chunk_size]
                message = qsclegacy_pb2.LegacyMessage()
                message.ParseFromString(message_raw)
                skip = 4 + chunk_size
                self._buffer = self._buffer[skip:]
                total_read[0] += skip
                yield message

            except Exception as e:  # no qa
                logger.warning("Problem parsing message. Banning+Dropping connection")
                logger.exception(e)
                self.peer_manager.ban_channel(self)
                return

    ###################################################
    ###################################################
    ###################################################
    ###################################################

    def send_version_request(self):
        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.VE,
                                          veData=qsclegacy_pb2.VEData())
        self.send(msg)

    def send_peer_list(self):
        """
        Get Peers
        Sends the peers list.
        :return:
        """
        trusted_peers = self.peer_manager.trusted_addresses
        logger.debug('<<< Sending connected peers to %s [%s]', self.peer, trusted_peers)

        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.PL,
                                          plData=qsclegacy_pb2.PLData(peer_ips=trusted_peers,
                                                                      public_port=config.user.p2p_public_port))

        self.send(msg)

    def send_sync(self, synced=False):
        state_str = ''
        if synced:
            state_str = 'Synced'

        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.SYNC,
                                          syncData=qsclegacy_pb2.SYNCData(state=state_str))
        self.send(msg)

    def send_fetch_block(self, block_idx):
        """
        Fetch Block n
        Sends request for the block number n.
        :return:
        """
        logger.info('<<<Fetching block: %s from %s', block_idx, self.peer)
        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.FB,
                                          fbData=qsclegacy_pb2.FBData(index=block_idx))
        self.send(msg)

    def send_get_headerhash_list(self, current_block_height):
        start_blocknumber = max(0, current_block_height - config.dev.reorg_limit)
        node_header_hash = qsc_pb2.NodeHeaderHash(block_number=start_blocknumber,
                                                  headerhashes=[])
        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.HEADERHASHES,
                                          nodeHeaderHash=node_header_hash)
        self.send(msg)