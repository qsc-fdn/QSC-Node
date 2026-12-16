.. _governance:

On-chain governance
===================

The chain carries one small, committed record that can change a handful of
consensus values without a fork: which signature schemes may be used, and what
weight approves the next change. It is deliberately narrow — the node validates
that an update carries enough approval under the rule *already in force* and
that the result is well formed, and never interprets why a change was made.

Section numbers are stable because the node cites them (``policy.py`` §3, §4;
``Transaction`` §5; the read API §6; ``tests/core/test_Policy.py`` §10). Append,
never renumber.

1. Scope
--------

Governed today, in two namespaces:

* ``consensus.signature_schemes`` — ``enabled`` / ``disabled`` per algorithm.
* ``governance.approval`` — the approval rule itself (``rule``).

Both live in one registry, ``policy.NAMESPACES``, which maps a namespace name to
a reader (and, where the record caches the value, an apply hook). Adding a
governed knob later is one entry there — validation, the known-namespace set and
``apply_update`` all read the registry — instead of three code paths that can
disagree. The namespace names are wire vocabulary: renaming one is a format
change, and a node rejects a namespace it does not know rather than ignoring it.

Not governed: rewards, fees, supply, the address format, the state layout, or
anything that would need a state migration. Those are fork territory
(:ref:`upgrades`), and putting them in a record would let a vote silently
redefine them.

2. Participants
---------------

Approval weight is bonded stake, read from the parent state root: a validator
counts when its registry entry's address holds at least ``rule.min_stake``. The
proposer allowlist (``foundation_proposer_addresses``, else
``foundation_addresses``) decides only *who may submit*; an empty allowlist is
the bootstrap rule where any payer may submit and validators still supply the
weight.

3. The record
-------------

One reserved address, ``policy.POLICY_ADDRESS``
(``sha256('QSC-POLICY-REGISTRY')`` before the fork and
``keccak512('QSC-POLICY-REGISTRY')`` from block 3,100), holds a deterministic
protobuf record as a single state-tree leaf, committed verbatim under the
``QSC-POLICY-V1`` version prefix.
 The address is not a spendable account. Absent record means the compiled
defaults, so a chain that never writes policy behaves exactly as before the
feature existed, and clearing the record restores the previous state root.

Entries carry ``namespace``, ``key``, ``value``, ``effective_height``,
``expiry_height`` and the ``tx_hash`` that wrote them. ``revision`` increments on
every applied update.

3.4 Ordering
~~~~~~~~~~~~

The value in force at height *h* is the entry for that ``(namespace, key)`` with
the greatest ``effective_height <= h``; ties are broken by the lexicographically
smallest ``tx_hash``, and an exact tie is rejected when the update is validated so
the rule is total rather than merely deterministic. Two updates may not name the
same ``(namespace, key, height)``, not even in one block.

3.5 Validation
~~~~~~~~~~~~~~

Shape and schedule only, no state: known namespace, known key for that
namespace, a decodable value of at most ``MAX_VALUE_BYTES``, at most
``MAX_CHANGES_PER_UPDATE`` changes, no duplicate key in one update, a description
within ``MAX_DESCRIPTION_BYTES``, and ``effective_height`` at least the required
delay above the current block.

4. Updates
----------

``PolicyUpdateTransaction`` carries the namespace, the changes, the schedule, a
description and detached approvals. Its own signature scheme must be live (§5),
so a retired algorithm cannot rewrite the record.

4.2 Approval digest
~~~~~~~~~~~~~~~~~~~

Every approval signs one digest, framed as::

    H("QSC-POLICY-APPROVAL-V1" || u32(len(chain_id)) || chain_id
      || namespace || 0x00
      || for each change sorted by key: key || 0x00 || u32(len(value)) || value
      || u64(effective_height) || u64(expiry_height))

``H`` is SHA-256 below block 3,100 and legacy Keccak-512 (64 bytes) at and above
it.

Fee, nonce and the paying account are excluded so approvals can be collected
before anyone builds the transaction, and ``chain_id`` prevents cross-chain
replay. ``QSC_governance`` mirrors the framing, and ``tests/codec_vectors.json``
there pins one digest that ``tests/core/test_Policy.py`` asserts, so the tool and
the node cannot drift.

4.3 Approval weight
~~~~~~~~~~~~~~~~~~~

Weight comes from the registry joined with the parent-root stake reader — never
from the transaction's own claims. Duplicate, unregistered, wrongly-typed and
badly-signed approvals are ignored and reported, never counted twice. The update
passes when approved weight is strictly greater than the rule's fraction of total
eligible weight.

4.5 What a block accepts
~~~~~~~~~~~~~~~~~~~~~~~~

A block accepts the update when the shape check passes, the key is not already
scheduled at that height, the proposer is authorised, and the approval weight
clears the rule. Otherwise the transaction is simply invalid, exactly like any
other invalid transaction: there is no partial application and no "rejected but
recorded" state.

4.6 Applying
~~~~~~~~~~~~

``apply_update`` is a pure function of the record plus one update: append to
``scheduled``, promote everything whose height has been reached into ``active``,
drop entries that expired before they could take effect, update the cached
approval rule, and bump ``revision``. ``revert`` restores the exact previous
bytes from a per-transaction undo journal, so a reorg leaves no trace.

5. Signature schemes
--------------------

The retirement path is the reason the record exists. A ``disabled`` entry is in
force from its ``effective_height`` and stops that algorithm authoring anything:
transactions (``Transaction._scheme_allowed``), proposer headers, attestations,
votes and certificates (:ref:`finality`), and new registrations. A scheme with an
activation height in ``slhdsa.SCHEME_ACTIVATION_HEIGHTS`` is refused until that
height even though the node can verify it.

Retiring takes the ordinary delay; re-enabling a retired scheme takes
``POLICY_REENABLE_MIN_DELAY`` (four times as long); a planned sunset is a
``disabled`` entry scheduled at the intended height. Retiring does **not** move
funds or remove validators: balances under a retired scheme are frozen and the
entry stays in the registry, so a retirement is paired with deregistration by the
operator and with migration by holders.

6. Reading it
-------------

The public API exposes the committed record read-only (``PolicyRecord``), so a
wallet can read what is in force, what is scheduled and from which height, and
warn a user before a retirement lands. The API never accepts an update; only a
transaction can write.

7. Delays
---------

``POLICY_MIN_DELAY`` is 10,000 blocks, longer than the operator upgrade window by
design: an update is scheduled far enough ahead that every node can be running
the code that understands it before it takes effect. There is no instant
switch — an instant one would be a griefing weapon — which is why an actively
exploited scheme still has a minimum exposure window.

8. Reversal and freeze
----------------------

A retirement can be reversed, but only slowly (see §5), because the two failure
modes need opposite treatment: if a scheme is merely weak, holders need time to
move; if it is forgeable, the signature no longer distinguishes the owner from an
attacker, so no consensus rule can rescue the balance. Freezing is the honest
default, and rescuing funds is a treasury decision taken off-chain, not a state
migration the record can trigger.

9. Limits
---------

* The record cannot add an algorithm, only retire one. Adding is a code change
  and a fork (:ref:`scheme-adoption`).
* The record cannot change the address format, supply or fee schedule.
* Two thirds of bonded stake is the root of trust: a compromised supermajority
  can already do anything, so the record's safety rests on the delay and on
  approvals being visible, not on a second check.

10. Invariants and tests
------------------------

10.2 What a block accepts
~~~~~~~~~~~~~~~~~~~~~~~~~

``tests/core/test_Policy.py`` pins the boundary cases: a value changes exactly at
``effective_height`` and not one block earlier, the greatest height wins, a
re-enable inside the short window is refused, a retired scheme cannot spend,
sign, be registered or be re-enabled early, and clearing the record restores the
previous root. If a change breaks one of those, it changed consensus, not
governance.
