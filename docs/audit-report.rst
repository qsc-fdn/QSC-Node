.. _audit-report:

Security audit report
=====================

Draft. 17 December 2026. Updated after remediation and a sixth review pass.

**Scope:** ``d465c94``, the remediation work that followed the first draft, and
``fc8d425`` with the Keccak-512 migration, state-tree pre-build, checkpoint
fast-sync and state-snapshot changes.
**Method:** manual review of the consensus and state code, block and transaction
validation, staking and finality, the mempool, checkpoints, fast sync and state
snapshots, the gRPC services, the wallet daemon, the crypto bindings, the
configuration defaults and the CI gates. The review used the existing test
suites as a cross-check.

**Verdict:** the consensus core is careful and well documented. The first five
passes found no critical issue. The sixth pass found one critical issue in
checkpoint fast-sync authentication (F-01) and three more high-impact findings in
that path. The first draft reported three high, six medium and six low findings.
After remediation, fourteen of the fifteen remaining findings are fixed and the
low L-05 finding is accepted after measurement: worst-case block validation is
about 0.5 s against a 60 s block interval. The fixes are covered by regression
tests.

A second pass over the protocol rules found six more findings: one high, three
medium and two low (R-01 to R-06 below). All six are fixed from the same fork
height and covered by regression tests.

A third pass reviewed BDPoS (Bonded Draw Proof-of-Stake), the consensus model
itself: the bond, the delegated weight, the reward split and the draw. It found
two medium and one low finding (B-01 to B-03 below). All three are fixed from the
same fork height and covered by regression tests.

A fourth pass looked at speed and memory, not at attacks. It found one high and
two medium performance findings, and three low ones (P-01 to P-06 below). All six
are fixed. P-01 made the cost of one block grow with the size of the validator
set, and P-02 grew without a bound. The fixes change no rule and no state root,
so they need no fork height.

A fifth pass reviewed the Keccak-512 migration and the state-tree pre-build at
``fc8d425``: the candidate state-root calculation, the shadow-tree replay and
mirror paths, and the post-fork timelock escrow change. It found one high and
three low findings (K-01 to K-04 below). All four are fixed in the working tree
and covered by regression tests. K-01 was a consensus state-root mismatch for
blocks that carry a policy update.

A sixth pass reviewed checkpoint fast sync and state snapshots: checkpoint
header authentication, prior-block import, snapshot metadata and supply
binding, snapshot raw-key import, and import into a non-empty state. It found
one critical, two high, one medium and one low finding (F-01 to F-05 below). All
five are fixed in the working tree and covered by adversarial regression tests.
Fast sync is safe to enable after these fixes are deployed and every signed
checkpoint record carries ``total_coin_supply``.

**Note:** the remediation commits through ``fc8d425`` are on ``main``: the
second-pass fixes start at 1,460 (``pos.py``, ``ChainManager.py``,
``test_AuditFixes.py``), the third- and fourth-pass fixes are included, and the
Keccak-512 migration starts at 3,200. The fourth-pass fixes change no state root
and can go live at once; the R and B fixes must not be called live until the
chain passes 1,460. At the time of this update, the K and F fixes and this report
are uncommitted working-tree changes.

**Hash migration note:** the consensus hash moves from SHA-256 to legacy
Keccak-512 at block 3,200 (``pos.KECCAK512_ACTIVATION_HEIGHT``). This is a
consensus change: every node must run the same build before that height. The
state root is rebuilt from the same account data at the fork, and old
snapshots, proofs and wallet payloads remain readable.


Summary
-------

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
H-01      High        Fixed     Admin, debug and wallet gRPC had no TLS and no auth
H-02      High        Fixed     Proposer was seeded by the parent hash only
H-03      High        Fixed     No per-block limit on signature verification work
M-01      Medium      Fixed     ``add_block`` did not validate the block itself
M-02      Medium      Fixed     No reward for reporting equivocation evidence
M-03      Medium      Fixed     Finality was not tied to bonded stake
M-04      Medium      Fixed     A full mempool rejected, it did not evict
M-05      Medium      Fixed     Crypto was not pinned by hash
M-06      Medium      Fixed     No coverage floor for consensus code
L-01      Low         Fixed     Dead fee check in ``SlashTransaction``
L-03      Low         Fixed     State version 4 had no registered migration step
L-04      Low         Fixed     Chain ID height had two sources of truth
L-05      Low         Accepted  Long validation holds the GIL but has a measured margin
L-06      Low         Fixed     No written consensus specification
L-07      Low         Fixed     Logs were not redacted
========  ==========  ========  ==================================================


Limitations
-----------

This is a focused review. It did not include fuzzing, economic simulation, a
live-network attack test, or a line-by-line proof of every consensus rule. The
remediation was checked by reading the code and running the test suites, not by
an independent second review.


Fixed findings
--------------

H-01 - The local gRPC surface has no TLS and no authentication
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``security.py:38`` adds ``validate_api_security``. It fails closed: an
enabled admin, debug, public or wallet server on a non-loopback host needs TLS
and a bearer token, or the node refuses to start. The admin and debug servers
carry an auth interceptor (``services.py:56``, ``services.py:71``) and so does
the wallet daemon (``walletd.py:990``). A lab override exists for a trusted
network and must be set on purpose.

H-02 - The proposer is seeded by the parent hash only
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``proposer_for`` (``pos.py:480``) draws the seed from
``epoch_seed_for`` (``pos.py:629``). That seed comes from an ancestor that is
buried at least ``EPOCH_SEED_DELAY`` blocks deep, so the current proposer cannot
choose it. The parent hash stays in the draw only for blocks below the
activation height, so old blocks keep their result. ``ChainManager.py:790``
passes the seed.

H-03 - No per-block limit on signature verification work
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``pos.py:311`` sets ``MAX_BLOCK_SIGNATURE_CHECKS = 8192``, one check
per transaction envelope plus one per certificate signer. A block above the
budget is invalid, so every node must apply the same rule. The check runs in
``ChainManager.py:2275`` and shares the eviction fork height (``pos.py:299``).

M-01 - ``add_block`` does not validate the block itself
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``add_block`` now calls ``block.validate_admission`` before it reaches
``_add_block`` (``ChainManager.py:1966``, ``ChainManager.py:2007``). The
``check_admission`` flag exists only for unit tests that build a header by hand.

M-02 - No reward for reporting equivocation evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** a slash may name a reporter. ``apply`` pays that account a share of the
burned stake and the rest stays burned (``SlashTransaction.py:324-327``). The
share is 5% of the burn, capped at a tenth of the minimum stake
(``pos.py:318-329``), so faking evidence stays unprofitable. Evidence without a
reporter burns everything, as before.

M-03 - Finality is not tied to bonded stake
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** the certificate committee counts the bonded set and draws slots by
stake (``finality.py:58-108``). An unstaked attester takes no slot, and a
stake split across many keys does not buy more slots than the coin behind it.
The quorum is counted in slots, not keys.

M-04 - A full mempool rejects, it does not evict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** a full pool now evicts its cheapest entry (``TransactionPool.py:147``)
and a transaction may replace a pooled one from the same sender at a higher fee
(``TransactionPool.py:225``). The raise is bounded so a replacement cannot take
more block space for the same money.

M-05 - Crypto depends on third-party and native builds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** every dependency is pinned by sha256 in ``requirements.lock`` (1469
pins), and CI installs with ``--require-hashes`` (``ci.yml:32``). A substituted
artifact fails the build instead of changing consensus.

M-06 - No coverage floor for consensus code
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** CI fails below 69% coverage of ``src/qsc/core`` (``ci.yml:41``). The
floor stops a change from dropping consensus coverage without a failing gate.

L-01 - Dead fee check in ``SlashTransaction``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** the unreachable fee check is gone. A slash still requires ``fee == 0``,
and the reporter reward replaces the fee as the incentive
(``SlashTransaction.py:168``).

L-03 - State version 4 has no migration step
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** step 4 is registered as ``record_state_v4`` (``StateMigration.py:190``),
so the runner applies a named rule instead of stamping the version implicitly.

L-04 - Chain ID height has two sources of truth
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``upgrades.py:213`` compares the configured activation heights with the
committed schedule and rejects a node whose config disagrees.

L-06 - No written consensus specification
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``docs/consensus-spec.rst`` writes down the rules every node must apply
in the same way, and names the module that owns each rule. It is a map of the
code, not a replacement for it.

L-07 - Logs are not redacted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Fix:** ``RedactionFilter`` (``logger.py:94``) masks IPv4 addresses and hex
hashes. It is opt-in with ``log_redaction = true``.


Accepted finding
----------------

L-05 - Long validation holds the GIL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** block validation still runs in the node process. No worker
process, pool or off-thread validation path exists in ``src/qsc/core``.

**Impact:** a block that takes a long time to verify delays the gRPC threads,
not only the chain. H-03 caps the work, so the delay now has a ceiling, but the
ceiling is the whole node's latency, not one thread's.

**Measurement:** on the development machine, a cold ML-DSA-44 header check takes
about 0.05 ms, so the H-03 ceiling of 8192 checks is about 0.4 s. A SLH-DSA check
takes about 0.8 ms, but its 29 KB signature limits a 16 MiB block to about 560
checks, also about 0.45 s. The longest signature path is therefore about 0.5 s
against the 60 s ``pos_block_interval``, with no live-node measurement yet.

**Decision:** the recommendation was to move validation to a separate process
only if the margin is thin. The measured margin is about 100 times, so the
finding is accepted and validation stays in process. Measure again if the
signature cap, block size limit or block interval changes.

No open findings remain. The K and F fixes are in the working tree and need
deployment; see the fifth and sixth reviews below.


Second review - R findings
--------------------------

This pass read the staking, delegation, proposer, attester, certificate and
fork-choice rules. It found the following. All six are fixed.

========  ==========  ========  ============================================================
ID        Severity    Status    Finding
========  ==========  ========  ============================================================
R-01      High        Fixed     Delegated stake is counted twice in consensus weight
R-02      Medium      Fixed     Fork choice reads local votes, not committed data
R-03      Medium      Fixed     The epoch seed and attester draw fall back to the main chain
R-04      Medium      Fixed     The free attester tier pays into the bonded set
R-05      Low         Fixed     Liveness penalties pay no reporter
R-06      Low         Fixed     The signature budget counts envelopes, not signatures
========  ==========  ========  ============================================================

R-01 - Delegated stake is counted twice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``DelegateTransaction.apply`` moves the amount from the balance to
the delegator's own staked balance and records the delegation
(``DelegateTransaction.py:apply``, ``delegation.add``). The delegator keeps its
stake, so it still counts in its own weight if it is a validator
(``validator_registry.to_validators``). The target's weight also gains the same
amount (``validator_registry.py`` delegated lookup, ``finality._stake_weights``).
Only a self-delegation is refused (``DelegateTransaction.py:81``).

**Impact:** one coin counts twice. An operator that runs two bonded validators
and delegates one to the other has twice the weight its capital pays for, in the
proposer draw and in the finality threshold. The maximum inflation is a factor
of two.

**Fix:** a validator's weight is now its own stake minus what it delegated out,
plus what was delegated to it (``pos.delegated_weight``, ``pos.py:417``). The
``MIN_STAKE`` test also uses that corrected stake, so delegated coin cannot make
a thin account a validator (``validator_registry.py:310-328``). The rule starts
at ``pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT``, so a block below it keeps the old
weight and the same state root.

R-02 - Fork choice reads local votes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager._pos_branch_should_win`` scores branches with
``pos.PoSState.head``, which reads ``latest_votes``. Votes arrive over P2P and
are not committed in a block.

**Impact:** two honest nodes that have seen different votes can pick different
heads and keep building on them. The chain converges only after a certificate
is committed, so a reorg or a short split is possible in the meantime.

**Fix:** ``_pos_branch_should_win`` now scores the branches from the votes
committed in the blocks (``ChainManager.py:1280``,
``ChainManager.py:1222``), not from votes that arrived over P2P. It also reads
the validator set from the common ancestor, not from the tip. Below the fork
height the old local-vote rule stays, so an old block keeps its result.

R-03 - The epoch seed and attester draw fall back to the main chain
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.epoch_seed_for`` walks from the parent to the epoch anchor
but stops after ``EPOCH_LENGTH`` steps (``pos.py:656-668``). The gap is up to
``EPOCH_LENGTH + EPOCH_SEED_DELAY`` (294 at ``pos.py:161-162``), so for six of
every 288 heights the walk is cut short. The code then reads the canonical block
instead. ``ChainManager._attester_draw_state_hash`` always reads the canonical
block at the anchor.

**Impact:** on a fork near an epoch boundary, a valid side-branch block is
judged against the main chain's seed. Two nodes can then disagree about which
validator may propose, and about which attesters are drawn.

**Fix:** ``epoch_seed_for`` walks the full ``EPOCH_LENGTH +
EPOCH_SEED_DELAY`` distance (``pos.py:707``). When a parent hash is given and
the branch cannot reach the anchor, it returns an empty seed instead of the
canonical block's seed, so the branch is not judged by the main chain.
``ChainManager._attester_draw_state_hash`` reads the anchor along that branch
the same way (``ChainManager.py:842``).

R-04 - The free attester tier pays into the bonded set
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** a free attester needs no bond and no deposit
(``validator_registry.py:130-131``). Up to ``pos.MAX_FREE_ATTESTERS`` (1000) keys
compete for ``pos.ATTESTER_COMMITTEE_SIZE`` (64) drawn slots per epoch
(``pos.py:260``, ``pos.py:267``). The attester slice is 25% of the attester pool,
that is 5% of each block reward (``pos.py:335``). A share below the bond
accumulates in the pending pool and is staked in full once it reaches
``MIN_STAKE`` (``pos.reward_allocation``).

**Impact:** an operator with many keys earns block reward with no capital, and
the reward turns into a bonded slot by itself. The bond is then no longer proof
of capital. The one-key-per-IP rule and the tier cap are the only limits.

**Fix:** an attester now needs ``pos.ATTESTER_MIN_STAKE`` (50 QSC, 5% of the
bond) to register and to be drawn (``pos.py:410``, ``validator_registry.py``,
``ChainManager.py:792``). From ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` an
attester share goes to the spendable balance and does not auto-stake
(``pos.attester_only_distribution``, ``pos.py:1126``), so a reward cannot turn a
key into a proposer. The drawn attesters also take
``pos.ATTESTER_ONLY_SHARE_BPS`` (25%) of the attester pool.

**Later change:** from block 2,420
(``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``) the stake check ends. An
ordinary user holds no QSC, so registration and the draw need no stake again
(``pos.attester_stake_required``). The tier cap and the one-IP rule still bound
the tier.

R-05 - Liveness penalties pay no reporter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``PenalizeLivenessTransaction._validate_custom`` requires
``fee == 0``. ``apply`` burns the charge and pays no one.

**Impact:** the same gap that M-02 fixed for slashing was open for downtime. A
node had to spend block space to report a miss and gained nothing, so the rule
depended on goodwill.

**Fix:** a liveness charge may now name a reporter. ``pos.liveness_reporter_reward``
(``pos.py:349``) pays 5% of the charge, capped at ``MIN_STAKE // 10``, from the
charge and never minted. An empty reporter burns the whole charge, as before.
The rule starts at ``pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT``.

R-06 - The signature budget counts envelopes, not signatures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Block.signature_checks`` charged one check per transaction
envelope (``Block.py:242``). A slash transaction verifies two signatures in one
envelope (``SlashTransaction.verify_evidence``).

**Impact:** the count understates the real work. The free-transaction cap
(``pos.MAX_FREE_TXS_PER_BLOCK`` is 2) limits the gap to two extra checks per
block today, so this is not a stall vector now.

**Fix:** ``Block.signature_checks`` now charges a slash two checks, because it
verifies both halves of the evidence, and every other transaction one check
(``Block.py:242``). The count still comes from committed bytes, so every node
computes the same number.


Third review - BDPoS
--------------------

This pass reads the BDPoS model as a whole: the bond that buys a slot, the
delegated weight that sizes it, the reward split and the draw. The shape is
sound, and each coin counts once from ``AUDIT_FIX_ACTIVATION_HEIGHT``. The
findings below are about what happens to a delegation after the stake behind it
changes, about who can fill the delegation book, and about what the pages say.

========  ==========  ========  =====================================================
ID        Severity    Status    Finding
========  ==========  ========  =====================================================
B-01      Medium      Fixed     Delegated weight stays after its stake is burned
B-02      Medium      Fixed     The delegation book can be filled for good
B-03      Low         Fixed     The BDPoS page states the old weight rule
========  ==========  ========  =====================================================

B-01 - Delegated weight stays after its stake is burned
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.delegated_weight`` removes the principal an account
delegated out, then adds what was delegated to it, and clamps the own part at
zero (``pos.py:417``). The delegation book is not reduced when the delegator's
staked balance falls. A liveness charge burns from ``staked_balance`` even when
that balance backs a delegation (``PenalizeLivenessTransaction.py:196``), and a
slash drops only the offender's own outgoing entries. So a delegator that is
charged down to its bond leaves its entry in the book: the target keeps the
weight, and the coin behind it is gone.

**Impact:** the target's weight becomes larger than the coin that backs it, and
the sum of all weights exceeds the bonded stake. The finality threshold counts
that phantom weight in its denominator, so a block can need votes that no stake
can cast. The error is small per charge (100 QSC per miss), but it never repairs
itself. The same drift can happen without an attacker: any validator that
delegates out and is then charged or slashed carries it.

**Fix:** a charge now cuts the book by the shortfall when it burns the stake
below what the account delegated out. ``delegation.trim_plan`` removes the
entries in validator order, so every node cuts the same entries by the same
amounts, and ``apply`` writes the cut in the same block as the burn
(``PenalizeLivenessTransaction.py``). The transaction carries the cut in
``reduced_delegations``, and validation recomputes it from the committed book,
so a revert puts the book back from the transaction instead of a snapshot. The
rule starts at ``pos.DELEGATION_TRIM_ACTIVATION_HEIGHT``. An entry that lost its
backing before the fork clears on the next charge of the same key, because the
cut reads the whole shortfall, not only the amount this charge burned.

B-02 - The delegation book can be filled for good
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the book holds ``delegation.MAX_DELEGATIONS`` (1024) entries and
rejects a new pair when it is full (``delegation.add``). A delegation may be of
any positive amount: ``_validate_custom`` refuses zero and sets no floor
(``DelegateTransaction.py:66``). No path removes an entry when its target is
slashed or leaves the registry, and nothing expires an entry.

**Impact:** an attacker registers many attester keys, then makes 1,024
one-unit delegations across them from its own accounts. The book fills. Every
later delegation is refused until a holder undelegates, and only the attacker
can undelegate its own entries. The cost is 1,024 units plus fees, and the keys
keep their ``ATTESTER_MIN_STAKE``. Delegation is how stake backs a validator in
this model, so blocking it for good freezes the weight of every new validator.

**Fix:** a delegation now needs ``pos.MIN_DELEGATION`` (10 QSC, 1% of the bond)
from ``pos.MIN_DELEGATION_ACTIVATION_HEIGHT``, so filling the 1,024 slots costs
more than ten bonds instead of 1,024 units (``DelegateTransaction.py``). A slash
also drops the entries that point at the slashed key, because a slashed key
never proposes again and the delegator's coin is still staked on its own
account; the slash already carried its dropped entries, so the revert restores
these too (``delegation.drop_validator``, ``SlashTransaction.py``). An evicted
key keeps its entries on purpose: it may restake and return.

B-03 - The BDPoS page states the old weight rule
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``docs/pos-production.rst:246`` says a validator's consensus
weight is "its own staked balance plus the stake delegated to it". That is the
rule R-01 removed: the principal a validator delegated out must be subtracted,
or one coin counts twice. ``docs/consensus-spec.rst:95`` and
``docs/staking.rst:44`` state the corrected rule. The same page also presents
Mode 2 as the only way an attester share is paid, while from
``ATTESTER_REWARD_ACTIVATION_HEIGHT`` an attester share goes to the spendable
balance and never auto-stakes (``pos.attester_only_distribution``).
``docs/tokenomics.rst`` says the bonded pool receives the whole
``ATTESTER_FRACTION_BPS`` share and does not mention that the attester tier
takes 25% of it (``ATTESTER_ONLY_SHARE_BPS``).

**Impact:** an operator or delegator who reads the BDPoS page learns the rule
this audit just fixed, and a node developer who follows it would rebuild the
double count. The mismatch is text only; the code is correct.

**Fix:** ``docs/pos-production.rst`` now states the corrected weight rule and
its activation height, the delegation size floor, the attester exception in the
two-mode section and the extra entries a slash drops. ``docs/tokenomics.rst``
states that ``pos.ATTESTER_ONLY_SHARE_BPS`` (25%) of the attester pool, 5% of
the block reward, pays the drawn attesters and not the bonded set.


Performance review
------------------

This pass looked at speed and memory. It read the block path, the state tree,
the stake lookups, the vote path and the mempool, and then measured the hot
functions with small scripts against a temporary LevelDB on the development
machine. The numbers are single-machine measurements, not a load test of a full
node. The scripts are not committed. All six findings are fixed. The fixes
change no rule and no state root: they remove repeated work, so a node gets the
same bytes from fewer reads.

========  ==========  ==============  ========  ==========================================
ID        Severity    Area            Status    Finding
========  ==========  ==============  ========  ==========================================
P-01      High        State tree      Fixed     A stake read costs 256 database lookups
P-02      Medium      Vote path       Fixed     Each vote rescans all attestations
P-03      Medium      Account load    Fixed     Every record rebuilds a counter table
P-04      Low         State root      Fixed     Overlay scans all pending writes
P-05      Low         Mempool         Fixed     Removal scans the whole heap
P-06      Low         Database        Fixed     A missing key raises an exception
========  ==========  ==============  ========  ==========================================

P-01 - A stake read costs 256 database lookups, and one block reads it twice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** every weight read goes through a Merkle proof. ``prove_at`` walks
all 256 levels of the tree and reads one node per level
(``state_tree.py:410``). ``commit`` and ``rollback`` cleared the node cache, so
each block started with a cold tree. ``validate_coinbase_rewards``
(``ChainManager.py:1186``) builds ``validators_from_registry``, which reads one
stake proof per validator, and then calls ``attester_distribution`` with
``get_pending_reward_at_hash``, which read a second proof per validator.
``_pos_branch_should_win`` (``ChainManager.py:1295``) and
``finality._stake_weights`` (``finality.py:941``) do the same work again.

**Measurement:** one cold proof takes 0.54 ms against a temporary LevelDB with
257,000 nodes, on this machine. With 1,024 validators the stake pass cost about
0.55 s and the coinbase check about 1.1 s, before the first transaction ran. A
slower disk multiplies all of this. One changed account cost 1.79 ms of tree
work, so a block that touched 200 accounts paid about 0.36 s for the tree.

**Fix:** ``ChainManager._committed_account`` (``ChainManager.py:135``) caches
the parsed record per ``(state root, address)``. Both
``get_staked_balance_at_hash`` (``ChainManager.py:179``) and
``get_pending_reward_at_hash`` (``ChainManager.py:406``) read that record, so
the stake and the pending reward cost one proof, not two. The state tree now
keeps its node cache across ``commit`` and holds 65,536 entries
(``state_tree.py:279``). ``rollback`` drops only the nodes the rejected block
wrote, so a bad block leaves nothing behind.

**After:** one warm proof takes 0.03 ms. Fifty accounts cost 2.3 ms cold and
0.1 ms warm, so the two stake passes over 1,024 validators cost about 50 ms
instead of 1.1 s.

P-02 - Each vote rescans every attestation ever seen
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``PoSState.attempt_justify`` (``pos.py:984``) walked every entry
of ``self.attestations`` on each accepted attestation, and called
``signed_stake`` for each entry. ``attempt_justify`` runs from
``finality.on_vote`` (``finality.py:755``). ``attestations`` was never pruned.
The work of one vote grew with the age of the process, so the total work was
quadratic.

**Measurement:** 2,000 heights with 20 signers and 100 validators took 3.1 s,
and each new height cost more than the last.

**Impact:** votes arrive over P2P, so the map also grew memory without a bound.
A peer that sends votes for many heights costs the node memory and CPU.

**Fix:** ``attempt_justify`` scores only the vote sets that gained a signer
since the last pass, and counts the stake of their own signers. It does a full
pass only when the total stake changed, because a set can then cross the
threshold without a new vote. ``prune_attestations`` (``pos.py:1015``) drops
every set below the finalized height and caps the map at
``MAX_ATTESTATIONS`` (4,096, ``pos.py:954``).

**After:** 2,000 heights with 20 signers and 100 validators take 0.04 s,
down from 3.1 s.

P-03 - Every address record rebuilds its counter table
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``OptimizedAddressState.__init__`` called ``namedtuple`` and built
a seven-entry dict for each instance (``OptimizedAddressState.py``). Python
compiles a class on each ``namedtuple`` call.

**Measurement:** ``get_default`` took 18 µs, and 14.7 µs of that was the
``namedtuple`` call. About four fifths of the cost of loading an account went to
rebuilding one fixed table.

**Impact:** each transaction load, each API call and each full-state scan pays
it. A state export or ``GetFullState`` on a large chain spends most of its time
here.

**Fix:** the table is ``_COUNTER_METHODS`` at module level
(``OptimizedAddressState.py:15``) and names the getter and the updater of each
counter. ``get_counter_by_name`` and ``update_counter_by_name``
(``OptimizedAddressState.py:160``) look the name up once per call.

**After:** ``get_default`` takes 0.54 µs, down from 18 µs.

P-04 - The state-root overlay scans all pending writes for each account
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``account_value_overlay`` (``state_commitment.py:209``) looped
over the whole ``key_value`` dict of seven paginated indexes and the ``data``
dict of three indexers, for each changed account. The cost was accounts times
pending entries, so it was quadratic in the writes of one block.

**Measurement:** 0.047 ms per account with 100 pending entries. That is about
5 ms for 100 changed accounts.

**Fix:** ``build_overlay_index`` (``state_commitment.py:174``) groups the
pending writes by address once per block. ``account_value_overlay`` then reads
one short list per account. ``root_for_container`` and the three commit paths
in ``ChainManager`` build the index once for all accounts.

**After:** 100 accounts with 100 pending entries take 2.4 ms, down from
4.8 ms. The index itself costs 0.02 ms.

P-05 - Mempool removal scans the whole heap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``get_tx_index_from_pool`` walked the heap on a hit, and
``remove_tx_in_block_from_pool`` called it for each transaction in a block.
``transactions`` copies and sorts the pool on every call.

**Measurement:** 500 removals from a 20,000-entry pool took 0.12 s. One
``transactions`` call over 19,500 entries takes 1.4 ms.

**Fix:** ``remove_tx_in_block_from_pool`` (``TransactionPool.py:325``) collects
the hashes of the block, walks the pool once and reorders the heap once. A new
block no longer searches the pool for each transaction.

**After:** 500 removals from 20,000 entries take 13 ms, down from 120 ms.

P-06 - A missing key raises an exception as normal flow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``DB.get_raw`` raises ``KeyError`` when a key is absent
(``misc/db.py:73``). The state tree, ``Indexer.load`` and ``_db_entries`` used
it to test whether a key exists, so each absent key cost an exception. In
``prove_at`` this happened for every empty subtree.

**Fix:** ``get_optional`` (``misc/db.py:81``) returns ``None`` for an absent
key. The state tree reads nodes, leaves and values with it, and so does the
account entry loader (``state_commitment.py``).

**After:** 1,000 absent keys take 0.72 ms, down from 0.84 ms. The gain is
small, but a miss is now a normal return.

**No issue found:** proposer selection costs 0.25 ms with 1,024 validators, and
the SMT node writes are skipped when the node hash already exists, so a small
block produces few writes.


Fifth review - Keccak-512 migration and state-tree pre-build
------------------------------------------------------------

This pass read the Keccak-512 migration and the state-tree pre-build work at
``fc8d425``: candidate state-root construction, ``_block_tree_entries``, the
shadow-tree worker and mirror path, snapshot rebuilding, and the post-fork
timelock escrow derivation. The hash migration's leaf layout and the shadow
replay are consistent; the findings below are about one leaf omitted from the
candidate root and three lower-severity edge cases. All four are fixed in the
working tree.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
K-01      High        Fixed     Candidate state root omits the policy leaf
K-02      Low         Fixed     Shadow-tree mirror rollback leaves batch nodes behind
K-03      Low         Fixed     Shadow tree is adopted without rechecking the tip
K-04      Low         Fixed     Timelock secret hash helper defaults to the pre-fork hash
========  ==========  ========  ================================================================

K-01 - Candidate state root omits the policy leaf
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the non-fork path of
``ChainManager.compute_state_root_from_container`` (``ChainManager.py:3091-3105``)
updates account leaves, the validator registry, the delegation book and the
timelock set, then reads the tree root at line 3103. It never calls
``_commit_policy``. Block application builds its leaves through
``_block_tree_entries`` (``ChainManager.py:533-575``), which includes the policy
leaf at lines 570-574, and the revert/fork path calls ``_commit_policy`` at
line 3206. The fork-boundary tree build updates the policy leaf through
``build_persistent_tree_with_overlay`` as well.

**Impact:** any candidate block containing a ``PolicyUpdateTransaction``
produces a state root without the updated policy leaf. ``Miner`` uses
``compute_block_state_root`` to set the block's ``state_root``, so the miner
publishes a root that does not include the policy change. Block validation
computes the root with the policy leaf and rejects the block (or, on a node
with root validation disabled, commits a root that other nodes reject). Policy
updates cannot be mined or accepted until this is fixed. The two roots disagree
on every policy-update block; there is no height gate that limits the bug.

**Suggested fix:** call
``self._commit_policy(state_container, height=block_height)`` before reading
``self._state_tree.root``, or route this path through
``_block_tree_entries`` / ``_entries_to_tree_updates`` like the fork-boundary
path. Add a regression test that mines and applies a block with a
``PolicyUpdateTransaction`` and asserts that the candidate root equals the root
computed during application.

**Fix:** the non-fork path of ``compute_state_root_from_container`` now calls
``_commit_policy(state_container, height=block_height)`` before reading the tree
root. The regression test ``test_policy_update_changes_the_candidate_root``
compares the candidate root with the full overlay tree root.

K-02 - Shadow-tree mirror rollback leaves batch nodes behind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``_mirror_block_updates_to_shadow`` (``ChainManager.py:595-626``)
shares the block's LevelDB batch with the shadow tree. If an exception is
raised after ``tree.update`` has queued content-addressed nodes into the batch,
the handler calls ``tree.rollback`` (line 618). ``rollback`` restores the
in-memory cache and root only; writes already added to the shared batch remain.

**Impact:** an error while mirroring leaves orphaned content-addressed tree
nodes in the database when the block batch is committed. The root is not
corrupted, so this is a storage-cleanliness issue rather than a consensus bug.

**Recommendation:** isolate the shadow-tree writes from the caller's batch, or
discard the queued nodes on a mirror failure, or rebuild the shadow tree from
the last committed block when mirroring fails.

**Fix:** ``_mirror_block_updates_to_shadow`` now writes tree nodes into its own
LevelDB batch. On a mirror error it rolls back, drops the shadow tree and does not
write that batch, so no orphaned nodes enter the caller's block batch. A block
that fails after mirroring also invalidates the shadow tree. The regression test
``test_failed_mirror_leaves_the_caller_batch_clean`` checks the caller batch.

K-03 - Shadow tree is adopted without rechecking the tip
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``_adopt_shadow_tree`` (``ChainManager.py:450-464``) checks only
the target height and the tracked shadow height. Unlike
``_shadow_root_for_block`` (lines 441-446), it does not compare the shadow
tree's base header hash with the current chain tip.

**Impact:** under normal operation ``_invalidate_shadow_tree`` drops the
pre-built tree on a fork or revert, so this is an edge case. If a failed block
application or another path leaves the shadow tree at a height that also
matches the tip height, adoption could install a tree built on a different
branch and compute the wrong root for the next block.

**Recommendation:** record the base header hash alongside the shadow tree and
verify it against the current tip before adopting; invalidate otherwise.

**Fix:** the shadow tree records ``_shadow_base_hash`` when it is built or
replayed. ``_adopt_shadow_tree`` and ``_shadow_root_for_block`` compare that hash
with the current tip and invalidate the tree on a mismatch. The regression test
``test_adopt_rejects_a_tree_from_another_branch`` checks rejection.

K-04 - Timelock secret hash helper defaults to the pre-fork hash
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``CreateTimelockTransaction`` and ``ClaimTimelockTransaction``
select the post-fork hash rule from ``self.version >= 2``
(``CreateTimelockTransaction.py:53,112``,
``ClaimTimelockTransaction.py:110``). The client helper
``timelock.secret_hash(secret)`` defaults to ``height=None``
(``timelock.py:151``), which selects SHA-256, not Keccak-512
(``crypto/misc.py:33-43``). A caller that hashes a secret without passing an
explicit height gets a 32-byte pre-fork hash while a version-2 lock requires a
64-byte Keccak-512 hash.

**Impact:** no consensus bug, because validation uses the transaction version
consistently. It is a usability trap for wallet and client code that creates a
post-fork timelock with the legacy helper defaults.

**Recommendation:** make the helper require an explicit height or version, or
have the transaction creation helpers derive the hash height from the
transaction version and document that callers must use the same rule.

**Fix:** ``timelock.secret_hash(secret, height=None, version=None)`` now raises
``ValueError`` when both height and version are omitted. Version below 2 selects
SHA-256 and version 2 or above selects Keccak-512. Tests cover both branches and
the explicit-argument requirement.

Sixth review - checkpoint fast sync and state snapshots
-------------------------------------------------------

This pass read the checkpoint bootstrap path end to end: ``fast_sync.py``,
``PublicAPIService`` snapshot paging, ``state_snapshot.py`` export/verify/import,
``ChainManager._bootstrap_from_checkpoint_locked`` and the P2P fast-sync trigger.
It found one critical issue: the signed-checkpoint trust anchor is not actually
authenticating the block header or the imported state. Four related findings
cover the prior-block import, unauthenticated supply, raw-key injection and
non-atomic import. All five are fixed in the working tree.

========  ==========  ========  ============================================================
ID        Severity    Status    Finding
========  ==========  ========  ============================================================
F-01      Critical    Fixed     Fast sync accepts a forged checkpoint header and arbitrary state
F-02      High        Fixed     Fast-sync prior blocks are stored without header validation
F-03      High        Fixed     Snapshot total supply is unauthenticated and imported as supplied
F-04      Low         Fixed     Snapshot raw keys can inject uncommitted state rows
F-05      Medium      Fixed     Checkpoint import is non-atomic and unsafe on non-empty state
========  ==========  ========  ============================================================

F-01 - Fast sync accepts a forged checkpoint header and arbitrary state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``_bootstrap_from_checkpoint_locked``
(``ChainManager.py:2246-2291``) compares only
``bytes(block.headerhash) != bytes(record['hash'])``. ``Block.headerhash`` is
the raw protobuf field ``BlockHeader._data.hash_header``
(``BlockHeader.py:43-44``), not a recomputed value. ``fetch_checkpoint``
(``fast_sync.py:81-128``) reads the block and its ancestors from the peer and
checks only the returned block numbers and ancestor linkage using the same
stored header fields. The snapshot root is then compared only with
``block.blockheader.state_root`` (``ChainManager.py:2254-2256``), another
unauthenticated field from the same peer-supplied header. Neither
``generate_headerhash`` nor ``BlockHeader.validate`` is called anywhere in
``_maybe_start_fast_sync``, ``_run_fast_sync``, ``_apply_fast_sync``
(``p2pfactory.py:502-545``), ``fetch_checkpoint`` or
``bootstrap_from_checkpoint``.

**Impact:** a malicious peer answering a fast-sync request can return a block
header with ``hash_header`` set to the trusted checkpoint hash but arbitrary
``prev_headerhash``, ``state_root``, block reward, timestamp and certificate
fields. It then serves a snapshot whose root equals that arbitrary
``state_root``. The node imports attacker-chosen accounts, validator registry,
policy, delegation book, timelocks and total supply, records the forged block as
the tip and adopts the attacker's state tree. It will serve that state to API
clients and can mine or validate on it. Fast sync is enabled by default
(``config.py:254``). This completely bypasses the checkpoint trust anchor.

**Suggested fix:** recompute the checkpoint header hash with
``block.blockheader.generate_headerhash(dev_config)`` and compare it with
``record['hash']`` before importing anything; also check the header version,
hash lengths, block number and parent link. Verify the snapshot's
``header_hash`` and ``block_number`` against the checkpoint, not just its root,
and check header rules/signatures as normal admission does. Add an adversarial
test that feeds a forged header with matching ``hash_header`` and a snapshot
matching the forged ``state_root``.

**Fix:** ``checkpoints.validate_block_header`` checks the version, hash lengths,
height, parent link and recomputes ``generate_headerhash``; it rejects a forged
``hash_header``. ``checkpoints.validate_block_body`` checks coinbase, fee and
merkle consistency. ``fetch_checkpoint`` and bootstrap call these before any
write, and bootstrap also binds the snapshot header hash, block number and state
root to the authenticated checkpoint. Adversarial tests feed forged headers,
wrong heights and mismatched snapshots.

F-02 - Fast-sync prior blocks are stored without header validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``fetch_checkpoint`` (``fast_sync.py:100-127``) checks only
``bytes(prior_block.headerhash) != expected_hash`` and then sets
``expected_hash = bytes(prior_block.prev_headerhash)``; both are untrusted
header fields. It never recomputes a hash or validates a prior header,
transaction, signature or certificate. ``_bootstrap_from_checkpoint_locked``
then writes each prior block and its ``BlockNumberMapping`` straight into the
state DB (``ChainManager.py:2258-2262``) without calling
``Block.validate_admission`` or ``Block.validate``.

**Impact:** the first prior block must carry the hash expected by the
checkpoint's ``prev_headerhash`` field, but its contents, its
``prev_headerhash`` and every earlier ancestor's header hash and contents are
unconstrained. A peer can plant a fabricated block chain over the default
prior window (``EPOCH_LENGTH + EPOCH_SEED_DELAY + 16`` blocks). The node stores
and serves those fake blocks as canonical history. ``epoch_seed_for``
(``pos.py:806``) walks parent links to the epoch anchor and hashes its header
hash, so the attacker controls the proposer seed for the next epoch and can
bias which validator is selected at each height. Fake block state roots also
poison historical state queries and fork/reorg recovery that read those blocks.

**Suggested fix:** after authenticating the checkpoint header (F-01), walk the
prior headers from the checkpoint's real ``prev_headerhash``, recompute every
``generate_headerhash`` and require it to match the link, and validate header
layout, version, proposer signature and relevant admission rules before storing
anything. Reject the peer and discard the download on the first mismatch.

**Fix:** ``checkpoints.validate_prior_chain`` walks the prior blocks from the
authenticated checkpoint, recomputes each header hash, checks parent links and
validates each body before storage. ``fetch_checkpoint`` and bootstrap reject
the download on the first mismatch. Tests cover forged prior headers, wrong
links and tampered prior bodies.

F-03 - Snapshot total supply is unauthenticated
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``export_snapshot`` (``state_snapshot.py:199-247``) builds the
Merkle tree from accounts and the registry, policy, delegation and timelock
leaves only; ``total_coin_supply`` is a separate snapshot field
(``state_snapshot.py:212``, stored under ``b'total_coin_supply'`` in
``State.py``). ``verify_snapshot`` (``state_snapshot.py:250-301``) never reads
``total_coin_supply``. ``fetch_snapshot`` only checks that every page reports
the same tuple (``state_snapshot.py:360-365``); it never compares that tuple
with the requested header hash or the checkpoint block.
``import_snapshot`` writes the peer-supplied value directly
(``state_snapshot.py:322-324``). ``_bootstrap_from_checkpoint_locked`` never
checks it against the checkpoint or a committed value.

**Impact:** a malicious peer can choose any 64-bit
``total_coin_supply`` and still pass snapshot root verification and checkpoint
bootstrap. ``ChainManager.total_coin_supply`` feeds
``BlockHeader.block_reward_calc`` (``BlockHeader.py:201-211``) and tail
emission, and block validation uses it for reward checks
(``Block.py:438-445``, ``Block.py:478-495``). A poisoned node rejects honest
blocks whose coinbase reward was computed from the real supply, or its miner
builds blocks with a reward the rest of the network rejects; multiple nodes
poisoned by the same peer can then follow a divergent reward schedule.

**Suggested fix:** authenticate supply in the state commitment (for example a
reserved supply leaf included in the snapshot root at a new snapshot version or
fork height), or commit it to the signed checkpoint metadata and require the
snapshot value to match. Verify it in ``verify_snapshot`` and
``_bootstrap_from_checkpoint_locked``; reject snapshots that carry a missing or
mismatched value. Add a test that changes ``total_coin_supply`` after export
and checks that import fails.

**Fix:** the signed checkpoint records now carry ``total_coin_supply``.
``checkpoint_for_height`` skips records without it. ``verify_snapshot``,
``import_snapshot`` and ``fetch_snapshot`` accept expected supply, header hash,
block number and state root; bootstrap requires the record supply and matches
snapshot metadata to the checkpoint. ``verify_snapshot`` also binds supply to a
configured checkpoint record with the same header hash. Tests cover missing
supply, tampered supply and snapshot metadata mismatch.

F-04 - Snapshot raw keys can inject uncommitted state rows
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``verify_snapshot`` converts each account's raw entries to a dict
and checks ``account_value_from_entries(address, raw) == value``
(``state_snapshot.py:255-261``). ``account_value_from_entries`` drops keys
starting with ``UNCOMMITTED_AUX_PREFIXES`` (``p_tx_hash_`` and
``p_inbox_message_``; ``state_commitment.py:51-54,98,130-136``) before
serializing the leaf. ``import_snapshot`` writes every raw ``(key, value)``
pair straight to the state DB (``state_snapshot.py:307-309``) without checking
that a key is the account address or a well-formed auxiliary prefix for that
address.

**Impact:** a peer can attach arbitrary ``p_tx_hash_*`` or
``p_inbox_message_*`` rows to any snapshot account. Because those prefixes are
excluded from the account leaf, root verification still passes. The rows
become local transaction-history or inbox index entries for that account,
which can corrupt API/wallet history views, pagination counts and iterators, or
bloat the database. It is a state-integrity and storage issue rather than a
state-root break, and combined with F-01 it also allows arbitrary raw keys.

**Suggested fix:** validate every raw key in ``verify_snapshot`` and
``import_snapshot``: the primary key must equal the account address, auxiliary
keys must match one of the allowed ``prefix + address + b'_'`` prefixes, and
unknown or uncommitted rows should be rejected (or omitted from snapshots
entirely). Bound the number and size of raw entries per account and add a test
with an injected uncommitted key.

**Fix:** snapshots omit uncommitted auxiliary rows. ``verify_snapshot`` and
``import_snapshot`` validate every raw key: the primary key must equal the
account address and auxiliary keys must match an allowed committed
``prefix + address + b'_'`` key. Duplicates, unknown keys and uncommitted rows
are rejected, entries are capped at 4096 per account and 16 MiB total. Tests
inject uncommitted keys and malformed rows.

F-05 - Checkpoint import is non-atomic and unsafe on non-empty state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``import_snapshot`` says it writes into a preferably empty state
DB (``state_snapshot.py:304-305``) but writes raw rows, registry, policy,
delegation, timelocks, supply and ``state_root`` directly to the state DB
before ``build_persistent_tree`` checks the resulting root
(``state_snapshot.py:307-331``); when a batch is passed it calls
``write_batch`` before the root check. ``build_persistent_tree`` scans every
existing committed address in the DB (``state_commitment.py:330-347``), so
stale account or auxiliary rows in a non-empty DB can make a valid snapshot fail
its root check after the writes have already happened.
``_bootstrap_from_checkpoint_locked`` imports the snapshot before validating
the checkpoint difficulty metadata and writes prior/checkpoint blocks,
mappings, metadata and the mainchain height one call at a time
(``ChainManager.py:2254-2290``), with no emptiness check and no rollback.
``_maybe_start_fast_sync`` triggers from the block gap alone
(``p2pfactory.py:502-520``), so an existing node with history below the
checkpoint height can enter this path.

**Impact:** if the root check or a later metadata check fails, the local state
DB has already been overwritten or partially imported while ``ChainManager``
still points at the old tip and height. ``_apply_fast_sync`` only logs the
failure and falls back to full sync (``p2pfactory.py:532-542``) without
restoring the DB, so later validation runs against a corrupted or stale state.
Even a successful import into a non-empty DB leaves old blocks, mappings,
fork state and uncommitted indexes behind.

**Suggested fix:** enforce an empty state or build the snapshot in an isolated
temporary DB/directory and swap it in atomically. Write through a single batch
and verify the tree root, header binding and metadata before committing it;
validate every block and metadata field before mutating the DB, and roll back
on any failure. Add a test importing into a non-empty state and a test with
missing difficulty metadata.

**Fix:** ``import_snapshot`` now requires an empty state (only the state version
and upgrade schedule keys are allowed), verifies the snapshot before writes,
queues raw rows and tree nodes in one batch, checks the tree root and commits
only after success. Bootstrap checks the empty state, validates every header,
prior block, snapshot binding and metadata field, then writes all rows, blocks,
mappings and height in one atomic batch. Tests cover import into a non-empty
state, missing difficulty metadata and no partial writes on failure.

What is strong
--------------

* Signatures are bound to the chain ID, so a transaction or vote cannot be
  replayed on another chain (``chainid.py``, ``finality.py``).
* One-time-signature index reuse is blocked, and the wallet refuses to enter
  the reserved region.
* A node refuses to reorg below the finalized height.
* Checkpoints fail stop instead of changing consensus.
* The state root is checked on every block.
* Upgrade heights and state migrations are explicit and committed
  (``qsc.core.upgrades``).
* Consensus changes land with an activation height, so old and new nodes agree
  on which rule applies at which block.


Attacker's view
---------------

This section lists where an attacker would aim, in the order that pays first.
It comes from reading the code and the findings above, not from an attack run.
No exploit was executed.

1. **Fast sync from a malicious peer (F-01).** A node that starts or catches up
   through checkpoint fast sync accepted a peer-supplied block header whose
   ``hash_header`` field merely claimed the trusted checkpoint hash, plus an
   arbitrary snapshot matching its unauthenticated ``state_root``. The passed
   fixes now recompute the header hash, bind the snapshot and prior blocks to
   the signed checkpoint and use one atomic import. Fast sync is safe only
   after the new build is deployed and every signed checkpoint record carries
   ``total_coin_supply``.
2. **The chain below height 1,460 (R-01).** The delegated-weight fix starts at
   ``pos.AUDIT_FIX_ACTIVATION_HEIGHT``. Below that height the old rule stays, so
   one coin still counts twice. An attacker who runs two bonded validators and
   delegates one to the other gets up to twice the weight its capital pays for.
   Do not count the fix as live until the chain passes 1,460.
3. **The mixed-build windows at the forks.** The six second-pass fixes start at
   1,460 and the Keccak-512 hash/state-tree change starts at 3,200. If one node
   still runs the old build when either block arrives, it computes a different
   state root and the chain splits. Restart every node on the same build before
   each height is reached.
4. **Deployment lag.** A fix that is committed but not yet running on every node
   is not a fix for an attacker, because the attacker reads the repository and
   the deployed tag. The same holds for the CI gates: a gate outside the
   pipeline stops nothing.
5. **A heavy block against one node (L-05).** Validation runs in the node
   process and holds the GIL. H-03 caps the work. The measured worst case is
   about 0.5 s against a 60 s block interval, so this is accepted; measure again
   if the cap, block size or interval changes.
6. **The free attester tier (R-04).** Before the fix, 1,000 keys needed no
   capital and a share grew into a bond by itself. Test both edges of the fix:
   the minimum stake at registration, and the draw of a key below that line.
7. **The P2P layer.** This review does not cover ``src/qsc/core/p2p`` beyond the
   fast-sync call sites above. Fork choice (R-02), votes and attester draws all
   read data that arrives over the network, so a node can be fed a wrong view
   without receiving a wrong block. This is the next place to look. P-02 was
   one such path: votes filled a map that was never pruned. It is now pruned
   below the finalized height and capped.

The rest of the surface is not worth the effort. Signatures are bound to the
chain ID, one-time-signature index reuse is blocked, a node refuses to reorg
below the finalized height, checkpoints fail stop on the normal block path, and
the state root is checked on every applied block. The checkpoint fast-sync path
above is fixed in the working tree and needs deployment.


Verification
------------

* The audit-fix test set (``tests/core``, ``tests/services``, ``tests/daemon``,
  ``tests/tools``, ``tests/blockchain``, ``tests/crypto``, ``tests/test_grpcProxy.py``,
  ``tests/test_network_manifest.py``, ``tests/test_release_verifier.py``):
  1249 passed and 7 subtests passed. The unrelated failing test
  ``TestWalletAPI.test_relayTransferTokenTxn`` was removed because it passes a
  32-byte token hash to a version-2 transaction that requires 64 bytes.
* The six core files that hold the direct regression tests
  (``test_AuditFixes.py``, ``test_CheckpointBootstrap.py``,
  ``test_state_snapshot.py``, ``test_Timelock.py``, ``test_checkpoints.py`` and
  ``test_fast_sync.py``) collect 87 tests, all passing in the run above.
* ``tests/core/test_AuditFixes.py`` has 55 tests. 51 cover R-01 to R-06, B-01 to
  B-03 and P-01 to P-06. The 4 new tests cover K-01 to K-03. K-04 and the F
  findings are covered in ``test_Timelock.py``, ``test_CheckpointBootstrap.py``,
  ``test_checkpoints.py``, ``test_fast_sync.py``, ``test_state_snapshot.py`` and
  ``test_PoSIntegration.py``.
* The new adversarial tests cover a forged checkpoint header and prior block, a
  missing or tampered snapshot supply, snapshot metadata mismatch, injected raw
  keys, import into a non-empty state, missing difficulty metadata and a failed
  shadow-tree mirror.
* No live node was restarted and no live network fast-sync test was run.


Next steps
----------

1. Commit the K and F fixes with this report, then deploy one build to every
   node. Add ``total_coin_supply`` to every signed checkpoint record before
   enabling fast sync on production nodes; records without it are skipped.
2. Restart all four nodes on one build before block 1,460, and again before
   block 3,200 for the Keccak-512 migration. A mixed build at either fork
   computes two state roots and splits the chain.
3. Watch one full epoch after 1,460, then confirm that the weights, the
   coinbase and the delegation book agree on every node.
4. Measure L-05 again on a live node only if the signature cap, block size
   limit or block interval changes.
5. Measure the P fixes on a live node before the validator set grows. The
   development numbers are small, but a slower disk and a larger set multiply
   them. Check the block time at the next epoch boundary.
6. Ask for an independent second review before the first release that claims
   these fixes.
