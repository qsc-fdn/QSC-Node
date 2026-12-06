.. _chain-id:

Chain identity and the chain-ID fork
====================================

Every signature the node produces is bound to a **chain ID** so that it cannot
be replayed on another network:

.. code-block:: text

   chain_id = genesis_prev_headerhash || genesis_header_hash

The chain ID is part of three signed domains:

* proposer signatures on block headers (``QSC-POS-PROPOSER-V1``),
* PoS attestations and finality votes (``QSC-POS-ATTESTATION-V1``,
  ``QSC-FINALITY-VOTE-V1``),
* transaction and staking-transaction signatures (``QSC-TX-V2``; the staking
  transactions also commit the chain ID in their payload).

Naming the signature scheme
---------------------------

Deriving the scheme from the public-key length (SLH-DSA 64 B; ML-DSA-44/65/87
1312/1952/2592 B) is unambiguous only while no two registered schemes share a
length, so the first scheme to collide would silently change how an
already-signed transaction is checked. Every transaction therefore names its
scheme in ``signature_scheme``, using the ids in
``qsc.crypto.slhdsa.SIGNATURE_TYPES`` (SLH-DSA = 2, ML-DSA-44/65/87 = 3/4/5;
``0`` means unnamed). The id must agree with the public key, and it is appended
to both the signed bytes and the transaction hash, so a signature cannot be
lifted out of one transaction and re-read under another scheme by editing the
field. A named transaction always uses the full ``QSC-TX-V2`` domain, whatever
``tx_signing_domain_enabled`` says on the node, so the id can never go unsigned.
Because the nonce is part of those signed bytes, a client must set it before
signing; the miner never rewrites the nonce of a transaction that names its
scheme.

``pos.SCHEME_TAG_ACTIVATION_HEIGHT`` is ``0``: the rule belongs to the chain
that starts with it. Requiring the tag is a hard fork for wallets — an untagged
transaction is rejected from that height on, and a named one fails on a node
that predates the rule — so it cannot be switched on over a chain whose users
run the old client. A chain generated from height 0 with this constant has no
legacy transaction to be compatible with and no wallet to break, which is why
the two ship together. The constant stays a height gate so the rule can be
re-scheduled deliberately; below it a tag is rejected, which keeps one encoding
per transaction.

The envelope also names its own version (``Transaction.version``, ``1`` from
genesis). It sits in the same signed bytes as the chain ID, type, nonce and
scheme id, and in the transaction hash, so the next envelope change is a version
number a node can accept or reject outright instead of a new field that older
nodes silently ignore. The block header carries a matching ``version`` in
``QSC-HEADER-V2``, together with the proposal ``round``.

Genesis data is release data
----------------------------

Genesis is identified by the compiled-in pin, not by whichever copy of the block
a node happens to hold. Genesis data is not distributed with the node: a data
directory without a genesis file fetches block 0 from a peer (``genesis_peers``,
defaulting to ``peer_list``) and accepts it only when its stored and recomputed
header hash equal the pin, its ``hash_header_prev`` matches
``genesis_prev_headerhash``, and the state root recomputed from the block's own
transactions matches the header. The verified block is cached as
``<qsc_dir>/genesis.pb``, so later starts do not need the network.

Set ``genesis_from_peers: false`` to require a locally supplied file. A
``<qsc_dir>/genesis.pb`` or ``genesis.yml`` provided by the operator is used
when no packaged copy exists and is still subject to the same pin. Test and
benchmark fixtures opt in explicitly through
``GenesisBlock.allow_custom_genesis(True)``.

On mainnet and testnet the loaded genesis must also match the compiled-in
``genesis_header_hashes`` pin. The pin is checked against both the stored header
hash and a recomputation from the header fields, so an edited genesis file or a
peer that serves a different block cannot run as the official network even if
its stored hash field is left unchanged. Tools and benchmarks that need a
different genesis must opt in through ``GenesisBlock.allow_custom_genesis(True)``
and do not claim to be the release network.

Changing the genesis allocation, validator set or emission curve is a new chain,
not a configuration update. It changes the genesis header hash and therefore the
chain ID, which every peer and signed domain verifies.

Where the chain ID comes from
-----------------------------

``genesis_header_hash`` used to be a hard-coded constant in
``qsc/core/config.py`` that had to be edited by hand whenever ``genesis.yml``
changed. When it drifted from the genesis block a node actually loads, the
signed domains stopped committing to the real chain: a signature made on a
different chain that shared the stale constant verified here.

The chain ID is now derived from the genesis block the node loaded
(``qsc.core.chainid``). ``config.genesis_header_hash`` is retained **only** as
the legacy chain ID that pre-fork signatures were made with.

Switching is a consensus change, so it is gated by a height:

``chain_id_activation_height`` (default ``0``)
    Below this height the legacy constant is used for signing and accepted for
    verification, so an upgraded node can replay and serve pre-fork history. At
    and above it only the derived chain ID is signed and accepted.

``0`` means "derived from genesis", which is correct for a **new** network. An
existing network must schedule the switch (see below) — with ``0`` an upgraded
node refuses every block, vote and transaction signed with the legacy constant,
which includes all of its existing history.

At startup the node logs the derived chain ID, the activation height and, when
the compiled-in constant no longer matches the loaded genesis, a warning naming
both IDs. The same values can be printed with::

   PYTHONPATH=src python -c "from qsc.core import chainid; \
       print(chainid.genesis_header_hash().hex()); \
       print(chainid.derived_chain_id().hex()); print(chainid.legacy_chain_id().hex())"

Rollout plan for an existing network
------------------------------------

``chain_id_activation_height`` is a **consensus parameter**: every node must use
the same value, and it must not be lowered below a height that has already been
produced.

#. Pick the fork height ``H``. Use the current tip plus a margin that comfortably
   covers the upgrade of every validator and the finality window, for example
   ``H = current_height + 200`` (about three hours at 60-second blocks, and at
   least two finality windows).
#. Put ``chain_id_activation_height: H`` in ``config.yml`` on **every** node
   (validators, non-voting nodes and archive nodes) and roll out the release
   before the chain reaches ``H``. Below ``H`` the new code behaves exactly like
   the old code for signing and verification, so a partially upgraded network
   keeps producing and finalizing blocks.
#. Upgrade wallets and API clients before ``H``. They sign with the chain ID in
   force at the next block, so after ``H`` they must run the new release.
#. Expect transaction churn at ``H``: transactions signed with the legacy ID
   that are not included before ``H`` no longer verify and are dropped from the
   mempool. Re-create and re-sign them with an upgraded client.
#. Watch the transition in the node log::

       Chain ID (derived from genesis ...): ...
       Chain ID activation height: H

   and confirm that block ``H`` and later finality certificates are accepted on
   every node. A node whose proposer signature fails logs
   ``PoS proposer signature verification failed for block #N (chain ID fork
   height H; see docs/chain-id.rst)``; that means its activation height (or its
   ``genesis.yml``) differs from the rest of the network.
#. Never lower ``chain_id_activation_height`` below an already produced height:
   blocks, votes and transactions at and above ``H`` were signed with the
   derived ID and no longer verify with the legacy one.

Rollback
~~~~~~~~

Before ``H`` the change is inert for new work; reverting the binary is safe.
After ``H`` the chain has derived-ID blocks, so a reverted node stops at
``H - 1`` and partitions. Recover by either upgrading again (keeping the same
``H``) or restoring a snapshot taken before ``H`` and restarting the network
with the old rule set — a decided, coordinated action, never a local one.

Fresh networks and testnets
---------------------------

* New chains keep the default ``chain_id_activation_height: 0``; nothing is
  signed with the legacy constant.
* A testnet or a private chain that was produced before the change (such as a
  ``--qrldir`` long-test node) should set ``chain_id_activation_height`` to a
  height above its tip when it is upgraded, or be re-genesised.
* ``tools/qsc_fastsync.py`` and the network manifest already derive
  ``genesis_header_hash`` from the loaded genesis block, so a manifest pin and a
  node agree on the chain identity they verify.

Tests
-----

``tests/core/test_chainid.py`` covers the derivation, the activation-height
switch, the pre-fork grace window, and that proposer, vote and staking
transaction signatures made with one chain ID do not verify with the other.
