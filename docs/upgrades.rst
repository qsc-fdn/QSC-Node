.. _upgrades:

Upgrade and fork activation
===========================

A consensus change that cannot be expressed as "always was true" needs a
schedule: the block height at which every node switches behaviour and, when the
change also alters the on-disk state, the ordered migration that rebuilds that
state. ``qsc.core.upgrades`` owns both halves.

QSC is pre-launch, so the two upgrades that exist today (``chain_id`` and
``bonded_staking``) activate at height 0 and the schedule is genesis-active. The
machinery exists so a live network can announce an upgrade well before its
height and have every node switch at the same block.


The schedule
------------

A schedule is a set of named upgrades with activation heights.:

* ``chain_id`` - sign proposer, attestation and transaction domains with the
  chain ID derived from the genesis block the node loaded, instead of the
  historical hard-coded constant (see :ref:`chain-id`). Configured with
  ``chain_id_activation_height``.
* ``bonded_staking`` - stake, unstake, withdraw, slash and validator
  registration. Configured with ``stake_activation_height`` (part of the dev
  config committed in the state).

Both heights default to ``0``. At startup the node derives the schedule from its
configuration, stores it under the state key ``b'upgrade_schedule'`` the first
time it loads a chain, and compares it on every later load.

The stored copy is the node's witness of the heights it was configured with when
it first saw the chain. It is local metadata and is **not** part of the state
root, so two nodes with different ``config.yml`` values do not produce a
state-root mismatch; instead the node that disagrees refuses to start:

.. code-block:: text

    UpgradeScheduleMismatch: configuration disagrees with the upgrade schedule
    committed on this chain (bonded_staking: chain 500, configuration 0); every
    node must use the same activation heights

That turns a silent fork into a startup error. The node logs the schedule it is
running, including the next activation, on every start::

    Upgrade schedule: bonded_staking@0, chain_id@0 (next: none)

Adding a new upgrade only to this binary is allowed: the stored schedule is
extended with the new name (its height must still be in the future). An upgrade
that is in the stored schedule but unknown to this binary is a startup error,
because the node cannot honour an activation it does not implement.


Adding an upgrade
-----------------

1. Pick a name and add it to ``KNOWN_UPGRADES`` in ``qsc/core/upgrades.py``.
2. Read its height from committed state where possible, and pass it explicitly
   into the validation code instead of reading ``config`` deep in the stack.
3. Add the height to ``configured_schedule()`` and document the config key.
4. Schedule a height in the future on every node, ship the binary, and only then
   let the chain reach the height. Never lower a height below an already
   produced block.
5. If the change also rewrites the state layout, add a migration step (below)
   and gate it on the new upgrade name.


State migrations
----------------

``qsc.core.StateMigration`` defines the migrations, one per target state version,
and ``migration_steps()`` registers them. ``upgrades.run_state_migrations`` walks
them in target-version order at startup, skipping versions the database already
has and skipping a step until the upgrade it is gated on is active. Each step
receives the chain manager, the ``StateMigration`` handle and the version the
database started at.

Registered steps:

====== ================================== ==================================
 Target Name                               Action
====== ================================== ==================================
 2      ``rebuild_supply``                 replay a version-0 database and
                                           verify the emission accounting
 3      ``restore_legacy_coinbase_reward`` credit the reward lost in the
                                           duplicate-coinbase block
====== ================================== ==================================

Rules for a new step:

* deterministic: rebuild from committed blocks or committed balances only, never
  from configuration or wall-clock time;
* idempotent: re-running it must not change balances again, and it must record
  the new version with ``state.put_state_version()`` only after its checks pass;
* verified: a step that cannot prove its result must raise, so the node stops
  instead of serving a state it cannot vouch for.

A failure aborts startup with the block number or the check that failed. The
node does not fall back to the old behaviour, because doing so would build a
different chain from the same blocks.


Operator procedure
------------------

#. Back up ``data/`` and ``finality.json``.
#. Put the same future height in ``config.yml`` on **every** node
   (``chain_id_activation_height`` or ``stake_activation_height``, or the new
   upgrade's key), with a margin of at least a few hundred blocks.
#. Upgrade every node before that height; the node must know the upgrade name.
#. Watch for ``Upgrade schedule:`` at startup and for the migration log lines
   when the height is reached.
#. Never lower an activation height or run a pre-upgrade binary past it: it will
   reject the schedule and refuse to start, which is the intended failure.
