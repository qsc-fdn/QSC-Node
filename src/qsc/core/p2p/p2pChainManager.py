from qsc.crypto.qrllib_compat import bin2hstr
from qsc.core.uint256 import uint256_to_string

from qsc.core import config, pos
from qsc.core.misc import logger
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.core.p2p.compact_block import CompactBlockIncomplete, reconstruct_compact
from qsc.core.p2p.p2pObserver import P2PBaseObserver
from qsc.core.txs.CoinBase import CoinBase
from qsc.generated import qsclegacy_pb2, qsc_pb2


class P2PChainManager(P2PBaseObserver):
    def __init__(self):
        super().__init__()

    def _penalise_rejected_block(self, source, block, reason):
        """Score a peer only for a block that is genuinely bad.

        pre_block_logic also refuses blocks we already have and blocks below the
        re-org limit, which peers re-announce constantly while flooding or
        syncing. Scoring those banned our own validators after two duplicates of
        a block that was perfectly valid.
        """
        chain_manager = getattr(source.factory, '_chain_manager', None)
        if chain_manager is not None:
            if chain_manager.get_block_is_duplicate(block):
                logger.debug('Duplicate block from %s is not misbehaviour', source.peer)
                return
            if block.block_number <= chain_manager.re_org_limit:
                logger.debug('Stale block from %s is not misbehaviour', source.peer)
                return
            try:
                finalized = int(chain_manager.finalized_height())
            except Exception:
                finalized = None
            if finalized is not None and int(block.block_number) <= finalized:
                logger.debug('Block at or below finalized height from %s is stale',
                             source.peer)
                return
            stale_proposal = getattr(chain_manager,
                                     'is_stale_proposal_block', None)
            if callable(stale_proposal) and stale_proposal(block) is True:
                logger.debug('Stale proposal from %s is not misbehaviour',
                             source.peer)
                return
        source.peer_manager.record_misbehavior(source, 50, reason)

    def new_channel(self, channel):
        channel.register(qsclegacy_pb2.LegacyMessage.BK, self.handle_block)
        channel.register(qsclegacy_pb2.LegacyMessage.CB, self.handle_compact_block)
        channel.register(qsclegacy_pb2.LegacyMessage.FB, self.handle_fetch_block)
        channel.register(qsclegacy_pb2.LegacyMessage.PB, self.handle_push_block)
        channel.register(qsclegacy_pb2.LegacyMessage.BH, self.handle_block_height)
        channel.register(qsclegacy_pb2.LegacyMessage.HEADERHASHES, self.handle_node_headerhash)
        channel.register(qsclegacy_pb2.LegacyMessage.FV, self.handle_finality_vote)

    def handle_fetch_block(self, source, message: qsclegacy_pb2.LegacyMessage):  # Fetch Request for block
        """
        Fetch Block
        Sends the request for the block.
        :return:
        """
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.FB)

        block_number = message.fbData.index

        logger.info(' Request for %s by %s', block_number, source.peer)
        # Block 0 is served too: a fresh node bootstraps its genesis from a peer
        # and authenticates it against the pinned header hash.
        if 0 <= block_number <= source.factory.chain_height:
            block = source.factory.get_block_by_number(block_number)
            if block is None:
                return
            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.PB,
                                              pbData=qsclegacy_pb2.PBData(block=block.pbdata))
            source.send(msg)

    def handle_push_block(self, source, message: qsclegacy_pb2.LegacyMessage):
        """
        Push Block
        This function processes requested blocks received while syncing.
        Block received under this function are directly added to the main
        chain i.e. chain.blockchain
        It is expected to receive only one block for a given blocknumber.
        :return:
        """
        # FIXME: Later rename
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.PB)
        if message.pbData is None:
            return

        try:
            block = Block(message.pbData.block)
            source.factory.block_received(source, block)

        except Exception as e:
            logger.error('block rejected - unable to decode serialised data %s', source.peer)
            logger.exception(e)
            source.peer_manager.record_misbehavior(source, 50, 'invalid pushed block')

    def handle_block(self, source, message: qsclegacy_pb2.LegacyMessage):  # block received
        """
        Block
        This function processes any new block received.
        :return:
        """
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.BK)
        try:
            block = Block(message.block)
        except Exception as e:
            logger.error('block rejected - unable to decode serialised data %s', source.peer)
            logger.exception(e)
            source.peer_manager.record_misbehavior(source, 50, 'invalid block')
            return

        logger.info('>>>Received block from %s %s %s',
                    source.peer.full_address,
                    block.block_number,
                    bin2hstr(block.headerhash))

        if not source.factory.master_mr.isRequested(block.headerhash, source, block):
            return

        if not source.factory.block_processor.pre_block_logic(block):
            self._penalise_rejected_block(source, block, 'invalid block')
            return
        source.factory.master_mr.register(qsclegacy_pb2.LegacyMessage.BK, block.headerhash, message.block)


    def handle_compact_block(self, source, message: qsclegacy_pb2.LegacyMessage):
        """Rebuild a compact block from the mempool, falling back to a full request."""
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.CB)
        compact = message.cbData
        if not source.factory.master_mr.isRequested(compact.hash, source):
            return

        try:
            block = reconstruct_compact(compact, source.factory._chain_manager.tx_pool)
        except CompactBlockIncomplete as exc:
            logger.debug('Compact block incomplete from %s: %s', source.peer, exc)
            self._request_full_block(source, compact)
            return
        except Exception as exc:
            logger.warning('Invalid compact block from %s: %s', source.peer, exc)
            source.peer_manager.record_misbehavior(source, 50, 'invalid compact block')
            return

        logger.info('>>>Rebuilt compact block from %s %s %s',
                    source.peer.full_address, block.block_number, bin2hstr(block.headerhash))

        if block.block_number >= pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT:
            # From the certificate activation the parent's finality certificate
            # rides in the block body, and a compact block has no field for it:
            # the rebuilt block could only fail validation, and scoring the peer
            # for that banned our own validators. Ask for the full block.
            self._request_full_block(source, compact)
            return

        try:
            coinbase = CoinBase.from_pbdata(compact.coinbase)
            mr_data = qsclegacy_pb2.MRData(hash=block.headerhash,
                                           type=qsclegacy_pb2.LegacyMessage.BK,
                                           stake_selector=coinbase.addr_from,
                                           block_number=block.block_number,
                                           prev_headerhash=block.prev_headerhash,
                                           reveal_hash=getattr(block, 'reveal_hash', b''))
            source.factory.master_mr.add_peer(block.headerhash, qsclegacy_pb2.LegacyMessage.BK, source, mr_data)
            if not source.factory.master_mr.isRequested(block.headerhash, source, block):
                self._request_full_block(source, compact)
                return
            if not source.factory.block_processor.pre_block_logic(block):
                self._penalise_rejected_block(source, block, 'invalid compact block')
                return
            source.factory.master_mr.register(qsclegacy_pb2.LegacyMessage.BK, block.headerhash, block.pbdata)
        except Exception as exc:
            logger.warning('Could not apply compact block from %s: %s', source.peer, exc)
            source.peer_manager.record_misbehavior(source, 50, 'compact block apply failed')

    def _request_full_block(self, source, compact: qsclegacy_pb2.CBData):
        """Request the full block after a compact reconstruction miss."""
        try:
            header = BlockHeader(compact.header)
            if header.block_number > source.factory.chain_height + config.dev.max_margin_block_number:
                return
            if header.block_number < source.factory.chain_height - config.dev.min_margin_block_number:
                return
            if not source.factory.is_block_present(header.prev_headerhash):
                return
            coinbase = CoinBase.from_pbdata(compact.coinbase)
            mr_data = qsclegacy_pb2.MRData(hash=header.headerhash,
                                           type=qsclegacy_pb2.LegacyMessage.BK,
                                           stake_selector=coinbase.addr_from,
                                           block_number=header.block_number,
                                           prev_headerhash=header.prev_headerhash,
                                           reveal_hash=b'')
            source.factory.master_mr.add_peer(header.headerhash, qsclegacy_pb2.LegacyMessage.BK,
                                              source, mr_data)
            source.factory.request_full_message(mr_data)
        except Exception as exc:
            logger.warning('Could not request full block from %s: %s', source.peer, exc)
            source.peer_manager.record_misbehavior(source, 50, 'compact fallback failed')


    def handle_finality_vote(self, source, message: qsclegacy_pb2.LegacyMessage):
        P2PBaseObserver._validate_message(message, qsclegacy_pb2.LegacyMessage.FV)
        vote = message.fvData
        from qsc.core import pos
        expected_len = 64 if int(vote.height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
        if len(bytes(vote.headerhash)) != expected_len or not vote.signature:
            source.peer_manager.record_misbehavior(source, 10, 'malformed finality vote')
            return
        manager = getattr(source.factory._qsc_node, 'finality_manager', None)
        if manager is None:
            return
        if manager.on_vote(vote):
            source.factory.broadcast_finality_vote(vote, ignore_peer=source)
        else:
            logger.debug('Ignored finality vote from %s', source.peer.full_address)

    def handle_block_height(self, source, message: qsclegacy_pb2.LegacyMessage):
        """
        Sends / Receives Blockheight
        :param source:
        :param message:
        :return:
        """
        if message.bhData.block_number == 0:
            block = source.factory.last_block
            cumulative_difficulty = source.factory.get_cumulative_difficulty()
            if block.block_number == 0:
                return
            bhdata = qsc_pb2.BlockHeightData(block_number=block.block_number,
                                             block_headerhash=block.headerhash,
                                             cumulative_difficulty=bytes(cumulative_difficulty))
            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.BH,
                                              bhData=bhdata)
            source.send(msg)
            return

        try:
            uint256_to_string(message.bhData.cumulative_difficulty)
        except ValueError:
            logger.warning('Invalid Block Height Data')
            source.loseConnection()
            return

        source.factory.update_peer_blockheight(source.peer.full_address,
                                               message.bhData.block_number,
                                               message.bhData.block_headerhash,
                                               message.bhData.cumulative_difficulty)

    def handle_node_headerhash(self, source, message: qsclegacy_pb2.LegacyMessage):
        """
        Sends/Receives NodeHeaderHashes
        :param source:
        :param message:
        :return:
        """

        if len(message.nodeHeaderHash.headerhashes) == 0:
            node_headerhash = source.factory.get_headerhashes(message.nodeHeaderHash.block_number)
            msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.HEADERHASHES,
                                              nodeHeaderHash=node_headerhash)
            source.send(msg)
        else:
            if len(message.nodeHeaderHash.headerhashes) > 2 * (config.dev.reorg_limit + config.dev.N_measurement):
                logger.warning('Header hashes size beyond limit %s %s',
                               source.peer.full_address,
                               len(message.nodeHeaderHash.headerhashes))
                source.loseConnection()
                return

            source.factory.compare_and_sync(source, message.nodeHeaderHash)