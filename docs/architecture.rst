.. _architecture:

Modular architecture
====================

Purpose
-------

This page defines the module boundaries the codebase is being moved towards,
the dependency rules between those modules, and the phased plan to get there
without changing consensus behaviour, the on-disk format, the gRPC/protobuf
surface or the CLI.

The design exists because ``qsc.core`` grew into a single 100-file, ~18k-line
package that owns domain objects, LevelDB access, consensus, fork handling,
sync and the query layer at the same time, with a handful of process-wide
globals that make testing and reuse hard. The target below is a set of small
packages with one-way dependencies; each step is independently shippable.

Scope: this document is a design plus an enforcement mechanism. Phases are
implemented one at a time; nothing is moved by this page alone.

Where the code is today
-----------------------

Measured on the current tree:

.. list-table:: Package sizes
   :header-rows: 1

   * - Package
     - Files
     - Lines
     - What it actually contains
   * - ``qsc.core``
     - 100
     - 18 417
     - domain objects, ``State`` (LevelDB), ``ChainManager``, fork/reorg,
       pruning, checkpoints, PoS registry, finality, ``QRLNode``, ``Miner``,
       fast sync, p2p, config globals
   * - ``qsc.crypto``
     - 11
     - 1 395
     - SLH-DSA / XMSS / XMSS^MT / addresses / AES
   * - ``qsc.services``
     - 8
     - 1 491
     - gRPC services
   * - ``qsc.daemon``
     - 4
     - 1 680
     - wallet daemon
   * - ``qsc.proxy``
     - 6
     - 239
     - gRPC/JSON-RPC proxy
   * - ``qsc.generated``
     - 13
     - 4 656
     - protobuf/grpc stubs (generated, do not edit)

Import-graph facts (AST scan of all 152 modules):

* **0 circular dependency clusters.** The graph is already acyclic at module
  granularity, so the target layering can be reached by moving files, not by
  untangling import cycles.
* Highest fan-in: ``qsc.core.misc`` (60 importers), ``qsc.core.txs.Transaction``
  (27), ``qsc.core.State`` (24), ``qsc.core.Block`` (14),
  ``qsc.core.StateContainer`` (14), ``qsc.core.config`` (9).
* Largest modules: ``ChainManager`` 1 911, ``cli`` 1 356, ``QRLNode`` 1 227,
  ``daemon/walletd`` 1 055, ``core/config`` 821,
  ``services/PublicAPIService`` 813, ``core/p2p/p2pfactory`` 764.
* These structural rules already hold and are enforced by
  ``tests/test_architecture.py``: crypto and generated are leaves; ``core``
  never imports the application layer; transaction types never import
  networking/services; nothing imports ``qsc.main``.

What the current layout costs
-----------------------------

1. **Five responsibilities in one package.** A change to a transaction's
   validation rules pulls in ``qsc.core`` and therefore LevelDB, Twisted and
   gRPC-adjacent modules; unit tests need a database and a genesis block.
2. **Process-wide mutable globals.** ``config.user`` / ``config.dev`` are
   mutated at runtime (tests and node startup both do it), ``GenesisBlock`` is
   a singleton read straight from ``config.user.qsc_dir``, the chain ID module
   holds a ``_height_getter`` installed by ``ChainManager.__init__``, and the
   logger is a module-level object in ``core.misc``. Any of these makes two
   nodes/instances in one process impossible and forces tests to patch globals.
3. **God modules.** ``ChainManager`` mixes chain storage, block validation,
   fork choice, dev-config activation, validator-registry bookkeeping,
   checkpoint bootstrap and pruning. ``QRLNode`` mixes node lifecycle, mining,
   finality votes, p2p broadcast and ~40 read-only query pass-throughs.
4. **Duplicated read path.** ``QRLNode`` re-exports most ``ChainManager``
   getters and implements its own pagination helpers; ``services`` consume
   ``QRLNode`` directly, so every API change reaches into node internals.
5. **Storage knows domain types.** ``State`` owns ``put_validator_registry``,
   token/slave key derivation and dev-config records, while domain objects call
   back into ``config`` — the storage and domain layers are fused.
6. **``misc`` is a dump.** logger, ``ntp``, ``db`` (LevelDB), ``grpc_config``,
   ``helper`` and ``fileutils`` share one package and are imported everywhere.

Target architecture
-------------------

Layers, from the bottom up. An arrow means "may import"; imports in the other
direction are a defect.

.. code-block:: text

    app        qsc.app            composition root: node, miner, main, cli, dashboard, walletd
    rpc        qsc.rpc            gRPC services + proxy (protobuf <-> use cases)
    query      qsc.query          read models for APIs (address/tx/block/token views)
    net        qsc.net            p2p protocol, peers, handshake, sync, compact blocks, manifest
    mempool    qsc.mempool        transaction pool + admission policy
    consensus  qsc.consensus      chain, validation, fork choice, activation, PoS, finality, identity
    storage    qsc.storage        LevelDB KV, mainchain index, repositories, migrations, snapshots
    domain     qsc.domain         blocks, headers, transactions, address state, registry values
    foundation qsc.foundation     logging, errors, clock/NTP, config schema+loader, small utils
    leaves     qsc.crypto, qsc.generated, qsc.network (data only)

Package contracts
-----------------

.. list-table:: Responsibilities and allowed dependencies
   :header-rows: 1

   * - Package
     - Owns
     - May import
     - Public API (``__init__``)
   * - ``qsc.foundation``
     - ``Settings`` dataclasses + loader, structured logging, ``Clock``,
       errors, LevelDB handle, file helpers
     - stdlib, ``qsc.crypto``
     - ``Settings``, ``load_settings``, ``get_logger``, ``Clock``
   * - ``qsc.domain``
     - ``Block``, ``BlockHeader``, ``Transaction`` and subclasses,
       ``AddressState``, ``ValidatorRegistry``, token/message values,
       signature domains and pure validation rules
     - foundation, crypto, generated
     - value types only; **no I/O, no globals, no config reads**
   * - ``qsc.storage``
     - ``ChainStore`` (KV + batches), ``StateView`` (read snapshot),
       ``Mainchain``, repositories (address, registry, dev config, tx index,
       tokens), migrations, snapshots, pruning primitives
     - foundation, domain, generated
     - ports + repositories; never validates transactions
   * - ``qsc.consensus``
     - append/rollback, fork choice, block+tx validation pipeline, activation
       registry (dev config by height), PoS registry, finality, chain identity
     - foundation, domain, storage
     - ``Chain``, ``BlockValidator``, ``Activation``, ``ChainIdentity``,
       ``Finality``
   * - ``qsc.mempool``
     - pool, ordering, eviction, admission rules
     - foundation, domain, consensus (read-only ports)
     - ``TxPool``
   * - ``qsc.net``
     - protocol/handshake, peer manager, block download, compact blocks,
       gossip, manifest fetch
     - foundation, domain, consensus ports, storage read ports
     - ``PeerManager``, ``SyncService``, ``ManifestStore``
   * - ``qsc.query``
     - read models and pagination for addresses, transactions, blocks, tokens
     - foundation, domain, storage
     - ``AddressQueries``, ``TransactionQueries``, ``BlockQueries``
   * - ``qsc.rpc``
     - protobuf mapping, rate limiting, auth
     - foundation, domain, query, consensus (submit only), mempool
     - generated services
   * - ``qsc.app``
     - process lifecycle, wiring, mining loop, CLI, dashboard, walletd
     - everything
     - entry points only

Hard rules:

* ``domain`` and ``foundation`` never import ``storage``, ``consensus``,
  ``net``, ``query``, ``rpc`` or ``app``.
* ``storage`` never imports ``consensus``; ``consensus`` never imports ``net``,
  ``query``, ``rpc`` or ``app``.
* ``query`` is read-only: it never writes through ``storage``.
* ``rpc`` talks to use cases, never to LevelDB.
* Only ``qsc.app`` performs dependency injection; every other package receives
  its collaborators as constructor arguments.

Seams to introduce
------------------

These are the concrete changes that make the layering possible. Each is small
and can land on its own.

**1. Settings instead of module globals.** Replace the module-level ``user`` /
``dev`` objects in ``core/config.py`` with frozen dataclasses and a loader::

    @dataclass(frozen=True)
    class ChainSettings:      # was config.dev
        reorg_limit: int
        max_coin_supply: int
        block_timing_in_seconds: int
        ...

    @dataclass(frozen=True)
    class NodeSettings:       # was config.user
        qsc_dir: Path
        pos_block_interval: int
        stake_unbonding_blocks: int
        ...

    load_settings(argv, qsc_dir) -> Settings   # yaml + env + CLI, validated once

Activation-dependent values (dev config per height) stay in
``consensus.Activation``; ``domain`` rules take the parameters they need as
arguments. A deprecated ``config.user``/``config.dev`` shim keeps old call
sites working for one release.

**2. Genesis as a value, not a singleton.** ``GenesisBlock`` becomes
``domain.Genesis.load(path)``; the node passes it to ``consensus.Chain`` and to
the chain-identity service. This removes the ``Singleton`` metaclass and the
``config.user.qsc_dir`` read inside a domain object.

**3. Chain identity as a service.** ``chainid`` stops holding
``_height_getter``; ``consensus.ChainIdentity(genesis_hash, activation_height)``
exposes ``signing_id(height)`` / ``accepted_ids(height)`` and is injected into
the miner, finality and transaction validation paths. Signature verification
becomes a pure function of ``(tx, chain_id, height)``.

**4. State view port.** Consensus and transaction rules depend on a protocol::

    class StateView(Protocol):
        block_number: int
        def address(self, addr: bytes) -> AddressState: ...
        def validator_registry(self) -> ValidatorRegistry: ...
        def dev_config(self) -> ChainSettings: ...

LevelDB implementation lives in ``storage``; tests use an in-memory view.

**5. Clock port.** ``foundation.Clock`` wraps NTP; block creation and vote
timestamps take it as a dependency, so tests no longer patch ``ntp.getTime``.

**6. Event sink.** ``notification`` becomes ``foundation.EventSink`` with
explicit publishers, so mining, finality and p2p stop grabbing node internals.

Decomposing the god modules
---------------------------

``core/ChainManager.py`` (1 911 lines) splits into:

.. list-table::
   :header-rows: 1

   * - Target module
     - Takes
   * - ``consensus/chain.py``
     - ``load``, ``_add_block``, ``add_chain``, ``_try_branch_add_block``,
       ``_pos_branch_should_win``, ``_rollback``, ``_fork_recovery``,
       ``_remove_block_from_mainchain``, ``_get_fork_point``
   * - ``consensus/validation.py``
     - ``validate_all``, ``validate_tx``, ``apply_txn``, ``validate_block_proposer``,
       ``transaction_meets_base_fee``, ``next_base_fee``, ``get_block_size_limit``,
       ``_validate_pos_proposer``
   * - ``consensus/activation.py``
     - ``get_config_by_block_number``, dev-config records, activation heights,
       hard-fork heights
   * - ``consensus/pos.py``
     - validator registry bookkeeping (``get_validator_registry*``,
       ``_commit_validator_registry``), stake/unbonding queries at height
   * - ``storage/mainchain.py`` + repositories
     - ``get_block``, ``get_block_by_number``, ``get_block_header_hash_by_number``,
       ``get_headerhashes``, block metadata, transaction indexes, ``get_last_transactions``
   * - ``consensus/pruning.py``
     - ``prune_block_bodies``, ``prune_state_history``,
       ``_archive_checkpoint_snapshot``
   * - ``consensus/checkpoints.py``
     - ``_get_checkpoints``, ``bootstrap_from_checkpoint``

``core/qrlnode.py`` (1 227 lines) splits into:

* ``app/node.py`` — lifecycle, peer counters, sync state, metrics, start/stop.
* ``app/mining.py`` — ``start_block_processing``, miner wiring, reward/epoch metrics.
* ``app/finality_runtime.py`` — vote broadcast, slash evidence submission.
* ``query/addresses.py``, ``query/transactions.py``, ``query/blocks.py``,
  ``query/tokens.py`` — the ~40 getters and every ``_load_*``/pagination helper.
* ``app/tx_builders.py`` — the ``create_*_txn`` helpers, moved next to the CLI
  use cases.

``core/State.py`` splits into ``storage/kv.py`` (LevelDB open/close, batches,
compaction), ``storage/mainchain.py`` (height, reorg limit, version),
``storage/repositories/{address,registry,dev_config,token,slave}.py``,
``storage/migrations/`` and ``storage/snapshots.py``.

``core/config.py`` splits into ``foundation/config_schema.py`` (dataclasses and
``*_FIELDS`` validation), ``foundation/config_loader.py`` (YAML/env/CLI,
migration of old keys) and ``foundation/config_defaults.py``.

Mapping of the remaining flat files:

.. list-table:: ``qsc.core`` -> target home
   :header-rows: 1

   * - Current
     - Target
   * - ``Block``, ``BlockHeader``, ``BlockMetadata``, ``GenesisBlock``
     - ``domain/blocks/``
   * - ``txs/*`` (26 files)
     - ``domain/txs/``
   * - ``AddressState``, ``OptimizedAddressState``, ``MultiSigAddressState``
     - ``domain/state/``
   * - ``TokenList``, ``TokenMetadata``, ``Message``, ``OutgoingMessage``,
       ``MessageRequest``, ``VoteStats``, ``ProposalRecord``
     - ``domain/values/``
   * - ``State``, ``StateContainer``, ``StateMigration``, ``Indexer``,
       ``PaginatedData``, ``PaginatedBitfield``, ``RequestedHash``,
       ``LastTransactions``, ``TransactionMetadata``, ``TransactionInfo``
     - ``storage/``
   * - ``state_tree``, ``state_snapshot``, ``state_commitment``, ``checkpoints``
     - ``storage/`` (commitments) and ``consensus/`` (checkpoint policy)
   * - ``ChainManager``, ``finality``, ``chainid``, ``validator_registry``, ``pos``
     - ``consensus/``
   * - ``TransactionPool``
     - ``mempool/``
   * - ``Miner``, ``node``, ``qrlnode``, ``fast_sync`` (orchestration part)
     - ``app/`` (sync algorithm itself to ``net/sync.py``)
   * - ``p2p/*``, ``notification/*``, ``processors/TxnProcessor``
     - ``net/``
   * - ``misc/{logger,logger_twisted,set_logger,ntp,fileutils,helper}``
     - ``foundation/``
   * - ``misc/db.py``
     - ``storage/kv.py``
   * - ``misc/grpc_config.py``
     - ``rpc/``
   * - ``config``, ``chainid`` (constants part), ``formulas``, ``security``
     - ``foundation/`` (settings), ``consensus/identity``, ``domain/formulas``
   * - ``metrics``
     - ``foundation/metrics.py``
   * - ``genesis.yml``
     - ``qsc/network/`` (data only)

``qsc.core`` then disappears; a compatibility package re-exporting the moved
names keeps external scripts working for one release.

Migration plan
--------------

Every phase is a separate change set that keeps the full test suite green,
leaves the on-disk format and protobufs untouched, and is reversible by
reverting that change set alone. Directory moves happen only in the phase that
also updates the imports; no phase mixes a move with a behaviour change.

**Phase 0 — guardrails (done).**
``tests/test_architecture.py`` locks the rules that already hold (crypto and
generated are leaves, ``core`` never imports the app layer, no imports of
``qsc.main``, no module import cycles). Characterisation coverage for the
consensus-critical paths already exists (staking matrix, finality votes, PoS
integration, chain ID). Exit: the test fails if any rule regresses.

**Phase 1 — foundation + settings.**
Move ``misc`` into ``qsc.foundation``, split ``config.py`` into
schema/loader/defaults, add ``Settings`` dataclasses and ``load_settings``.
Keep ``config.user``/``config.dev`` as deprecated properties backed by one
``Settings`` instance. Exit: no module reads YAML directly; tests construct
``Settings`` without touching globals.

**Phase 2 — domain.**
Move blocks, headers, transactions, address states and value types into
``qsc.domain``. Replace ``config`` reads inside them with explicit parameters
(chain ID, unbonding blocks, activation heights). Exit: ``qsc.domain`` imports
only foundation/crypto/generated; a transaction can be constructed, signed and
validated with no database and no global state.

**Phase 3 — storage ports.**
Split ``State`` into ``kv`` + ``mainchain`` + repositories + migrations; add
``StateView``/``StateWriter`` protocols and an in-memory implementation used by
new tests. ``ChainManager`` keeps working through an adapter. Exit: domain and
consensus import no LevelDB symbol; state migrations have their own module.

**Phase 4 — consensus split.**
Explode ``ChainManager`` per the table above; introduce
``consensus.ChainIdentity`` and ``consensus.Activation`` objects, drop the
``chainid`` height getter. Exit: no module above ~600 lines in
``qsc.consensus``; block validation callable as a pure pipeline over
``StateView``.

**Phase 5 — query + rpc.**
Extract ``query`` read models from ``QRLNode``, point the gRPC services at
them, and keep ``QRLNode`` as the lifecycle facade delegating to ``query``.
Move ``misc/grpc_config.py`` into ``rpc``. Exit: no service imports ``QRLNode``;
pagination logic exists once.

**Phase 6 — app + net + mempool.**
Move ``qrlnode``/``miner``/``node``/``cli``/``dashboard``/``daemon`` into
``qsc.app``, ``p2p`` into ``qsc.net``, ``TransactionPool`` into ``qsc.mempool``;
delete ``qsc.core`` and the compatibility shims. Exit: the contracts in this
document are the only allowed edges, and the architecture test enforces the
full matrix.

Enforcement
-----------

* ``tests/test_architecture.py`` parses every module with ``ast`` (no new
  dependency) and asserts (a) the layer contracts listed above and (b) that the
  module graph stays acyclic. Rules are added in the phase that makes them
  true, so the suite never carries a knowingly failing rule.
* When the layout settles, the same contracts can be expressed with
  ``import-linter`` (``[[tool.importlinter.contracts]]`` in ``pyproject.toml``)
  for IDE feedback; the AST test remains the source of truth.
* Review checklist: new code goes into the package that owns the
  responsibility, takes collaborators as arguments, and adds no import that
  points "up" the layer diagram. Public surface changes go through the
  package ``__init__``.

Risks and constraints
---------------------

* **Consensus compatibility.** Moving validation code must not change a single
  acceptance decision; phases 2-4 are refactors guarded by the existing
  staking/finality/PoS/chain-ID tests plus a golden genesis-hash test.
* **On-disk state.** LevelDB keys are part of the deployed contract; moving
  ``State`` keeps key builders byte-identical and migrations versioned.
* **Import path churn.** Protobuf modules, CLI entry points and scripts that
  import ``qsc.core.*`` are public; the shim package absorbs the churn and is
  removed only after a release.
* **Runtime cost.** Extra indirection must not sit on the per-transaction hot
  path; ``StateView`` is a thin protocol implemented by the same objects that
  exist today.
* **One process, one global.** Removing ``config``/``GenesisBlock``/
  ``chainid`` globals is a prerequisite for running two chains (or two nodes in
  tests) in one interpreter; it is why phase 1 comes before the rest.
