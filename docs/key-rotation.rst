PQ key lifecycle: rotation and recovery
=======================================

Two very different signature families coexist in QSC, and they have very
different key lifecycles:

* **Stateless** schemes (SLH-DSA, ML-DSA) can sign an unbounded number of
  messages. Their secret key is the whole backup: lose it and the funds are
  gone, leak it and the funds are gone, and no counter has to be tracked.
* **Stateful** schemes (XMSS, XMSS^MT) spend one one-time signature (OTS) per
  signature. A key with tree height ``h`` has exactly ``2 ** h`` signatures,
  and signing twice with the same index leaks the private key.

The lifecycle code in :mod:`qsc.core.key_rotation` reports how much of that
budget is left and produces rotation and recovery plans.

Independent of the signature scheme
-----------------------------------

An address is only an identifier here. The scheme and the signature budget are
properties of the key and are passed in as a :class:`qsc.core.key_rotation.KeyProfile`:

.. code-block:: python

    KeyProfile(scheme='xmss', num_signatures=2 ** 20, address=..., ots_index=...)

``num_signatures=None`` means the scheme is stateless, so there is no budget to
exhaust. A new signature scheme therefore only needs a profile; nothing in this
module branches on address length, address descriptor bits or signature-type
markers.

Profiles can be built from a wallet key (``profile_from_keypair``) or from a
public key (``profile_from_public_key``), which reads the scheme from the key
material. Addresses are never inspected.

.. note::

   Legacy 39-byte XMSS addresses do encode the tree height in their
   descriptor. Transaction validation no longer reads it: the reserved-OTS rule
   in ``Transaction.validate_all`` takes the budget from the sender's public
   key (``profile_from_public_key``), so the verification path depends on the
   key and not on the address format. The public OTS RPC still receives only an
   address and therefore uses
   ``OptimizedAddressState.get_height_from_address`` for descriptor addresses;
   that is the remaining place where an address is interpreted, and it will go
   away with on-chain scheme metadata.

Health states
-------------

``ots_status`` classifies an address:

===============  ==========================================================
State            Meaning
===============  ==========================================================
``ok``           Plenty of usable signatures remain.
``rotate``       Fewer than ``warn_fraction`` (10%) of the usable budget left.
``reserve-only`` The usable band is spent; only the reserved keys remain.
``exhausted``    Every key in the tree has been spent, reserved ones included.
``unbounded``    Stateless scheme: no budget applies.
===============  ==========================================================

The usable band is ``num_signatures - RESERVED_OTS_KEYS``. The reserved keys
exist so that a sweep transaction (``tx_transfer_all``) can still be signed
after ordinary signing has stopped.

Each report contains ``budget``, ``reserved``, ``usable``, ``used``,
``remaining`` and ``remaining_fraction``.

Rotation
--------

``rotation_plan`` turns a status into an ordered procedure:

1. create a replacement address (it does not have to use the same scheme),
2. sweep the balance with ``tx_transfer_all``, which spends one reserved key,
3. move validator and staking identity to the new address,
4. re-create any slave/recovery delegation that pointed at the old address.

For an ``exhausted`` key the plan starts by stating that only a pre-signed
sweep or a previously delegated slave key can still move the funds.

``qrl address_key_health --address <addr>`` prints the same report from a
running node.

Recovery
--------

``recovery_plan`` covers the case where the owner key is already at the edge of
its budget:

* if a sweep transaction was signed in advance, broadcast it;
* otherwise sign a sweep while a reserved key is still unused;
* if a slave key was delegated beforehand, let it sign the sweep.

For stateless schemes there is no OTS state to restore. The practical recovery
policy is a backup of the secret key, or a multisig/guardian arrangement,
because a single key is both necessary and sufficient to move the funds.

This is also why stateful keys should not hold long-lived balances without a
pre-delegated recovery path, and why the wallet keeps a reserved band.

Relation to RFC 10033
---------------------

RFC 10033 treats a stateful signature key as critical state: the signing index
must be durable, must never be reused, and backups must be handled carefully
because restoring an old copy can rewind the index. QSC keeps the index in the
wallet and reconciles it with the on-chain bitfield before signing. Rotation is
the terminating condition that keeps that state bounded: every address has a
finite number of signatures, so an address must eventually be retired rather
than kept alive forever.

Open work
---------

The on-chain account state does not record the signature scheme. Consensus
currently infers what it needs from the address format for legacy XMSS
addresses, and stateless 64-byte addresses need no inference. A fully
scheme-independent account model - a stable account identifier plus an
on-chain scheme/rotation record - is the account-abstraction item in
:ref:`roadmap`.
