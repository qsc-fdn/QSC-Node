.. _audit-report:

Security audit report
=====================

Draft. 12 December 2026. Updated after remediation.

**Scope:** ``d465c94`` plus the hardening changes in the working tree, and the
remediation work that followed the first draft.
**Method:** manual review of the consensus and state code, block and transaction
validation, staking and finality, the mempool, the gRPC services, the wallet
daemon, the crypto bindings, the configuration defaults and the CI gates. The
review used the existing test suites as a cross-check.

**Verdict:** the consensus core is careful and well documented. This review
found no critical issue. The first draft reported three high, six medium and
seven low findings. After remediation, fourteen of the fifteen remaining
findings are fixed and one low finding is open. The fixes are covered by
regression tests.

A second pass over the protocol rules found six more findings: one high, three
medium and two low (R-01 to R-06 below). All six are fixed and covered by
regression tests. The high one, delegated stake counted twice, decided
consensus weight, so it came first. The fixes share the eviction fork height
(``pos.EVICTION_ACTIVATION_HEIGHT`` = 1200): every node applies them from the
same block.

**Note:** the fixes below were uncommitted changes in the working tree when this
page was written. A release must not claim them until they carry a commit.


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
L-05      Low         Open      Long validation holds the GIL and delays RPC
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


Open finding
------------

L-05 - Long validation holds the GIL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** block validation still runs in the node process. No worker
process, pool or off-thread validation path exists in ``src/qsc/core``.

**Impact:** a block that takes a long time to verify delays the gRPC threads,
not only the chain. H-03 caps the work, so the delay now has a ceiling, but the
ceiling is the whole node's latency, not one thread's.

**Recommendation:** measure a worst-case block against the block interval, then
move validation to a separate process if the margin is thin.


Second review - fixed findings
------------------------------

This pass read the staking, delegation, proposer, attester, certificate and
fork-choice rules. It found the following.

========  ==========  ========  ====================================================
ID        Severity    Status    Finding
========  ==========  ========  ====================================================
R-01      High        Fixed     Delegated stake is counted twice in consensus weight
R-02      Medium      Fixed     Fork choice reads local votes, not committed data
R-03      Medium      Fixed     The epoch seed and attester draw fall back to the main chain
R-04      Medium      Fixed     The free attester tier pays into the bonded set
R-05      Low         Fixed     Liveness penalties pay no reporter
R-06      Low         Fixed     The signature budget counts envelopes, not signatures
========  ==========  ========  ====================================================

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

**Fix:** ``pos.delegated_weight`` (``pos.py:398``) counts each coin once: it
takes the own stake, removes the principal the account delegated out, then adds
what was delegated to it. All three weight paths use it: the proposer set
(``validator_registry.to_validators``), the certificate quorum
(``ChainManager._certificate_signers``) and the finality threshold
(``finality._stake_weights``). The own-bond filter uses the corrected own
stake, so a delegator cannot enter the set on coin it gave away. Below
``pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT`` the old weight is kept, so an older
block keeps its proposer and its coinbase.

R-02 - Fork choice reads local votes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager._pos_branch_should_win`` scores branches with
``pos.PoSState.head``, which reads ``latest_votes``. Votes arrive over P2P and
are not committed in a block.

**Impact:** two honest nodes that have seen different votes can pick different
heads and keep building on them. The chain converges only after a certificate
is committed, so a reorg or a short split is possible in the meantime.

**Fix:** ``ChainManager._committed_votes`` reads the signer list from the
certificate each block commits, and ``pos.ghost_head`` scores the branches with
those votes (``ChainManager.py:1222``). A block's certificate attests its
parent, so a vote is committed data. From ``pos.EVICTION_ACTIVATION_HEIGHT``
two nodes with different local votes derive the same head from the same chain.
Below it the old local-vote rule stays, so an older block is judged as it was.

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

**Fix:** the walk limit is now ``EPOCH_LENGTH + EPOCH_SEED_DELAY``, which covers
the full gap (``pos.py:725``), and a branch that cannot reach its anchor gets no
seed instead of the canonical one. ``_attester_draw_state_hash`` follows the
parent hash to the anchor rather than reading the canonical block
(``ChainManager.py:842``). Below the fork height the old limit and the canonical
fallback stay, so older blocks keep their proposer and attester draw.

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

**Fix:** entry now needs ``pos.ATTESTER_MIN_STAKE`` (5% of the bond) of the
key's own stake, checked at registration, and a key below it is not drawn
(``RegisterValidatorTransaction.py:193``, ``ChainManager.eligible_attesters``).
From the fork height an attester share is paid to the spendable balance, not
auto-staked, so a reward alone never makes a key a proposer
(``pos.attester_only_distribution``). The tier cap, the one-IP rule and the
eviction rule still limit the tier.

R-05 - Liveness penalties pay no reporter
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``PenalizeLivenessTransaction._validate_custom`` requires
``fee == 0``. ``apply`` burns the charge and pays no one.

**Impact:** the same gap that M-02 fixed for slashing is still open for
downtime. A node must spend block space to report a miss and gains nothing, so
the rule depends on goodwill.

**Fix:** a penalty may name a reporter. ``apply`` pays that account a share of
the charge and the rest is burned (``PenalizeLivenessTransaction.py:219``). The
share is 5%, capped at a tenth of the minimum stake (``pos.py:342``), so a fake
report is not worth the block space. Evidence without a reporter burns
everything, as before.

R-06 - The signature budget counts envelopes, not signatures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Block.signature_checks`` charges one check per transaction
envelope (``Block.py:242-256``). A slash transaction verifies two signatures in
one envelope (``SlashTransaction.verify_evidence``).

**Impact:** the count understates the real work. The free-transaction cap
(``pos.MAX_FREE_TXS_PER_BLOCK`` is 2) limits the gap to two extra checks per
block today, so this is not a stall vector now.

**Fix:** ``Block.signature_checks`` charges a slash two checks, because
``verify_evidence`` checks two signatures (``Block.py:242``). Every other class
still costs one. The budget is now the real work, not the envelope count.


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


Verification
------------

* ``tests/core tests/services``: 1081 tests and 7 subtests pass on
  ``19b4d24`` plus the remediation changes.
* The regression tests for the second pass live in
  ``tests/core/test_AuditFixes.py``: 34 tests, including both sides of the
  activation height for R-01, R-03 and R-04.


Next steps
----------

1. Commit the remediation changes. Today they are only in the working tree.
2. Restart every node on the same build before the fork height is reached, then
   watch one full epoch past it. The rules share height 1200, and a mixed
   build splits the validator set.
3. Measure L-05 with a worst-case block and decide if validation needs its own
   process.
4. Ask for an independent second review before the first release that claims
   these fixes.
