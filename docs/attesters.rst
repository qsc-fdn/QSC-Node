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

Today one gate, ``pos.MIN_STAKE`` (1,000 QSC), controls both roles: a validator
can propose a block and sign finality votes only if it holds that stake. A new
address cannot get 1,000 QSC at the start of the chain, so it cannot join the
finality set at all. The chain then has no way to grow its attester base.

This draft splits the two roles:

* **Proposer**: must hold at least ``pos.MIN_STAKE``. It proposes blocks and
  signs finality votes with full stake weight.
* **Attester**: needs no stake. It registers an attester key and signs finality
  votes with zero weight. Its vote is a signal, not a quorum vote.

A staked address is a proposer. An unstaked address is an attester. No address
is both, and no new transaction type is needed to move between the roles.


Roles
-----

.. list-table::
   :header-rows: 1

   * - Action
     - Proposer (stake >= 1,000 QSC)
     - Attester (stake = 0)
   * - Register a key
     - yes, with the registration bond
     - yes, with no bond, while free slots remain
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
* ``attester_only = true``: the sender pays no bond and its staked balance does
  not change. The transaction is refused when the number of bond-free entries
  is already ``pos.MAX_FREE_ATTESTERS`` (64). A full tier is a hard rejection,
  not a silent skip, so the sender keeps its nonce.
* **A zero-balance address can register.** With ``attester_only = true`` the
  bond check is skipped entirely: the sender needs no spendable balance, no
  staked balance and no earlier transaction. Today
  ``RegisterValidatorTransaction._validate_extended`` refuses the sender when
  its balance is below ``pos.REGISTRATION_BOND``; for an attester that check
  must not run. The registration fee is already zero for this kind, so a
  sender with no coins can send it.
* The sender must still sign the registration with the key it registers
  (``addr_from == address_from_pk(PK)``), so the earning address is bound to the
  attester key. No other binding is added, and the address may not exist in
  state yet.
* The existing rules still apply: one registration per address, a chain-wide
  unique ``key_id``, an active signature scheme, and the
  ``pos.MAX_VALIDATORS`` cap on the whole registry.
* The tier is free, so its size is not the only anti-sybil limit: a bond-free
  key must name a bonded validator that vouches for it, and the first slot of
  that voucher is free while each later one holds a deposit. See *Vouchers and
  deposits* below.
* Free transactions are capped at ``pos.MAX_FREE_TXS_PER_BLOCK`` (2) per block,
  so filling 64 slots takes at least 32 blocks.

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
uniqueness, which is enough to stop one host from running a validator and 64
free attester keys on the same address. A host with several real addresses can
still run several nodes, one per address; that is the limit of this rule.

Vouchers and deposits
---------------------

A free key that is free to multiply is not a size limit. Two rules bound it,
and both live in the registry, so every node checks them the same way.

**A voucher.** An attester names the ``key_id`` of the bonded validator that
backs it (``RegisterValidator.voucher_key_id``, field 5, stored as
``ValidatorRegistryEntry.voucher_key_id``, field 10). The voucher must be
registered, not slashed, not past a voluntary exit, and hold at least
``pos.MIN_STAKE`` at the height the registration applies. One voucher backs at
most ``pos.MAX_ATTESTERS_PER_VOUCHER`` (2) **active** attesters; a voluntary
exit frees the slot it held. On a chain with three bonded validators the tier
holds six entries, not 64: it grows only as fast as the set that vouches for
it, and every slot is tied to 1,000 QSC of stake.

The link is a declaration, not a co-signature: the voucher does not have to
sign the registration, so a stranger can use a validator's two slots. The cap
still holds, because it counts entries, not senders. A later version can add
the voucher's signature over the registration.

**A deposit.** The first slot of a voucher is free, because a new user with no
coin has to be able to join. Every later slot holds ``pos.ATTESTER_DEPOSIT``
(50 QSC) on the entry (``ValidatorRegistryEntry.deposit``, field 11), taken from
the registrant's spendable balance. It is not stake: it earns nothing, carries
no weight and cannot be withdrawn while the entry lives. A voluntary exit
returns it to the spendable balance and sets ``deposit_refunded``, so a reverted
exit takes it back. A slashed entry does not get its deposit back.

With these two rules one machine that wants many attester keys must, for each
pair of keys, either find another bonded validator to vouch or fund a second
slot. Both cost coin, and neither can be repeated for free.

The slice stays small on purpose. The attester share is 25% of the attester pool,
that is 5% of the block reward, split equally. So 1 key and 20 keys on one host
pay that host the same total: extra keys buy no extra income, only a bigger
share of the same 5%. That is what keeps the deposit small.

Promotion and demotion
----------------------

The proposer set is still ``validator_registry.to_validators(..., min_stake=
pos.MIN_STAKE)``. Membership follows the stake, not the flag:

* An attester that reaches 1,000 QSC joins the proposer set at the next height.
  It needs no new transaction and no registry change. Its pay is not
  spendable, so the stake comes from the pending pool: the coinbase stakes the
  whole pool on the block where it reaches the bond. It leaves the attester
  pay list because its stake is now at or above the minimum, and it holds no
  free attester slot any more.
* A proposer that unstakes below 1,000 QSC leaves the proposer set and becomes
  eligible for the attester share, with no new registration. It paid a bond
  before, so it does not consume a free slot, and its pay is credited to the
  pending pool until the bond is met again.

``attester_only`` therefore records *how* an entry joined (with or without a
bond). It is not the eligibility rule. Eligibility is read from the state
before the parent -- the certificate is verified against the parent's
``prev_headerhash`` -- so every node computes the same set.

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
* If the certificate has no eligible attester, ``attester_slice = 0`` and the
  whole pool goes to the bonded set. The proposer never keeps the slice on its
  own.
* Division dust (fewer than one unit per signer) goes to the proposer credit.

Equal shares are the only fair split without stake. The tier cap is what bounds
the sybil gain: with 64 free slots, one operator can hold at most 64 shares, and
only by registering 64 distinct keys before anyone else.

The attester share follows the same two-mode rule as every other reward, so it
does not arrive as spendable coin. The coinbase entry is
``(address, amount, payout=0, stake=0)`` and the ``amount`` goes into the
attester's ``pending_reward`` pool. The address may hold zero and need not exist
in state: the credit creates it, as a coinbase already does for a fresh reward
address.

When ``pending + this block's share`` reaches ``pos.MIN_STAKE``, the coinbase
stakes that whole pool in one block. The entry then reads
``(address, amount, payout=0, stake=pending+amount)``. Two state changes follow
from that block, and both are automatic:

* The key's stake now meets the bond, so ``validators_from_registry`` puts it in
  the proposer set. It proposes a block when the draw selects it.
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

An attester earns this while it signs. Its pay builds the bond first: the pool
auto-stakes at 1,000 QSC and the key becomes a proposer, so the tier is a path
to stake, not a second way to spend. The pool is not spendable before that: a
key that wants liquid coin sooner must find another way to hold coin, such as
buying it, because the slice is the only income a free key has. The slice size
is a design parameter: raise ``ATTESTER_ONLY_SHARE_BPS`` to bootstrap faster,
at the cost of the bonded pool.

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
   * - ``MIN_STAKE``
     - 1,000 QSC
     - unchanged; the proposer gate
   * - ``MAX_FREE_ATTESTERS``
     - 64
     - bond-free registry entries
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
* ``pos``: ``ATTESTER_ONLY_ACTIVATION_HEIGHT`` (0), ``MAX_FREE_ATTESTERS`` (64),
  ``MAX_ATTESTER_SIGNERS`` (64), ``ATTESTER_ONLY_SHARE_BPS`` (2500),
  ``attester_only_split`` and ``attester_only_distribution``.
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
* ``cli``: ``tx_register_validator --attester --voucher-key-id <id> [--ip <address>]``.
* The IP claim: the field is signed, a duplicate active address is rejected on
  both tiers, and a voluntary exit frees it.
* The voucher and deposit rules: ``pos.MAX_ATTESTERS_PER_VOUCHER`` (2),
  ``pos.ATTESTER_DEPOSIT`` (50 QSC), ``pos.attester_deposit``,
  ``validator_registry.count_by_voucher``, the entry fields 10 to 12, the debit
  at registration and the refund at exit.
* The pending-pool rule: ``attester_only_distribution`` takes the parent's
  pending pool and calls ``reward_allocation`` with ``staked=0``, so the share
  accrues and auto-stakes at the bond. ``count_free_attesters`` takes a stake
  lookup, so a promoted key frees its free slot.
* Tests: zero-balance registration under a voucher, the two-slot cap, the
  deposit on the second slot, the refund at exit, the tier cap, the signed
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
* No slashing or liveness charge applies to an attester. A zero-weight key
  cannot be penalised, so the tier stays advisory.
* The 64 free slots are first come, first served. See Open questions.

Open questions
--------------

* **Two slots per validator.** The tier can hold at most ``2 x bonded
  validators`` entries, so a chain with three validators holds six attesters.
  Growing the tier means bonding more validators, which is the intended path,
  but a wider tier needs a wider bonded set first.
* **Slots can still be taken.** A stranger can fill a validator's two slots
  with keys it controls; the cap bounds the loss to two entries. A voucher
  signature would tie each slot to consent, at the cost of one more signature
  in the registration.
* **Certificate size.** 64 attester signatures add about 154 kB per block with
  ML-DSA-44 and about 500 kB with SLH-DSA. The block limit is 16 MB, so this
  fits, but it is a cost on every block. Lower ``MAX_FREE_ATTESTERS`` to 32 if
  the size matters more than the tier.
* **Slice size.** 25% of the attester pool is a starting point, not a measured
  optimum. It trades boot speed for the bonded reward.
* **No penalty.** An attester that signs nothing loses only the pay it did not
  earn. A zero-weight key cannot be slashed, so the tier stays advisory.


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
     - This draft
   * - Who proposes a block
     - A small elected producer set
     - Anyone that holds the bond, no election
   * - How a newcomer joins
     - Wins votes from holders
     - Registers a key, no bond, while slots remain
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
* **Phase 1, from ``pos.ELECTION_ACTIVATION_HEIGHT``.** Holders elect a
  committee of about 21 keys from delegation weight. That committee signs
  finality only; block production stays permissionless. Certificate version 2
  carries the elected set.
* **Phase 2, from ``pos.DPOS_ACTIVATION_HEIGHT``.** The elected producers
  propose and finalise, with 2/3+1 of the elected set. Certificate version 3.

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
   ``sha256('QSC-POS-CERT-V1' + certificate)``. Certificates at version 2 and 3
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
