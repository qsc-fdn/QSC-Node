# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import argparse
import faulthandler
import os
import shutil
import sys

from unittest.mock import MagicMock
from twisted.internet import reactor, threads
from pyqrllib.pyqrllib import hstr2bin, bin2hstr

from qsc.core.AddressState import AddressState
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.finality import FinalityError, load_finality_key
from qsc.core.manifest_manager import ManifestManager, format_report, log_report
from qsc.crypto.slhdsa import SCHEMES as PQ_SIGNATURE_SCHEMES, XMSS_MT_SCHEME
from qsc.crypto.xmss import hash_functions
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.misc import ntp, logger, set_logger
from qsc.core.qrlnode import QRLNode
from qsc.services.services import start_services
from qsc.core import config
from qsc.core.config import ConfigError
from qsc.core.State import State
from qsc.core.mining_resources import resolve_mining_thread_count


def parse_arguments():
    parser = argparse.ArgumentParser(description='QSC node')
    parser.add_argument('--mining_thread_count', '-m', dest='mining_thread_count', type=int, required=False,
                        default=None, help="Number of threads for mining")
    parser.add_argument('--quiet', '-q', dest='quiet', action='store_true', required=False, default=False,
                        help="Avoid writing data to the console")
    parser.add_argument('--qrldir', '-d', dest='qsc_dir', default=None,
                        help="Use a different directory for node data/configuration (disables the testnet suffix)")
    parser.add_argument('--no-colors', dest='no_colors', action='store_true', default=False,
                        help="Disables color output")
    parser.add_argument("-l", "--loglevel", dest="logLevel", choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        help="Set the logging level")
    parser.add_argument('--network-type', dest='network_type', choices=['mainnet', 'testnet'],
                        default='mainnet', required=False, help="Runs QSC Testnet Node")
    parser.add_argument('--miningAddress', dest='mining_address', required=False, default=None,
                        help="QSC Wallet address on which mining reward has to be credited.")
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

    GenesisBlock.reset()

    valid_schemes = set(PQ_SIGNATURE_SCHEMES) | set(hash_functions) | {XMSS_MT_SCHEME}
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

    if args.mining_thread_count is None:
        args.mining_thread_count = config.user.mining_thread_count
    logger.debug("=====================================================================================")

    config.create_path(config.user.wallet_dir)
    mining_address = None
    ntp.setDrift()

    logger.info('Initializing chain..')
    persistent_state = State()

    if args.mocknet:
        args.debug = True
        config.user.mining_enabled = True
        config.user.mining_thread_count = 1
        args.mining_thread_count = 1
        config.user.mining_pause = 500
        config.dev.pbdata.block.block_timing_in_seconds = 1
        config.user.genesis_difficulty = 2

        # Mocknet mining address
        # Q01050058bb3f8cb66fd90d0347478e5bdf3a475e82cfc5fe5dc276500ca21531e6edaf3d2d0f7e
        # Mocknet mining hexseed
        # 010500dd70f898c2cb4c11ce7fd85aa04554e41dcc46569871d189a3f48d84e2fbedbe176695e291e9b81e619b3625c624cde6
        args.mining_address = 'Q01050058bb3f8cb66fd90d0347478e5bdf3a475e82cfc5fe5dc276500ca21531e6edaf3d2d0f7e'

    args.mining_thread_count = resolve_mining_thread_count(args.mining_thread_count)

    if args.debug:
        logger.warning("FAULT HANDLER ENABLED")
        faulthandler.enable()

    if args.mining_address is not None:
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
    if manifest_manager is not None:
        qrlnode.set_finality_keyring(manifest_manager.keyring)
    if args.finality_key:
        if manifest_manager is None:
            logger.error('--finality-key requires --manifest/--manifest-keyring')
            return False
        try:
            qrlnode.set_finality_key(load_finality_key(args.finality_key,
                                                       manifest_manager.keyring))
        except (OSError, ValueError, FinalityError) as exc:
            logger.error('Failed to load the finality key: %s', exc)
            return False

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
    admin_service, grpc_service, mining_service, debug_service = start_services(qrlnode)

    qrlnode.start_listening()

    if args.metrics_port:
        from twisted.web.server import Site
        from qsc.core.metrics import MetricsResource
        reactor.listenTCP(args.metrics_port, Site(MetricsResource(qrlnode)),
                          interface=args.metrics_bind)
        logger.info('Metrics endpoint on %s:%d', args.metrics_bind, args.metrics_port)

    qrlnode.start_pow(args.mining_thread_count)

    logger.info('QSC blockchain ledger %s', config.dev.version)
    if config.user.mining_enabled:
        logger.info('Mining/staking address %s using %s threads (0 = auto)', 'q' + bin2hstr(mining_address), args.mining_thread_count)

    elif args.mining_address or args.mining_thread_count:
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

    reactor.run()



if __name__ == '__main__':
    if main() is False:
        raise SystemExit(1)
