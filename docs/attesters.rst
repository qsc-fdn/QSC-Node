.. _attesters:

Attesters: the two-role model (design draft)
============================================

.. note::

   The registration and the reward rules on this page are in the code. They
   take effect from ``pos.ATTESTER_ONLY_ACTIVATION_HEIGHT``, a protocol constant
   like every other rule that gates block validity. The constant is 0, so the
   change belongs to a chain that starts with it: a chain that already holds
   blocks cannot validate them under the new coinbase rule, and needs a fresh
   genesis. See "Implementation status" at the end for what is done and what is
   not.

   Note on the live chain: the proposer bond is ``pos.min_stake_at(height)``:
   1,000 QSC below height 4,800 and 100,000 QSC from height 4,800. The registry
   holds 1,400 entries: 1,000 free attester slots and 400 bonded validator
   slots. From block 1,460 to block 2,419 a free attester had to hold 50 QSC of
   its own stake; from block 2,420 (``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``)
   that rule ends, so an ordinary user can register and be drawn again.

One gate, ``pos.min_stake_at(height)``, controls both roles: a validator can
propose a block and sign finality votes only if it holds that stake. A new
address cannot get the bond at the start of the chain, so it cannot join the
finality set at all. The chain then has no way to grow its attester base.

This draft splits the two roles:

* **Proposer**: must hold at least ``pos.min_stake_at(height)`` (100,000 QSC
  from height 4,800). It proposes blocks and signs finality votes with full
  stake weight.
* **Attester**: needs no stake. It registers an attester key and signs finality
  votes with zero weight. Its vote is a signal, not a quorum vote.

A staked address is a proposer. An unstaked address is an attester. No address
is both, and no new transaction type is needed to move between the roles.


Roles
-----

.. list-table::
   :header-rows: 1

   * - Action
     - Proposer (stake >= min_stake_at(height))
     - Attester (stake < min_stake_at(height))
   * - Register a key
     - yes, with the registration bond
     - yes, no stake from block 2,420 (50 QSC of its own stake from 1,460 to
       2,419), while free slots remain
   * - Propose a block
     - yes
     - no
   * - Sign finality votes
     - yes, weight = stake
     - yes, weight = 0
   * - Count toward the 2/3 quorum
     - yes
     - no
   * - Earn the attester pool
     - yes, by stake
     - yes, an equal share of the unstaked slice

Registration
------------

``RegisterValidatorTransaction`` gets one new field,
``RegisterValidator.attester_only`` (protobuf field 3, default ``false``). The
registry entry gets a matching field, ``ValidatorRegistryEntry.attester_only``
(protobuf field 8: fields 6 and 7 already carry ``deregistered_height`` and
``last_penalized_height``).

* ``attester_only = false`` keeps today's rule: the sender pays
  ``pos.REGISTRATION_BOND`` and the bond moves to its staked balance.
* ``attester_only = true``: the sender pays no registration bond. From block
  1,460 to block 2,419 it must already hold ``pos.ATTESTER_MIN_STAKE``
  (50 QSC) in its staked balance; from block 2,420
  (``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``) it needs no stake, and below
  block 1,460 the old rule stays. The transaction is refused when the number of
  bond-free entries is already ``pos.MAX_FREE_ATTESTERS`` (1,000). A full tier
  is a hard rejection, not a silent skip, so the sender keeps its nonce.
* **The stake check is for one range only.** ``pos.attester_stake_required``
  is true from ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` (1,460) until
  ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT`` (2,420). In that range an
  attester must hold ``pos.ATTESTER_MIN_STAKE`` of its own, because a key with
  no coin must not fill the tier and earn from it. From block 2,420 the check
  ends: an ordinary user holds no QSC, so a key joins and is drawn with no
  stake. It needs no spendable balance beyond the zero registration fee in
  either case.
* The sender must still sign the registration with the key it registers
  (``addr_from == address_from_pk(PK)``), so the earning address is bound to the
  attester key. No other binding is added, and the address may not exist in
  state yet.
* The existing rules still apply: one registration per address, a chain-wide
  unique ``key_id``, an active signature scheme, and the
  ``pos.MAX_VALIDATORS`` cap on the whole registry.
* The tier is open: a key joins on its own signature. It needs no
  registration bond, no voucher and no deposit. It holds
  ``pos.ATTESTER_MIN_STAKE`` of its own only from block 1,460 to block 2,419;
  from block 2,420 it needs no stake. The cap and the one-IP rule bound it.
  See *What bounds the tier* below.
* Free transactions are capped at ``pos.MAX_FREE_TXS_PER_BLOCK`` (2) per block,
  so filling 1,000 slots takes at least 500 blocks, about eight hours.

One IP, one node
----------------

A registration may claim the public P2P address the node runs on:
``RegisterValidator.ip`` (protobuf field 4, 4 bytes for IPv4 or 16 for IPv6),
stored as ``ValidatorRegistryEntry.ip`` (field 9). The rule is one node per
address, for both tiers:

* a registration that claims an address an **active** entry already holds is
  rejected (``ip already registered``);
* a voluntary exit sets ``deregistered_height`` and returns the address to the
  pool, so a host that left can come back under a new key;
* a slashed entry keeps its address, so a key that was caught cannot free the
  address for its own return;
* an empty ``ip`` claims nothing and never conflicts. The genesis validators
  hold no IP, and a node behind NAT with no public address leaves it empty.

The address is a **claim**, not a proof: the chain does not see the network, so
nothing checks that the node really answers there. What consensus enforces is
uniqueness, which is enough to stop one host from running a validator and the
free attester keys behind one address. A host with several real addresses can
still run several nodes, one per address; that is the limit of this rule.

The claim also lets a new node join with no edit on the nodes that already run.
A node with ``p2p_pq_trust_registry_claims`` set to ``true`` accepts a peer whose
source address an active registry entry claims. The claim authenticates the
connection only: a vote still counts by stake, so an attester still carries zero
weight. A node behind NAT claims no address and still needs a pinned identity.

Joining the live chain
----------------------

One command joins the mainnet as a free attester:

.. code-block:: sh

    qsc-run-node --role attester --register

No coin is needed. With no ``--peer`` the command uses the mainnet seeds, trusts
their P2P identities, imports the state snapshot at the built-in checkpoint
(block 2,315) and follows the chain from there. On ``--register`` the node finds
its public address itself (``QSC_PUBLIC_IP`` overrides it), claims that address
in the registration and starts. The seeds then accept its P2P identity through
the on-chain claim, so no peer needs an edit. A follower has no key and no
claim, so its printed identity still goes under ``p2p_pq_trusted_identities`` on
the peers. See :ref:`usage` for the validator two-step command.

What bounds the tier
--------------------

A free key that is free to multiply is not a size limit. Three rules bound it,
and every node checks them the same way.

**The cap.** ``pos.MAX_FREE_ATTESTERS`` (1,000) limits the entries below the
bond. A full tier is a hard rejection, not a silent skip, so the sender keeps
its nonce.

**A slot comes back.** The cap counts active entries, so the tier cannot be
filled for good by keys that left. A slashed key frees its slot at once, and a
voluntary exit frees it at the exit height. The entry itself stays in the
registry, so neither key can register again. A key whose stake now meets the
bond is a proposer, so it holds no slot either. A bonded validator that loses
its bond to a liveness charge is deregistered by that block; see *Bonded
validators* under *Eviction: a key that stops signing*.

**One IP, one node.** A registration may claim the address its node runs on, and
a second active entry on that address is rejected at either tier. See *One IP,
one node* above.

**A small slice.** The attester share is 25% of the attester pool, that is 5% of
the block reward, split equally among the keys that sign. So 1 key and 20 keys
on one host pay that host about the same total: the same 5% can only be split,
never grown. The whole tier together buys no more than 5% of the reward.

**Only a drawn committee earns.** The tier holds many more keys than an epoch
pays. Each epoch draws ``pos.ATTESTER_COMMITTEE_SIZE`` (64) keys from the active
entries with the committed epoch seed, and only those keys sign and share the
slice. A key is drawn about once every ``tier / 64`` epochs: with 1,000 keys
registered, about once every 16 epochs, or three days.

The tier needs no voucher. An earlier plan asked a bonded validator to back each
attester, with a deposit on the second slot of one voucher. That rule is gone:
a new user must be able to join alone, with no coin and no help. The registry
entry still has the ``voucher_key_id`` and ``deposit`` fields, so older entries
and blocks parse, but a new registration sets neither. An entry that still holds
a deposit gets it back at a voluntary exit.

Promotion and demotion
----------------------

The proposer set is still ``validator_registry.to_validators(..., min_stake=
pos.min_stake_at(height))``. Membership follows the stake, not the flag.
Below height 4,800 the bond is 1,000 QSC; from height 4,800 it is 100,000 QSC:

* An attester that reaches the bond joins the proposer set at the next height.
  It needs no new transaction and no registry change. Its pay is not
  spendable, so the stake comes from the pending pool: the coinbase stakes the
  whole pool on the block where it reaches the bond. It leaves the attester
  pay list because its stake is now at or above the minimum, and it holds no
  free attester slot any more.
* A proposer that unstakes below the bond leaves the proposer set and becomes
  eligible for the attester share, with no new registration. It paid a bond
  before, so it does not consume a free slot, and its pay is credited to the
  pending pool until the bond is met again.

``attester_only`` therefore records *how* an entry joined (with or without a
bond). It is not the eligibility rule. Eligibility is read from the state
before the parent -- the certificate is verified against the parent's
``prev_headerhash`` -- so every node computes the same set.

Eviction: a key that stops signing
-----------------------------------

A key that is registered and never signs is of no use to the chain, and before
height 1,200 it kept its slot forever. From block 1,200
(``pos.EVICTION_ACTIVATION_HEIGHT``) the chain removes it by itself. No
transaction and no operator action is involved.

One block is one drawn slot. A block carries the certificate of its parent, so
the draw for the parent height says which keys were expected to sign and the
certificate says which did. Every block counts one signed or one missed slot for
each drawn free attester, in two counters on the registry entry
(``attester_signed`` and ``attester_missed``).

A window is ``pos.ATTESTER_EVICTION_WINDOW_BLOCKS`` (35 epochs, about a week at
60 s blocks). The counters cover one window and are judged when the window rolls
over, so a short outage costs nothing: a key that signs for most of the window
ends the window with a few misses, far below the limit. When the window closes a
key is removed if it missed ``pos.ATTESTER_EVICTION_MISS_BPS`` (90%) of its drawn
slots. At least ``pos.ATTESTER_EVICTION_MIN_SLOTS`` (10) slots must have been
counted, so a key that was rarely drawn is not judged on one bad block.

The removal is an exit, not a slash: the block that judges the window sets
``deregistered_height`` to its own height, so the key leaves the tier at once
with no 288-block delay. Its slot returns to the pool, its IP is free for a new
key, and the entry stays as a tombstone, so the key itself cannot rejoin. Only a
free attester is counted; a bonded validator is charged through
``PenalizeLiveness`` instead.

The same fork covers a bonded validator. A liveness charge burns 10% of the
height-aware bond per miss (100 QSC below height 4,800, 10,000 QSC from height
4,800). When a charge takes the stake below the 50% eviction buffer
(``pos.LIVENESS_EVICTION_BUFFER_BPS`` = 5000; 500 QSC below 4,800 and 50,000 QSC
from 4,800), the key leaves the proposer set. From block 1,200 that same block
also sets ``deregistered_height`` and the key is deregistered: it is out of the
registry for good and its IP is free. A voluntary unstake is not an eviction.
It keeps the entry and may restake.

Three things follow from this rule:

* A key that goes offline is removed at the next window boundary, so the delay
  after the last missed slot is up to one window.
* The counters start at block 1,200, so the first window closes at height 10,080
  and no attester can be removed before then.
* The rule is a hard fork. Every node must run a binary with it before block
  1,200, or the state roots split at that block.

Finality weight
---------------

Attester votes carry zero weight. Today ``ChainManager._certificate_signers``
gives weight to every entry with ``stake > 0``, which includes a key below the
bond, so that check has to become ``stake >= pos.MIN_STAKE``.
``FinalityManager._stake_weights`` already keeps only keys at or above
``pos.MIN_STAKE``. With that one change, the attester tier changes no quorum
number:

* The 2/3 threshold is still two thirds of the bonded stake.
* The committee draw is still stake-weighted over the bonded set, so an
  attester never takes a committee slot and never weakens the sample.
* An attester signature cannot make a block final, and cannot block it either.
  If every attester is offline, finality works as it does today.

Zero weight is deliberate: an unstaked key must not be able to move finality,
because the tier is free.

Attester signatures in the certificate
--------------------------------------

The certificate that a block carries for its parent is the record of who
signed the parent. The attester share is paid from the signers of that
certificate, so the record must include the attesters. Two signed lists keep the
quorum clean:

* ``FinalityCertificate.signers`` (field 4): the bonded quorum, unchanged.
* ``FinalityCertificate.attesters`` (field 5): the unstaked signers, new. Each
  entry is a ``CertificateSigner`` (``key_id``, ``signature``).

Both lists sign the same message, ``QSC-FINALITY-VOTE-V1 || chain_id || height
|| headerhash``, so an attester uses the same finality key file and the same
vote code path as a proposer. The lists are disjoint.

``CERTIFICATE_VERSION`` stays 1. The field is additive and the encoder writes it
only when the list is not empty, so a certificate with no attester signature is
byte-identical to one built before this rule. An old node re-encodes the parsed
message without field 5, the canonical-bytes check fails, and it rejects the
certificate. That is the hard fork, and it needs no version bump: a node that
does not know the field cannot read the certificate or the coinbase it pays.
The attester list is also refused below
``pos.ATTESTER_ONLY_ACTIVATION_HEIGHT``, so a node cannot list one early.

A certificate is valid with an empty attester list. A certificate is invalid
when an attester entry is:

* not in the registry at the state before the parent, slashed, or deregistered
  at that height,
* holding stake at or above ``pos.MIN_STAKE`` at the state before the parent,
  which makes it a proposer and no longer an attester (the ``attester_only``
  flag is not checked: a demoted proposer is eligible too),
* also present in ``signers``,
* a duplicate ``key_id``,
* more than ``pos.MAX_ATTESTER_SIGNERS`` in total, or
* signed with an invalid signature or the wrong algorithm.

These checks belong in ``finality.verify_certificate`` and run in the same pass
as the quorum check, so a block with a bad attester list is invalid, not merely
unpaid.

Reward split
------------

The block reward keeps its current shape, with one extra division of the
attester pool:

* ``attester_pool = reward_total * pos.ATTESTER_FRACTION_BPS // 10000``
  (20% of the reward, unchanged).
* ``stake_pool = attester_pool - attester_slice``, split by stake over the
  bonded set with the existing ``pos.attester_distribution``. Delegation and
  Mode-2 auto-stake apply to this part as today.
* ``attester_slice = attester_pool * pos.ATTESTER_ONLY_SHARE_BPS // 10000``
  (25% of the pool, 5% of the reward), split **equally** over the distinct
  eligible attesters in this block's certificate.
* Before ``pos.PARAMETER_FIX_ACTIVATION_HEIGHT`` (6,000) the historical rule
  stays: with no eligible attester the 5% slice becomes proposer credit. From
  height 6,000, if the certificate has no eligible attester,
  ``attester_slice = 0`` and the whole pool goes to the bonded set; the
  proposer does not keep the slice on its own.
* Division dust (fewer than one unit per signer) goes to the proposer credit.

Equal shares are the only fair split without stake. The epoch draw is what
bounds the sybil gain: an operator that registers many keys gains no more than
the 64 seats one epoch hands out, and each seat pays 1/64 of a 5% slice.

From ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` (1,460) the attester share is
paid to the spendable balance (``payout = share, stake = 0``); it no longer
auto-stakes into the pending pool. Below height 1,460 it accrued in
``pending_reward`` and auto-staked at the bond.
* ``eligible_attesters`` stops listing the key, so the certificate no longer
  pays it an attester slice. From then on the key earns by stake, like any
  bonded validator, and its bonded share is paid to its spendable balance.

Nothing is registered again and no coin is moved by hand. The ``attester_only``
flag on the entry is history, not the role: the role follows the stake at every
height. A promoted key also holds no free slot in ``MAX_FREE_ATTESTERS``, so a
new free key can take its place.

The node still has to be ready to propose. It needs ``pos_proposer_key`` and
``pos_proposer_id`` set to the same key, and ``mining_enabled`` on, before the
pool reaches the bond. Until then the key is never selected, so enabling the
proposer path early costs nothing. A node without them keeps its registry slot
and its stake, but passes every proposal turn to the next round.

The split is a pure function of the state before the parent (registry, stake,
pending rewards) and the certificate in the same block. A validator recomputes
it and rejects a coinbase that pays a different list or stakes another amount,
so the proposer and every validating node derive the same ``stake``. Nothing
depends on local vote state.

Sizing, with a 10.2 QSC block reward and 60-second blocks:

.. list-table::
   :header-rows: 1

   * - Attesters paid
     - Share per block
     - Blocks to 1,000 QSC
     - Time to 1,000 QSC
   * - 1
     - 0.51 QSC
     - about 2,000
     - about 1.4 days
   * - 8
     - 0.064 QSC
     - about 15,700
     - about 11 days
   * - 64
     - 0.008 QSC
     - about 125,000
     - about 87 days

An attester earns this while it signs. From block 1,460 its share is paid to
its spendable balance, so a reward alone never stakes the key into the
proposer set: the key must stake on purpose. Below that height the share
accrued in the pending pool and auto-staked at the then-current bond. The slice size is a
design parameter: raise ``ATTESTER_ONLY_SHARE_BPS`` to bootstrap faster, at the
cost of the bonded pool.

Censorship
----------

The proposer builds the certificate from the votes it holds, so it can leave an
attester out. The cost is bounded, not zero:

* Omitting one signer raises the share of the others; the proposer gains
  nothing while at least one attester remains in the list.
* Omitting every attester returns the slice to the bonded set, of which the
  proposer keeps only its stake share.
* The attester loses one block of pay, and the next proposer pays for the same
  vote that is still in its vote table.

A stronger rule needs a penalty, and a zero-weight key cannot be penalised. This
draft accepts the bounded loss and documents it.

Build and validation order
--------------------------

Payout now depends on the certificate, so the proposer must build the
certificate first:

1. ``Miner.create_block`` collects the parent certificate with
   ``_certificate_for(last_block)``.
2. It reads the attester list from that certificate and computes the coinbase.
3. It creates the block, sets ``pos_certificate`` and the certificate digest,
   then hashes and signs the header.

Today the coinbase is built first (``Miner.create_block``, around the
``coinbase_rewards`` call) and the certificate later (``_certificate_for``,
around the ``pos_certificate`` write). The two blocks of code must swap places.
No other result changes.

Validation already reads the certificate first: ``Block.validate`` calls
``validate_pos_certificate`` (line ~294) before
``validate_coinbase_rewards`` (line ~372).
``ChainManager.validate_coinbase_rewards`` gains the decoded certificate, or
reads ``block.pbdata.pos_certificate`` and decodes it again. The decoded value
is preferred, so one block is decoded once.

Constants
---------

New protocol constants in ``qsc.core.pos``. They gate block validity, so they
are not local settings:

.. list-table::
   :header-rows: 1

   * - Name
     - Value
     - Meaning
   * - ``min_stake_at(height)``
     - 1,000 QSC below 4,800; 100,000 QSC from 4,800
     - the proposer gate
   * - ``MAX_FREE_ATTESTERS``
     - 1,000
     - bond-free registry entries
   * - ``ATTESTER_COMMITTEE_SIZE``
     - 64
     - attesters drawn per epoch
   * - ``ATTESTER_DRAW_ACTIVATION_HEIGHT``
     - 0
     - height from which the draw applies
   * - ``MAX_ATTESTER_SIGNERS``
     - 64
     - attester entries in one certificate
   * - ``ATTESTER_ONLY_SHARE_BPS``
     - 2500
     - share of the attester pool paid to unstaked signers
   * - ``ATTESTER_ONLY_ACTIVATION_HEIGHT``
     - 0
     - height from which all of the above apply
   * - ``ATTESTER_VOTE_GRACE``
     - 1.5 s
     - how long a proposer waits for attester votes (local timing, not
       consensus)

The certificate version changes at the same height, so the fork height covers
the registry rule, the certificate shape, the coinbase rule and the finality
weight rule. Before it, the chain behaves exactly as today.

Implementation status
---------------------

Done, in the code:

* ``qsc.proto``: ``RegisterValidator.attester_only`` (field 3),
  ``ValidatorRegistryEntry.attester_only`` (field 8) and
  ``FinalityCertificate.attesters`` (field 5). The generated modules are rebuilt.
* ``pos``: ``ATTESTER_ONLY_ACTIVATION_HEIGHT`` (0), ``MAX_FREE_ATTESTERS``
  (1,000), ``ATTESTER_COMMITTEE_SIZE`` (64),
  ``ATTESTER_DRAW_ACTIVATION_HEIGHT``, ``MAX_ATTESTER_SIGNERS`` (64),
  ``ATTESTER_ONLY_SHARE_BPS`` (2500), ``attester_epoch_start``,
  ``attester_committee``, ``attester_only_split`` and
  ``attester_only_distribution``.
* ``ChainManager.attester_committee``: the epoch draw. It reads the registry and
  stakes at the epoch anchor and the seed from ``epoch_seed_for``, so the set is
  the same for the whole epoch on every node. ``attester_addresses`` and the
  certificate check both use it, and ``finality.build_certificate`` leaves out a
  free key that was not drawn.
* ``RegisterValidatorTransaction``: the flag is signed and copied to the entry,
  the bond and the balance check are skipped, and a full tier is a hard
  rejection.
* ``validator_registry``: ``add_entry(..., attester_only=...)`` and
  ``count_free_attesters``.
* ``finality``: the encoder and the decoder carry the attester list, a signer
  below ``pos.MIN_STAKE`` goes to that list, ``verify_certificate`` checks it
  strictly and keeps it out of the quorum, and ``committee_applies`` counts the
  bonded set only.
* ``ChainManager``: ``_certificate_signers`` weighs only ``stake >= pos.MIN_STAKE``;
  ``eligible_attesters``, ``attester_addresses`` and
  ``expected_coinbase_rewards`` give the miner and the validator one derivation.
* ``Miner.create_block``: the certificate is built before the coinbase.
* ``cli``: ``tx_register_validator --attester [--ip <address>]``. The signer
  name comes from the ``key_id`` field of the key file; ``--key-id`` overrides
  it, and the fallback is ``validator-<address prefix>``.
* The IP claim: the field is signed, a duplicate active address is rejected on
  both tiers, and a voluntary exit frees it.
* The registry entry fields 10 to 12 (``voucher_key_id``, ``deposit``,
  ``deposit_refunded``) stay, so older state parses. No new registration sets
  them, and the exit still refunds a deposit an older entry holds.
* The reward rule: from block 1,460 ``attester_only_distribution`` pays the
  share to the spendable balance; below it the share accrues in the pending
  pool and auto-stakes at the bond. ``count_free_attesters`` takes a stake
  lookup and the block height, so a promoted, exited or slashed key frees its
  free slot.
* The free-join fork: ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT`` (2,420) and
  ``pos.attester_stake_required`` end the 50 QSC check at block 2,420, in both
  ``RegisterValidatorTransaction`` and ``ChainManager.eligible_attesters``.
  The chain-history rules also hold: blocks below
  ``pos.AUDIT_FIX_ACTIVATION_HEIGHT`` use the old eligible set, and transactions
  below ``LEGACY_PAYLOAD_FORK_HEIGHT`` (1,200) may use an older registration
  payload form.
* The join path: ``qsc-run-node`` defaults to the mainnet seeds (built-in
  addresses, P2P identities and the checkpoint at block 2,315), finds the
  public address on its own, sets ``p2p_pq_trust_registry_claims``, and reuses
  the latest home for the role when ``--name`` is left out.
  ``P2PFactory.pq_trusted_by_registry_claim`` and the handshake in
  ``p2pprotocol`` accept a peer whose source address an active registry entry
  claims. A finality keyring file is optional: the ``FinalityManager`` builds
  its keyring from the on-chain registry.
* Tests: zero-balance registration with no voucher, several keys joining
  alone, the refund of a stored deposit at exit, the tier cap, the signed
  flag, the reach of the IP rule, the split, the certificate list, and an
  attester that registers with no coin and is paid.

Timing limit. A block pays the attesters listed in the certificate it
carries, so an attester is paid only if its vote reaches the proposer before
the proposal. A proposer whose own stake already meets the quorum would certify
the moment it sees the parent, so it waits ``pos.ATTESTER_VOTE_GRACE`` (1.5 s)
for attester votes. Two consequences: a vote that arrives late is paid by no
block, and a registered attester that is down adds up to 1.5 s to every block.

Not done:

* An attester vote is dropped above ``CERTIFICATE_COMMITTEE_THRESHOLD`` bonded
  validators, because a committee slot is drawn by stake only. The tier pays
  nothing once the bonded set passes 100, so a separate attester sample is
  needed before then.
* No slashing charge applies to an attester: a zero-weight key cannot be
  slashed. Liveness is handled by eviction instead (see *Eviction: a key that
  stops signing*).
* The 1,000 free slots are first come, first served, and 64 of them are drawn
  each epoch. See Open questions.

Open questions
--------------

* **Slots can still be taken.** A stranger can fill all 1,000 slots with keys it
  controls; the epoch draw bounds the loss to 5% of the reward, because only 64
  seats are paid. A voucher rule would tie each slot to a bonded validator, but
  it also keeps a new user out when no one vouches, so it was dropped.
* **Eviction is judged per window.** A key is removed when a window closes, not
  at the first missed block after the limit, because a sliding window would need
  a history of every height. The price is a delay of up to one window.
* **Certificate size.** 64 attester signatures add 158,094 B per block with
  ML-DSA-44 and 1,937,404 B with SLH-DSA. Combined with 100 ML-DSA-44 signers
  the certificate is 398,754 B; with 100 SLH-DSA signers and 64 SLH-DSA
  attesters it is 4,888,090 B. From ``pos.PARAMETER_FIX_ACTIVATION_HEIGHT``
  (6,000) a certificate above ``pos.MAX_CERTIFICATE_BYTES`` (1 MiB) is
  rejected, so use ML-DSA-44 for committee keys.
* **Slice size.** 25% of the attester pool is a starting point, not a measured
  optimum. It trades boot speed for the bonded reward.
* **No slash.** An attester that signs nothing loses the pay it did not earn and
  then its slot. A zero-weight key cannot be slashed, so the tier stays
  advisory.


Alternatives: DPoS, and a staged rollout
----------------------------------------

Delegated proof of stake (DPoS) is the mature answer to the same question this
draft asks: how does a person with no capital join block production? Holders
vote stake for a small set of producers, and those producers take turns to
propose and to finalise. It has run in production since 2014, so its failure
modes are known: vote buying, cartels, exchange-held stake that votes without
its owners, low turnout, and a producer set that can censor an address.

The two models differ in where power sits:

.. list-table::
   :header-rows: 1

   * - Question
     - DPoS
     - BDPoS
   * - Who proposes a block
     - A small elected producer set
     - Anyone that holds the bond, no election
   * - How a newcomer joins
     - Wins votes from holders
     - Posts the registration bond (100,000 QSC from height 4,800), while slots remain
   * - What a vote is worth
     - 1 token = 1 vote, it elects and removes
     - Zero. An attester vote is a signal
   * - Control over a bad producer
     - Voted out at the next election
     - Slashed. Attesters cannot be slashed
   * - Reward flow
     - Producers pay voters
     - Bonded validators pay the unstaked signers
   * - Certificate size
     - About 21 to 101 signatures
     - Up to 64 attester signatures

**Where DPoS is better.** It is proven, and it gives a no-capital person a real
role, not a signal. It also fits large post-quantum signatures: a certificate
carries one signature per signer, so a fixed producer set keeps every block
small, while a stake-weighted draw over up to 1,024 validators does not.

**Where it is not free.** It changes who controls the chain. Today QSC is
permissionless: pay the bond and propose. DPoS makes production a seat that
holders give and take away. That is a governance change, and it needs a larger
fork: a vote transaction, a vote tally in state, an epoch boundary, a producer
schedule, a new certificate version and a liveness rule for too few producers.

Staged rollout
~~~~~~~~~~~~~~

The staged plan is the right shape. Full DPoS at genesis is weak: with few
holders, a small group decides the first election, and the result looks like a
founder committee with extra steps. So run a narrow rule first and widen it
later, in two phases:

* **Phase 0, genesis to the election height.** Today's rule: any bonded key
  proposes, the quorum is 2/3 of bonded stake, certificate version 1. The
  attester tier from this draft can run here, at zero weight.
* **Phase 1, from a new ``pos.ELECTION_ACTIVATION_HEIGHT``.** Holders elect a
  committee of about 21 keys from delegation weight. That committee signs
  finality only; block production stays permissionless. Certificate version 2
  carries the elected set.
* **Phase 2, from a new ``pos.DPOS_ACTIVATION_HEIGHT``.** The elected producers
  propose and finalise, with 2/3+1 of the elected set. Certificate version 3.

Neither constant exists in ``pos.py`` today, and no election phase is
implemented. Stake delegation is: a holder can back a validator and add to its
weight, but nothing in the chain elects a producer set. Add the constants, the
vote transaction and the committed tally with phase 1, not before.

**Do not make the switch automatic on a condition.** "Stable and mature" has no
on-chain definition. A rule such as "switch when 60% of stake votes" can fire
at a bad moment, and the switch becomes a thing an attacker can steer. Use a
fixed height, written in ``pos.py`` and published before launch, like every
other rule that gates block validity. Publish the entry criteria as text --
share of stake that votes, number of independent operators, miss rate -- so
operators know what to aim for, but keep the trigger a constant.

Two rules for the staged plan:

1. Decide at genesis what is hard to change later: epoch length, committee
   size, vote transaction format, and how a vote locks against unstaking.
2. One switch per phase, and test both sides of it. A codebase with two
   consensus rules in it is where bugs live; the attester tier already adds
   one version switch.


Security review
---------------

This section reviews the finality rules that both the attester tier and the
DPoS phases depend on. It comes from reading the code; no exploit was run.

What already holds, and must not be weakened:

* The quorum is 2/3 of bonded stake, counted in stake, never in keys. A
  validator that splits its bond over many keys gains nothing.
* Above ``pos.CERTIFICATE_COMMITTEE_THRESHOLD`` (100) registered validators, a
  committee of ``pos.CERTIFICATE_COMMITTEE_SIZE`` (100) slots is drawn by stake
  weight, and the quorum is counted in slots. A signature from outside the
  committee makes the certificate invalid, not merely unpaid.
* A certificate carries at most ``MAX_CERTIFICATE_SIGNERS`` (4,096) signers.
* Two votes for one height with different hashes are proved by the two
  signatures, and cost 100% of bonded and unbonding stake.
* A branch at or below the finalized height is refused. Checkpoints fail
  closed. Unbonding is 20,160 blocks, so stake cannot move quickly to change a
  vote.

Open findings:

1. **The committee seed was the block's own hash.** The proposer chooses that
   hash, so it could retry the draw until the committee favoured it: at half
   the stake, one draw almost never reaches two thirds of the slots, but many
   tries do, and each try costs one fee. This lowers the real threshold from
   67% of stake to about half, for whoever proposes blocks.
   *Status: fixed.* ``committee_draws`` now seeds with the ancestor hash (the
   hash the certified block builds on), and ``COMMITTEE_DOMAIN`` is version 2.
   Both forks at one height draw the same committee; the vote message still
   binds the hash. This is a consensus change: every node must run it before
   the registry reaches 100 entries.
2. **The exposure starts above 100 validators.** Below the threshold the whole
   set certifies and there is no draw to bias. Both plans grow the set past
   that line, so fix and test the seed first, as above.
3. **DPoS lowers the price of capture.** An elected set of 21 is a known list.
   Bribing 14 named producers is cheaper than buying stake, and it leaves no
   on-chain evidence. A sortition draw is not known in advance, so a briber
   must pay almost everyone. This is the strongest security argument against
   phase 2.
4. **An election needs vote state; sortition needs none.** The committee at
   height H must be computed the same way by every node that syncs, on any
   branch. A draw from committed state does that for free. An election needs a
   frozen tally per epoch, committed or recomputable, and a rule for what a
   reorg across an epoch boundary does to it. This is new consensus state and a
   new source of disagreement.
5. **Phase 2 can start a captured chain.** A fixed height is right for
   predictability, but the height can land while one party still holds most
   stake, and no rule prevents that. Publish the height early, and publish the
   independent-operator count that operators should reach before it.
6. **The certificate digest tag is fixed.** A header commits
   ``H('QSC-POS-CERT-V1' + certificate)``, with ``H`` switching from SHA-256 to
   legacy Keccak-512 at block 3,100. Certificates at version 2 and 3
   would still be committed under a tag that says V1. Bump or rename the tag
   with the certificate version.
7. **Liveness.** 67 of 100 drawn slots must sign, so a third of the drawn
   members offline stalls finality at that height; the draw is redone for the
   next one. An elected set of 21 has the same shape, with 14 of 21. Fewer
   members means a cheaper outage attack, but a paid, stable set means fewer
   outages. Measure both before phase 2.

A rule that holds across all phases: the reward split and the certificate must
be read from the same object by every node. ``Block.validate`` checks the
certificate before the coinbase for this reason, and any new certificate
version must keep that order.
