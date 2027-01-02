# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
import argparse
import faulthandler
import json
import os
import shutil
import sys

import yaml

import time
from unittest.mock import MagicMock
from twisted.internet import reactor, threads

# The Twisted reactor schedules delayed calls against the wall clock
# (twisted.python.runtime.seconds -> time.time), so an NTP/system-clock step
# stalls every delayed call (block production included) by the step size. Use a
# monotonic clock for reactor time so block intervals are immune to clock jumps.
reactor.seconds = staticmethod(time.monotonic)
from qsc.crypto.qrllib_compat import hstr2bin, bin2hstr

from qsc.core.AddressState import AddressState
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.finality import FinalityError, load_finality_key
from qsc.core.manifest_manager import ManifestManager, format_report, log_report
from qsc.crypto.slhdsa import SCHEMES as PQ_SIGNATURE_SCHEMES
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.misc import ntp, logger, set_logger
from qsc.core.qrlnode import QRLNode
from qsc.services.services import start_services
from qsc.core import chainid, config
from qsc.core.config import ConfigError
from qsc.core.State import State
from qsc.core.security import validate_api_security, warn_if_mixed_p2p


WATCHDOG_STALL_SECONDS = 120
WATCHDOG_HEARTBEAT_SECONDS = 30


def arm_reactor_watchdog(reactor_obj, stall_seconds=WATCHDOG_STALL_SECONDS,
                         heartbeat_seconds=WATCHDOG_HEARTBEAT_SECONDS):
    """Dump thread tracebacks only when the reactor stops turning.

    ``faulthandler.dump_traceback_later`` fires on a timer thread whether or
    not the reactor is alive, so it must be re-armed from a reactor heartbeat:
    while the reactor runs, the heartbeat keeps cancelling and re-arming the
    timer and nothing is dumped. If the reactor stalls (a blocking call on the
    reactor thread, a deadlock), the heartbeat stops, the timer expires, and
    the dump shows where every thread is stuck. Repeat stays on so a long
    stall keeps reporting.
    """
    def _heartbeat():
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(stall_seconds, repeat=True)
        reactor_obj.callLater(heartbeat_seconds, _heartbeat)

    faulthandler.dump_traceback_later(stall_seconds, repeat=True)
    reactor_obj.callLater(heartbeat_seconds, _heartbeat)



def parse_arguments():
    parser = argparse.ArgumentParser(description='QSC node')
    parser.add_argument('--quiet', '-q', dest='quiet', action='store_true', required=False, default=False,
                        help="Avoid writing data to the console")
    parser.add_argument('--qscdir', '-d', dest='qsc_dir', default=None,
                        help="Use a different directory for node data/configuration (disables the testnet suffix)")
    parser.add_argument('--no-colors', dest='no_colors', action='store_true', default=False,
                        help="Disables color output")
    parser.add_argument("-l", "--loglevel", dest="logLevel", choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        help="Set the logging level")
    parser.add_argument('--network-type', dest='network_type', choices=['mainnet', 'testnet'],
                        default='mainnet', required=False, help="Runs QSC Testnet Node")
    parser.add_argument('--mining', dest='mining', action='store_true', default=False,
                        help="Produce blocks (requires pos_enabled and a staked proposer key).")
    parser.add_argument('--miningAddress', dest='mining_address', required=False, default=None,
                        help="QSC Wallet address on which mining reward has to be credited.")
    parser.add_argument('--mining_pause', dest='mining_pause', type=int, default=None,
                        help="Minimum milliseconds to sleep between mining hashes (testnet throttle)")
    parser.add_argument('--mockGetMeasurement', dest='measurement', required=False, type=int, default=-1,
                        help="Warning: Only for integration test, to mock get_measurement")
    parser.add_argument('--debug', dest='debug', action='store_true', default=False,
                        help="Enables fault handler")
    parser.add_argument('--mocknet', dest='mocknet', action='store_true', default=False,
                        help="Enables default mocknet settings")
    parser.add_argument('--manifest', dest='manifest', default=None,
                        help="Signed network manifest (file path or https URL)")
    parser.add_argument('--manifest-keyring', dest='manifest_keyring', default=None,
                        help="JSON keyring of trusted manifest signing keys")
    parser.add_argument('--manifest-threshold', dest='manifest_threshold', type=int, default=2,
                        help="Number of valid manifest signatures required (>= 2)")
    parser.add_argument('--allow-single-signer', dest='allow_single_signer', action='store_true',
                        default=False, help="Development only: allow a single manifest signer")
    parser.add_argument('--metrics-port', dest='metrics_port', type=int, default=0,
                        help="Prometheus metrics HTTP port (0 disables)")
    parser.add_argument('--metrics-bind', dest='metrics_bind', default='127.0.0.1',
                        help="Metrics bind address (default 127.0.0.1)")
    parser.add_argument('--finality-key', dest='finality_key', default=None,
                        help="JSON finality signing key (key_id, algorithm, secret_key)")
    parser.add_argument('--manifest-refresh', dest='manifest_refresh', type=int, default=0,
                        help="Manifest refresh interval in seconds (0 disables)")
    parser.add_argument('--check-config', dest='check_config', action='store_true', default=False,
                        help="Verify the network manifest, print the report and exit")
    return parser.parse_args()


def get_mining_address(mining_address: str):
    try:
        if not mining_address:
            mining_address = bytes(hstr2bin(config.user.mining_address[1:]))
        else:
            mining_address = bytes(hstr2bin(mining_address[1:]))

        if not AddressState.address_is_valid(mining_address):
            raise ValueError('Mining Address Validation Failed')

        return mining_address
    except Exception as e:
        logger.info('Failed Parsing Mining Address %s', e)

    return None


def main():
    logger.info('-> 0) ==============================================================')
    args = parse_arguments()

    qsc_dir_post_fix = ''
    copy_files = []
    testnet_config_path = None
    testnet_genesis_path = None
    if args.qsc_dir is None:
        args.qsc_dir = config.user.qsc_dir
        if args.network_type == 'testnet':
            qsc_dir_post_fix = '-testnet'
    if args.network_type == 'testnet':
        # Hard Fork Block Height For Testnet
        config.dev.hard_fork_heights = list(config.dev.testnet_hard_fork_heights)
        # Hard Fork Block Height Disconnect Delay For Testnet
        config.dev.hard_fork_node_disconnect_delay = list(config.dev.testnet_hard_fork_node_disconnect_delay)
        package_directory = os.path.dirname(os.path.abspath(__file__))
        testnet_genesis_path = os.path.join(package_directory, 'network/testnet/genesis.yml')
        testnet_config_path = os.path.join(package_directory, 'network/testnet/config.yml')
        copy_files.append(testnet_genesis_path)
        copy_files.append(testnet_config_path)

    logger.debug("=====================================================================================")
    logger.info("QSC Path: %s", args.qsc_dir)
    config.user.qsc_dir = os.path.expanduser(os.path.normpath(args.qsc_dir) + qsc_dir_post_fix)
    config.create_path(config.user.qsc_dir, copy_files)
    # create_path only copies into a fresh directory; make sure an existing
    # testnet directory still gets the (network-specific) genesis/config.
    for src in copy_files:
        dst = os.path.join(config.user.qsc_dir, os.path.basename(src))
        if not os.path.exists(dst):
            shutil.copy(src, dst)
    if testnet_genesis_path is not None:
        shutil.copy(testnet_genesis_path, os.path.join(config.user.qsc_dir, 'genesis.yml'))
        config.user.load_yaml(testnet_config_path)
    try:
        config.user.load_yaml(config.user.config_path)
    except ConfigError as exc:
        logger.error('Invalid configuration: %s', exc)
        return False

    # The CLI, not config.yml, decides which packaged genesis is authoritative.
    config.user.network_type = args.network_type

    if args.network_type == 'mainnet' and not config.user.pos_validators:
        # The packaged genesis commits the bootstrap validator registry in its
        # state root, so a node without that registry computes a different root
        # and refuses the chain. The registry is public chain data, so ship it
        # with the node instead of requiring every operator to copy it.
        packaged_validators = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                           'network', 'mainnet', 'validators.yml')
        if os.path.isfile(packaged_validators):
            with open(packaged_validators) as handle:
                data = yaml.safe_load(handle) or {}
            config.user.pos_validators = data.get('pos_validators') or []
            logger.info('Loaded %d bootstrap validator(s) from %s',
                        len(config.user.pos_validators), packaged_validators)

    violations = validate_api_security(config.user)
    if violations:
        for violation in violations:
            logger.error('Unsafe API configuration: %s', violation)
        logger.error('Refusing to start; set QSC_ALLOW_INSECURE_API=1 only for local development')
        return False
    for warning in warn_if_mixed_p2p(config.user):
        logger.warning(warning)

    GenesisBlock.reset()

    # Chain identity for every signed domain (proposer, attestation, transaction).
    derived_chain_id = chainid.derived_chain_id()
    legacy_chain_id = chainid.legacy_chain_id()
    logger.info('Chain ID (derived from genesis %s): %s',
                chainid.genesis_header_hash().hex(), derived_chain_id.hex())
    logger.info('Chain ID activation height: %d', chainid.activation_height())
    if chainid.activation_height() == 0:
        logger.info('Chain ID fork active from genesis: legacy chain IDs are not accepted')
    if derived_chain_id != legacy_chain_id:
        logger.warning('Configured genesis_header_hash constant is stale (%s != derived %s); '
                       'it is only used for signatures below chain_id_activation_height '
                       '(see docs/chain-id.rst)', legacy_chain_id.hex(), derived_chain_id.hex())

    valid_schemes = set(PQ_SIGNATURE_SCHEMES)
    for setting in ('daily_signature_scheme', 'critical_signature_scheme'):
        value = getattr(config.user, setting)
        if value not in valid_schemes:
            logger.error('Unsupported %s: %r', setting, value)
            return False

    manifest_manager = None
    if args.check_config and not args.manifest:
        logger.error('--check-config requires --manifest')
        return False
    if args.manifest:
        if not args.manifest_keyring:
            logger.error('--manifest requires --manifest-keyring')
            return False
        if args.manifest_threshold < 2 and not args.allow_single_signer:
            logger.error('--manifest-threshold must be >= 2 '
                         '(use --allow-single-signer for development)')
            return False
        if args.allow_single_signer:
            args.manifest_threshold = 1
        network_id = 'qsc-testnet' if args.network_type == 'testnet' else 'qsc-mainnet'
        expected_immutable = {
            'genesis_header_hash': GenesisBlock().headerhash.hex(),
            'address_format': 'qrl2-64',
        }
        try:
            manifest_manager = ManifestManager.from_keyring_file(
                args.manifest, args.manifest_keyring, args.manifest_threshold,
                network_id, expected_immutable, config.user.qsc_dir)
        except (OSError, ValueError) as exc:
            logger.error('Failed to load the manifest keyring: %s', exc)
            return False

        if args.check_config:
            report = manifest_manager.check()
            print(format_report(report))
            ok = report['status'] in ('verified', 'applied', 'cached') and not report['fatal']
            sys.exit(0 if ok else 1)

    if manifest_manager is None and args.network_type == 'mainnet':
        # Without a signed manifest the node has no checkpoint anchor: its only
        # reorg floor is whatever finality it happens to observe locally. That
        # is a legitimate mode for development, not for a mainnet validator, so
        # say so at error level rather than silently running unanchored.
        logger.error('No signed network manifest configured (--manifest/--manifest-keyring): '
                     'this node has no checkpoint anchor and will trust only the finality '
                     'it observes itself')

    logger.debug("=====================================================================================")

    config.create_path(config.user.wallet_dir)
    mining_address = None
    ntp.setDrift()

    logger.info('Initializing chain..')
    persistent_state = State()

    if args.mocknet:
        args.debug = True
        config.user.mining_enabled = True
        config.user.mining_pause = 500
        config.dev.pbdata.block.block_timing_in_seconds = 1
        config.user.genesis_difficulty = 2

        # Mocknet mining address
        # Q01050058bb3f8cb66fd90d0347478e5bdf3a475e82cfc5fe5dc276500ca21531e6edaf3d2d0f7e
        # Mocknet mining hexseed
        # 010500dd70f898c2cb4c11ce7fd85aa04554e41dcc46569871d189a3f48d84e2fbedbe176695e291e9b81e619b3625c624cde6
        args.mining_address = 'Q01050058bb3f8cb66fd90d0347478e5bdf3a475e82cfc5fe5dc276500ca21531e6edaf3d2d0f7e'

    if args.mining_pause is not None:
        config.user.mining_pause = max(0, int(args.mining_pause))

    # Always on, not just --debug: a native crash (LevelDB/crypto) otherwise
    # exits silently with no traceback anywhere, which made a devnet node
    # death undiagnosable. The cost is nil until a fatal signal arrives.
    faulthandler.enable()
    if args.debug:
        logger.warning("FAULT HANDLER ENABLED")

    if args.mining or args.mining_address is not None:
        config.user.mining_enabled = True

    if config.user.mining_enabled:
        mining_address = get_mining_address(args.mining_address)

        if not mining_address:
            logger.warning('Invalid Mining Credit Wallet Address')
            logger.warning('%s', args.mining_address)
            return False

    logger.info('-> 1) ==============================================================')
    chain_manager = ChainManager(state=persistent_state)
    if args.measurement > -1:
        chain_manager.get_measurement = MagicMock(return_value=args.measurement)

    if not chain_manager.load(Block.deserialize(GenesisBlock().serialize())):
        logger.error('Failed to load the chain state (genesis invariant failed)')
        return False

    qrlnode = QRLNode(mining_address=mining_address)
    qrlnode.set_chain_manager(chain_manager)
    keyring = manifest_manager.keyring if manifest_manager is not None else None
    if keyring is None and config.user.finality_keyring_file:
        try:
            with open(config.user.finality_keyring_file) as keyring_file:
                keyring = json.load(keyring_file)
        except (OSError, ValueError) as exc:
            logger.error('Failed to load finality keyring: %s', exc)
            return False
    if keyring is not None:
        qrlnode.set_finality_keyring(keyring)
    finality_key_path = args.finality_key or config.user.finality_key_file
    if finality_key_path:
        try:
            # An attester key is registered on chain, not in the manifest, so the
            # manifest is not required to list it. Whether its votes count is
            # decided by the on-chain registry when they are verified, and a node
            # with no keyring at all can still run an attester.
            finality_key = load_finality_key(finality_key_path, keyring,
                                             require_member=False)
        except (OSError, ValueError, FinalityError) as exc:
            logger.error('Failed to load the finality key: %s', exc)
            return False
        if keyring is None:
            logger.info('No manifest keyring: the on-chain registry decides '
                        'whether key %s takes part in finality',
                        finality_key.get('key_id'))
        elif str(finality_key.get('key_id')) not in keyring:
            logger.warning('Finality key %s is not in the manifest keyring; it '
                           'votes only if it is registered on chain',
                           finality_key.get('key_id'))
        qrlnode.set_finality_key(finality_key)

    logger.info('-> Node info: %s', qrlnode.get_node_info())

    set_logger.set_logger(args, qrlnode.sync_state)

    if manifest_manager is not None:
        report = manifest_manager.refresh()
        log_report(report)
        if report['status'] == 'error' and report['fatal']:
            logger.error('Refusing to start: network manifest verification failed')
            return False
        if not chain_manager.verify_checkpoints():
            logger.error('Refusing to start: mainchain conflicts with a signed checkpoint')
            return False

    #######
    # NOTE: Keep assigned to a variable or might get collected
    admin_service, grpc_service, debug_service = start_services(qrlnode)

    qrlnode.start_listening()

    if args.metrics_port:
        from twisted.web.server import Site
        from qsc.core.metrics import MetricsResource
        reactor.listenTCP(args.metrics_port, Site(MetricsResource(qrlnode)),
                          interface=args.metrics_bind)
        logger.info('Metrics endpoint on %s:%d', args.metrics_bind, args.metrics_port)

    qrlnode.start_block_processing()

    logger.info('QSC blockchain ledger %s', config.dev.version)
    if config.user.mining_enabled:
        logger.info('Block reward address %s (proposer key is the staked validator)',
                    'q' + bin2hstr(mining_address))
        if not config.user.pos_enabled:
            logger.warning('Mining is enabled but pos_enabled is false: this node will not produce blocks')

    elif args.mining_address:
        logger.warning('Mining is not enabled but you sent some "mining related" param via CLI')

    if manifest_manager is not None and args.manifest_refresh > 0:
        def _refresh_manifest():
            def _done(report):
                log_report(report)
                if not chain_manager.verify_checkpoints():
                    logger.error('Mainchain conflicts with a signed checkpoint; stopping')
                    reactor.stop()
                    return
                reactor.callLater(args.manifest_refresh, _refresh_manifest)

            def _failed(failure):
                logger.warning('Network manifest refresh failed: %s', failure.getErrorMessage())
                reactor.callLater(args.manifest_refresh, _refresh_manifest)

            deferred = threads.deferToThread(manifest_manager.refresh)
            deferred.addCallbacks(_done, _failed)

        reactor.callLater(args.manifest_refresh, _refresh_manifest)

    # Watchdog: dump every thread's traceback only if the reactor actually
    # stalls. A heartbeat on the reactor re-arms the faulthandler timer, so a
    # healthy node never dumps; the previous unconditional
    # dump_traceback_later(120, repeat=True) dumped every two minutes whether
    # or not anything was wrong, which made the dump useless as a crash
    # signal (it was mistaken for one during devnet testing).
    arm_reactor_watchdog(reactor)

    reactor.run()
    chain_manager.close_snapshot_archives()



if __name__ == '__main__':
    if main() is False:
        raise SystemExit(1)
