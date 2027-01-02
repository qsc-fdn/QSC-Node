# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
import shutil
import decimal
import ipaddress
from os.path import expanduser
import base64

from qsc.crypto.qrllib_compat import hstr2bin
from qsc import __version__ as version
from qsc.generated import qsc_pb2

import os

import yaml
from math import ceil

from pydantic import ConfigDict, Field, ValidationError, create_model


# One-time-signature keys kept at the top of every address's tree for the final
# "transfer all" (sweep) transaction. This is a protocol-wide constant (not a
# per-node setting) so every node and wallet agrees on the boundary; the node
# refuses to hand these keys out for normal transactions. The sweep walks these
# keys in order, so a transiently failed attempt consumes one key and the next
# attempt uses a fresh one (re-using a key after an ambiguous broadcast could
# leak it). Must be >= 1.
RESERVED_OTS_KEYS = 3


class ConfigError(ValueError):
    pass


PORT_FIELDS = {
    'p2p_local_port', 'p2p_public_port', 'admin_api_port', 'public_api_port',
    'mining_api_port', 'debug_api_port', 'grpc_proxy_port', 'wallet_daemon_port',
    'wallet_api_port',
}


NON_NEGATIVE_FIELDS = {
    'genesis_timestamp', 'genesis_difficulty',
    'mining_pause', 'pos_activation_height', 'pos_block_interval',
    'pos_signed_activation_height', 'pos_attester_fraction',
    'stake_unbonding_blocks', 'chain_id_activation_height',
    'max_redundant_connections', 'peer_q_size',
    'block_download_window', 'block_download_max_buffered_bytes',
    'block_download_stall_seconds',
    'fast_sync_enabled', 'fast_sync_threshold_blocks',
    'fast_sync_peer_api_port', 'checkpoint_archive_interval_blocks',
    'checkpoint_archive_keep', 'peer_rate_limit', 'p2p_q_size',
    'outgoing_message_expiry', 'max_ignore_tx_ip_limit',
    'ignore_tx_duration_seconds', 'ban_minutes', 'public_api_threads',
    'public_api_max_concurrent_rpc', 'public_api_tx_push_rate_limit',
    'public_api_tx_push_rate_limit_window', 'public_api_tx_push_rate_limit_max_ips',
    'public_api_ots_rate_limit', 'public_api_ots_rate_limit_window',
    'public_api_ots_rate_limit_max_ips', 'public_api_block_rate_limit',
    'public_api_block_rate_limit_window', 'public_api_block_rate_limit_max_ips',
    'public_api_snapshot_rate_limit', 'public_api_snapshot_rate_limit_window',
    'public_api_snapshot_rate_limit_max_ips', 'admin_api_threads',
    'admin_api_max_concurrent_rpc', 'mining_api_threads',
    'mining_api_max_concurrent_rpc', 'debug_api_threads',
    'debug_api_max_concurrent_rpc', 'grpc_proxy_threads',
    'state_root_retention_blocks', 'state_prune_interval_blocks',
    'certificate_retention_blocks',
    'deterministic_block_timestamp',
}


def _config_model(defaults):
    fields = {}
    for key, default in defaults.items():
        if key.startswith('manifest_'):
            continue
        field_type = type(default)
        if field_type not in (bool, int, float, str, list, dict, bytes):
            field_type = object
        field_info = default
        if key in PORT_FIELDS:
            field_info = Field(default=default, ge=1, le=65535)
        elif key == 'genesis_difficulty':
            field_info = Field(default=default, gt=0)
        elif key in NON_NEGATIVE_FIELDS:
            field_info = Field(default=default, ge=0)
        fields[key] = (field_type, field_info)
    return create_model('UserConfigValues',
                        __config__=ConfigDict(extra='forbid', arbitrary_types_allowed=True),
                        **fields)


# Keys accepted from older releases but no longer used. They are dropped while
# loading so existing config.yml files keep working; delete the line when
# upgrading. Block production is Proof-of-Stake and needs no hashing threads.
LEGACY_IGNORED_FIELDS = {'mining_thread_count', 'pos_min_stake',
                        'stake_unbonding_blocks'}


def validate_config_values(data, defaults):
    """Validate and normalize a YAML configuration mapping."""
    if not isinstance(data, dict):
        raise ConfigError('configuration root must be a mapping')

    manifest_values = {key: value for key, value in data.items()
                       if str(key).startswith('manifest_')}
    values = {key: value for key, value in data.items()
              if not str(key).startswith('manifest_')}
    for key in list(values):
        if key in LEGACY_IGNORED_FIELDS:
            values.pop(key)
    for key, value in list(values.items()):
        default = defaults.get(key)
        if value is None and isinstance(default, list):
            values[key] = []
        elif value is None and isinstance(default, dict):
            values[key] = {}

    try:
        model = _config_model(defaults).model_validate(values)
    except ValidationError as exc:
        error = exc.errors()[0]
        location = '.'.join(str(part) for part in error['loc'])
        raise ConfigError('%s: %s' % (location or 'configuration', error['msg']))

    normalized = model.model_dump()
    normalized.update(manifest_values)

    peers = normalized.get('peer_list', defaults.get('peer_list', []))
    for peer in peers:
        if not isinstance(peer, str):
            raise ConfigError('peer_list entries must be strings')
        host, sep, port = peer.rpartition(':')
        if not sep:
            host, port = peer, None
        elif peer.startswith('[') and ']' in peer:
            host, port = peer[1:peer.index(']')], peer[peer.index(']') + 2:]
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise ConfigError('peer_list entry is not a numeric IP: %s' % peer)
        if port is not None and not (port.isdigit() and 0 < int(port) <= 65535):
            raise ConfigError('peer_list entry has an invalid port: %s' % peer)

    pins = normalized.get('p2p_pq_pins', defaults.get('p2p_pq_pins', {}))
    if not isinstance(pins, dict):
        raise ConfigError('p2p_pq_pins must be a mapping')

    trusted = normalized.get('p2p_pq_trusted_identities',
                              defaults.get('p2p_pq_trusted_identities', []))
    if not isinstance(trusted, list):
        raise ConfigError('p2p_pq_trusted_identities must be a list of fingerprints')
    for fingerprint in trusted:
        if not isinstance(fingerprint, str) or len(fingerprint) not in (64, 128):
            raise ConfigError('p2p_pq_trusted_identities entries must be 64 or 128 hex characters')
        try:
            bytes.fromhex(fingerprint)
        except ValueError:
            raise ConfigError('p2p_pq_trusted_identities entries must be 64 or 128 hex characters')
    if normalized.get('p2p_pq_require_trusted',
                      defaults.get('p2p_pq_require_trusted', False)) and not trusted:
        raise ConfigError('p2p_pq_require_trusted needs p2p_pq_trusted_identities')

    required = normalized.get('p2p_pq_required', defaults.get('p2p_pq_required', True))
    enabled = normalized.get('p2p_pq_enabled', defaults.get('p2p_pq_enabled', True))
    if required and not enabled:
        raise ConfigError('p2p_pq_required requires p2p_pq_enabled')

    return normalized


class UserConfig(object):
    __instance = None

    def __init__(self, ignore_check=False):
        # TODO: Move to metaclass in Python 3
        if not ignore_check and UserConfig.__instance is not None:
            raise Exception("UserConfig can only be instantiated once")

        UserConfig.__instance = self

        self.genesis_prev_headerhash = b'in the middle of every difficulty lies opportunity' # b'The sleeper must awaken'
        self.genesis_timestamp = 1728271369 # changed
        self.genesis_difficulty = 600000  # ~10 kH/s -> 60s blocks at launch
        # Set by main() from --network-type. Unset in tools/tests so they can
        # infer the network from an unmodified genesis file.
        self.network_type = None

        # Default configuration
        self.mining_enabled = False
        self.mining_address = ''
        self.mining_pause = 0  # this will force a sleep (ms) while mining to reduce cpu usage. Only for mocknet
        self.pos_enabled = False
        # Addresses allowed to submit a policy_update (q-address or hex).
        # Empty keeps the design bootstrap: any payer may propose; validators
        # still supply the approval weight.
        self.foundation_proposer_addresses = []
        # Deprecated and ignored: PoS activation is the protocol constant
        # pos.SIGNED_ACTIVATION_HEIGHT so every node agrees on it.
        self.pos_activation_height = 0
        self.pos_block_interval = 60
        self.pos_signed_activation_height = 0
        self.pos_proposer_key = ''
        # Deprecated and ignored: the expected proposer comes from the on-chain
        # validator registry, never from local configuration.
        self.pos_proposer_public_key = ''
        self.pos_proposer_algorithm = ''
        self.pos_validators = []
        # Genesis is not shipped with the node: a data directory without a
        # genesis file fetches block 0 from a peer and verifies it against the
        # pinned header hash before caching it as <qsc_dir>/genesis.pb.
        self.genesis_from_peers = True
        self.genesis_peers = []
        self.genesis_fetch_timeout = 30.0
        self.pos_proposer_id = ''
        # Deprecated and ignored: only a registry-selected validator may propose.
        self.pos_bootstrap_id = ''
        self.finality_keyring_file = ''
        self.finality_key_file = ''
        # Height at which signed domains (proposer, attestation, transaction)
        # switch from the legacy hard-coded genesis constant to the chain ID
        # derived from the real genesis block. 0 = derived from genesis, which
        # is correct for a new network; an existing network must schedule a
        # future height before upgrading (see docs/chain-id.rst).
        self.chain_id_activation_height = 0
        # Deprecated: the bond and attester share are protocol constants
        # (pos.min_stake_at(height), pos.ATTESTER_FRACTION_BPS) because the
        # coinbase and eligibility are validated against them.
        self.pos_attester_fraction = 2000  # 20% (basis points)
        self.stake_unbonding_blocks = 14 * 24 * 60  # 14 days at a 60s target (testnets override)

        # Ephemeral Configuration
        self.accept_ephemeral = True

        # PEER Configuration
        self.max_redundant_connections = 5  # Number of connections allowed from nodes having same IP
        self.enable_peer_discovery = True  # Allows to discover new peers from the connected peers

        self.peer_list = []

        self.peer_q_size = 10000
        # Pipelined sync requests in flight from one peer. 64 keeps the
        # peer busy while this node validates/applies earlier blocks on
        # the reactor thread; buffered blocks are bounded by this window.
        self.block_download_window = 64
        # Bytes of received blocks the window may hold while they wait to be
        # applied. This keeps the wider window from growing memory without
        # bound when blocks arrive out of order.
        # 8 MiB fits a small cloud VM (< 1 GB RAM) with room to spare.
        self.block_download_max_buffered_bytes = 8 * 1024 * 1024
        # A download whose target peer goes away can leave the window waiting on
        # blocks that will never arrive. After this long without a block applied,
        # the next chain comparison drops it and starts a fresh download.
        self.block_download_stall_seconds = 120
        # A node that falls further behind than this starts again from the
        # newest signed checkpoint instead of replaying history it cannot verify
        # any more: certificates below that checkpoint are pruned once it ships
        # (see ChainManager.prune_block_certificates), so replaying from genesis
        # would stall on blocks no peer can still serve. It only engages when the
        # signed manifest carries a checkpoint, and only when this node does not
        # already hold that height, so a running node never rewinds.
        self.fast_sync_enabled = True
        self.fast_sync_threshold_blocks = 1000
        self.fast_sync_peer_api_port = 19009
        # Archive a state snapshot every N blocks (0 disables) so a fresh
        # fast-sync checkpoint can be published from an archived height at
        # any time. Fetching the live tip snapshot instead must finish inside
        # one block interval, which a slow link or the snapshot rate limit
        # makes unreliable. Only the newest few interval snapshots are kept;
        # configured checkpoint snapshots are never pruned.
        # Archive an interval snapshot every 1000 blocks by default. Set this
        # to 0 to turn interval snapshots off on a small VM. Configured
        # checkpoint snapshots are still archived.
        self.checkpoint_archive_interval_blocks = 1000
        # Keep the newest two interval snapshots so the previous one stays
        # available until the new one is verified. Configured checkpoint
        # snapshots are never pruned.
        self.checkpoint_archive_keep = 2
        self.deterministic_block_timestamp = False
        self.p2p_local_port = 19001  # Locally binded port at which node will listen for connection, changed from 19000
        self.p2p_public_port = 19001  # Public port forwarding connections to server, changed from 19000

        self.peer_rate_limit = 500  # Max Number of messages per minute per peer
        self.p2p_q_size = 10000
        self.outgoing_message_expiry = 90  # Outgoing message expires after 90 seconds

        # Post-quantum P2P transport (Falcon-1024 identity + ML-KEM-1024 KEM).
        self.p2p_pq_enabled = True
        # PQ transport is mandatory: peers that cannot negotiate it are dropped.
        # Set to false only during a mixed-version rollout.
        self.p2p_pq_required = True
        self.p2p_pq_handshake_timeout = 2.0
        self.p2p_pq_identity_path = None
        self.p2p_pq_pins = {}
        # Fingerprints (Keccak-512 of the Falcon public key, or legacy SHA-256)
        # of peers whose channel
        # is authenticated, not merely confidential. An empty set leaves the
        # channel unauthenticated; a non-empty set is the trust anchor, and
        # requiring it drops any peer that is not in it.
        self.p2p_pq_trusted_identities = []
        self.p2p_pq_require_trusted = False
        # Accept a peer whose source address is claimed on chain by a
        # bonded validator. The registry allows one node per address, so
        # this lets a newly registered validator join without an edit on
        # the peers that already run.
        self.p2p_pq_trust_registry_claims = False
        self.max_ignore_tx_ip_limit = 10000  # Number of peer ip to be maintained to ignore tx
        self.ignore_tx_duration_seconds = 60 * 60  # 3600 seconds = 1 hour
        self.chance_trigger_tx_validation_before_pending_pool = 0.1  # 10% chance to trigger the validation

        self.ntp_servers = ['pool.ntp.org', 'ntp.ubuntu.com']
        self.ntp_refresh = 12 * 60 * 60  # 12 hours
        self.ntp_request_timeout = 10  # 10 seconds ntp timeout
        self.ban_minutes = 20  # Allows to ban a peer's IP who is breaking protocol
        self.peer_misbehavior_limit = 100
        self.peer_misbehavior_decay_seconds = 600

        self.monitor_connections_interval = 30  # Monitor connection every 30 seconds
        self.max_peers_limit = 50  # Number of allowed peers
        self.chain_state_timeout = 180
        self.chain_state_broadcast_period = 30
        # must be less than ping_timeout

        # Signature scheme policy: SLH-DSA for critical/high-value use,
        # ML-DSA-44 for daily use.
        self.state_root_retention_blocks = 1000
        self.state_prune_interval_blocks = 500  # 0 disables periodic pruning
        self.prune_state_history_on_load = True
        # How many recent blocks keep their finality certificate bytes. 0 follows
        # the lowest signed checkpoint when one exists; with no checkpoint it
        # keeps every certificate. A 100-signer ML-DSA-44 committee is ~243 kB
        # per block. Setting a nonzero window turns older bytes into ordinary
        # pruned data: headers, hashes and transactions stay intact.
        self.certificate_retention_blocks = 0

        # ======================================
        # DATABASE
        # ======================================
        self.db_cache_size = 64 * 1024 * 1024
        self.db_write_buffer_size = 32 * 1024 * 1024
        self.db_max_open_files = 1000
        self.daily_signature_scheme = 'ml_dsa_44'
        self.critical_signature_scheme = 'slh_dsa_sha2_256s'

        self.transaction_minimum_fee = int(0 * dev.shor_per_quanta)
        self.transaction_pool_size = 20000
        self.transaction_pool_size_in_bytes = 200 * 1024 * 1024  # 200 MB
        self.pending_transaction_pool_size = 20000
        self.pending_transaction_pool_size_in_bytes = 200 * 1024 * 1024  # 200 MB
        # 1% of the pending_transaction_pool will be reserved for moving stale txn
        self.pending_transaction_pool_reserve = int(self.pending_transaction_pool_size * 0.01)
        self.stale_transaction_threshold = 15  # 15 Blocks

        self._qsc_dir = expanduser(os.path.join("~/.qsc")) # changed
        # Mask peer IPs, addresses and hashes in log lines. Opt in for
        # production deployments whose logs leave the host.
        self.log_redaction = False

        # ======================================
        #        ADMIN API CONFIGURATION
        # ======================================
        self.admin_api_enabled = False
        self.admin_api_host = "127.0.0.1"
        self.admin_api_port = 19008
        self.admin_api_threads = 1
        self.admin_api_max_concurrent_rpc = 100
        # TLS and a bearer token are required before the admin API may bind a
        # non-loopback address (see qsc.core.security).
        self.admin_api_tls_cert = ''
        self.admin_api_tls_key = ''
        self.admin_api_auth_token = ''

        # ======================================
        #        PUBLIC API CONFIGURATION
        # ======================================
        self.public_api_enabled = True
        self.public_api_host = "127.0.0.1"
        self.public_api_port = 19009
        self.public_api_threads = 1
        self.public_api_max_concurrent_rpc = 100
        self.public_api_tx_push_rate_limit = 20            # max PushTransaction calls per IP per window
        self.public_api_tx_push_rate_limit_window = 60     # window in seconds
        self.public_api_tx_push_rate_limit_max_ips = 1000  # max tracked IPs
        self.public_api_ots_rate_limit = 600               # max GetOTS calls per IP per window
        self.public_api_ots_rate_limit_window = 60         # window in seconds
        self.public_api_ots_rate_limit_max_ips = 1000      # max tracked IPs
        self.public_api_block_rate_limit = 120             # max block/latest-data calls per IP per window
        self.public_api_block_rate_limit_window = 60
        self.public_api_block_rate_limit_max_ips = 1000
        self.public_api_snapshot_rate_limit = 30           # max state-snapshot pages per IP per window
        self.public_api_snapshot_rate_limit_window = 60
        self.public_api_snapshot_rate_limit_max_ips = 1000
        # Optional TLS for the public API. Both paths must be supplied.
        self.public_api_tls_cert = ''
        self.public_api_tls_key = ''
        self.public_api_auth_token = ''
        # New chains must bind chain ID, transaction type and nonce into the
        # signature. Legacy mode exists only for old-chain compatibility.
        self.tx_signing_domain_enabled = True

        # ======================================
        #        MINING API CONFIGURATION
        # ======================================
        self.mining_api_enabled = False
        self.mining_api_host = "127.0.0.1"
        self.mining_api_port = 19007
        self.mining_api_threads = 1
        self.mining_api_max_concurrent_rpc = 100

        # ======================================
        #        DEBUG API CONFIGURATION
        # ======================================
        self.debug_api_enabled = False
        self.debug_api_host = "127.0.0.1"
        self.debug_api_port = 52134
        self.debug_api_threads = 1
        self.debug_api_max_concurrent_rpc = 100
        self.debug_api_tls_cert = ''
        self.debug_api_tls_key = ''
        self.debug_api_auth_token = ''

        # ======================================
        #        GRPC PROXY CONFIGURATION
        # ======================================
        self.grpc_proxy_host = "127.0.0.1"
        self.grpc_proxy_port = 18090
        self.grpc_proxy_threads = 4

        # ======================================
        #      WALLET DAEMON CONFIGURATION
        # ======================================
        self.public_api_server = "127.0.0.1:19009"
        self.wallet_daemon_host = "127.0.0.1"
        self.wallet_daemon_port = 18091
        self.number_of_slaves = 3
        # One-time-signature keys reserved at the top of each address's tree for
        # the final "transfer all" (sweep) transaction. Normal transactions must
        # not consume them, so a wallet can always move its remaining funds to a
        # new address before the key space is exhausted (otherwise the coins are
        # locked forever once every OTS key has been used). Defaults to the
        # protocol constant; a wallet may reserve more locally, but never fewer
        # than the node enforces.
        self.reserved_ots_keys = RESERVED_OTS_KEYS

        # ======================================
        #        WALLET API CONFIGURATION
        # ======================================
        self.wallet_api_host = "127.0.0.1"
        self.wallet_api_port = 19010
        self.wallet_api_threads = 1
        self.wallet_api_max_concurrent_rpc = 100
        self.wallet_api_tls_cert = ''
        self.wallet_api_tls_key = ''
        self.wallet_api_auth_token = ''

        # WARNING! loading should be the last line.. any new setting after this will not be updated by the config file
        self.load_yaml(self.config_path)
        # WARNING! loading should be the last line.. any new setting after this will not be updated by the config file

    @property
    def qsc_dir(self):
        return self._qsc_dir

    @qsc_dir.setter
    def qsc_dir(self, new_qsc_dir):
        self._qsc_dir = new_qsc_dir
        self.load_yaml(self.config_path)

    @property
    def wallet_dir(self):
        return expanduser(self.qsc_dir)

    @property
    def data_dir(self):
        return expanduser(os.path.join(self.qsc_dir, "data"))

    @property
    def config_path(self):
        return expanduser(os.path.join(self.qsc_dir, "config.yml")) # TODO

    @property
    def log_path(self):
        return expanduser(os.path.join(self.qsc_dir, "qsc.log"))

    @property
    def walletd_log_path(self):
        return expanduser(os.path.join(self.qsc_dir, "walletd.log"))

    @property
    def mining_pool_payment_wallet_path(self):
        return expanduser(os.path.join(self.qsc_dir, 'payment_slaves.json'))

    @staticmethod
    def getInstance():
        if UserConfig.__instance is None:
            return UserConfig()
        return UserConfig.__instance

    @classmethod
    def reset(cls):
        cls.__instance = None

    def load_yaml(self, file_path):
        """
        Overrides default configuration using a yaml file
        :param file_path: The path to the configuration file
        """
        if os.path.isfile(file_path):
            with open(file_path) as f:
                dataMap = yaml.safe_load(f)
                if dataMap is not None:
                    if 'genesis_prev_headerhash' in dataMap:
                        dataMap['genesis_prev_headerhash'] = dataMap['genesis_prev_headerhash'].encode()
                    self.__dict__.update(**validate_config_values(dataMap, self.__dict__))


def create_path(path, copy_files=None):
    tmp_path = os.path.join(path)
    if os.path.isdir(tmp_path):
        return
    os.makedirs(tmp_path)
    if not copy_files:
        return
    for file in copy_files:
        shutil.copy(file, tmp_path)


class DevConfig(object):
    __instance = None

    def __init__(self, pbdata, ignore_check=False, ignore_singleton=False):
        super(DevConfig, self).__init__()
        # TODO: Move to metaclass in Python 3
        if not ignore_check and DevConfig.__instance is not None:
            raise Exception("DevConfig can only be instantiated once")

        if not ignore_singleton:
            DevConfig.__instance = self

        self._data = pbdata

        self.version = version + ' python'

        ################################################################
        # Warning: Don't change following configuration.               #
        #          For QRL Developers only                             #
        ################################################################

        self.block_lead_timestamp = 30
        # One future-timestamp tolerance: deferral uses block_lead_timestamp.
        self.block_max_drift = self.block_lead_timestamp
        self.max_future_blocks_length = 64
        self.max_margin_block_number = 32
        self.min_margin_block_number = 7

        self.public_ip = None
        self.cache_frequency = 1000

        self.message_q_size = 300
        self.message_receipt_timeout = 10  # request timeout for full message
        self.message_buffer_size = 16 * 1024 * 1024  # 16 MB
        self.max_peer_list_per_peer = 100

        self.timestamp_error = 5  # Error in second

        self.blocks_per_epoch = 100

        # Maximum number of ots index upto which OTS index should be tracked. Any OTS index above the specified value
        # will be managed by OTS Counter
        self.max_ots_tracking_index = 8192
        self._ots_tracking_per_page = 8192

        self._ots_bitfield_size = ceil(self.ots_tracking_per_page / 8)

        self.default_nonce = 0
        self.default_account_balance = 0 * (10 ** 9)
        self.hash_buffer_size = 4
        self.minimum_minting_delay = 45  # Minimum delay in second before a block is being created

        self.tx_extra_overhead = 15  # 15 bytes
        self.coinbase_address = b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00' \
                                b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'

        # Directories and files
        self.db_name = 'state'
        self.peers_filename = 'known_peers.json'
        self.chain_file_directory = 'data'
        self.wallet_dat_filename = 'wallet.json'
        self.slave_dat_filename = 'slave.qsc'
        self.banned_peers_filename = 'banned_peers.qsc'

        self.trust_min_msgcount = 10
        self.trust_min_conntime = 10

        self.supplied_coins = 40000000 * (10 ** 9) # 30M founders + 10M treasury
        # Dynamic per-byte base fee ceiling (EIP-1559-lite).
        self.base_fee_max = 10 ** 9

        # ======================================
        #      STATE VERSION
        # ======================================
        # Max number of data to be stored per key
        self._state_version = 4

        # ======================================
        #      STATE PAGINATION CONTROLLER
        # ======================================
        # Max number of data to be stored per key
        self._data_per_page = 10000

        # ======================================
        #            P2P SETTINGS
        # ======================================
        # Aligned with MAX_FRAME_SIZE in the PQ transport and large enough for
        # the maximum block size plus framing overhead.
        self.max_receivable_bytes = 32 * 1024 * 1024  # 32 MB
        self.reserved_quota = 1024  # 1 KB
        self.max_bytes_out = self.max_receivable_bytes - self.reserved_quota
        self.sync_delay_mining = 60  # Delay mining by 60 seconds while syncing blocks to mainchain

        # ======================================
        #            API SETTINGS
        # ======================================
        self.block_timeseries_size = 1440

        # ======================================
        # SHOR PER QUANTA / MAX ALLOWED DECIMALS
        # ======================================
        self.shor_per_quanta = decimal.Decimal(10 ** 9)

        # ======================================
        # FINALITY / STAKING
        # ======================================
        self.stake_activation_height = 0
        self.stake_unbonding_blocks = 14 * 24 * 60  # 14 days at a 60s target

        # ======================================
        # # FOUNDATION MULTI-SIG ADDRESSES
        # # ======================================
        # self.percentage = 100  # multiplier for foundation_address_threshold_percentage to keep it an integer
        # self.foundation_multi_sig_addresses = [b'\x11\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
        #                                        b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'
        #                                        b'\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00',
        #                                        ]

        # ======================================
        # HARD FORK HEIGHTS LIST
        # ======================================
        self.hard_fork_heights = [1, 2, 3] # original: [942375, 1938000, 2078800] # [0, 0, 0] will crash generate_genesis.py?
        self.hard_fork_node_disconnect_delay = [0, 0, 0] # original: [0, 0, 2880] 
        self.testnet_hard_fork_heights = [0, 0, 0]
        self.testnet_hard_fork_node_disconnect_delay = [0, 0, 0]

        # ======================================
        # PROPOSAL CONFIG
        # ======================================
        self.proposal_unit_percentage = 100
        self.banned_address = [bytes(hstr2bin('010600fcd0db869d2e1b17b452bdf9848f6fe8c74ee5b8f935408cc558c601fb69eb553fa916a1'))] #???

        # ======================================
        # New Block CONFIG
        # ======================================
        self.block_max_size_limit_in_bytes = 16 * 1024 * 1024  # Max block size

    @property
    def pbdata(self):
        return self._data

    @property
    def state_version(self):
        return self._state_version

    @property
    def prev_state_key(self):
        return self._data.prev_state_key

    @property
    def current_state_key(self):
        return self._data.current_state_key

    @property
    def activation_header_hash(self):
        return self._data.activation_header_hash

    @property
    def activation_block_number(self):
        return self._data.activation_block_number

    @property
    def data_per_page(self):
        return self._data_per_page

    @property
    def ots_tracking_per_page(self):
        return self._ots_tracking_per_page

    @property
    def ots_bitfield_size(self):
        return self._ots_bitfield_size

    @property
    def reorg_limit(self):
        return self.pbdata.chain.reorg_limit

    @property
    def max_coin_supply(self):
        return decimal.Decimal(self.pbdata.chain.max_coin_supply)

    @property
    def complete_emission_time_span_in_years(self):
        return self.pbdata.chain.complete_emission_time_span_in_years

    @property
    def tail_emission_rate(self):
        return self.pbdata.chain.tail_emission_rate

    @property
    def coin_remaining_at_genesis(self):
        return decimal.Decimal(self.pbdata.chain.max_coin_supply - 40000000) # 60M miner emission

    @property
    def mining_nonce_offset(self):
        return self.pbdata.block.mining_nonce_offset

    @property
    def extra_nonce_offset(self):
        return self.pbdata.block.extra_nonce_offset

    @property
    def mining_blob_size_in_bytes(self):
        return self.pbdata.block.mining_blob_size_in_bytes

    @property
    def block_timing_in_seconds(self):
        return self.pbdata.block.block_timing_in_seconds

    @property
    def number_of_blocks_to_analyze(self):
        return self.pbdata.block.block_size_controller.number_of_blocks_analyze

    @property
    def size_multiplier(self):
        return self.pbdata.block.block_size_controller.size_multiplier / 100

    @property
    def block_min_size_limit_in_bytes(self):
        return self.pbdata.block.block_size_controller.block_min_size_limit_in_bytes

    @property
    def transaction_multi_output_limit(self):
        return self.pbdata.transaction.multi_output_limit

    # @property
    # def foundation_address_threshold_percentage(self):
    #     return self.pbdata.transaction.foundation_multi_sig.threshold_percentage

    @property
    def message_max_length(self):
        return self.pbdata.transaction.message.max_length

    @property
    def slave_pk_max_length(self):
        return self.pbdata.transaction.slave.slave_pk_max_length

    @property
    def max_token_symbol_length(self):
        return self.pbdata.transaction.token.symbol_max_length

    @property
    def max_token_name_length(self):
        return self.pbdata.transaction.token.name_max_length

    @property
    def lattice_pk1_max_length(self):
        return self.pbdata.transaction.lattice.pk1_max_length

    @property
    def lattice_pk2_max_length(self):
        return self.pbdata.transaction.lattice.pk2_max_length

    @property
    def lattice_pk3_max_length(self):
        return self.pbdata.transaction.lattice.pk3_max_length

    @property
    def proposal_threshold_per(self):
        return self.pbdata.transaction.proposal.threshold_per

    @property
    def default_proposal_options(self):
        return self.pbdata.transaction.proposal.default_options

    @property
    def description_max_length(self):
        return self.pbdata.transaction.proposal.description_max_length

    @property
    def options_max_number(self):
        return self.pbdata.transaction.proposal.options_max_number

    @property
    def option_max_text_length(self):
        return self.pbdata.transaction.proposal.option_max_text_length

    @property
    def proposal_config_activation_delay(self):
        return self.pbdata.transaction.proposal.proposal_config_activation_delay

    @property
    def N_measurement(self):
        return self.pbdata.pow.N_measurement

    @property
    def kp(self):
        return self.pbdata.pow.kp

    @staticmethod
    def getInstance(prev_state_key,
                    current_state_key: bytes,
                    current_block_header_hash: bytes,
                    current_block_number: int):
        if DevConfig.__instance is None:
            return DevConfig.create(prev_state_key,
                                    current_state_key,
                                    current_block_header_hash,
                                    current_block_number)
        return DevConfig.__instance

    @classmethod
    def reset(cls):
        cls.__instance = None

    @staticmethod
    def get_state_key(headerhash: bytes):
        return b'dev_config_' + headerhash

    @staticmethod
    def create(prev_state_key,
               current_state_key: bytes,
               current_block_header_hash: bytes,
               current_block_number: int,
               ignore_check=False,
               ignore_singleton=False):
        chain = qsc_pb2.DevConfig.Chain(reorg_limit=300,
                                        max_coin_supply=100000000, # orginal: 105000000
                                        complete_emission_time_span_in_years=200,
                                        tail_emission_rate=200)  # 2% annual tail emission
        block_size_controller = qsc_pb2.DevConfig.Block.BlockSizeController(number_of_blocks_analyze=10,
                                                                            size_multiplier=110,  # 1.1
                                                                            block_min_size_limit_in_bytes=8 * 1024 * 1024)
        block = qsc_pb2.DevConfig.Block(mining_nonce_offset=39,
                                        extra_nonce_offset=43,
                                        mining_blob_size_in_bytes=76,
                                        block_timing_in_seconds=60,
                                        block_size_controller=block_size_controller)

        message = qsc_pb2.DevConfig.Transaction.Message(max_length=80)

        slave = qsc_pb2.DevConfig.Transaction.Slave(slave_pk_max_length=67)

        token = qsc_pb2.DevConfig.Transaction.Token(symbol_max_length=10,
                                                    name_max_length=30)

        lattice = qsc_pb2.DevConfig.Transaction.Lattice(pk1_max_length=1088,
                                                        pk2_max_length=1472,
                                                        pk3_max_length=65)

        foundation_multi_sig = qsc_pb2.DevConfig.Transaction.FoundationMultiSig(threshold_percentage=10)

        # Legacy proposal transactions are not in TYPENAME_MAP; keep the field
        # at the reorg limit so it matches the documented rule.
        proposal = qsc_pb2.DevConfig.Transaction.Proposal(threshold_per=51,
                                                          default_options=["YES", "NO", "ABSTAIN"],
                                                          description_max_length=400,
                                                          options_max_number=100,
                                                          option_max_text_length=30,
                                                          proposal_config_activation_delay=300)

        transaction = qsc_pb2.DevConfig.Transaction(multi_output_limit=100,
                                                    message=message,
                                                    slave=slave,
                                                    token=token,
                                                    lattice=lattice,
                                                    foundation_multi_sig=foundation_multi_sig,
                                                    proposal=proposal)

        dev_config = qsc_pb2.DevConfig(chain=chain,
                                       block=block,
                                       transaction=transaction,
                                       pow=qsc_pb2.DevConfig.POW(N_measurement=30, kp=5))

        if prev_state_key is not None:
            dev_config.prev_state_key = prev_state_key
        dev_config.current_state_key = current_state_key

        dev_config.activation_header_hash = current_block_header_hash
        dev_config.activation_block_number = current_block_number

        return DevConfig(dev_config,
                         ignore_check,
                         ignore_singleton)

    def serialize(self) -> str:
        return self._data.SerializeToString()

    @staticmethod
    def deserialize(data):
        pbdata = qsc_pb2.DevConfig()
        pbdata.ParseFromString(bytes(data))
        dev_config = DevConfig(pbdata)
        return dev_config

    def update_from_pbdata(self, pbdata):
        self._data = pbdata





# Base64 string
base64_string = "2HwlUVLHEApC7eQCEMYclFdAh/5I7Bjj3Hd4r3oJd/c=" # NOTE: needs change if genesis.pb changed!
# Decode Base64 to bytes
byte_data = base64.b64decode(base64_string)
# Convert bytes to hex string
hex_string = byte_data.hex()
#print(hex_string)


# Hard coded Genesis Header Hash, must be updated if any change is made to genesis block
genesis_header_hash = bytes(hstr2bin(hex_string)) 

# Testnet genesis is pinned separately. Rebuilding or editing the testnet
# genesis must update this constant, otherwise nodes refuse to start.
testnet_base64_string = "+sKcJ/kOCYCNrHNTGlby8/TfvI+6c664WHzzYcGN7Hc=" # NOTE: needs change if testnet genesis.yml changed!
testnet_byte_data = base64.b64decode(testnet_base64_string)
testnet_hex_string = testnet_byte_data.hex()
testnet_genesis_header_hash = bytes(hstr2bin(testnet_hex_string))
genesis_header_hashes = {
    'mainnet': genesis_header_hash,
    'testnet': testnet_genesis_header_hash,
}
dev = DevConfig.getInstance(None,
                            DevConfig.get_state_key(genesis_header_hash),
                            genesis_header_hash,
                            0)
user = UserConfig.getInstance()

