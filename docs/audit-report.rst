.. _audit-report:

Security audit report
=====================

Draft. 20 December 2026. Updated after remediation, a seventh review pass, an
eighth review of the uncommitted E-01 and split-prevention changes, a ninth
review of the follow-up fixes, a tenth review of the revised working tree, an
eleventh full code and architecture sweep, a twelfth verification pass over
the uncommitted follow-up fixes, a thirteenth verification pass over the
D-01 to D-12 follow-up fixes, the follow-up fixes for D-13 and D-14, a
fourteenth review of PoS block production timing, a fifteenth verification
pass over the D-15 timing follow-up, and a sixteenth verification pass over the
D-16 to D-18 timing follow-up, a seventeenth review of PQ signature size
limits, the follow-up fix for D-19, an eighteenth review of blockchain
parameters, a nineteenth review of the live mainnet chain, a twentieth
review of the 2-2 precommit split at height 10688, a twenty-fourth review
of commits ``e55aca2`` and ``09e8e53`` on 2 January 2027, and a re-audit of
its pass-25 fixes in the working tree.

**Scope:** ``d465c94``, the remediation work that followed the first draft,
``fc8d425`` with the Keccak-512 migration, state-tree pre-build, checkpoint
fast-sync and state-snapshot changes, ``25c257a`` with the K and F fixes, the
uncommitted E-01 minimum-stake, split-prevention, RPC, tool and P2P edits and
their follow-up fixes in the working tree, the eleventh-pass full sweep of
validation, P2P sync, finality, governance, wallet, API and tooling code, and
the twelfth-pass review of the changes that claim to fix C-01 to C-32, the
thirteenth-pass review of the changes that claim to fix D-01 to D-12, the
D-13 and D-14 follow-up fixes, the fourteenth-pass review of PoS proposer
timing, round selection and live block cadence, the fifteenth-pass review of
the D-15 timing follow-up, the sixteenth-pass review of the D-16 to D-18
timing follow-up, the seventeenth-pass review of PQ signature size limits, the
D-19 follow-up fix, the eighteenth-pass review of blockchain parameters, the
nineteenth-pass read-only review of the live mainnet chain at heights
10678-10684 on 25 December 2026, the twentieth-pass review of the 2-2
precommit split at height 10688 on 25 December 2026, the live recheck at
11:50 HKT and the height 10807 stall on 25 December 2026, the twenty-third
review of commits ``53a5567`` through ``7d9daf1``, its re-audit, the
twenty-fourth review of commits ``e55aca2`` and ``09e8e53`` on 2 January 2027,
and the re-audit of the pass-25 fixes in the working tree.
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
three low findings (K-01 to K-04 below). All four are fixed in ``25c257a``
and covered by regression tests. K-01 was a consensus state-root mismatch for
blocks that carry a policy update.

A sixth pass reviewed checkpoint fast sync and state snapshots: checkpoint
header authentication, prior-block import, snapshot metadata and supply
binding, snapshot raw-key import, and import into a non-empty state. It found
one critical, two high, one medium and one low finding (F-01 to F-05 below). All
five are fixed in ``25c257a`` and covered by adversarial regression tests. Fast
sync is safe to enable after these fixes are deployed and every signed
checkpoint record carries ``total_coin_supply``.

A seventh pass checked the validator bond and delegation economics. It found
one high design issue (E-01 below): with four validators bonded at the
1,000 QSC minimum, slightly more than 2,000 QSC can halt finality and 8,000 QSC
can reach a two-thirds quorum against the honest set. The issue is a consensus
parameter and delegation-design choice, not a code defect. The uncommitted
working tree raises the floor and caps delegated weight. A follow-up after the
ninth pass removes the vote-replacement rule so vote-equivocation slashing
stays effective after height 4,800; the E-01 parameters are in the working
tree, with live verification of the 100,000 QSC own stakes still required
before deployment (E-02 is fixed in code and tests; the cutover remains a
deployment precondition).

An eighth pass reviewed the uncommitted working-tree changes that attempt to
address E-01 and the block-4,665 split: the 100,000 QSC minimum stake and
registration bond at height 4,800, the new vote-replacement and fork-choice
rules, and the accompanying RPC, tool and P2P edits. It found four high-severity
problems in the split-prevention rules (S-01 to S-04), two high and two medium
problems in the E-01 cutover and height-gating work (E-02 to E-05), and one low
test-and-hygiene finding (E-06).

A ninth pass reviewed the follow-up working-tree fixes for S-01 to S-04 and
E-02 to E-06. It confirmed S-02, S-04 and E-03 are fixed, but found S-01 still
open: the new slashing filter rejected all known same-height vote pairs after
activation, so vote equivocation was no longer slashable, and validity depended
on which blocks a node had stored. S-03, E-02, E-04, E-05 and E-06 also retained
open issues.

A follow-up after the ninth pass removes vote replacement instead of trying to
exempt it from slashing. Validators sign one vote per height again, so every
distinct same-height vote pair remains slashable and ``SlashTransaction``
validation does not read local block storage (S-01, S-03). The follow-up also
gates eviction on the eviction floor (E-04), removes the legacy display values
and requires explicit heights/mins (E-05), and adds the justified-height,
gradual-burn, real slash-validation, API and run-node tests plus a cutover
shortfall check (E-02, E-06).

A tenth pass reviewed the revised working tree. It confirmed that the strict
single-vote lock resolves S-01 to S-03, the committed-vote fork choice resolves
S-04, and the E-03, E-04 and E-05 code paths are present. It found that E-02 is
still a hard cutover with only a startup warning, that the top-up test uses a
mock stake map rather than a real ``StakeTransaction``, that ``cutover_shortfall``
misses stake delegated out, and that several test claims in E-06 are overstated.
It also recorded residual issues T-01 to T-06 below.

A follow-up after the tenth pass fixes those residual issues: equivocation
purges the earlier local ``PoSState`` attestation and latest vote (T-01),
``cutover_shortfall`` subtracts delegated-out principal (T-02), coinbase and
proposer reward thresholds use the child height (T-03),
``PolicyUpdateTransaction`` updates the validation container only after all
checks pass (T-04), zero-fee protocol transactions bypass a positive relay
minimum fee (T-05), and the per-height vote lock is documented as an accepted
design (T-06). Tests now cover a real ``StakeTransaction`` top-up across the
activation, a known-block equivocation, the key-rotation bond path, the
policy-container mutation cases, the relay-fee exemption and the reward
boundary. The work is still uncommitted and no live node test was run.

An eleventh pass widened the review to the remaining code and architecture:
multi-transaction block validation, fork choice, the attestation cache and
Keccak boundary, delegation rewards and governance weight, the timelock
escrow, the whole checkpoint-fast-sync and block-download state machine, the
wallet daemon, API startup security and the tools. It found one critical issue
(C-01), eleven high findings, sixteen medium findings and several low/tooling
issues (C-01 to C-32 below). All were open at the time of that review and are
now fixed in the uncommitted working tree. In particular,
``Block.validate`` rejects valid blocks with two sequential transactions from
one sender, GHOST starts at the canonical tip and rejects all side branches,
the fast-sync caller references an undefined ``record`` so fast sync always
fails, and the new delegated-weight cap is applied retroactively from height
1,460. The fast-sync trust fixes in F-01/F-02 were not sufficient while the
fetch path was broken. The follow-up after the eleventh pass fixes C-01 to
C-32, adds regression tests, and keeps the 4,800 activation as the single
consensus change point; one build with this work must still be deployed and
retested on the live network before the 4,800 cutover.

A twelfth pass verified those follow-up changes against the code and reran the
full project test set (1266 passed, 7 subtests passed). Most of C-01 to C-32
were fixed, but the pass found twelve open defects in the follow-up work,
including a rollback path that still dropped the unfinalized chain before a
side block was fully validated (D-01), a withdrawal revert that could not
restore the parent state root (D-02), fast sync remaining unusable on a
normally started node (D-03), and an ungated policy-record change that broke
historical replay if a chain already contained an approval update (D-05). The
follow-up after that review fixes D-01 to D-12 and the incomplete sides of
C-05, C-08, C-09, C-14, C-15, C-20, C-21, C-23 and C-30. A thirteenth pass
verified those fixes and reran the full suite (1281 passed, 7 subtests passed).
It confirms D-02 to D-10 and D-12, but found two open regressions: a
timelock-sweep revert that still fails the parent state root when the escrow is
credited earlier in the same block (D-13), and failed competing-branch restore
that leaves finality votes/finalization from the abandoned blocks in place
(D-14). The follow-up after that review fixes both regressions: it records the
exact swept timelock amount for fresh-container reverts, defers finality until
every ready block has been applied, and checks the rollback result before
restoring the old chain. D-01 to D-14 are now Fixed.

A fourteenth pass reviewed PoS block production timing after the live network
showed a mean block time around 150 seconds against the 60-second target. It
found one open high-severity issue (D-15): blocks are timestamped when the
candidate is created but broadcast only after ``pos_block_interval``, so peers
receive each parent already one interval old; ``Miner._current_round`` then
starts at round 1 instead of round 0, all recent blocks are round 1 or 2, and
fallback rounds wait on a staggered 60-second monitor poll. The review also
recorded the stale ``validator-a`` mining configuration on ``node-a`` as an
operational note. The follow-up fixes D-15: a candidate now carries its
broadcast-slot timestamp, fallback wakes on the next round boundary, a new tip
clears stale candidates, and a normal on-time round-1 fallback is not counted
as a missed round-0 slot. A fifteenth pass verified that follow-up and found
three follow-up issues (D-16 to D-18): a round-0/round-1 boundary race, a
liveness grace that suppressed real misses and depended on a locally configured
interval, and a 20 Hz monitor busy-loop when the parent was older than the
capped round horizon. The follow-up fixes all three: round 1 waits a protocol
grace after the round-0 slot, every later-round block counts as a missed round-0
slot without reading local config, and the capped boundary schedules one
interval ahead. A sixteenth pass verified the D-16 to D-18 follow-up: round 1
now waits the protocol propagation grace, liveness counts every later-round
block without reading local block-interval config, and the capped round horizon
schedules one interval ahead instead of busy-looping. The focused timing,
miner and PoS tests pass and no new defect was found in the timing path.
D-15 to D-18 are Fixed. A seventeenth pass reviewed the PQ signature sizes and
transaction size limits after the signature size was reported larger than
expected. The actual signatures match their FIPS sizes (ML-DSA-44/65/87:
2,420/3,309/4,627 B; SLH-DSA-SHA2-256s: 29,792 B), but it found D-19: the
per-type transaction size allowance uses the SLH-DSA maximum for every
stateless key, so ML-DSA transactions are allowed about 25-27 KB more than
their scheme-specific limits. D-19 is Fixed in the follow-up: ``_max_size_limit``
now uses the public key's own scheme signature size and public-key growth,
and no historical transaction on the live chain relied on the wider ML-DSA
allowance. No live node was changed by the review.

An eighteenth pass reviewed the protocol constants, genesis allocation,
economic parameters, certificate and attester sizing, fee-market and
block-size settings, and node configuration parameters against the code and
documentation. It found six medium and three low open issues (D-20 to D-28):
unfunded genesis stake allocations and a supply-counter mismatch (D-20); a
100,000 QSC bond that cannot fill the designed 1,024 bonded slots and a
fresh-chain cliff (D-21); PQ certificate sizing and retention parameters that
are miscalculated for SLH-DSA keys (D-22); a committee threshold that drops
and evicts free attesters above 100 bonded validators (D-23); missing attester
signatures paying the attester slice to the proposer instead of the bonded set
(D-24); a 2% annual tail emission from block 1 that contradicts the fee-market
and roadmap docs and dominates main emission (D-25); a permanent 4 MiB
zero-fee block tier (D-26); ignored or inconsistent configuration parameters
(D-27); and operator documentation still describing pre-4,800 parameters and
incorrect certificate sizes (D-28). No live node was changed. A follow-up in the
working tree fixes D-20 and D-22 to D-28: new genesis stakes are funded from the
max-supply account and over-cap allocations are rejected; the registry cap is
1,400 (1,000 free attester slots plus 400 bonded slots); a certificate above
1 MiB is rejected from the parameter activation height; drawn attesters are kept
in certificates above the committee threshold; the no-attester 5% slice goes to
the bonded set from the parameter activation height; the 2% tail emission is
confirmed and the docs now match it; the base fee has a nonzero floor from the
same height; ignored parameters, timestamp tolerance and block-time comments are
fixed; and the operator docs use the height-aware parameters and measured
certificate sizes. D-21 is partial: the capacity is reconciled to 400 bonded
slots, but the height-4,800 floor is still a hardcoded live-chain migration
constant for fresh builds. The new consensus rules share
``pos.PARAMETER_FIX_ACTIVATION_HEIGHT`` = 6,000; the live chain was at 5,834
when the height was set.

A nineteenth pass monitored the live mainnet chain read-only on 25 December
2026 (height 10678 to 10684). The chain was live, SYNCED and finalized at the
tip, with no reorg, conflicting finality or equivocation event. It found two
high, three medium and one low open operational and liveness issues (LC-01 to
LC-06): round-0 proposer misses on about 85% of blocks, liveness penalty
exposure of all four bonded validators, a retired validator key on ``node-a``,
an unstable and lagging peer, false validation failures on duplicate gossip,
and a finality quorum with one bonded validator of margin. No live node was
changed. A follow-up in the working tree fixes LC-01, LC-05 and the code part
of LC-04: the round-0 miner retries the certificate without blocking the
reactor, duplicate
gossip is ignored before validation and during sync, and a stale block at or
below the finalized height adds no misbehavior score. LC-02 now has a
working-tree consensus fix at height 10,950; LC-03 and LC-06 need node or
validator operations. The focused set passed 281 tests and the full suite
passed 1572 tests with 7 subtests. No live node was changed.

A twentieth pass audited the 2-2 precommit split at height 10688 on 25
December 2026 from the incident record and the read-only validator logs. It
found three open issues (VS-01 to VS-03): the 2-2 precommit split has no
automatic recovery; cross-round prevotes can build two precommit sets; and a
late round-1 block from validator-f raced the round-2 proposer tencent-node,
so two valid blocks existed at height 10688. The chain stalled for about 95
minutes and recovered only after a manual ``finality.json`` reset and
restart. No live node was changed by this review.

A live recheck at 11:50 HKT found LC-01, the LC-04 code part and LC-05 fixed
and active on all four remote validators. LC-03 was fixed on ``node-a`` at
10:07 HKT. LC-02 and LC-06 stay open. The same check found a new fork-choice
problem on local ``node-a`` after two blocks at height 10779.

A second live stall started at height 10807 at 11:50:55 HKT on 25 December
2026. It found four more open issues (VS-04 to VS-07): a hard ban on a
download header mismatch isolated validator-f during fork recovery; a
10-minute block-processing lock blocked validator-e; queued handshakes
expired and made validator-e ban all peers; and the losing block at height
10806 did not switch to the finalized block. The chain was still at height
10807 at 12:38 HKT.

A follow-up in the working tree fixes LC-02, VS-01 to VS-04, VS-06 and VS-07.
The consensus fixes (LC-02, VS-01 and VS-02) activate at height 10,950, so
every node must run the new build before that height. VS-05 stays open: block
validation and apply still run synchronously in the reactor thread. The
focused test set passed 429 tests. No live node was changed.

A twenty-first pass reviewed the uncommitted pass-20 changes on 25 December
2026. The new regression file passed 24 of 25 tests and the related existing
tests passed 193 of 194. It found five issues (P20-01 to P20-05): a broken new
snapshot test, a prevote round limit that rejects valid rounds and breaks the
height-10688 split test, an incomplete prevote memory bound for unknown
blocks, repeated wallet key encryption on every key access, and an overbroad
nonce-conflict exemption for liveness penalty transactions. The live chain
recovered and finalized block #11384 by 22:39 HKT. This review changed no code
or node.

A twenty-second pass reviewed commit ``407090f`` on 28 December 2026. The
focused test set passed 63 tests. It found three issues (P22-01 to P22-03): an
ambiguous hex/base64 REST parser, an untested unknown-block round fallback with
a copied round formula, and rejected far-future prevotes kept in the seen-vote
cache. The follow-up fixes all three in the working tree with regression tests.
The Docker, entrypoint, docs and line-ending changes matched the code. No live
node was changed.

A twenty-third pass reviewed commits ``53a5567`` through ``7d9daf1`` and the
uncommitted snapshot and sync changes on 2 January 2027. The focused set ran
103 tests: 102 passed and 1 failed. It found five open issues (P23-01 to
P23-05): the file fast-sync path calls the dictionary apply function and
fails, file snapshot import breaks checkpoint bootstrap atomicity, archived
snapshot serving reads the whole state for each page, an incident test has a
stale assertion, and the download window docs no longer match the code. The
pass-22 fixes in ``6e3b482`` match the earlier findings. No live node was
changed.

A re-audit of the pass-23 fixes on 2 January 2027 confirmed all five are fixed.
The focused set passed 116 tests, and a direct file bootstrap on a genesis-only
state applied block 2 correctly. It found two remaining performance issues
(P24-01 and P24-02): the file fast-sync path verifies the snapshot four times,
and each archived snapshot page request still decompresses from the start of
the file. No live node was changed.

A twenty-fourth pass reviewed commits ``e55aca2`` and ``09e8e53`` and the
issues in the review report of 2 January 2027. It confirmed both P24 fixes.
``mypy --config-file mypy.ini`` reports six errors in ``state_snapshot.py``,
so the quality gate fails. The review found open issues P25-01 to P25-10: the
mypy errors, a binary snapshot format that breaks downgrade, ``keep=1`` pruning
and unpruned old archives, a crash-unsafe chunked import, missing snapshot
byte limits, a page cache that does not self-heal, an archive worker with no
retry and an unbounded queue, the prevote-support wiring change, a pre-verified
import path that skips raw account checks, and fast-sync temp files in the
system temp directory. The reported runtime bug in ``import_snapshot_file``
did not reproduce. No live node was changed.

A re-audit of the pass-25 fixes on 2 January 2027 confirmed all ten findings
are fixed in the working tree: P25-01 to P25-07 and P25-09 to P25-10 in code
and tests, and P25-08 in documentation. ``mypy --config-file mypy.ini`` now
passes with no errors. The focused snapshot, archive and fast-sync tests
passed 38 tests. The full devnet regression suite passed 8 tests in 337.83s.
The full non-integration suite was not run and no live node was changed.

**Note:** the remediation commits through ``25c257a`` are on ``main``: the
second-pass fixes start at 1,460 (``pos.py``, ``ChainManager.py``,
``test_AuditFixes.py``), the third- and fourth-pass fixes are included, the
Keccak-512 migration starts at 3,200, and the K and F fixes are in
``25c257a``. The fourth-pass fixes change no state root and can go live at once;
the R and B fixes must not be called live until the chain passes 1,460. The
seventh-pass report update, the E-01/split-prevention changes reviewed in the
eighth and ninth passes, the follow-up fixes reviewed in the tenth pass and
fixed after it, and the eleventh-pass report update are uncommitted at the time
of writing.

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

No open findings remain from the first six passes. After the follow-up to the
tenth pass, S-01 to S-04, E-02 to E-06 and T-01 to T-05 are fixed in the working
tree, and T-06 is accepted and documented. The K and F fixes are committed in
``25c257a`` and need deployment. The eleventh review below then found new open
issues in the current checkout, including the critical block-validation bug
C-01 and the broken fast-sync path C-03; see the fifth through eleventh reviews
below.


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
candidate root and three lower-severity edge cases. All four are fixed in
``25c257a``.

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
non-atomic import. All five are fixed in ``25c257a``.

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

Seventh review - validator bond and delegation economics
---------------------------------------------------------

This pass checked the cost of attacking the bonded validator set rather than a
code path: the minimum stake and registration bond, the finality thresholds,
slashing, the live-proposer rule and delegated weight. It found one open
high-severity economic issue (E-01). The numbers below use the 40M QSC genesis
supply (``config.py:572``) and assume four validators each bonded at the
1,000 QSC floor.

========  ==========  ========  ========================================================
ID        Severity    Status    Finding
========  ==========  ========  ========================================================
E-01      High        Fixed     Minimum bond leaves finality cheap to halt or capture
========  ==========  ========  ========================================================

E-01 - Minimum bond leaves finality cheap to halt or capture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.MIN_STAKE`` and ``pos.REGISTRATION_BOND`` are both 1,000
QSC (``pos.py:34,245``). Registering moves the bond from the spendable balance
to the registrant's own ``staked_balance``
(``RegisterValidatorTransaction.py:256-258``); it is refundable after
``stake_unbonding_blocks`` (20,160 blocks, 14 days at a 60 s target,
``config.py:230``), not burned. A block above the checkpoint floor requires a
finality certificate for its parent carrying
``need_stake = (2 * total_stake + 2) // 3`` (``finality.py:432``,
``ChainManager.py:1499-1535``). Slashing burns only the offender's own
``staked_balance`` and ``unbonding_balance`` (``SlashTransaction.py:337-360``);
delegated stake increases the validator's quorum weight
(``ChainManager.py:1191-1227``) but the delegator's principal stays on the
delegator's account. Withholding votes is not slashed: the 100 QSC liveness
penalty is for missed proposer slots (``pos.py:114``). The live-set rule
(``pos.py:701``, ``finality.py:457``) does not remove an attacker's weight
while the attacker remains in the live-proposer window.

**Attack cost:** let ``H`` be the honest bonded stake and ``A`` the attacker's.
A certificate needs ``ceil(2 * (A + H) / 3)`` total stake; a certificate
carrying only the attacker's stake can finalize a competing block when
``A >= 2H``.

* **Halt finality:** any stake strictly greater than one third of the total,
  ``A > H / 2``, leaves the honest validators below the two-thirds threshold.
  With ``H = 4,000`` QSC (four minimum-bond validators), ``A = 2,001`` QSC is
  enough: the honest 4,000 cannot reach ``ceil(2 * 6,001 / 3) = 4,001``. That
  is 0.005% of the 40M genesis supply. No equivocation is needed, so no stake
  is slashed.
* **Finalize a competing fork:** ``A = 2H = 8,000`` QSC gives the attacker
  exactly two thirds of 12,000. That is 0.02% of the genesis supply, split
  across eight 1,000 QSC keys or held in one account. If the attacker signs
  two conflicting votes, the 100% slash reaches only its own
  ``staked_balance``, not delegated principal.
* **Delegated amplification:** one 1,000 QSC validator with 7,000 QSC
  delegated to it has 8,000 QSC quorum weight but only 1,000 QSC of slashable
  own stake. Delegators lose only rewards if the validator equivocates, so a
  borrowed delegation can supply most of the two-thirds weight with one eighth
  of the slashable capital.

**Impact:** if the four live validators are bonded near the minimum, the chain
is one low-cost liveness withdrawal from stalling and one low-cost stake
purchase from a conflicting two-thirds certificate. The cost scales with
honest total bonded stake, not with the number of validators: if the live
validators hold ``H`` in total, the thresholds are still ``H/2`` to halt and
``2H`` to finalize. The bond floor is what sets the minimum honest stake;
actual cost rises if validators bond more than the floor, so remediation should
raise the floor and verify actual total bonded stake.

**Suggested fix:** raise ``pos.MIN_STAKE`` and ``pos.REGISTRATION_BOND`` behind
new activation heights so old blocks still validate under the old constants,
and set the floor so total honest bonded stake is meaningful relative to the
value the chain secures. In parallel, cap a validator's consensus weight
relative to its own slashable stake (or make delegated stake slashable) so
delegation cannot create large quorum weight with little at risk. Add tests
that pin the halt and finality thresholds and the delegated-weight cap. This
finding is open; the code changes above do not address it.

**Fix (uncommitted, reviewed in the ninth and tenth passes and followed up
after them):** the minimum stake and registration bond rise to 100,000 QSC at
``pos.MIN_STAKE_100K_ACTIVATION_HEIGHT = 4800``. New registrations and
eligibility both use the 100,000 QSC floor at height 4,800. From the
delegated-weight activation height, incoming delegation is capped at one times
the validator's own slashable stake in ``pos.delegated_weight``. Proposer
selection, certificate weights, rewards and finality all call the same helper.
The follow-up removes vote replacement, so vote-equivocation slashing remains
effective after 4,800 (S-01), adds a real ``StakeTransaction`` top-up test that
proposes across the activation with the same validator key, and adds
``pos.cutover_shortfall`` and a node-start warning to check live own stake
before the cutover (E-02, T-02). Tests cover the cap, the scaled thresholds and
the real top-up path. The live 100,000 QSC own-stake claim remains a deployment
precondition to check with the new helper or node warning before block 4,799;
``cutover_shortfall`` now subtracts delegated-out principal.

Eighth review - E-01 and split-prevention changes
--------------------------------------------------

This pass reviewed the uncommitted working tree after the seventh pass: the
100,000 QSC minimum-stake activation, the vote-replacement and fork-choice
changes intended to prevent a split, and the accompanying RPC, tool and P2P
edits. The review read the code and tests but could not run the tests because
the review environment lacked the project's Python dependencies
(``structlog``). The follow-up fixes were reviewed again in the ninth pass and
revised after it; the statuses below reflect the revised working tree.

========  ==========  ========  ========================================================
ID        Severity    Status    Finding
========  ==========  ========  ========================================================
S-01      High        Fixed     Vote replacement conflicts with equivocation slashing
S-02      High        Fixed     Vote replacement is arrival-order dependent
S-03      High        Fixed     Superseded votes leave PoSState stale
S-04      High        Fixed     Fork choice reads node-local vote history
E-02      High        Fixed     100,000 QSC floor is a hard cutover cliff at 4,800
E-03      High        Fixed     Delegated-weight cap is still not implemented
E-04      Medium      Fixed     Liveness penalty and legacy constants are not height-gated
E-05      Medium      Fixed     RPC, CLI and tools still report the legacy bond
E-06      Low         Fixed     New tests miss the transition and adversarial cases
========  ==========  ========  ========================================================

The follow-up closes E-02 and E-06 in code and tests: the 4,800 cutover keeps
no grace window by operator decision, the top-up path uses a real
``StakeTransaction``, ``cutover_shortfall`` checks own stake, and the missing
adversarial, transition, API, tool and residual-case tests are added. Deployment
still depends on an independent live-stake check before block 4,799.

S-01 - Vote replacement conflicts with equivocation slashing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``FinalityManager.on_vote`` now accepts a second vote for the
same unfinalized height when ``pos.vote_supersedes`` judges the new block
better (``finality.py:800-821``). ``SlashTransaction.verify_evidence`` still
accepts any two distinct valid vote signatures at one height as equivocation
and has no activation-height or better-block exception
(``SlashTransaction.py:225-238``).

**Impact:** a validator that uses the new rule signs two distinct votes at one
height. Any observer who collects both can submit a valid ``SlashTransaction``
and burn the honest validator's stake. Nodes that see the two votes in
different orders can also disagree about whether to slash, because the
in-memory check is arrival-order dependent (S-02). The vote replacement cannot
be safe until the slashing rule and the vote rule agree.

**Suggested fix:** make the slashing rule recognise the same activation height
and better-block ordering (and keep a way to slash contradictory votes outside
that rule), or replace the mechanism with one that never signs two different
messages at one height. Add tests that build slashing evidence from a
legitimate replacement and verify it is rejected/accepted consistently.

**Fix (follow-up after the ninth pass, reviewed in the tenth pass):** the
vote-replacement rule is removed instead of exempting it from slashing.
``FinalityManager.vote_tip`` refuses a different block at the same height, and
``on_vote`` treats any second distinct signed vote for the same height and key
as equivocation again. ``vote_supersedes``, ``block_preferred``,
``block_vote_key``, the pending-vote buffer and
``SlashTransaction._vote_evidence_allowed`` are removed, so vote evidence is
valid for any two distinct signed votes at a height and validation does not
read local block storage. ``PoSState.add_attestation`` rejects a second hash at
the same height and keeps the first attestation. Tests cover both arrival
orders, both with unknown-block hashes (the test does not actually create a
known height-2 block), a justified height, a real post-4,800
``SlashTransaction.validate_all`` with real signatures, and the absence of
block-store reads. The post-tenth follow-up purges the equivocator's earlier
``PoSState`` attestation, ``latest_votes`` entry and pending key (T-01).

S-02 - Vote replacement is arrival-order dependent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``finality.py:800-840`` sets ``superseded`` only when the newly
received vote is better than the first vote received for that key and height.
``pos.vote_supersedes`` (``pos.py:672-683``) also compares blocks through
``block_vote_key`` (``pos.py:648-669``), which returns ``None`` if the local
node has not stored a block yet.

**Impact:** if a validator moves from a worse block A to a better block B, a
peer that receives A then B accepts the change, while a peer that receives B
then A (or receives a delayed A after B, or receives a vote for a block it does
not know) flags the validator as equivocated, discards all its votes, and may
submit slash evidence. Different network delivery orders therefore give
different vote sets, bans and slash decisions on different nodes. The test at
``tests/core/test_SplitPrevention.py:128-141`` only covers the favourable
order and patches verification.

**Suggested fix:** make the decision independent of receipt order, and defer or
buffer votes for unknown blocks until the block is known instead of treating
them as equivocation. Test both arrival orders and an unknown-block arrival.

**Fix (follow-up after the ninth pass, reviewed in the tenth pass):** vote
replacement is removed entirely, so there is no arrival-order comparison to
depend on. Both arrival orders mark the second distinct same-height vote as
equivocation and keep the first vote as the evidence; ``_pending_votes`` is
gone. Tests cover both arrival orders and a known stored height-2 block against
an unknown hash (E-06).

S-03 - Superseded votes leave PoSState stale
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** after accepting a replacement, ``on_vote`` calls
``self._pos_state.add_attestation(...)`` for the new vote
(``finality.py:852-859``), but ``PoSState.add_attestation`` rejects a second
different hash at the same height and returns ``False`` (``pos.py:1144-1161``);
the return value is ignored. The old vote remains in
``PoSState.attestations`` and ``latest_votes``, while the old entry in
``self._votes`` is removed (``finality.py:778-790``).

**Impact:** the local vote set and the PoS justification state disagree after a
replacement. The old block can still be justified or finalized from stale
``PoSState`` attestations, and the new vote is never counted there. On a split
height this can make a node finalize the branch it just abandoned or fail to
finalize the branch it voted for.

**Suggested fix:** add an explicit replace path to ``PoSState`` that removes the
superseded attestation and updates ``latest_votes`` atomically, and check the
return value from ``add_attestation``. Test justification and local
finalization after a replacement.

**Fix (follow-up after the ninth pass, reviewed in the tenth pass):** vote
replacement is removed, so there is no superseded vote to leave ``PoSState``
stale. ``PoSState.add_attestation`` again rejects a second, different hash for
the same key and height and keeps the first attestation and ``latest_votes``
entry. ``FinalityManager.on_vote`` treats the second distinct vote as
equivocation and does not add it as an attestation. Because a justified height
cannot receive a replacement vote, its ``justified_heights`` and ``justified``
entries cannot become stale. Tests cover the second-hash rejection and a
conflicting vote at a justified height. The post-tenth follow-up removes the
equivocator's earlier attestation from ``PoSState.attestations`` and
``latest_votes``, and clears the pending key (T-01).

S-04 - Fork choice reads node-local vote history
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager._pos_branch_should_win`` reads
``self.get_last_vote()`` from the node's persisted ``finality.json`` state and
refuses a side branch that abandons that vote unless it offers a better block
(``ChainManager.py:1815-1835``). The same-height tie-break returns before the
GHOST comparison for sibling tips (``ChainManager.py:1836-1843``).

**Impact:** fork choice is no longer a deterministic function of the chain and
received blocks. Two nodes with the same chain but different local vote history
(one validator voted, a non-validator or restarted node did not, or the two
voted on different forks) can choose different heads. The design already
requires fork choice to derive from committed certificates/votes so all nodes
agree (``ChainManager.py:1730-1745``). The tie-break can also override a
majority certificate for sibling blocks.

**Suggested fix:** remove local vote history from consensus fork choice; express
the split-prevention preference solely in committed block/header ordering and
certificates. Keep any "do not abandon my vote" behaviour local to the voting
strategy, not to branch acceptance. Add tests with nodes that have different
``last_vote`` values.

**Fix:** ``ChainManager._pos_branch_should_win`` no longer reads
``get_last_vote`` and no longer applies the local tie-break before the committed
GHOST comparison. Fork choice now uses only chain data and committed votes. A
test makes any local-vote read fail, supplies a non-empty validator set, and
confirms the GHOST branch calls the committed-vote path. The follow-up also
passes ``min_stake=eligibility_min_stake_at(ancestor_height)`` when reading
validators from the ancestor state, so the threshold and the state height agree
at the 4,800 boundary; a test pins that argument.

E-02 - The 100,000 QSC floor is a hard cutover cliff at 4,800
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.min_stake_at`` switches from 1,000 to 100,000 QSC at
height 4,800 (``pos.py:39-56``). From that height the new threshold is used by
proposer selection (``pos.py:714-718``), certificate weights
(``ChainManager.py:1224-1228``), eligible attesters
(``ChainManager.py:1265-1269``), coinbase rewards
(``ChainManager.py:1656-1672``, ``Miner.py:359-361``), finality weights
(``finality.py:1139-1146``) and registration (``RegisterValidatorTransaction.py``).
Existing 1,000 QSC validators are **not** forced to re-register: their registry
entries stay, ``PenalizeLivenessTransaction`` does not evict them merely for
being below the new floor (``PenalizeLivenessTransaction.py:247-252``), and a
``StakeTransaction`` can top up the same account. However, from 4,800 they no
longer count as bonded proposers or quorum weight.

**Impact:** ``proposer_for(4800)`` reads the parent state at block 4,799, so
top-up transactions must be included by block **4,799**. If every live
validator is still below 100,000 QSC at that point, ``proposer_for`` returns
``None`` and the chain cannot produce block 4,800 at all. There is no grace
period or fallback, and both the stake rise and the split-prevention change
activate at the same height, only about 135 blocks above the reported block
4,665 incident. A mixed build across 4,800 also splits the chain as at the
earlier fork heights.

**Suggested fix:** define and test a transition path before activating this
height: either a grace window/fallback for legacy validators, or an explicit
verified top-up cutover with tests proving existing validators can reach the
floor and continue proposing without re-registration. Do not set the activation
height until every live validator has the required spendable balance and
top-up transaction included.

**Fix (follow-up after the ninth pass, reviewed and completed after the tenth
pass):** the height-4,800 cutover keeps no grace window, as the operator states
every live validator already holds at least 100,000 QSC staked. The follow-up
closes the tenth-pass limits:

* ``test_real_stake_transaction_top_up_continues_across_activation`` uses a
  real chain and a real ``StakeTransaction``. It applies the top-up in the
  block before activation, checks the committed own stake, and proposes the
  activation block with the same validator key, proving that no
  re-registration is needed.
* ``pos.cutover_shortfall`` now subtracts delegated-out principal before it
  compares the stake with the floor (T-02), using the same rule as
  ``to_validators``. A validator with 100,000 QSC staked and 50,000 QSC
  delegated out appears in the shortfall list with 50,000 QSC own stake.
  ``QRLNode`` calls the helper on startup to warn before the cutover.
* ``proposer_for(4800)`` still requires at least one validator with 100,000 QSC
  own stake at the parent of 4,800. Deployment depends on verifying every live
  validator's own stake before block 4,799. No live node check was run in this
  tree. The one-miss penalty at an exact 100,000 QSC bond is covered by the
  eviction-buffer fix in E-04.

E-03 - Delegated-weight cap is still not implemented
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.delegated_weight`` (``pos.py:507-520``) is unchanged; the
weight is still ``own + delegated_in`` with no cap. The seventh-pass suggested
fix asks for a cap relative to the validator's own slashable stake or making
delegated stake slashable, plus tests pinning the cap and halt/finality
thresholds (``docs/audit-report.rst:1057-1064``). None of that is in the
working tree.

**Impact:** at the new 100,000 QSC floor one validator with 100,000 QSC own
stake and 700,000 QSC delegated still carries 800,000 QSC quorum weight with only
100,000 QSC slashable. Raising the floor 100x raises the honest cost to
``H = 400,000`` QSC (halt at about 200,001 QSC and capture at 800,000 QSC, or
0.5% and 2% of the 40M genesis supply), and the delegation amplification
remained until the cap below was added.

**Suggested fix:** cap consensus weight at a protocol-defined multiple of the
validator's own slashable stake (or make delegated stake slashable), apply it
to proposer selection, certificates and coinbase consistently, and add tests
that pin both the halt/finality thresholds and the delegated-weight cap.

**Fix:** ``pos.delegated_weight`` caps incoming delegation at
``DELEGATED_WEIGHT_CAP_MULTIPLE = 1`` times the validator's own slashable stake.
``validator_registry.to_validators``, ``ChainManager``, ``finality`` and reward
paths use the same helper. Tests pin the cap and the new-floor thresholds. The
cap still allows total quorum weight of twice the slashable own stake, so the
E-01 attack-cost analysis should be read with that residual exposure.
``pos.validators_from_chain`` remains uncapped but has no production caller.

E-04 - Liveness penalty and legacy constants are not height-gated
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``LIVENESS_PENALTY_PER_MISS`` is still
``MIN_STAKE // 10`` = 100 QSC (``pos.py:136``), and
``SLASH_REPORTER_REWARD_CAP``, ``LIVENESS_REPORTER_REWARD_CAP``,
``MIN_DELEGATION`` and ``ATTESTER_MIN_STAKE`` also derive from the legacy
``MIN_STAKE`` (``pos.py:361,380,432,446``). Eviction at 4,800 uses the new
100,000 QSC threshold (``PenalizeLivenessTransaction.py:247-252``) while the
charge that can trigger it remains 100 QSC.

**Impact:** one miss costs 0.1% of the new floor rather than 10%, so the
documented ten-miss rule no longer holds after 4,800. A validator bonded at
exactly 100,000 QSC loses 100 QSC on its first missed proposal and drops below
the floor, which permanently deregisters its key (the tombstone prevents
re-registration); the same edge existed at the old floor, but the new
parameters make it much easier to hit at a freshly registered bond.

**Suggested fix:** scale or height-gate the liveness penalty and eviction
threshold (and the reporter caps and delegation/attester floors), define the
buffer or grace rule for a validator at the floor, and test the first-miss
cases before and after activation.

**Fix (follow-up after the ninth pass):** ``pos.liveness_penalty(missed,
available, height)`` charges 10% of the 100,000 QSC floor from height 4,800;
the unused ``staked`` parameter is removed. Reporter caps use the floor at the
block height. ``min_delegation_at`` and ``attester_min_stake_at`` replace the
legacy constants. Eviction now gates on ``staked_before >= eviction_floor``
(half the floor) and a balance below that floor, so a validator charged from
100,000 QSC can still be evicted when repeated charges cross 50,000 QSC, while
one miss at the exact floor does not tombstone its key. Tests cover old and new
floors, a one-miss buffer and the gradual-burn edge; the legacy display defaults
are removed under E-05.

E-05 - RPC, CLI and tools still report the legacy bond
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``PublicAPIService.GetStakingInfo`` returns
``min_stake=int(pos.MIN_STAKE)`` (``PublicAPIService.py:145``) and ``GetPolicy``
builds its rule with ``int(pos.MIN_STAKE)`` (``PublicAPIService.py:511``).
``run_node.py:334`` and ``:474`` check and print
``pos.REGISTRATION_BOND``; ``tools/qsc_keyrotate.py:271,317,427`` does the
same, and ``config.py:228`` keeps the legacy display value.
``PolicyUpdateTransaction.py:153`` gates by ``effective_height`` while
``ChainManager.approval_rule_in_force`` (``ChainManager.py:822-825``) gates by
``state_container.block_number``; the latter has no production caller but the
two rules disagree. ``pos.attester_distribution`` (``pos.py:1388-1410``) and
``policy.record_rule`` (``policy.py:236-247``) still default to legacy
``MIN_STAKE`` when callers omit ``min_stake``.

**Impact:** after 4,800 ``qsc-run-node --register`` tells an operator 1,000 QSC
is sufficient while the transaction validator requires 100,000, and ``qsc_keyrotate``
does the same. API clients see the wrong minimum stake and policy rule. Any
future caller using the defaults would compute a different threshold from the
height-gated consensus path.

**Suggested fix:** use ``min_stake_at()`` / ``registration_bond_at()`` at the
relevant height in the gRPC service, CLI, key-rotation tool and config/display
paths; pass an explicit height/min-stake from every defaulted helper (or
require it); align ``approval_rule_in_force`` with the effective-height rule;
add tests for the pre/post-4,800 responses.

**Fix (follow-up after the ninth pass, reviewed in the tenth pass):**
``PublicAPIService.GetStakingInfo`` uses the next block height and
``GetPolicy`` uses the response height; tests cover both sides of the 4,800
boundary. ``run_node.py`` and ``qsc_keyrotate.py`` read the node height before
showing the bond, and ``run_node.py`` docstrings and the key-rotation comments
now describe the height-gated bond. The legacy ``pos_min_stake`` display field
is removed (old configs still parse it through ``LEGACY_IGNORED_FIELDS``), and
``finality_min_stake`` is removed from ``DevConfig``. ``policy.record_rule``,
``pos.attester_distribution`` and ``pos.attester_only_distribution`` raise when
neither a height nor an explicit minimum is given, so no future caller can fall
back to the legacy constant. The API tests cover the pre/post-4,800 responses, a test covers
``run_node.registration_bond_from_targets``, and ``TestKeyrotateBond`` exercises
``tools/qsc_keyrotate.py``'s ``register`` bond check below and at the 4,800
boundary. The tool still reads the next block height before showing the bond.

The tenth pass also noted that ``approval_rule_in_force``
(``ChainManager.py:822-828``) still has no production caller. The actual
approval path computes the rule directly with
``min_stake_at(self.effective_height)`` in
``PolicyUpdateTransaction.py:154``. The follow-up changes
``_validate_extended`` to update ``policy_pending`` and
``policy_effective_height`` only after all checks pass, so a failed validation
leaves the container unchanged (T-04). One semantic consequence is intended:
an update submitted before 4,800 but effective after 4,800 is judged for
approval with the 100,000 QSC validators in force at its effective height.

E-06 - New tests miss the transition and adversarial cases
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the two new untracked test files,
``tests/core/test_MinStakeActivation.py`` and
``tests/core/test_SplitPrevention.py``, cover the threshold boundary,
``proposer_for`` arguments, basic ordering helpers, one favourable replacement
path, and ``record_last_vote(replace=True)``. They do not cover reverse-order
votes, unknown-block votes, slashing evidence after replacement, ``PoSState``
justification/finalization, existing-validator top-up at 4,800, liveness
eviction at the new floor, the delegated-weight cap (not implemented), or the
RPC/tool/CLI values. ``FinalityManager._last_voted_round`` is stored and loaded
but never read (``finality.py:612,703,724,990``), and
``record_last_vote(replace=True)`` performs no ordering check itself
(``ChainManager.py:2630-2646``). The working tree also bundles unrelated P2P
``fetch_single_block`` changes, a new default-checkpoint
``total_coin_supply`` value, and transaction-signing height updates in
``tools/pos_send.py`` / ``tools/pos_stake.py`` without tests.

**Impact:** the new tests give false confidence: they exercise the happy path
of a rule whose slashing, ordering and state-update interactions are the risky
part. The unrelated changes need separate verification and, for the checkpoint
supply value, confirmation against the signed checkpoint snapshot.

**Suggested fix:** add the missing adversarial and transition tests above; move
the unrelated P2P, checkpoint and signing changes into separate commits with
their own tests. Drop or wire up ``_last_voted_round`` and make
``record_last_vote`` self-validating.

**Fix (follow-up after the ninth pass, reviewed in the tenth pass):** the
tests cover both arrival orders for a conflicting vote, a conflicting vote at
a justified height, real post-4,800 ``SlashTransaction.validate_all`` with
real signatures and no block-store read, liveness eviction at the new floor and
the gradual-burn edge, the cutover shortfall helper and warning, and
post-4,800 RPC/API and run-node bond output. The fork-choice test now runs
with a non-empty validator set and reaches the committed-vote/GHOST path, and
the min-stake argument is pinned to the ancestor height.
``_last_voted_round``, ``_pending_votes`` and the ``replace`` path are
removed, and ``record_last_vote`` refuses a different same-height hash; tests
cover that refusal and the justified-height conflict.

The follow-up after the tenth pass closes those gaps:

* A known-block equivocation test uses a stored height-2 block and an unknown
  hash, and checks that ``PoSState`` is purged. A direct ``PoSState`` test
  checks that a purged vote cannot justify a height.
* The existing-validator top-up test uses a real chain and a real
  ``StakeTransaction`` across the activation (see E-02).
* ``TestKeyrotateBond`` exercises ``tools/qsc_keyrotate.py``'s bond path below
  and at height 4,800.
* Tests cover T-01 to T-05, including the relay-fee exemption for zero-fee
  protocol transactions and the policy validation-container rollback.
* T-06 is accepted and documented in ``docs/consensus-spec.rst``.
* The unrelated P2P, checkpoint and signing edits remain in the same
  uncommitted tree and still need separate commits.

Residual issues after the tenth pass (resolved or accepted)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

These are smaller correctness, boundary and reporting issues found in the
revised working tree. None restores the vote-replacement split risk. T-01 to
T-05 are fixed after the tenth pass; T-06 is accepted and documented.

* **T-01 - Equivocation does not purge the earlier ``PoSState`` attestation.**
  In ``FinalityManager.on_vote`` (``finality.py:796-815``), the equivocation
  branch removes the key from ``self._votes`` and logs "ignoring its votes",
  but it does not remove the key from ``self._pos_state.attestations``,
  ``latest_votes`` or ``_pending_keys``. The first vote was already added at
  ``finality.py:831-839``, so it can still be counted by a later
  ``attempt_justify`` and contribute to ``pos_state.finalized`` until the key
  is slashed on-chain or pruned. The new tests only check that the second hash
  is rejected. Medium/low.

  **Resolution:** ``PoSState.remove_attestations`` clears the key from
  ``attestations`` and ``latest_votes`` and discards its pending keys;
  ``FinalityManager.on_vote`` calls it on the equivocation branch. Tests cover
  the purge and confirm the removed vote cannot justify a height.
* **T-02 - ``cutover_shortfall`` ignores delegated-out principal.**
  ``pos.cutover_shortfall`` (``pos.py:652-687``) compares raw
  ``staked_lookup(address)`` with the floor, while
  ``validator_registry.to_validators`` computes own stake as
  ``stake - delegated_out``. A validator with 100,000 QSC staked and stake
  delegated out can be excluded at 4,800 without appearing in the warning.
  Medium for deployment.

  **Resolution:** ``cutover_shortfall`` now subtracts delegated-out principal
  when the delegated-weight rule is active, and returns the own stake used for
  the comparison. A test covers a validator with 100,000 QSC staked and
  50,000 QSC delegated out.
* **T-03 - Coinbase reward threshold lags one block at 4,800.**
  ``ChainManager.expected_coinbase_rewards`` and
  ``validate_coinbase_rewards`` use
  ``eligibility_min_stake_at(parent_block.block_number)``
  (``ChainManager.py:1659,1715``), and ``Miner.py:359-361`` does the same.
  For block 4,800 the parent is 4,799, so the coinbase and proposer reward
  split use the 1,000 QSC threshold while proposer selection, certificates and
  votes use 100,000 QSC. Miner and validator agree, so this does not split the
  chain, but a 1,000 QSC validator can still receive a bonded reward in block
  4,800. Consider the child height if the new floor is meant to apply to that
  coinbase. Low.

  **Resolution:** ``expected_coinbase_rewards``, ``validate_coinbase_rewards``
  and ``Miner`` now use the child height for the stake threshold. Tests check
  the reward split on both sides of the 4,800 boundary and the validator
  consensus check.
* **T-04 - ``PolicyUpdateTransaction`` mutates the validation container before
  checks pass.** ``_validate_extended`` sets
  ``state_container.policy_effective_height = int(self.effective_height)``
  (``PolicyUpdateTransaction.py:153``) before authorization and approval
  checks, and also mutates ``policy_pending`` (:142-150). A failed validation
  leaves those attributes changed for a caller that reuses the container. The
  state-root impact is normally avoided because a failed transaction aborts
  block application. Low.

  **Resolution:** ``_validate_extended`` reads the pending set first and only
  updates ``policy_pending`` and ``policy_effective_height`` after every check
  passes. Tests cover a failed validation that leaves the container unchanged
  and a successful one that records both values.
* **T-05 - Zero-fee slash transactions can be dropped by a positive relay
  minimum fee.** ``SlashTransaction`` requires ``fee == 0``
  (``SlashTransaction.py:169,185``), and the node submits slash evidence with
  ``fee=0`` (``qrlnode.py:259-267,285-290``). ``add_unprocessed_txn``
  (``p2pfactory.py:633``) and ``TransactionPool``
  (``TransactionPool.py:181,257``) reject transactions below
  ``config.user.transaction_minimum_fee``. The default is 0, but a positive
  configured minimum silently drops slashing evidence. Low/config edge.

  **Resolution:** ``is_zero_fee_protocol_transaction`` exempts the zero-fee
  protocol transaction types from the relay minimum in ``add_unprocessed_txn``
  and both ``TransactionPool`` entry points. Tests cover a zero-fee slash with a
  positive minimum and show a zero-fee transfer is still rejected.
* **T-06 - The strict vote lock is per-height only.** ``PoSState.add_attestation``,
  ``vote_tip`` and ``record_last_vote`` prevent two different votes at one
  height, satisfying the literal S-01 requirement. A validator can still vote
  for block A at height ``h`` and a conflicting branch block B' at height
  ``h+1`` without equivocation or slashing. That may be acceptable fork
  behavior, but it is not full cross-height vote locking and should be
  documented as an accepted residual or tightened. Low/design observation.

  **Resolution:** accepted as designed. The lock is per height; fork choice
  uses committed certificates, not local vote history. ``docs/consensus-spec.rst``
  now documents this rule and names T-06 as an accepted residual.

What looks correct in the uncommitted work: the central
``min_stake_at()`` / ``registration_bond_at()`` helpers keep legacy rules below
4,800 and are wired into almost every consensus path; validators sign at most
one vote per height again, so vote-equivocation slashing and consensus validity
do not depend on local block storage; the delegated-weight cap uses the same
helper across selection, certificates and rewards; and no path forces existing
validators to re-register.

Eleventh review - full code and architecture sweep
---------------------------------------------------

This pass read the paths the earlier reviews did not cover in depth: block
validation and apply/revert symmetry, fork choice, attestation and reward
boundaries, the timelock escrow, checkpoint fast sync from the P2P caller
through the block-download state machine, the wallet daemon, API startup
security and the tools. It found one critical issue, eleven high findings,
sixteen medium findings and several low/tooling issues. All were open at the time of the review; the table below marks
them Fixed after the follow-up in the working tree.

========  ==========  ========  ==========================================================
ID        Severity    Status    Finding
========  ==========  ========  ==========================================================
C-01      Critical    Fixed      Block validation does not apply earlier block transactions
C-02      High        Fixed      Fork choice starts at the canonical tip and rejects every side branch
C-03      High        Fixed      Fast sync references an undefined ``record`` and always fails
C-04      High        Fixed      Attester draw cache ignores the Keccak-512 fork height
C-05      High        Fixed      Delegated-weight cap applies retroactively from height 1,460
C-06      High        Fixed      Exited validators stay in finality weight and one block past exit as proposers
C-07      High        Fixed      Local finality weights use post-block/canonical state
C-08      High        Fixed      Timelock escrow exact-balance check can be grief-locked with dust
C-09      High        Fixed      Delegation reward split gives delegators 90% of the whole validator share
C-10      High        Fixed      Wallet daemon never sets transaction nonces
C-11      High        Fixed      Failed wallet unlock leaves the daemon authenticated
C-12      High        Fixed      Empty ``wallet_api_host`` and unchecked proxy host bypass API security
C-13      Medium      Fixed      Fast-synced nodes lack prior metadata and serve misaligned ``HEADERHASHES``
C-14      Medium      Fixed      Fast-sync failure handling retries and suppresses normal sync
C-15      Medium      Fixed      Unauthenticated ``HEADERHASHES`` can force rollback of unfinalized blocks
C-16      Medium      Fixed      ``start_download`` calls a missing ``randomize_block_fetch`` method
C-17      Medium      Fixed      Block-download state machine loses ready blocks and stalls on peer loss
C-18      Medium      Fixed      ``fetch_single_block`` lets one peer pin the download target
C-19      Medium      Fixed      Base-fee exemptions disagree with zero-fee protocol transactions
C-20      Medium      Fixed      Policy approval rule takes effect immediately
C-21      Medium      Fixed      Governance approval weight counts exited and delegated-out stake
C-22      Medium      Fixed      ``find_by_ip`` releases an IP claim before the exit height
C-23      Medium      Fixed      Unstake/Undelegate revert writes ``unbonding_height = 0``
C-24      Low         Fixed      Coinbase attester reward mode still uses the parent height at 1,460
C-25      Medium      Fixed      ``ChainManager.add_block`` is still not a full validation boundary
C-26      Low         Fixed      Fast-sync body validation ignores ``pos_certificate`` digest
C-27      Medium      Fixed      P2P handshake defers unbounded parsed messages
C-28      Low         Fixed      ``SlashTransaction.revert`` leaves ``slashed_height`` from the reverted slash
C-29      Low         Fixed      Validator cache key omits the state root on the canonical path
C-30      Medium      Fixed      ``slh_transfer`` signs a dashboard-supplied digest without binding it to the transaction
C-31      Medium      Fixed      Genesis regeneration can lose premine keys and signs with the old chain ID
C-32      Medium      Fixed      Public API has unrate-limited heavy endpoints and reports rejected transactions as submitted
========  ==========  ========  ==========================================================

C-01 - Block validation does not apply earlier block transactions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Block.validate`` creates one state container from the parent
state (``Block.py:360-364``) and loops over ``self.transactions[1:]``. For each
transaction it calls ``update_state_container`` and ``tx.validate_all``
(``Block.py:382-399``), but it never calls ``tx.apply``. It also does not apply
the coinbase before validating the user transactions.

**Impact:** every transaction is checked against the pre-block state. A block
with two transactions from one sender (nonces ``n+1`` and ``n+2``) rejects the
second transaction with ``nonce incorrect`` even though the miner built it
with the correct sequential state. The same failure happens when a recipient
spends coin received earlier in the block, or when a transaction relies on a
token/policy change made earlier in the same block. ``Miner.create_block``
applies transactions and therefore builds such blocks, while
``BlockProcessor.pre_block_logic`` calls this validator and rejects them. An
ordinary sender can broadcast two valid sequential transactions and leave the
miner repeatedly building a block that every node rejects, stalling block
production. This is a cheap remote liveness attack.

**Suggested fix:** validate on a throwaway state snapshot that applies the
coinbase and each transaction in order, exactly as ``_apply_state_changes``
does, or share a single ordered validation/apply helper and test a block with
multiple nonces from one sender and a recipient-spend chain.

C-02 - Fork choice starts at the canonical tip and rejects every side branch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager._pos_branch_should_win`` builds ``blocks`` with
the canonical tip inserted first and ancestors after it
(``ChainManager.py:1793-1802``), then merges ``side`` and calls
``pos.ghost_head`` (``ChainManager.py:1834-1853``). ``ghost_head`` starts at
``head = next(iter(blocks))`` (``pos.py:1286``). Because the caller inserted
the canonical tip first and no side block is its child, the loop sees no
children of the tip and returns the tip immediately. ``head in side`` is
therefore false for every side branch once committed votes exist.

**Impact:** a side branch can never win fork choice. A node cannot switch to a
heavier or longer branch after ``AUDIT_FIX_ACTIVATION_HEIGHT``, so fork
recovery, reorg handling, and the S-04 committed-vote fix do not function. A
split network or a withheld block can leave the node permanently on the
losing branch.

**Suggested fix:** start GHOST from the common ancestor or the root (the block
whose parent is not in the map), not from an arbitrary insertion-order key;
derive the root explicitly. Add a test where the canonical tip is inserted
before the side blocks and the committed vote is on the side branch.

C-03 - Fast sync references an undefined ``record`` and always fails
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``fast_sync.fetch_checkpoint(server, checkpoint_height,
prior_count=None)`` has no ``record`` parameter, but lines 97 and 100 read
``record['hash']`` and ``record.get('total_coin_supply')``
(``fast_sync.py:86-102``). Its only production caller,
``P2PFactory._run_fast_sync``, calls ``fetch_checkpoint(server, height)``
without passing ``record`` (``p2pfactory.py:546-549``). The static check finds
both references as undefined names.

**Impact:** every fast-sync attempt raises ``NameError`` before downloading the
snapshot; ``_run_fast_sync`` catches it, logs a warning, and calls
``_fast_sync_failed``. The F-01 header/snapshot authentication code is never
reached from a running node, so checkpoint fast sync is unusable despite the
F-01 fixes. Existing tests cover ``bootstrap_from_checkpoint`` directly and do
not call ``fetch_checkpoint``.

**Suggested fix:** give ``fetch_checkpoint`` the checkpoint record (or look it
up from configured checkpoints) and pass ``record`` from ``_run_fast_sync``;
add a test that calls the P2P fetch path with a fake gRPC server.

C-04 - Attester draw cache ignores the Keccak-512 fork height
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager.attester_committee`` caches a draw under
``key = (epoch_start, anchor_hash, seed)`` (``ChainManager.py:1322-1329``) and
computes it with ``pos.attester_committee(..., height=height)``. That function
ranks keys with ``hash_for_height(..., height)``
(``pos.py:1344-1366``), which is SHA-256 below block 3,200 and Keccak-512 at
and above it. Epoch 3168 keeps the same anchor and seed for heights
3168..3455 because the epoch anchor is 3168. A node that caches the draw while
processing heights below 3,200 returns the SHA-256 draw after 3,200; a node
restarted after 3,200 computes a different Keccak draw.

**Impact:** nodes disagree on the eligible and paid attester set for the rest
of the epoch crossing the hash fork. Certificates built by one node can be
rejected by another, and attester payments diverge. This is a consensus split
at the 3,200 fork even when all nodes otherwise run the same build.

**Suggested fix:** include the effective hash rule (or ``height``) in the
cache key, or clear ``_attester_draw_cache`` at a state-tree/hash upgrade.
Add a test that computes the same epoch before and after 3,200 on a restarted
node and compares the draw.

C-05 - Delegated-weight cap applies retroactively from height 1,460
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the new cap is computed for every height at or above
``DELEGATED_WEIGHT_ACTIVATION_HEIGHT`` (1,460), which is an existing fork
height (``pos.py:434,525-546``). There is no new activation height for the
cap. On a live chain already above 4,800, a validator with
``delegated_in > own`` has a smaller weight under the working tree than under
the committed build for every block from 1,460 onward. The cap is used by
proposer selection, certificate weights, finality weights and the coinbase
reward split (``validator_registry.to_validators``, ``ChainManager`` and
``finality``).

**Impact:** as soon as a delegation in history or the current state exceeds a
validator's own stake, a new build computes a different proposer, quorum
denominator or reward distribution than the deployed build. Old nodes and new
nodes split, and a fresh node replaying history can reject blocks produced
under the old rule. Even if no historical delegation exists, the first future
delegation above own stake triggers a split because old nodes are not running
the new cap.

**Suggested fix:** put the cap behind a new future activation height (for
example the height used for the next consensus change, or 4,800 if that is
still ahead), keep the old ``own + delegated_in`` rule below it, and add tests
for the cap boundary and a chain replay below and above it. The docs and E-03
note currently say the cap starts at the delegated-weight height and need the
same correction.

C-06 - Exited validators stay in finality weight and one block past exit as proposers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``FinalityManager._registry_keyring`` and
``_registry_keyring_for_parent`` skip only ``slashed`` entries; they never call
``entry_is_active`` (``finality.py:620-687``). ``ChainManager._certificate_signers``
likewise adds every non-slashed registry entry to ``keyring`` and to
``weights`` when its stake clears the bond floor (``ChainManager.py:1202-1231``).
A voluntarily exited validator keeps its stake and its tombstone entry.
Separately, ``pos.proposer_for`` passes the parent height to
``validators_from_registry`` (``pos.py:738-745``), and ``to_validators`` tests
``entry_is_active(entry, height)`` against that parent height, so an exit whose
effective height is ``H`` still allows the validator to propose block ``H``.

**Impact:** voluntary exit does not remove a key from the finality keyring,
quorum weight or certificate signer set. An exited validator can still certify
blocks, and its staked weight remains in the denominator after it stops
running, making it harder for the remaining validators to reach two thirds.
Proposer selection also keeps the exit key for one block past the effective
height. This contradicts the registry contract and the exit documentation.

**Suggested fix:** filter both finality keyrings and ``_certificate_signers``
by ``entry_is_active(entry, height)`` using the height being judged, and pass
the target height separately from the state lookup height in
``validators_from_registry``/``to_validators``. Add tests for a validator
whose exit height equals the certified/proposed height.

C-07 - Local finality weights use post-block/canonical state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``FinalityManager._stake_weights(height, state_root)`` includes
``state_root`` in its cache key but reads ``get_delegation_book_at(height)``
and ``get_staked_balance_at(height, address)`` (``finality.py:1086-1116``).
Those helpers read the canonical block at height ``H``, i.e. the state after
the certified block. Certificate validation reads ``_certificate_signers(
parent_block.prev_headerhash, parent_block.block_number)``, which reads the
state at ``H-1`` (``ChainManager.py:1547-1548`` and ``1155-1231``).
``_try_finalize`` also passes the block's own state root to a function that
never uses it (``finality.py:1180``).

**Impact:** if block ``H`` includes a Stake, Unstake, Delegate, Undelegate,
Slash or liveness transaction, local ``on_vote``/``_try_finalize`` computes a
different quorum denominator and signer weight than peers and the certificate
rule. A node can locally finalize a block its own certificate validation would
reject, or fail to finalize a valid block. A side-branch finality judgement
also reads the canonical chain's state instead of the branch state.

**Suggested fix:** read stake and delegation from the state at the parent of
the certified block (``H-1`` or the parent hash) and use the state root
actually supplied; test a block that changes a validator's stake at height H
and assert local weights equal certificate weights.

C-08 - Timelock escrow exact-balance check can be grief-locked with dust
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** claim and refund validation require
``escrow_state.balance == int(record.amount)``
(``ClaimTimelockTransaction.py:116-124``,
``RefundTimelockTransaction.py:97-103``). The escrow address is deterministic
and public once the lock transaction exists, and ordinary transfers can send
any positive amount to it (``TransferTransaction`` only checks address
validity). Both claim and refund then reject forever; the excess cannot be
withdrawn because no key controls the escrow address.

**Impact:** anyone can permanently lock a timelock's entire amount by sending
one shor to its escrow address. The sender cannot refund and the beneficiary
cannot claim; the funds are permanently frozen. The same condition can also be
triggered accidentally by a third-party transfer to the address.

**Suggested fix:** accept ``escrow_state.balance >= record.amount`` and pay
exactly ``record.amount``, leaving excess in escrow (or explicitly account
for excess), rather than rejecting. Update both claim and refund tests with a
dust-overpay case.

C-09 - Delegation reward split gives delegators 90% of the whole validator share
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.attester_distribution`` computes the validator's share from
its total weight (own plus delegated, capped) and then, when a validator has
any delegators, pays them ``share * (10000 - commission_bps) // 10000`` split
pro-rata, leaving the validator only the 10% commission plus rounding
(``pos.py:1470-1500``; called with both lookups from
``ChainManager.py:1667-1670``). It never separates the own-stake portion of the
share from the delegated portion. For a validator with 100,000 QSC own stake
and a 1,000 QSC delegator, the validator's entire share ``S`` is split roughly
10% to the validator and 90% to the 1,000 QSC delegator. A delegation has no
validator consent requirement (``DelegateTransaction`` accepts any active
validator).

**Impact:** anyone can delegate the minimum to any active validator and capture
about 90% of that validator's block reward, including the reward earned by the
validator's own stake. The 1,000 QSC remains the delegator's staked balance
and is recoverable after unbonding, so the attack is close to free apart from
capital lockup. Validators are strongly harmed and the reward economics do not
match the stated 10% commission model.

**Suggested fix:** split the validator's share into own-stake and
delegated-stake components (using own/capped delegated weights), pay the
validator its own-stake component plus commission on the delegated component,
and pay only the remainder to delegators; add a test with a small delegation
and a large own stake near a 4,800 boundary.

C-10 - Wallet daemon never sets transaction nonces
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** every wallet daemon send method creates a transaction with
``TransferTransaction.create``/``MessageTransaction.create``/etc. and then
calls ``sign_and_push_transaction`` (``walletd.py:625-843``). No method assigns
``tx._data.nonce``; the only ``nonce`` occurrence in ``walletd.py`` is the
read-only conversion in ``to_plain_transaction`` (line 109). Transaction
``validate_all`` requires ``nonce == state.nonce + 1``
(``Transaction.py:531-540``).

**Impact:** a new transaction has nonce 0 and is invalid for every account
whose nonce is non-negative. Local ``tx.validate(True)`` in
``sign_and_push_transaction`` skips the nonce check, and ``PushTransaction``
returns SUBMITTED after only signature validation, so clients receive false
success while every walletd-created transaction is rejected by the miner and
every validating node. All relay and sweep paths are effectively unusable.

**Suggested fix:** read the signer account's committed nonce (and handle
pending transactions from the same account if desired) before creating or
signing each transaction, set ``nonce + 1``, and add an integration test that
submits a walletd transfer through a real validation path.

C-11 - Failed wallet unlock leaves the daemon authenticated
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``WalletD.unlock_wallet`` assigns ``self._passphrase = passphrase``
before calling ``Wallet.decrypt`` (``walletd.py:891-897``), and
``change_passphrase`` assigns the old passphrase before decrypting
(``walletd.py:900-918``). When decryption raises on a wrong passphrase, the
assignment is not rolled back. ``authenticate`` only checks whether
``self._passphrase`` is non-empty (``walletd.py:197-200``). While the wrong
passphrase remains set, operations that do not decrypt the wallet still pass
authentication, including ``ListAddresses``, ``RemoveAddress`` and
``AddNewAddress``; ``remove_address`` saves the wallet, while adding an address
can encrypt a new item with the wrong passphrase and produce a wallet with
mixed passphrases (``walletd.py:219-230,288-294``).

**Impact:** an unauthenticated local caller can bypass the locked wallet,
delete addresses from the wallet file, and corrupt the wallet by adding an
address encrypted with a wrong passphrase.

**Suggested fix:** verify the passphrase before assigning it (or reset it in
a ``finally`` on exception); clear all cached keys and passphrases on failed
unlock/lock/change; require successful decryption of the operation's target
before any mutating wallet call.

C-12 - Empty ``wallet_api_host`` and unchecked proxy host bypass API security
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``validate_api_security`` only checks the wallet bind when
``wallet_host`` is truthy: ``if wallet_host and not _is_loopback(wallet_host)``
(``security.py:62-70``). An empty string is accepted by the config model
(``config.py:423``), and ``bind_api_port`` formats an empty host as
``:19010``, which gRPC binds on all interfaces (``security.py:92-112``).
Separately, ``grpc_proxy_host`` is never checked by ``validate_api_security``,
and ``proxy/main.py`` serves plaintext HTTP with no authentication
(``proxy/main.py:47-52``).

**Impact:** setting ``wallet_api_host: ""`` starts the wallet daemon
unauthenticated and unencrypted on a wildcard interface; with the default
unencrypted wallet, a remote caller can spend funds or fetch recovery seeds.
A non-loopback proxy exposes the public API and payment bridge without TLS or
authentication and collapses all proxy clients into one rate-limit bucket.

**Suggested fix:** treat an empty bind host as wildcard and reject it unless
TLS and a token are configured; validate ``grpc_proxy_host`` in the same
fail-closed check (or bind proxy only on loopback), and add startup tests for
empty host, wildcard host and proxy host cases.

C-13 - Fast-synced nodes lack prior metadata and serve misaligned HEADERHASHES
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``_bootstrap_from_checkpoint_locked`` writes ``BlockMetadata``
only for the checkpoint block (``ChainManager.py:2334-2346,2366``); it writes
prior blocks and number mappings but no metadata. On the PoS path the
checkpoint metadata also has an empty ``last_N_headerhashes`` because the field
is only populated in the non-PoS branch (line 2346).
``chain_repository.get_headerhashes`` walks backward through
``block_metadata.last_N_headerhashes`` and dereferences the metadata
(``chain_repository.py:36-61``), so a request starting below the checkpoint
either raises ``AttributeError`` when metadata is missing or stops at the
empty checkpoint metadata. It still labels the one-element/truncated list with
the requested starting height.

**Impact:** a fast-synced node cannot serve valid header-hash inventories for
history at/before the checkpoint; peers can receive misaligned hashes, treat
them as a fork and reject or roll back blocks, and historical block metadata
lookups fail. Once C-03 is fixed, this becomes the next blocker to serving the
chain.

**Suggested fix:** write metadata for every prior block contiguous with the
checkpoint and populate the checkpoint's ``last_N_headerhashes`` from the prior
headers; make ``get_headerhashes`` fail closed when metadata is unavailable
and test both fresh fast-sync and header inventory requests across the
checkpoint boundary.

C-14 - Fast-sync failure handling retries and suppresses normal sync
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``handle_chain_state`` calls ``_maybe_start_fast_sync`` and
returns immediately when it starts one (``p2pPeerManager.py:401-425``), but
``_maybe_start_fast_sync`` checks only ``_fast_sync_in_progress``, not
``_syncing_enabled`` (``p2pfactory.py:525-544``). On failure,
``_apply_fast_sync`` logs “falling back to full sync” and returns without
starting a header-hash request (``p2pfactory.py:555-565``), and
``_fast_sync_failed`` only clears the flag (``p2pfactory.py:567-568``). A node
with existing history below the checkpoint is rejected by bootstrap's
empty-state requirement and re-enters the same failing path on later chain
states.

**Impact:** a failed fast sync leaves normal sync waiting for another chain
state cycle, and a node below the checkpoint can loop through failing fast
sync indefinitely instead of falling back to block/header sync. Two peers can
also start fast sync while a block download is active, mixing the two state
machines.

**Suggested fix:** gate fast sync on ``not _syncing_enabled``, pass a clear
result/failure callback that triggers header-hash sync or a full-sync flag,
and remember a failed checkpoint/peer so it is not retried on every chain
state message. Add tests for a failing fast sync while a block download is in
progress and for a non-empty node below the checkpoint.

C-15 - Unauthenticated HEADERHASHES can force rollback of unfinalized blocks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``compare_and_sync`` accepts a peer's header-hash list, and when
it finds a mismatch plus a longer claimed chain it calls
``rollback_to_block(fork_block_number - 1)`` immediately
(``p2pfactory.py:486-516``), before requesting or validating any competing
block. ``rollback_to_block`` only refuses to cross the finalized height
(``ChainManager.py:1131-1139``). Any connected peer can send a header-hash
message that disagrees at the local tip and claims one extra height.

**Impact:** a peer can repeatedly force a node to drop its unfinalized blocks
and state without proving a valid alternative chain, causing lost blocks,
wasted mining/voting work and sync stalls. The peer is not scored or banned.

**Suggested fix:** download the claimed branch headers/blocks to a side cache
and validate them before rolling back; rollback only after a valid winning
branch is available, or require the peer to provide authenticated headers.
Add a test that a malformed/unsupported header-hash inventory does not mutate
the local chain.

C-16 - ``start_download`` calls a missing ``randomize_block_fetch`` method
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``BlockProcessor.start_download`` calls
``self.p2p_factory.randomize_block_fetch()`` (``node.py:159-175``), but
``P2PFactory`` defines no such method (the class has no callable with that
name; only sync methods such as ``compare_and_sync`` and
``fetch_single_block`` exist).

**Impact:** when the node returns to the unsynced state with connected peers,
the Twisted callback raises ``AttributeError`` and never starts the fallback
download. The node remains between unsynced/syncing until another path
induces a sync.

**Suggested fix:** call the existing peer header/chain-state sync method (for
example request block heights or send a header-hash request) or implement
``randomize_block_fetch``; add a test of the unsynced fallback path with a
non-empty peer list.

C-17 - Block-download state machine loses ready blocks and stalls on peer loss
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** in ``peer_fetch_block``, blocks already in the chain are marked
with ``window.skip(number)`` and then ``window.ready()`` is called without
using its return value (``p2pfactory.py:424-432``). ``skip`` inserts a
``None`` placeholder, so ``ready()`` consumes the placeholder and any buffered
out-of-order blocks after it; those blocks are discarded. Separately,
``remove_connection`` does not clear ``_target_channel`` or
``_syncing_enabled`` (``p2pfactory.py:853-861``), while the
``if channel is None`` recovery branch is unreachable during an active
download because the object remains set; retries then run against the closed
channel up to the retry/stall limits.

**Impact:** a block can be silently skipped (causing the next block to fail
parent validation), and a completed/closed target can leave syncing stuck for
minutes or indefinitely if no other peer triggers comparison.

**Suggested fix:** apply the return value of ``window.ready()`` (or only call
``skip`` for numbers already applied and then process returned blocks), clear
the target/sync state from ``remove_connection`` when it matches the target,
and add tests for out-of-order buffers with an already-present block and for
peer disconnect during a download.

C-18 - ``fetch_single_block`` lets one peer pin the download target
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the uncommitted ``handle_chain_state`` path calls
``fetch_single_block`` for any peer claiming ``local_height + 1`` with a
32/64-byte hash (``p2pPeerManager.py:401-416``); ``fetch_single_block`` sets
``_target_channel``, the window and ``_syncing_enabled = True`` unconditionally
(``p2pfactory.py:445-465``) and the handler returns. ``block_received`` rejects
blocks from any other peer while the target is set (``p2pfactory.py:314-323``),
and ``compare_and_sync`` ignores other peers while syncing until the stall
interval. The chain-state version check also returns compatible for a missing
version string because parsing falls through to ``True``
(``p2pPeerManager.py:219-223``).

**Impact:** one connected peer can make the node request a block from it and
then withhold it, blocking sync from honest peers for up to the stall timeout
and repeating on reconnect. The claimed hash length is not matched to the
height's hash rule.

**Suggested fix:** only start the one-block fetch from a peer whose chain
state is trusted/consistent, validate hash length for the height, and allow
another peer's block or header-hash comparison to replace a stalled target;
penalize a peer that never serves a requested block.

C-19 - Base-fee exemptions disagree with zero-fee protocol transactions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``transaction_meets_base_fee`` exempts CoinBase, Slash,
PenalizeLiveness and Reinstate, but omits ``RegisterValidatorTransaction`` and
``DeregisterValidatorTransaction`` (``ChainManager.py:1080-1086``); both
transactions require ``fee == 0`` (``RegisterValidatorTransaction.py:133``,
``DeregisterValidatorTransaction.py:68``). ``Miner.create_block`` allows only
Slash, Register and Reinstate in its free-transaction whitelist, omitting
PenalizeLiveness and Deregister (``Miner.py:281-285``), while
``TransactionPool.is_zero_fee_protocol_transaction`` lists all five
(``TransactionPool.py:20-34``).

**Impact:** once ``next_base_fee`` becomes positive (any block larger than
half the size target raises it from zero), registration and deregistration
cannot pass block validation, liveness penalties are never selected by the
standard miner, and a pending Register transaction can make the miner build
blocks that every node rejects. Validator lifecycle and liveness reporting
break under positive base fee.

**Suggested fix:** define one shared zero-fee protocol transaction set and use
it for mempool relay, miner free-space accounting and base-fee validation;
explicitly test all five transaction types with ``base_fee > 0``.

C-20 - Policy approval rule takes effect immediately
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``policy.apply_update`` calls ``config.apply(updated, changes)``
for the submitted changes immediately (``policy.py:499-537``), and
``_apply_approval`` copies the new rule into ``record.approval``
(``policy.py:154-157``). ``policy.record_rule`` returns
``record.approval`` whenever the field is present, without checking the
entry's ``effective_height`` (``policy.py:236-245``). A scheduled approval
rule update therefore changes the threshold/allowlist right away; the existing
``test_rule_change_carries_the_new_allowlist`` asserts this immediate effect.

**Impact:** the documented 10,000-block effective-height delay and no-instant-
switch invariant for governance updates are bypassed. A 2/3-approved rule
change can change authorization and thresholds for subsequent updates in the
same block/next block instead of at its effective height; a later scheduled
rule overwrites an earlier one immediately.

**Suggested fix:** do not call ``_apply_approval`` at scheduling time; derive
the active rule from the policy entries at the block height (or store the
effective height with the cached rule) and apply it only on promotion. Update
the test to assert the old rule remains in force before ``effective_height``.

C-21 - Governance approval weight counts exited and delegated-out stake
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``policy.approval_weight`` iterates every registry entry
without ``entry_is_active`` or ``slashed`` checks, and reads raw
``staked_balance`` through ``stake_lookup`` without subtracting delegated-out
principal or applying the delegation cap (``policy.py:356-378``). The
``stake_lookup`` is the parent-root raw staked balance reader supplied by
``ChainManager.new_state_container``.

**Impact:** an exited validator that still has stake, or a slashed key that
has restaked, remains eligible to approve policy updates and counts in the
total denominator. A validator that delegated most of its stake out still
votes with the full raw balance even though its own consensus weight is below
the floor or counts elsewhere, so governance outcomes diverge from proposer
and quorum weights.

**Suggested fix:** build eligible approvers through the same active-entry and
own-stake/delegated-weight rules used for consensus, use the parent state root
and height, and test exited, slashed, self-delegated and delegated-out cases.

C-22 - ``find_by_ip`` releases an IP claim before the exit height
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``find_by_ip(active_only=True)`` skips any entry with a nonzero
``deregistered_height`` (``validator_registry.py:84-100``), but
``DeregisterValidatorTransaction`` sets that field to
``block_number + EXIT_DELAY_BLOCKS`` (``DeregisterValidatorTransaction.py:95-100``)
and the entry remains active until that height. ``RegisterValidatorTransaction``
checks only ``find_by_ip(registry, self.ip)`` without passing the block height
(``RegisterValidatorTransaction.py:184``).

**Impact:** after a validator or attester schedules an exit, a new key can
register the same IP immediately while the old key is still active for up to
288 blocks. Repeating this lets one host hold many simultaneous active keys,
bypassing the one-IP-per-node rule and inflating the free attester tier or
validator overlap.

**Suggested fix:** pass the current block height into ``find_by_ip`` and skip
only entries where ``not entry_is_active(entry, height)``; add a test that an
exit scheduled in the future still reserves its IP until the effective height.

C-23 - Unstake/Undelegate revert writes ``unbonding_height = 0``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``WithdrawStakeTransaction.apply`` leaves ``unbonding_height``
at its old maturity value after a full withdrawal (``WithdrawStakeTransaction.py:67-72``),
and the next unstake/undelegate accepts because it checks only
``unbonding_balance != 0``. Their ``revert`` methods unconditionally call
``set_unbonding_height(0)`` (``UnstakeTransaction.py:92-98``,
``UndelegateTransaction.py:105-111``), even if the parent account had a
nonzero stale height.

**Impact:** reverting a block containing an unstake/undelegate for an account
that previously completed a withdrawal produces a different account record
and state root than the parent. ``revert_state_changes`` then fails its
parent-root check, breaking fork recovery/reorg for that account.

**Suggested fix:** do not store the stale height after full withdrawal, or
carry/restore the previous ``unbonding_height`` in the transaction/revert or
restore the parent account record. Add a revert test after a completed
withdrawal.

C-24 - Coinbase attester reward mode still uses the parent height at 1,460
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``expected_coinbase_rewards`` now uses the child height for
``min_stake`` (``ChainManager.py:1659-1663``), but passes
``height=int(parent_block.block_number)`` to
``pos.attester_only_distribution`` (``ChainManager.py:1674-1677``). That
function chooses spendable payout versus pending/auto-stake by checking
``height >= ATTESTER_REWARD_ACTIVATION_HEIGHT`` (1460) (``pos.py:1429-1432``).

**Impact:** at block 1,460 (parent 1,459), the consensus coinbase still uses
the pre-fork pending/auto-stake rule for attester rewards, so a drawn attester
can be paid into pending reward and possibly auto-staked instead of receiving
spendable coin. Miner and validators call the same function, so this is an
off-by-one rule/state error rather than a split.

**Suggested fix:** pass the child height to ``attester_only_distribution`` and
add a boundary test at block 1,460.

C-25 - ``ChainManager.add_block`` is still not a full validation boundary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``add_block`` calls only ``block.validate_admission`` and then
``_add_block`` (``ChainManager.py:2706-2757``). ``_apply_state_changes``
validates transactions, state root and base fee but never calls
``block.blockheader.validate(...)`` or ``validate_coinbase_rewards``; those
run only in ``Block.validate`` (``Block.py:428-443``). ``add_block`` is a
public method used directly by tools/tests and ``StateMigration``; its comment
claims transaction and coinbase economics are rechecked in
``_apply_state_changes``.

**Impact:** a direct caller that skips ``Block.validate`` can apply a block
with arbitrary header reward/fee/merkle fields or an invalid coinbase split
when the state root and tx checks happen to match. The normal P2P path calls
``Block.validate`` first, so this is defense-in-depth rather than a direct P2P
exploit, but the advertised validation boundary is false.

**Suggested fix:** have ``add_block`` call the full header/coinbase checks
(or move those checks into a shared apply-side validation helper) and add a
test passing an invalid-reward block directly to ``add_block``.

C-26 - Fast-sync body validation ignores ``pos_certificate`` digest
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``checkpoints.validate_block_body`` checks coinbase, fee and
merkle root but never calls ``block.finality_certificate()`` or compares
``certificate_digest(body_certificate)`` with the header's committed digest
(``checkpoints.py:166-198``; ``Block.finality_certificate`` at
``Block.py:207-240``).

**Impact:** a fast-sync peer can attach arbitrary bytes in the checkpoint or
prior block's ``pos_certificate`` body without changing the authenticated
header hash. The node stores and re-serves those bytes; this is a storage
bloat/integrity gap rather than a state forgery because the snapshot and
header hash are still authenticated.

**Suggested fix:** validate the certificate body against the header digest in
``validate_block_body`` (and reject a body with no digest or a digest with no
body where the height requires one).

C-27 - P2P handshake defers unbounded parsed messages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** before the PQ handshake completes, every parsed non-PQ message
is appended to ``self._pq_deferred`` (``p2pprotocol.py:176-187,328``). The
buffer cap in ``dataReceived`` covers only ``_buffer`` and
``_pq_encrypted_buffer``, not the deferred list (``p2pprotocol.py:128-137``);
the message-size limit is per frame and the rate limit counts messages, not
deferred bytes. The deferred list is cleared only on successful secure
completion.

**Impact:** an unauthenticated connecting peer can send many large frames
during the handshake window to exhaust memory before authentication.

**Suggested fix:** bound ``_pq_deferred`` by count and bytes, count deferred
bytes against the connection quota, and drop/close on limit; add a test for
excess deferred messages.

C-28 - ``SlashTransaction.revert`` leaves ``slashed_height`` from the reverted slash
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``SlashTransaction.apply`` calls ``mark_slashed(..., slash_height)``
which sets ``entry.slashed_height``; ``revert`` clears only
``entry.slashed = False`` (``SlashTransaction.py:344-347,364-374``). A
previously slashed/reinstated key has a nonzero prior ``slashed_height`` that
is overwritten and not restored.

**Impact:** the reverted registry entry differs from the parent state. In the
normal modern rollback path ``revert_state_changes`` replaces the entire
registry from the parent root, masking the error, but direct transaction
revert or any state-tree-unavailable path leaves the wrong slash-evidence
cutoff and state root.

**Suggested fix:** store the prior ``slashed_height`` in the transaction or
restore it in ``revert``; add a slash/revert test after reinstatement.

C-29 - Validator cache key omits the state root on the canonical path
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.validators_from_registry`` caches by
``(height, registry_digest, book_digest, min_stake, parent_hash)``
(``pos.py:638-646``). When ``parent_hash`` is empty, stake lookup reads the
canonical block at ``height``; two sibling blocks at that height can have
identical registry/book bytes but different staked balances (for example one
contains a ``StakeTransaction``). Reorging to the sibling reuses cached
weights from the old canonical block. ``_pos_branch_should_win`` is one caller
that omits ``parent_hash`` (``ChainManager.py:1827-1829``).

**Impact:** fork-choice or other canonical callers can compute validator
weights from a different branch's stake after a reorg.

**Suggested fix:** include the state root (or block hash) in the cache key
whenever stakes are read from the canonical state, and pass the ancestor block
hash in fork choice.

C-30 - ``slh_transfer`` signs a dashboard-supplied digest without binding it to the transaction
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``tools/slh_transfer.py`` obtains ``prep`` from
``/api/transfer/prepare``, sets ``message = bytes.fromhex(prep['hash'])`,
signs it with the wallet secret key, and only checks that the signature
verifies against that same message (``slh_transfer.py:157-170``). It never
recomputes the signable hash from ``prep['tx']`` or verifies that the
transaction's recipient, amount, fee, nonce and chain ID match the user's
request.

**Impact:** a malicious or modified dashboard (default plaintext HTTP
``127.0.0.1:8080`` and likely remote deployments) can return a prepared drain
transaction and its matching hash; the tool signs it and the attacker submits
it, stealing the wallet's funds.

**Suggested fix:** rebuild/verify the transaction from the user's request and
compute the signed digest locally from the transaction bytes; never trust the
server-supplied hash. Require HTTPS for a remote dashboard.

C-31 - Genesis regeneration can lose premine keys and signs with the old chain ID
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``_dump_keys`` calls ``os.makedirs(os.path.dirname(path))``
(``tools/create_genesis.py:106``); with a relative ``--keys-path`` such as
``keys.json`` the dirname is empty and ``makedirs('')`` raises after the
genesis/config files have already been replaced, leaving the newly generated
premine secret keys unwritten. The overwrite guard checks only the public keys
file, not ``keys_path + '.d'`` (line 298), so a deleted public file lets the
tool overwrite existing secret key files without ``--force``. Separately,
``transfer_tx.sign(treasury)`` happens before the new genesis exists and
derives the chain ID from the currently loaded genesis
(``create_genesis.py:346``; ``chainid.py:97-103``), so a regenerated genesis
contains a premine signature bound to the old chain ID; local validation uses
the same old ID and passes, and genesis loading applies the transfer without
checking its signature (``genesis_state.py:76-81``).

**Impact:** accidental loss of premine secret keys, overwrite of existing
secrets, and an invalidly signed genesis transfer in the new chain.

**Suggested fix:** expand/normalize the keys path before writing, check both
the public file and secret directory for overwrite, and build the new genesis
first (or pass its chain ID/height explicitly) before signing, then validate
genesis transaction signatures and merkle root on load/import.

C-32 - Public API has unrate-limited heavy endpoints and reports rejected transactions as submitted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``PublicAPIService.GetObject`` returns a full ``BlockExtended``
with all transactions (``PublicAPIService.py:421-490``) but never calls
``_block_rate_limited``; ``GetAccountProof`` and ``GetPolicy`` perform tree
proofs, and ``GetChainStats`` walks the state directory, without rate limits.
The default ``public_api_threads`` is 1 (``config.py:354``). Separately,
``PushTransaction`` calls ``self.qrlnode.submit_send_tx(tx)`` and ignores its
return value, always answering SUBMITTED after local signature validation
(``PublicAPIService.py:262-287``), while ``submit_send_tx`` returns
``add_unprocessed_txn``'s boolean.

**Impact:** an unauthenticated client can bypass the block response limit and
tie up the single public worker with expensive requests, blocking all RPCs
including transaction submission. Clients also receive false success when the
pool rejects a transaction (for example under a positive relay minimum fee).

**Suggested fix:** apply the existing rate limiter to every expensive/block
endpoint and return a distinct error when the pool rejects a transaction;
consider increasing the default worker count only with per-IP limits.

Additional low-severity and tooling findings
----------------------------------------------

* ``DaemonHelper.Wallet`` (the class walletd actually uses) has the older lax
  ``verify_wallet`` that accepts any fully encrypted payload and
  ``save_wallet`` does not verify before writing, unlike ``core.Wallet``
  (``DaemonHelper.py:233-250,286-311``). Wallet key objects remain in
  ``Wallet.get_key_by_index``'s ``lru_cache`` after ``lock_wallet`` and
  ``change_passphrase`` (``Wallet.py:93-109``; ``walletd.py:884-922``), so a
  lock does not erase secret keys from process memory.
* ``WalletD.transfer_all`` computes ``amount = balance - fee`` before
  ``sign_and_push_transaction`` raises the fee to the node's base fee
  (``walletd.py:330-334,594-620``); the resulting dry-run sweep is rejected for
  insufficient funds and consumes a reserved OTS key if the key is stateful.
* Testnet tools (``tools/pos_send.py``, ``pos_stake.py``, ``qsc_keyrotate.py``,
  ``stress_test.py``, ``boundary_test.py``, ``qsc_fastsync.py``) set only
  ``genesis_prev_headerhash`` or forget to set ``network_type``; they can
  derive the mainnet genesis chain ID, and some sign transactions without a
  height (fixed at version 1) so they become invalid at/after block 3,200.
* ``tools/security_check.py`` checks ``wallet.json`` but not the wallet
  daemon's actual ``walletd.json`` permissions; ``tools/qsc_config.py`` writes
  secret key files with default umask before ``chmod 600``; and
  ``tools/qsc_release.py`` assumes every artifact has a ``sha256`` field even
  though current metadata emits only ``keccak512`` (so ``verify`` can raise
  ``KeyError`` and ``check-artifact`` misreports what was verified).
* ``ManifestManager.refresh`` evaluates ``cached['manifest'].get(...)`` before
  its exception handling; a structurally malformed cache such as
  ``{"manifest": []}`` prevents startup instead of falling back to an error
  report (``manifest_manager.py:79-81,135-143``). ``WalletAPIService.GetOTS``
  can raise ``UnboundLocalError`` on error because ``resp`` is assigned only
  after ``walletd.get_ots`` succeeds (``WalletAPIService.py:398-409``).

Follow-up after the eleventh pass
--------------------------------

The working tree now fixes C-01 to C-32 and the small tooling findings:

* Block validation applies the coinbase and each earlier transaction on the
  validation state before checking the next one (C-01), and ``add_block``
  rechecks header economics and the coinbase split for direct callers (C-25).
  Fast-sync body validation checks the certificate body against its committed
  digest (C-26). ``SlashTransaction`` and ``WithdrawStakeTransaction`` restore
  the prior ``slashed_height`` and ``unbonding_height`` on revert (C-28, C-23).
* GHOST fork choice starts from the map root instead of the canonical tip
  (C-02), the attester draw cache includes the Keccak-512 rule (C-04), and the
  delegated-weight cap and the owner-only delegation reward split start at the
  height-4,800 activation instead of applying retroactively from 1,460
  (C-05, C-09). Exited validators leave finality keyrings and certificate
  signer sets at their effective height (C-06), local finality weights read the
  parent commitment (C-07), and the validator cache key includes the active
  height and fork-choice parent hash (C-29).
* Fast sync passes the signed checkpoint record into ``fetch_checkpoint``
  (C-03), writes metadata for every prior block and the checkpoint's header
  history (C-13), gates on an empty state and normal sync (C-14), backs off
  failed checkpoints and falls back to header sync, validates a competing
  block before rolling back (C-15), starts the unsynced fallback through an
  existing peer request (C-16), applies the return value of ``window.ready``
  and clears a lost target (C-17), and replaces a stalled single-block target
  with a height-correct hash check (C-18). The pre-handshake deferred message
  queue is bounded by count and bytes (C-27).
* Timelock escrow accepts dust overpayment and pays only the locked amount
  (C-08). Walletdaemon sends use the committed next nonce (C-10), a failed
  unlock or passphrase change leaves the daemon locked and clears the key
  cache (C-11), and an empty wallet host or a non-loopback proxy host is
  refused by startup security (C-12). ``slh_transfer`` checks the prepared
  transaction fields and signs a locally computed digest (C-30). Genesis
  regeneration normalizes the key path, checks the secret directory for
  overwrite, and signs the premine transfer with a genesis-state-root chain ID;
  genesis loading now checks the transaction merkle root and signatures, with
  the two historical genesis hashes grandfathered (C-31).
* Base-fee exemptions use the shared zero-fee protocol set (C-19). A scheduled
  approval-rule update waits for its effective height (C-20), and governance
  approval weight excludes exited, slashed and delegated-out stake (C-21).
  An IP claim stays reserved until a scheduled exit takes effect (C-22).
  Coinbase attester rewards use the child height at 1,460 (C-24). Public API
  heavy endpoints use the block rate limiter and ``PushTransaction`` reports a
  pool rejection instead of false success (C-32). The low tooling items are
  fixed: wallet verification and erase-on-lock, sweep fee calculation,
  testnet tool network type and signing height, ``walletd.json`` permission
  check, atomic 0600 key writes, release digest labels, malformed manifest
  cache fallback and ``GetOTS`` response initialization.

Regression coverage is in ``tests/core/test_AuditPass11.py`` and
``tests/daemon/test_AuditPass11Wallet.py``, plus the updated policy and P2P
tests. No live node was restarted and no live-network test was run.

Twelfth review - verification of the eleventh-pass follow-up
------------------------------------------------------------

This pass read the uncommitted diff for every claimed C-01 to C-32 fix and the
tooling changes, then reran the project tests in a Python 3.12 virtualenv with
the project dependencies: 1266 passed and 7 subtests passed in 86.73s. Static
checks (``compileall`` and ``ruff`` on the touched core, P2P, daemon, services
and tool files) pass. The new regression tests pass, including
``tests/core/test_AuditPass11.py`` (22 tests),
``tests/daemon/test_AuditPass11Wallet.py`` (2 tests),
``tests/core/test_MinStakeActivation.py`` and
``tests/core/test_SplitPrevention.py``.

The pass confirms the main fixes for most of C-01 to C-32, in particular GHOST
root selection, attester cache keying, finality exit filtering, timelock dust
acceptance, walletd nonce assignment and failed-unlock state, API bind
security, ordered block validation, ``add_block`` economics, zero-fee protocol
exemptions, governance active-entry lookup, IP claims until exit, and the
public API rate/pool-rejection changes. It found the following open defects in
the follow-up work and in the interaction between fixes. Those findings are
recorded below; the follow-up after this pass fixes all of them.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-01      High        Fixed     Side-branch rollback still precedes full validation and loses the old chain
D-02      High        Fixed     Full-withdrawal revert cannot restore the parent ``unbonding_height``
D-03      High        Fixed     Fast sync still cannot bootstrap a normally started node
D-04      Medium      Fixed     First block at 4,800 computes coinbase rewards with the old delegated weights
D-05      High        Fixed     Policy approval changes are not height-gated and break historical replay
D-06      Medium      Fixed     Validation applies policy transactions' undo journal to the live database
D-07      Medium      Fixed     ``WalletD.transfer_all`` always raises on its zero-amount fee probe
D-08      Medium      Fixed     Wallet daemon base-fee calculation uses the unsigned transaction size
D-09      Medium      Fixed     Unstake/Undelegate revert still overwrites a stale parent ``unbonding_height`` with zero
D-10      Low         Fixed     Fast-sync failure backoff is keyed only by checkpoint height
D-11      Low         Fixed     Timelock overpayment dust stays permanently locked in the keyless escrow
D-12      Low         Fixed     ``slh_transfer`` still leaves fee upper bound and transaction envelope fields unbound
========  ==========  ========  ================================================================

D-01 - Side-branch rollback still precedes full validation and loses the old chain
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Block.validate`` returns early for a side branch through
``_validate_against_parent`` (``Block.py:368-375, 518-576``), which checks only
the coinbase split, header reward/merkle fields and total supply; it does not
apply transactions or check the state root. In ``P2PFactory._apply_ready_blocks``
the competing block is passed to ``ready_block.validate(...)`` and then
``rollback_to_block(pending)`` is called before ``add_block`` (``p2pfactory.py``
``_apply_ready_blocks``). If ``add_block`` fails later on a bad transaction,
nonce, signature, state root or apply-time rule, the function calls
``is_syncing_finished(force_finish=True)`` and returns ``False``; the removed
canonical blocks are never restored.

**Impact:** a proposer or peer supplying a block with a valid proposer
signature, certificate and header economics but invalid transactions or state
root can make a node roll back its unfinalized canonical chain and then fail to
apply the replacement. The node keeps the old chain only if it happens to have
the blocks re-downloadable; its own tip blocks and state are already removed.
This is the C-15 rollback risk moved one step later rather than eliminated.

**Suggested fix:** validate a side block's full state transition against the
parent state root in a throwaway overlay (or stage the branch in a side cache)
before calling ``rollback_to_block``; if applying after rollback fails, restore
the removed old-chain path atomically. Add a test with a side block that passes
header/coinbase checks but has a bad transaction or state root and assert the
old tip remains intact.

D-02 - Full-withdrawal revert cannot restore the parent ``unbonding_height``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``WithdrawStakeTransaction.apply`` saves the previous height only
in ``state_container.withdraw_prior_unbonding_height`` and clears the account's
``unbonding_height`` to zero when the balance reaches zero
(``WithdrawStakeTransaction.py:66-82``). ``ChainManager.revert_state_changes``
builds a fresh state container for the block, so that in-memory map is absent
when transactions are reverted. In ``WithdrawStakeTransaction.revert`` the
fallback calls ``chain_manager._committed_account(parent_hash, ...)`` with
``state_container.parent_headerhash``, which is the parent's **block header
hash**, while ``_committed_account`` expects a **state root** (``ChainManager.py``
``_committed_account``, ``prove_at(state_root, ...)``). The lookup fails and
returns ``None``, so the reverted account keeps ``unbonding_height = 0``
instead of the parent's maturity height.

**Impact:** every reorg or fork rollback of a block containing a full
withdrawal recomputes a parent account record with the wrong height and fails
the parent state-root check in ``revert_state_changes``. Fork recovery cannot
roll back such a block. The new direct unit test calls ``apply`` and ``revert``
on the same container, so the in-memory map hides the real fresh-container
path.

**Suggested fix:** restore the previous height from the parent state in a
branch-aware way: resolve the parent block's ``state_root`` and pass that to
``_committed_account`` (or read the parent account directly from the parent
commitment), or carry the value in revert-visible committed data. Add a real
``revert_state_changes`` test for a block with a full withdrawal.

D-03 - Fast sync still cannot bootstrap a normally started node
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``main.py:279`` always calls ``chain_manager.load(genesis)``
before starting P2P; a fresh node therefore has height 0 and a non-empty state
database (genesis block, mappings, state). ``P2PFactory._maybe_start_fast_sync``
only refuses when ``int(self._chain_manager.height) > 0`` (`= 0` is allowed),
so it downloads the checkpoint and snapshot. ``ChainManager._bootstrap_from_checkpoint_locked``
requires ``get_mainchain_height() < 0`` and no database keys except
``state_version`` and ``upgrade_schedule``; it raises ``ValueError`` on that
normal node. The exception marks the checkpoint height as failed and falls back
to header sync. A node already above height 0 skips fast sync entirely because
of the same ``height > 0`` gate.

**Impact:** the runtime fast-sync path fixed in C-03/C-14 still never
completes on a real node: the only callers that work are tools that build an
empty state and call ``bootstrap_from_checkpoint`` directly. Fresh nodes replay
normal block sync instead, and a node that can only catch up from the
checkpoint cannot use the feature.

**Suggested fix:** decide using the actual state-empty predicate (the same one
``bootstrap_from_checkpoint`` uses), not ``height > 0``. Either allow a fresh
genesis-only state to clear its genesis rows after authenticating the
checkpoint/snapshot, or start the empty-state bootstrap path before loading
genesis. Add a test that starts with a loaded genesis and drives
``_maybe_start_fast_sync`` through a successful bootstrap.

D-04 - First block at 4,800 computes coinbase rewards with the old delegated weights
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager.expected_coinbase_rewards`` sets
``child_height = parent_block.block_number + 1`` and passes the child floor to
``validators_from_registry``, but calls it with ``height=parent_block.block_number``
and does not pass ``active_height=child_height`` (``ChainManager.py:1660-1669``).
``validator_registry.to_validators`` then uses ``rule_height = parent height``
(4,799 at the activation boundary), so ``delegated_weight`` returns the old
``own + delegated_in`` without subtracting delegated-out stake or applying the
cap for block 4,800. ``expected_coinbase_rewards`` also uses the resulting old
``own_stake`` and weights in ``attester_distribution``. A direct reproduction
with a 200,000 QSC account that delegated 100,000 QSC out and a 100,000 QSC
validator receiving that delegation gives the old 50/50 split at child 4,800
instead of the new 1/3 and 2/3 weights (plus the corrected delegator split).

**Impact:** the block at height 4,800 pays the bonded attester pool and
delegation split under the pre-cutover weights, while proposer selection,
certificate weights and finality at that height already use the 4,800 cap and
own-stake rule. Miner and validators agree, so this is a wrong boundary reward
rule rather than a split, and it affects the exact activation block the change
was intended to gate.

**Suggested fix:** pass ``active_height=child_height`` to
``validators_from_registry`` in ``expected_coinbase_rewards`` (and audit every
caller that passes a parent height with a child floor), then test the coinbase
split at child 4,800 with delegated-out and capped incoming stake.

D-05 - Policy approval changes are not height-gated and break historical replay
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the C-20/C-21 fixes change consensus validation and the committed
policy leaf at **all** heights without an activation height:

* ``policy.apply_update`` no longer calls ``_apply_approval`` when scheduling an
  approval-rule update; at block 4,799 the old build wrote the new rule into
  ``record.approval``, while the new build leaves it empty/old. Replaying the
  same approval transaction therefore commits a different ``PolicyRecord``
  serialization and state root. A direct check of ``policy_value(apply_update(...))``
  differs between the old and new behavior.
* ``policy.record_rule`` still falls back to ``record.approval`` whenever
  ``value_at`` at the current height finds no effective entry. If a pre-fix
  record already contains a future scheduled approval entry and the old cached
  future rule, the fallback returns that future rule before its
  ``effective_height`` (reproduced: a rule scheduled at height 200 is returned
  at height 100). The new code only prevents this for freshly built records.
* ``policy.approval_weight`` now applies active-entry filtering and delegated
  weight/outgoing subtraction at every height, changing whether historical
  policy transactions meet quorum.

**Impact:** if the deployed chain already contains an approval-rule policy
update, a new node replaying history rejects the historical state root, and
mixed old/new nodes produce different state roots on the next approval update
or policy transaction. Even without historical policy transactions, the change
takes effect before height 4,800, contrary to the report's single-4,800-change
claim. Pre-fix records still let a future rule govern early.

**Suggested fix:** gate the new record encoding/validation behavior behind an
activation height (or migrate committed records and provide a replay rule for
older blocks); when an approval entry exists for the key but none is effective
at the requested height, return the bootstrap/prior in-force rule rather than
the stale cached field. Add replay tests for a pre-fix scheduled approval
update and a policy transaction at the activation boundary.

D-06 - Validation applies policy transactions' undo journal to the live database
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Block.validate`` defines a ``_DryRunState`` whose policy undo
methods are deliberate no-ops, with the comment “during validation it must not
touch the live database” (``Block.py:24-42``), but then selects
``validation_state = getattr(chain_manager, '_state', None) or _DryRunState()``
and calls ``tx.apply(validation_state, state_container)``. Every real
``ChainManager`` has ``_state``, so a policy transaction in a received block
calls ``state.put_policy_undo(txhash, ...)`` with ``batch=None`` while merely
validating; ``State.put_policy_undo`` writes directly to LevelDB. If a later
transaction in the same block fails, the journal entry remains in the live
database after the block is rejected. The test fake lacks ``_state`` and uses
``_DryRunState``, hiding the path.

**Impact:** P2P block validation has an unbatched database side effect before
the block is accepted or its state root checked; invalid blocks can leave
orphan journal entries and validation is no longer read-only. It also bypasses
the normal atomic block batch.

**Suggested fix:** always use ``_DryRunState`` during validation (it already
implements the only methods transactions call through ``state``), or give a
side-effect-free state view; add a test with a policy tx followed by an invalid
tx asserting no policy undo key is written.

D-07 - ``WalletD.transfer_all`` always raises on its zero-amount fee probe
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the C-10/low-tooling follow-up added a probe transaction in
``WalletD.transfer_all`` using
``TransferTransaction.create(..., amounts=[0], ...)`` to estimate the base fee
(``walletd.py:604-612``). ``TransferTransaction._validate_custom`` rejects any
zero amount, so ``create`` raises ``ValueError: Custom validation failed``
before the sweep is built (reproduced directly).

**Impact:** the transfer-all recovery path is completely unusable. That path is
the documented way to sweep a bounded/stateful key once its normal OTS keys are
reserved or exhausted; failing it can leave funds inaccessible.

**Suggested fix:** use a valid nonzero amount and account for the serialized
size of the final signed transaction (see D-08), or add a side-effect-free fee
estimator; add a test that executes ``transfer_all`` through a mocked node with
a positive base fee.

D-08 - Wallet daemon base-fee calculation uses the unsigned transaction size
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``WalletD.ensure_base_fee`` calculates
``required = self._base_fee() * tx.size`` and ``sign_and_push_transaction``
calls it before ``tx.sign(key, ...)`` (``walletd.py:330-333, 364-374``).
``tx.size`` is the protobuf ``ByteSize()`` of the unsigned transaction; signing
adds the signature (and the version/signature-scheme fields), and the nonce is
also assigned after the fee calculation. Node validation checks
``tx.fee >= base_fee * tx.size`` on the signed transaction
(``ChainManager.transaction_meets_base_fee``). A direct measurement with an
ML-DSA transaction and base fee 1 gave ``fee = 1389`` for an unsigned size of
1392, while the signed size was 3854, requiring 3854 shor.

**Impact:** once the dynamic base fee becomes positive, every wallet-daemon
transaction that relies on ``ensure_base_fee`` underpays and is rejected by
nodes. The sweep path's probe/final fee also uses the unsigned size, so the
“fee calculation” fix does not actually cover the signed transaction.

**Suggested fix:** compute the fee from the serialized size after setting the
nonce/version/signature-scheme fields and a signature-size estimate (or sign,
check size, and rebuild with the exact fee before re-signing/submitting);
verify against the signed ``tx.size`` before pushing. Add a test with a real
signed ML-DSA transaction and a positive base fee.

D-09 - Unstake/Undelegate revert still overwrites a stale parent height with zero
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``UnstakeTransaction.revert`` and ``UndelegateTransaction.revert``
still unconditionally call ``set_unbonding_height(0)``
(``UnstakeTransaction.py:92-98``, ``UndelegateTransaction.py:105-111``). The
C-23 follow-up only clears the stale height in ``WithdrawStakeTransaction.apply``
for new withdrawals. A parent state can still have nonzero
``unbonding_height`` with zero ``unbonding_balance`` from old blocks, or after a
liveness penalty burns the entire unbonding balance (``PenalizeLivenessTransaction``
leaves the height untouched). A new Unstake/Undelegate in a block reverted on
that account then writes 0 instead of the parent's nonzero height.

**Impact:** reorg/fork recovery of such a block recomputes a different parent
state root and fails, even for new blocks produced after the withdrawal fix.

**Suggested fix:** save and restore the previous ``unbonding_height`` for
Unstake and Undelegate just as for Withdraw, or clear the height in every path
that drains ``unbonding_balance``; add a fresh-container revert test covering a
nonzero parent height with zero balance.

D-10 - Fast-sync failure backoff is keyed only by checkpoint height
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``P2PFactory._fast_sync_failed`` and ``_apply_fast_sync`` add
``height`` to ``self._fast_sync_failed_heights`` on any fetch/apply failure,
and ``_maybe_start_fast_sync`` refuses that ``height`` regardless of which peer
originated the attempt (``p2pfactory.py`` ``_fast_sync_failed`` /
``_maybe_start_fast_sync``). A connected peer can announce a high chain state
to trigger fast sync, then fail or serve invalid data; the checkpoint height is
then disabled for all peers until restart, and the peer is not penalized.

**Impact:** one transient or malicious peer can disable fast sync for the
current signed checkpoint on a node; the node falls back to replay/header sync
instead of trying an honest peer.

**Suggested fix:** key the backoff by ``(peer, height)`` or allow another peer
to retry the same checkpoint with bounded attempts; penalize peers whose
checkpoint/snapshot fetch fails verification. Add a test where peer A fails and
peer B can still fast-sync the same height.

D-11 - Timelock overpayment dust stays permanently locked in the keyless escrow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ClaimTimelockTransaction`` and ``RefundTimelockTransaction`` now
accept ``escrow_state.balance >= record.amount`` and their ``apply`` methods
subtract only ``record.amount`` (``ClaimTimelockTransaction.py:116-120``,
``RefundTimelockTransaction.py:97-101`` and corresponding ``apply``). The
escrow address has no key, and the lock record is removed, so any balance above
the locked amount remains in that keyless account forever.

**Impact:** the original whole-lock grief is fixed, but any accidental
overpayment remains permanently unspendable dust rather than being returned to
the beneficiary/sender or rejected.

**Suggested fix:** sweep the exact escrow balance on settlement (or account for
the excess explicitly in the settlement entries) and test that the escrow
account ends at zero.

D-12 - ``slh_transfer`` still leaves fee upper bound and envelope fields unbound
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``tools/slh_transfer.py`` now checks recipient, amount,
``tx.fee >= --fee`` and the public key, and computes the digest locally
(``_local_transfer_digest``). It still accepts any higher fee than the user
requested, does not check the prepared transaction's nonce, ``master_addr`` or
OTS key fields, and prints the fee only after submission. A modified dashboard
can therefore inflate the fee (paid to the proposer, potentially the attacker),
change the paying master account, or select a stale/reserved OTS key while the
recipient/amount remain as expected.

**Impact:** the arbitrary-digest drain is fixed, but a malicious dashboard can
still choose a larger fee or unexpected envelope fields within the user's
balance; on a stateful key an unexpected OTS index can also burn a reserved key.

**Suggested fix:** require the prepared fee to equal the user-requested
effective fee (or show/confirm any increase), and verify nonce, ``master_addr``,
``ots_key``, version and signature scheme against the wallet/request before
signing; require HTTPS for remote dashboards.

Follow-up fixes for D-01 to D-12
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* D-01: ``_apply_ready_blocks`` records the removed path and
  ``ChainManager.restore_removed_chain`` re-applies it if the competing block
  fails after rollback; the old tip stays intact.
* D-02/D-09: ``committed_account_at_parent`` resolves the parent block's state
  root before reading the parent account. Withdraw, Unstake and Undelegate
  save and restore the prior ``unbonding_height`` per transaction.
* D-03: checkpoint bootstrap accepts a genesis-only state loaded by normal
  startup and replaces it with the verified snapshot in the same batch.
* D-04: ``expected_coinbase_rewards`` passes the child height as
  ``active_height`` to the validator snapshot.
* D-05: approval record encoding, rule lookup and approval weight use the old
  rule below ``pos.POLICY_APPROVAL_ACTIVATION_HEIGHT`` (the 4,800 cutover). A
  cached future rule is not returned before its effective height.
* D-06: block validation always uses ``_DryRunState``, so a policy undo entry
  is never written to the live database during validation.
* D-07/D-08: ``transfer_all`` builds a valid transfer, computes the base fee
  from the unsigned envelope plus an exact signature-length placeholder, and
  iterates the sweep amount until the signed size is covered. The same signed
  size check runs before pushing any wallet-daemon transaction.
* D-10: fast-sync failure backoff is keyed by peer and checkpoint height, so
  one peer cannot disable the checkpoint for another peer.
* D-11: timelock claim and refund sweep the whole escrow balance to the
  beneficiary or sender, and revert restores that amount. The keyless escrow
  ends at zero.
* D-12: ``slh_transfer`` requires the prepared fee to equal ``--fee``, checks
  the sender, master address, nonce, version, signature scheme and OTS key
  against the wallet/request, and requires HTTPS for a remote dashboard.

Thirteenth review - verification of the D-01 to D-12 follow-up
---------------------------------------------------------------

This pass read the uncommitted D-01 to D-12 follow-up diff and reran the full
project test suite in a Python 3.12 virtualenv with the project dependencies:
1281 passed and 7 subtests passed in 90.98s (the developer reported 92.43s).
The static checks pass. The fixes for D-01 to D-12 are present and D-02 to
D-10 and D-12 are confirmed, including the parent-state-root account lookup
for withdrawal/staking reverts, genesis-only checkpoint replacement, the
child-height coinbase weight boundary, policy activation gating at 4,800,
dry-run block validation, signed-size wallet fees, peer-keyed fast-sync
backoff, and stricter ``slh_transfer`` binding.

The pass found two remaining defects in the new fixes. At that review,
``Partial`` in the D table meant a D item's primary fix landed but one of these
findings remained. The follow-up after the review fixes both.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-13      Medium      Fixed     Timelock sweep revert misses same-block escrow credits
D-14      Medium      Fixed     Failed competing-branch restore leaves finality side effects
========  ==========  ========  ================================================================

D-13 - Timelock sweep revert misses same-block escrow credits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the D-11 fix makes ``ClaimTimelockTransaction.apply`` and
``RefundTimelockTransaction.apply`` sweep the whole escrow balance
(``settled = int(escrow_state.balance)``) and saves it only in
``state_container.timelock_settled_amounts`` (``ClaimTimelockTransaction.py``
``apply``; same in ``RefundTimelockTransaction.py``). A fresh revert container
does not have that in-memory map, so ``revert`` falls back to the parent
account's escrow balance read through ``committed_account_at_parent``. That is
the balance at the start of the block, not immediately before the claim. If an
earlier transaction in the same block credits the escrow (for example a
``TransferTransaction`` to the escrow address, which is a normal committed
64-byte account), the claim sweeps parent balance plus the credit, but revert
restores only the parent balance; reverting the earlier transfer then subtracts
its credit, leaving the escrow short and the beneficiary overcredited. The
recomputed parent state root does not match and reorg/fork recovery fails.

**Reproduction:** a real chain was built with a 1,000 QSC timelock created in
block 1 and block 2 containing a 5 QSC transfer to the escrow followed by the
beneficiary's claim. Block 2 applied (escrow 0, beneficiary +1,005 QSC), but
``rollback_to_block(block1)`` logged ``State root mismatch after reverting
block #2`` (parent root ``5275...`` vs recomputed ``ca0d...``), returned
``ok=False`` and left the node at height 2. The existing D-11 tests call
``apply`` and ``revert`` on the same container (or a parent with no same-block
escrow credit), so the fresh-container mismatch is hidden.

**Impact:** a block containing a timelock settlement preceded by any credit to
the same escrow in that block is accepted normally, but cannot be reverted.
A beneficiary or cooperating proposer can construct such a block and break
fork recovery for nodes that accepted it; the D-01 failed-branch restore also
cannot remove a competing block containing such a timelock settlement.

**Suggested fix:** persist or reconstruct the exact amount swept by the
settlement for fresh-container reverts (for example record per-transaction
undo amounts in block metadata or replay the block prefix / escrow deltas
forward before reverting). Add a real ``revert_state_changes``/``rollback_to_block``
test with a transfer to the escrow before the claim or refund.

D-14 - Failed competing-branch restore leaves finality side effects
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``P2PFactory._apply_ready_blocks`` validates and adds ready
blocks one at a time and immediately calls
``finality_manager.note_block(ready_block)`` and
``finality_manager.vote_tip(ready_block)`` after each successful
``add_block`` (``p2pfactory.py:386-425``). If a later block in the same
``window.ready()`` list fails, ``_restore_after_failed_rollback`` restores only
the chain state. ``vote_tip`` has already signed, persisted
(``record_last_vote``) and broadcast a vote for the competing block at that
height, locking the node out of voting for a different block at the same
height; ``note_block`` can also call ``_try_finalize`` and
``ChainManager.set_finalized`` if the vote map already holds a quorum for the
competing block, after which the restore's ``rollback_to_block(fork_hash)``
can fail. The restore call ignores the rollback return value and still calls
``restore_removed_chain``.

**Impact:** a validator or follower processing a pipelined competing branch can
be made to persist a vote for—or even finalize—a branch that then fails
validation, while the old chain is restored. At best the node is unable to vote
for the old-chain block at that height; at worst the restore attempts to apply
old blocks on top of a chain whose rollback was refused. The existing D-01 test
only checks chain height/tip after a single failing block and does not inspect
the finality manager.

**Suggested fix:** defer ``note_block``/``vote_tip`` (and any finality side
effects) until every block in the ready batch has been validated and applied,
or restore/rollback by a path that rejects the batch before signing any vote;
check the return of ``rollback_to_block`` before restoring. Add a test with two
ready blocks where the first competing block is added and the second fails,
asserting no vote/finality state was persisted for the abandoned branch.

Follow-up fixes for D-13 and D-14
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* D-13: ``_apply_state_changes`` stores the exact escrow amount swept by each
  timelock claim or refund in a local state-DB row keyed by the transaction
  hash. The row is not committed and does not change the state root. A fresh
  revert container reads and deletes that row, so it restores the parent
  balance plus any same-block escrow credit. Real-chain rollback tests now
  cover both a claim and a refund preceded by a transfer to the same escrow.
* D-14: ``_apply_ready_blocks`` applies the whole ready batch before it calls
  ``note_block`` or ``vote_tip``, so a later failed block cannot leave a signed
  vote or finalization on the abandoned branch. ``_restore_after_failed_rollback``
  checks the ``rollback_to_block`` result and skips ``restore_removed_chain``
  when the rollback is refused. A two-block batch test asserts the old tip is
  restored and the finality manager receives no calls.

Fourteenth review - PoS block production timing
------------------------------------------------

This pass investigated why the live chain was producing blocks about 112 to
150 seconds apart while ``config.user.pos_block_interval`` and
``block_timing_in_seconds`` are both 60. It reviewed ``BlockHeader.create``,
``Miner.prepare_next_unmined_block_template``, ``Miner._current_round``,
``BlockProcessor.monitor_miner``, the liveness/missed-proposal accounting and a
read-only view of the live node at height 5,699.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-15      High        Fixed     Round 0 is skipped and 60 s blocks stretch to ~150 s
========  ==========  ========  ================================================================

D-15 - Round 0 is skipped and 60 s blocks stretch to ~150 s
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``BlockHeader.create`` sets a new block's timestamp to
``int(ntp.getTime())`` when the block is assembled (``BlockHeader.py:140-156``).
``Miner.prepare_next_unmined_block_template`` then schedules
``_submit_pos_block`` a full ``pos_block_interval`` later
(``Miner.py:220-234``), so the block is broadcast with a timestamp already
about 60 seconds old. Live node-a receive logs confirm this: each block
arrives 60-63 seconds after its own header timestamp.

When a peer receives a parent, ``Miner._current_round`` computes:

```text
overdue = ntp.getTime() - (parent_block.timestamp + interval)
if overdue < 0: return 0
return min(MAX_PROPOSAL_ROUND, overdue // interval + 1)
```

Because ``parent.timestamp + interval`` is already at or behind the local
clock at receipt, ``overdue`` is normally ``>= 0`` and the function starts at
round 1 (or later), not round 0. Over the last 300 mainchain blocks at height
5,699, the observed round distribution was 208 round-1 blocks, 93 round-2
blocks and **zero round-0 blocks**. Header timestamp deltas averaged 112.5 s
overall: round-1 blocks averaged 96.1 s and round-2 blocks averaged 149.0 s,
with a minimum of 65 s and a maximum of 180 s.

Fallback rounds additionally wait on ``BlockProcessor.monitor_miner``, which
rechecks ``_mine_next`` only once per ``pos_block_interval`` on an independent
per-node phase (``node.py:186-190``). A missed immediate proposal therefore
waits 0-60 s for that node's next poll before the next round is selected. A
stale ``_pos_scheduled`` candidate can also make a node ignore the immediate
post-receipt attempt until its old submit timer fires, adding another polling
window. The observed round-2 gaps (~149 s) match this 60 s hold plus staggered
poll delay.

There is a second consequence in liveness accounting: ``pos.missed_proposals``
counts every block whose header round is greater than zero as a missed slot
for the validator that ``proposer_for(..., round 0)`` selected
(``pos.py:786-800``). Since every recent block is round 1 or 2, every height is
being recorded as a missed round-0 proposal even when the round-0 validator is
online and healthy. ``PenalizeLivenessTransaction`` can then charge or evict
validators using those false misses.

**Operational note:** the active registry shows ``validator-a`` with
``deregistered_height = 936`` (inactive), while ``node-a`` still has
``mining_enabled: true`` and ``pos_proposer_id: validator-a``. It logs
``Mining Block #...`` every interval but cannot be selected; those logs are
misleading and should not be used to diagnose block production. The four
active validators are ``validator-b``, ``validator-e``, ``validator-f`` and
``validator-tencent``.

**Impact:** the chain runs at roughly 1.9-2.5 times the intended block
interval, reducing transaction throughput and reward cadence; round 0 is
effectively dead; every block is exposed to fallback polling delay; and the
liveness accounting treats normal round-1/2 production as missed round-0
proposals, creating a false penalty/eviction vector against online validators.
The issue is a timing/state-machine defect, not a consensus state-root split,
but it affects liveness and validator economics on the live network.

**Suggested fix:** align the header timestamp with the actual broadcast/slot
time rather than candidate-creation time. Either create and sign the block at
the slot and broadcast it immediately, or set the timestamp to the scheduled
slot before signing and broadcast at that slot; then round 0 remains available
for its full window and ``_current_round`` selects it normally. Replace or
align the 60 s ``monitor_miner`` poll with a timer scheduled to the exact next
slot/round boundary (or a short tick aligned to that boundary), and clear stale
``_pos_scheduled`` candidates when a competing block arrives. Add regression
tests that a block received at its nominal slot selects round 0, that fallback
wakes at the round boundary rather than on a staggered poll, and that a normal
round-1 fallback does not count as a round-0 liveness miss. Before relying on
the live network, correct or disable the stale ``validator-a`` mining
configuration on ``node-a``.

**Follow-up:** ``BlockHeader.create`` and ``Block.create`` accept the scheduled
slot timestamp, and ``Miner.prepare_next_unmined_block_template`` sets it before
hashing and signing. A round-0 candidate is broadcast at its slot; a fallback
candidate is created and broadcast when its round starts. ``BlockProcessor``
schedules its miner tick at the next round boundary rather than on a fixed
60-second phase, and a new canonical block clears any stale scheduled candidate.
``pos.missed_proposals`` ignores a round-1 block produced within the nominal
round-0 slot (plus ``LIVENESS_MISS_GRACE_SECONDS``), so normal boundary fallback
is not a missed-proposal charge. Regression tests are in
``tests/core/test_AuditPass13.py`` plus the updated liveness tests in
``tests/core/test_PoSIntegration.py``.

Fifteenth review - verification of the D-15 timing follow-up
-------------------------------------------------------------

This pass reviewed the D-15 follow-up diff in ``BlockHeader.py``, ``Block.py``,
``Miner.py``, ``node.py``, ``pos.py``, ``docs/pos-production.rst`` and the new
``tests/core/test_AuditPass13.py``. The focused timing, miner and PoS
integration tests pass (23 passed). The main fix is present: candidates now
carry the broadcast-slot timestamp, round 0 receives its slot, fallback
monitor ticks are boundary-scheduled, and new tips clear stale candidates.
The pass found the following three open issues in the follow-up.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-16      High        Fixed     Round-0 and round-1 candidates race at the same slot boundary
D-17      High        Fixed     Liveness grace hides real misses and reads local config in penalty validation
D-18      Medium      Fixed     Monitor busy-loops after the capped round horizon
========  ==========  ========  ================================================================

D-16 - Round-0 and round-1 candidates race at the same slot boundary
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** with the new timing, the round-0 proposer builds a candidate
whose timestamp is ``parent.timestamp + interval`` and schedules
``_submit_pos_block`` for that exact slot (``Miner._proposal_slot`` and
``prepare_next_unmined_block_template``). At the same instant, every other
node's monitor tick calls ``_current_round(parent, now)``; when
``now == parent.timestamp + interval``, ``overdue`` is 0 and
``_current_round`` returns **1** (``overdue // interval + 1``). A selected
round-1 proposer then gets ``_proposal_slot(...) = now`` and schedules its
submission with delay 0. Thus an online round-0 proposer and an online round-1
proposer can both create and broadcast valid blocks for the same height at the
same slot boundary. Nothing in ``_current_round`` gives the round-0 broadcast
a grace or propagation window; the only grace added is in
``pos.missed_proposals``, after the race.

**Impact:** normal operation can repeatedly produce two competing headers at
the slot boundary (round 0 and round 1), splitting vote gossip/finality
collection and occasionally selecting the round-1 block. That leaves the
round-0 proposer looking unreliable while its block may simply have been
racing the boundary; it also makes block cadence and fork-choice noisy instead
of deterministic.

**Suggested fix:** delay the round-1 window past the round-0 broadcast slot by
a propagation grace (for example select round 1 only after
``slot + ROUND_BOUNDARY_GRACE``), and use the same grace in
``next_round_boundary``/the monitor scheduler. Keep the normal round-0 block
timestamp at the slot while ensuring round 1 cannot preempt it at the same
second. Add a boundary test where both proposers are online and assert only
the round-0 candidate is eligible at the exact slot.

D-17 - Liveness grace hides real misses and reads local config in penalty validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.missed_proposals`` now treats any block with
``round > 0`` and ``block.timestamp <= parent.timestamp + interval + grace``
as a normal round-1 boundary fallback and does **not** count it as a missed
round-0 slot (``pos.py`` ``missed_proposals``; ``LIVENESS_MISS_GRACE_SECONDS``).
But a round-1 block is produced at the nominal slot exactly when the round-0
proposer failed to produce it. With the new timing, an offline round-0
validator and a healthy round-1 backup produce a round-1 block at
``parent.timestamp + interval``; ``missed_proposals`` then reports zero misses.
A validator can stay offline indefinitely while round-1 backups keep the chain
at 60 s and never accrue a liveness charge.

The same function obtains ``interval`` from
``user_config.user.pos_block_interval``, a local node setting, not from a
protocol constant or committed config. ``PenalizeLivenessTransaction``'s
validation compares the transaction's claimed ``missed`` count with this
local lookup. Two nodes configured with different ``pos_block_interval``
values can therefore disagree on whether a liveness-penalty transaction is
valid (and on the state root), and historical replay of a penalty transaction
now depends on the current local config.

**Impact:** the liveness penalty can be bypassed by leaving the round-0
proposer offline whenever a backup round-1 proposer is online, and a local
config mismatch can split validation of liveness-penalty blocks. The change
also alters liveness accounting for historical round-1 blocks in the window
without an activation gate.

**Suggested fix:** count a round-1 block as a missed round-0 slot unless the
round-0 proposer's block actually arrived late within a protocol-defined
grace; do not treat every nominal-slot round-1 fallback as normal. Use a
protocol constant/committed timing value for the interval and gate any
accounting change at an activation height. Add tests for an offline round-0
proposer followed by an on-time round-1 fallback (must count as a miss), and
for two nodes with different local ``pos_block_interval`` values producing the
same penalty validation result.

D-18 - Monitor busy-loops after the capped round horizon
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``Miner.next_round_boundary`` computes
``round_number = _current_round(parent, now)`` (capped at
``pos.MAX_PROPOSAL_ROUND = 64``), then
``boundary = parent.timestamp + interval * (round_number + 1)``. If the parent
is older than that capped horizon, it adds only one interval once; the
resulting boundary can still be in the past. For
``parent.timestamp = 1000``, ``interval = 60`` and ``now = 7000``,
``_current_round`` returns 64, ``next_round_boundary`` returns 4960 and
``seconds_to_next_boundary`` clamps to the minimum 0.05 s.
``BlockProcessor._schedule_miner_tick`` then schedules ``monitor_miner`` every
50 ms, and each tick calls ``_mine_next`` and logs ``Mining Block`` even when
the selected proposer is not local.

**Impact:** if the chain stalls for more than about 65 minutes (the capped
round horizon), every synced PoS node enters a 20 Hz miner/monitor loop,
consuming CPU and flooding logs. That slows recovery and can obscure the real
stall; with a local key selected at the capped round it can also repeatedly
attempt candidate creation.

**Suggested fix:** when the round cap is reached, make
``next_round_boundary`` return ``max(now + interval, ...)`` (or loop until
strictly greater than ``now``) rather than a past timestamp, and avoid logging
``Mining Block`` when the local validator was not selected. Add a unit test
with a parent older than ``MAX_PROPOSAL_ROUND * interval`` asserting the
scheduled delay is one interval, not 0.05 s.

**Follow-up (D-16 to D-18):** ``pos.ROUND_BOUNDARY_GRACE_SECONDS`` keeps round
0 eligible for a short propagation window after its broadcast slot, and
``Miner._current_round`` and ``next_round_boundary`` use the same grace.
``pos.missed_proposals`` counts any later-round block again; it no longer
ignores on-time round-1 fallback or reads the local block interval. At the
capped round horizon, ``next_round_boundary`` returns ``now + interval`` so the
monitor does not busy-loop, and the miner logs ``Mining Block`` only when the
local validator is selected. Tests are in ``tests/core/test_AuditPass13.py``.

Sixteenth review - verification of the D-16 to D-18 follow-up
--------------------------------------------------------------

This pass reviewed the D-16 to D-18 follow-up in ``Miner.py``, ``node.py``,
``pos.py``, ``BlockHeader.py``, ``docs/pos-production.rst`` and
``tests/core/test_AuditPass13.py``. The focused timing, miner and PoS
integration tests pass (25 passed). The review confirmed the fixes:

* ``pos.ROUND_BOUNDARY_GRACE_SECONDS`` (2 s) is applied consistently in
  ``Miner._current_round`` and ``Miner.next_round_boundary``. For a parent at
  timestamp 1000 and a 60 s interval, round 0 owns the slot through 1061,
  round 1 starts at 1062, and the monitor boundary is 1062; after round 1 the
  next boundary is 1122. Round 0 is no longer preempted at its exact broadcast
  slot.
* ``pos.missed_proposals`` again counts every later-round block as a missed
  round-0 slot and no longer reads local ``pos_block_interval`` config, so
  penalty validation is deterministic across nodes and an offline round-0
  proposer cannot escape liveness accounting via an on-time round-1 backup.
* At the capped round horizon, ``next_round_boundary`` returns
  ``now + interval``; the reproduced case (parent timestamp 1000, now 7000)
  returns 7060 with a 60 s delay rather than the old 0.05 s busy-loop. The
  miner logs ``Mining Block`` only when the local validator was selected.
* A new canonical tip clears stale scheduled candidates, and the active
  ``prepare_next_unmined_block_template`` result is used for the mining log.

No new issue was found in this follow-up. The remaining deployment conditions
are unchanged: deploy one build with these timing fixes to every node, verify
the 60-second cadence on a live node, and disable the stale ``validator-a``
mining configuration on ``node-a`` (``validator-a`` has been deregistered
since height 936).

Seventeenth review - PQ signature and transaction size limits
--------------------------------------------------------------

This pass reviewed ``qsc.crypto.slhdsa``, ``Transaction._max_size_limit``,
the per-type transaction size limits, wallet fee estimation and a live block
from node-a. It was prompted by a report that the signature size was larger
than expected.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-19      Medium      Fixed     Transaction size allowance uses the SLH-DSA maximum for ML-DSA keys
========  ==========  ========  ================================================================

D-19 - Transaction size allowance uses the SLH-DSA maximum for ML-DSA keys
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the actual signature byte lengths are correct: ML-DSA-44 is
2,420 B, ML-DSA-65 is 3,309 B, ML-DSA-87 is 4,627 B and
SLH-DSA-SHA2-256s is 29,792 B. Live block 5,699 confirmed a 2,420 B header
proposer signature, a 12,291 B certificate body (five 2,420 B signatures plus
framing), and a signed ML-DSA-44 transfer of 3,851 B (2,420 B signature +
1,312 B public key + envelope fields).

However, ``Transaction._max_size_limit`` widens every stateless key by the
global ``SLHDSA_SIGNATURE_SIZE`` constant (29,792 B):

```python
if is_slhdsa_pk(pk):
    return base_limit - self.LEGACY_MAX_SIGNATURE_SIZE + SLHDSA_SIGNATURE_SIZE
```

``is_slhdsa_pk`` is true for all supported stateless schemes, including
ML-DSA. With a base transfer limit of 8,497 B, the current and expected limits
are:

==========  ==============  ==========  =================  ==========
Scheme      Signature (B)   Current     Scheme-specific    Excess (B)
ml_dsa_44   2,420           35,149      7,777              27,372
ml_dsa_65   3,309           35,149      8,666              26,483
ml_dsa_87   4,627           35,149      9,984              25,165
slh_dsa     29,792          35,149      35,149             0
==========  ==============  ==========  =================  ==========

**Impact:** ``validate_size`` accepts ML-DSA transactions about 25-27 KB
larger than the per-type limits were designed to allow. Actual signatures and
fee calculation still use the real signed byte size, so this is not a
signature-verification failure; it relaxes the consensus transaction-size
boundary and makes the documented per-type caps much looser for ML-DSA users.

**Suggested fix:** resolve the public key scheme with
``scheme_from_public_key(pk)`` and use ``SCHEMES[scheme].SIGNATURE_SIZE`` in
``_max_size_limit`` (falling back to the legacy descriptor branch only for
legacy keys). Because this changes transaction validation, gate it at an
activation height or verify that no historical transaction relies on the
larger allowance before applying it unconditionally. Add tests pinning the
per-scheme maximum for each transaction type and update
``docs/scheme-adoption.rst`` if it still describes the global maximum as the
allowance.

**Follow-up:** ``Transaction._max_size_limit`` now resolves the public key
scheme with ``scheme_from_public_key`` and uses
``SCHEMES[scheme].SIGNATURE_SIZE`` plus the public-key growth above the
67-byte legacy descriptor. The key growth is needed because the base limits
were sized for the 3,140-byte legacy signature and the 67-byte legacy
public key; the signature-only change rejected valid ML-DSA-44 message
(3,796 B) and multisig vote (3,815 B) transactions. The legacy descriptor
branch is unchanged. Resulting transfer limits are 9,022 B (ML-DSA-44),
10,551 B (ML-DSA-65), 12,509 B (ML-DSA-87) and 35,149 B (SLH-DSA). A scan of
blocks 0 through 5,736 in a copy of the node-a state found 8 SLH-DSA
transactions and 26 ML-DSA-44 transactions, with no transaction above the new
per-scheme limit, so the fix is applied without a new activation height.
Regression tests are in ``tests/core/txs/test_TxSizeLimits.py`` and cover all
22 transaction types for all four schemes, the ``validate_size`` boundary, the
legacy and unknown-key branches, and signed ML-DSA message and vote
transactions. ``docs/scheme-adoption.rst`` now describes the per-scheme
signature size and public-key growth.

Eighteenth review - blockchain parameters
-----------------------------------------

This pass reviewed the consensus constants in ``qsc.core.pos``, the genesis
allocation and emission schedule, the validator/attester/certificate sizing,
the fee-market and block-size controller, and the node configuration parameters
against the code and the documentation. It is a read-only review plus direct
calculations; no live node was changed.

========  ==========  ========  ================================================================
ID        Severity    Status    Finding
========  ==========  ========  ================================================================
D-20      Medium      Fixed     Genesis stake allocations are unfunded and excluded from tracked supply
D-21      Medium      Partial   100,000 QSC bond cannot fill 1,024 bonded slots and hardcodes a fresh-chain cliff
D-22      Medium      Fixed     PQ certificate and attester sizing is unbounded and miscalculated for SLH-DSA
D-23      Medium      Fixed     Committee threshold drops and evicts free attesters above 100 bonded validators
D-24      Medium      Fixed     Missing attester signatures pay the 5% attester slice to the proposer
D-25      Medium      Fixed     2% tail emission from block 1 dominates main emission and contradicts docs
D-26      Low         Fixed     Base fee leaves 4 MiB per block free forever
D-27      Low         Fixed     Several configured parameters are ignored or internally inconsistent
D-28      Low         Fixed     Operator documentation still describes pre-4,800 parameters and wrong certificate sizes
========  ==========  ========  ================================================================

D-20 - Genesis stake allocations are unfunded and excluded from tracked supply
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** mainnet ``src/qsc/core/genesis.pb`` has the zero account at
100,000,000 QSC, three genesis validators with 1,000 QSC each in
``staked_balance``, a 40,000,000 QSC genesis coinbase to the treasury and a
30,000,000 QSC treasury transfer to ten founders. The coinbase debits the zero
account by ``supplied_coins`` (40M), leaving 60M in the zero account. After
genesis the sum of balances and staked balances is:

* mainnet: 60M reserve + 10M treasury + 30M founders + 3,000 staked =
  100,003,000 QSC, which is 3,000 QSC above ``max_coin_supply`` (100M);
* testnet: 60M reserve + 40M treasury + 5 x 10,000 QSC staked = 100,050,000
  QSC, 50,000 QSC above the 100M cap.

Yet ``ChainManager.load`` seeds ``total_coin_supply`` from
``config.dev.supplied_coins`` (40M), not from the sum of balances and stakes.
``genesis_state.apply_genesis_transactions`` writes every
``genesis_balance`` entry without checking that its balances and stakes are
funded from the max-supply account or from the 40M allocation, and
``tools/create_genesis.py --stake-file`` accepts arbitrary balance/staked
values and adds them to the genesis block with no accounting check.

**Impact:** the genesis staked coins are withdrawable after unbonding, but they
never entered ``total_coin_supply``; slashing them subtracts from a counter
they were never added to, so the tracked supply can drift below the 40M genesis
coinbase while spendable coins still exist. Snapshots and checkpoints carry the
wrong ``total_coin_supply``, and the documented 100M main-emission cap is
already exceeded in the genesis state. The zero-account 60M reserve is
documented, but the extra 3,000/50,000 QSC of staked genesis coins are not
funded anywhere.

**Suggested fix:** fund genesis stakes from the zero/max-supply account or from
the genesis premine, include all genesis balances and stakes in the tracked
supply (or track the reserve explicitly), and make genesis construction/load
reject any allocation whose balances plus stakes exceed
``max_coin_supply * shor_per_quanta`` or disagree with ``supplied_coins``. The
live genesis cannot be rewritten without a new chain; document the existing
allocation and migrate/correct the supply accounting explicitly if the current
chain is to keep its tracker exact.

D-21 - 100,000 QSC bond cannot fill 1,024 bonded slots and hardcodes a fresh-chain cliff
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.MIN_STAKE_100K = 100_000 QSC`` applies from
``MIN_STAKE_100K_ACTIVATION_HEIGHT = 4800`` (also the registration bond).
``validator_registry.MAX_VALIDATORS`` is 2,048, described as 1,000 free
attester slots plus 1,024 bonded validator slots. The top comment in ``pos.py``
still justifies the bond as "at 1,000 QSC the 1,024 bonded slots lock 1.024M QSC
-- 2.56% of the 40M genesis supply -- rather than the 10.24M (25.6%) a 10,000
bond demands". At the actual post-4,800 floor those 1,024 slots require
102,400,000 QSC, more than the 100M main cap and more than the 40M genesis
supply; at most 400 validators can be bonded even if every genesis coin is
staked (and only ~1,000 from the entire 100M main-supply cap), so
``MAX_VALIDATORS`` can never be reached with a full attester tier.

The height 4,800 is a live-chain migration constant hardcoded in the protocol.
A fresh genesis built from this code raises the bond 100x after 4,800 blocks
(about 3.3 days at the 60 s target), and the ``--stake-file`` example in
``docs/pos-production.rst`` pre-stakes 10,000 QSC, which is below the floor
after that height. Several docs (``tokenomics.rst``, ``attesters.rst``,
``usage.rst``, ``consensus-spec.rst``) still state the proposer bond is 1,000
QSC.

**Impact:** the validator capacity and economic security target are
inconsistent: the registry and comments are sized for 1,024 bonded slots that
the bond makes impossible. New networks inherit a surprise 100x bond cliff and
operators following the docs can underfund a validator.

**Suggested fix:** choose the bonded-set capacity and bond together and make
``MAX_VALIDATORS``, the comments and the docs agree (for example, 100,000 QSC
with a documented 400-slot bonded capacity, or a lower bond/supply change).
Make the floor a genesis/chain parameter rather than a hardcoded height for new
chains, or remove the 4,800 migration cliff from a fresh-genesis build, and
update the pre-stake examples and all bond references.

D-22 - PQ certificate and attester sizing is unbounded and miscalculated for SLH-DSA
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** from the certificate activation height a block carries the
certificate for its parent. Below ``CERTIFICATE_COMMITTEE_THRESHOLD = 100`` all
bonded validators sign; above it the sample is ``CERTIFICATE_COMMITTEE_SIZE =
100``. In addition ``ATTESTER_COMMITTEE_SIZE = 64`` and
``MAX_ATTESTER_SIGNERS = 64`` can put up to 64 free-attester signatures in the
same certificate. All four stateless schemes plus ed25519 are accepted for
registry keys, and the docs tell operators they may use ML-DSA-44 or SLH-DSA.

Measured with ``finality.certificate_bytes``:

==================================================  ==============
Certificate                                         Wire size (B)
100 ML-DSA-44 signers                               243,180
64 ML-DSA-44 attesters                              158,094
100 ML-DSA-44 signers + 64 ML-DSA-44 attesters      398,754
100 ML-DSA-87 signers                               463,880
100 SLH-DSA signers                                 2,980,580
64 SLH-DSA attesters                                1,937,404
100 SLH-DSA signers + 64 SLH-DSA attesters          4,888,090
==================================================  ==============

At 60 s blocks the last case is 4.9 MB per block (~7.0 GB/day) and fills about
61% of the 8 MiB minimum block-size limit before any transaction is included.
``certificate_retention_blocks`` defaults to 0, which keeps every certificate
when no signed checkpoint is configured; the config comment says "0 keeps every
certificate", while ``docs/configuration.rst`` says 0 follows the lowest
signed checkpoint (the implementation does the latter only when a checkpoint
exists).

The docs also understate the size: ``docs/attesters.rst`` says 64 attester
signatures add about 154 kB with ML-DSA-44 and about 500 kB with SLH-DSA (the
measured SLH-DSA figure is 1,937 kB), and ``docs/configuration.rst`` /
``docs/finality.rst`` say a 100-signer committee costs about 160 kB per block
(measured 243 kB for ML-DSA-44). At 60 s blocks the 100-signer committee alone
is about 1.28 TB over ten years (not 0.9 TB), before the 64 attesters.

**Impact:** a network using SLH-DSA registry keys can put megabyte certificates
in every block, consuming most of the minimum block size, inflating bandwidth
and storage by one to two orders of magnitude, and making the stated L-05
validation and storage budgets wrong. The default retention behavior can retain
all of these bytes unless signed checkpoints are deployed.

**Suggested fix:** bound the certificate by bytes or by scheme (for example
restrict validator/attester signing schemes to ML-DSA-44 or a size-capped
subset), or reduce ``CERTIFICATE_COMMITTEE_SIZE`` / ``ATTESTER_COMMITTEE_SIZE``;
make retention default explicit and prune on checkpoints. Recalculate the
documented worst-case sizes and storage figures and add a benchmark/test that
pins the maximum certificate size for every supported scheme.

D-23 - Committee threshold drops and evicts free attesters above 100 bonded validators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``finality.committee_applies`` turns on committee sampling when
the bonded set exceeds ``CERTIFICATE_COMMITTEE_THRESHOLD = 100``. In
``build_certificate`` the eligibility filter is:

```python
eligible = committee if committee is not None else keyring
...
if committee is not None and key_id not in eligible:
    continue
```

This check runs before the unstaked/attester split, so above the threshold an
attester vote is discarded even when the attester is in the epoch draw. A
direct call with one bonded key and one drawn attester produced a certificate
with the bonded signer only and no ``attesters`` list when ``committee`` was
supplied, while the same inputs with ``committee=None`` produced the attester
entry.

``ChainManager.attester_committee`` still draws 64 free attesters for every
height, and ``ChainManager.count_attester_liveness`` still expects every drawn
free attester in the block's certificate. Above the threshold the certificate
has no attesters, so every drawn key is counted as a miss on every block of its
drawn epoch; at the next eviction-window rollover a key with at least 10 slots
and 90% misses is given ``deregistered_height`` (a permanent tombstone). The
docs note under "Not done" that attester votes are dropped above the threshold,
but the consensus consequence is stronger: the tier is silently switched off
and the active keys that happen to be drawn are evicted.

**Impact:** as soon as the bonded validator set grows past 100, the free
attester tier stops earning and its drawn members are deregistered rather than
retaining their keys. This conflicts with the 1,000-attester design and with
the 2,048 registry cap.

**Suggested fix:** give attesters their own independent sample or include
drawn attesters in the certificate outside the bonded committee filter, or
disable the attester draw/liveness accounting cleanly above the threshold with
a defined activation rule. Do not tombstone attesters because a committee
certificate cannot carry them.

D-24 - Missing attester signatures pay the 5% attester slice to the proposer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager.expected_coinbase_rewards`` splits the block
reward with ``pos.attester_only_split(pool)`` into ``bonded_pool`` (15% of the
block reward) and ``attester_slice`` (5%). It computes the bonded distribution
from ``bonded_pool``, then if ``attester_slice > 0`` appends
``attester_only_distribution(attesters, attester_slice)``. When the certificate
has no attesters (no attester registered, all offline, or the D-23 committee
case), the appended list is empty and only 15% is paid through coinbase
rewards. ``validate_coinbase_rewards`` computes
``proposer_credit = reward_total + fee_reward - sum(expected)``, so the
remaining 5% becomes proposer credit.

A direct calculation with a 10,000-unit pool gave bonded rewards of 7,500 and
a proposer residual of 2,500 with no attester; with one attester the total
reward entries were 10,000 and the residual was 0.

This contradicts ``docs/attesters.rst``: "If the certificate has no eligible
attester, ``attester_slice = 0`` and the whole pool goes to the bonded set.
The proposer never keeps the slice on its own." The docstring of
``pos.attester_only_split`` also says a chain with no attester signature pays
exactly what it paid before.

**Impact:** every block without attester signatures pays the proposer an extra
5% at the expense of the bonded validator set, including early blocks before
attesters register and any outage of the free tier. It changes the documented
reward split and gives the proposer an incentive to omit attesters.

**Suggested fix:** when no attester is eligible/listed, pay the full 20% pool
to ``attester_distribution`` (as the documentation specifies), or explicitly
choose and document the actual rule. This is a consensus coinbase change and
needs an activation height and tests for empty and populated attester lists.

D-25 - 2% tail emission from block 1 dominates main emission and contradicts docs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``DevConfig.create`` sets ``tail_emission_rate=200`` (2% per
year) and ``BlockHeader.block_reward_calc`` adds
``tail_emission_reward(total_coin_supply)`` to the main emission on every
block from block 1, not only after the 60M main pool is exhausted.
``docs/tokenomics.rst`` describes this as a "small perpetual tail emission"
and does disclose that it compounds and is unbounded; ``docs/fee-market.rst``
says "there is no burn and no tail emission, so the 100M QSC cap is preserved"
and ``docs/roadmap.rst`` item 2 also says "no burn or tail emission".

Using the configured 60 s emission schedule and exact main-reward formula, 2%
compounded on tracked supply from block 1 reaches about 45.9M QSC after year 1,
passes the 100M main cap during year 14, and is about 4.65B QSC after 200
years. The annual tail reward overtakes the annual main emission in year 13
(about 1.9M QSC/year versus 1.8M QSC/year) and then grows compounded, so the
tail is not a small late substitute for the main pool.

**Impact:** the effective monetary policy is 2% perpetual compounding plus the
60M decaying pool, not a 100M cap with a small tail subsidy. The contradiction
between ``tokenomics.rst`` and ``fee-market.rst``/``roadmap.rst`` makes it
unclear which policy is intended; changing the rate or start height later is a
hard fork because ``reward_block`` is committed in every header.

**Suggested fix:** confirm the intended monetary policy. If a 2% tail from
block 1 is intended, state the resulting supply trajectory prominently and
correct the fee-market/roadmap text and the "small tail" description. If the
tail was meant only after the main pool or at a lower rate, change the genesis
parameter before a new chain and schedule any live-chain change as a hard fork.

D-26 - Base fee leaves 4 MiB per block free forever
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``DevConfig.create`` sets the block-size controller minimum to
8 MiB, and ``next_base_fee`` uses ``target = block_size_limit // 2``. The base
fee starts at 0 and stays 0 whenever the parent block is at or below target;
normal transactions with ``fee == 0`` satisfy ``fee >= base_fee * tx.size``
when ``base_fee == 0``, so the miner's zero-fee/protocol budget does not limit
them. A block can therefore carry up to 4 MiB of ordinary zero-fee
transactions every 60 seconds while the base fee stays 0, about 5.8 GiB per
day (6.0 GB), indefinitely.

**Impact:** the fee market provides no price signal for the first half of the
minimum block size. An attacker with many funded addresses can fill that space
for free, growing chain storage and peer bandwidth by several GiB per day
without paying fees or buying priority. The minimum block floor also prevents
the controller from shrinking the free allowance below 4 MiB.

**Suggested fix:** set a nonzero minimum base fee (or a concrete floor/target
that is much smaller than the min block size), or lower
``block_min_size_limit_in_bytes`` and the target fraction. If ordinary
zero-fee transactions should also be capped, apply a free-transaction budget to
them rather than only to protocol-zero-fee types. Any change is consensus and
needs a fork height.

D-27 - Several configured parameters are ignored or internally inconsistent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** several parameters look consensus-relevant but are hardcoded or
dead:

* ``Block.get_block_size_limit`` loops over a hardcoded ``range(0, 10)``
  instead of reading ``dev_config.number_of_blocks_to_analyze`` (the
  ``DevConfig`` field exists and its accessor is unused).
* ``UserConfig.stake_unbonding_blocks`` is accepted and validated from
  ``config.yml`` (``NON_NEGATIVE_FIELDS``), but consensus uses
  ``DevConfig.stake_unbonding_blocks`` (20,160) and the API reports
  ``config.dev``; changing the YAML setting has no effect.
* ``proposal_config_activation_delay=10`` is set in ``DevConfig.create`` with a
  comment that it "should not be less than reorg_limit" (300), and the legacy
  proposal transaction types are not in ``TYPENAME_MAP``.
* Future-timestamp checks use two constants: ``BlockHeader.validate`` accepts
  up to ``block_lead_timestamp`` (30 s) into the future, while
  ``Block.is_future_block``/``pre_block_logic`` defer any block more than
  ``block_max_drift`` (15 s) ahead. A block timestamped 20 s ahead passes header
  validation but is held in the future-block queue.
* ``LIVE_WINDOW_BLOCKS`` comments that blocks are "~5s apart" and the window is
  "about 24 minutes"; the deployed target is 60 s, making it 4.8 hours.

**Impact:** operators cannot rely on the documented-looking YAML parameters,
and a regenerated genesis with a different analyze window would diverge from
the hardcoded median calculation. The timestamp mismatch delays otherwise valid
future blocks and the stale liveness comment hides the real 4.8-hour window.

**Suggested fix:** read ``number_of_blocks_to_analyze`` (or remove the field),
remove/ignore explicitly the dead YAML fields as with other deprecated
settings, fix or remove the legacy proposal delay, make the future-timestamp
tolerance one consensus-defined value (and align node deferral with it), and
correct the block-time comments.

D-28 - Operator documentation still describes pre-4,800 parameters and wrong certificate sizes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** after the height-4,800 cutover, several live docs still publish
the legacy values:

* ``docs/tokenomics.rst`` and ``docs/attesters.rst`` state ``MIN_STAKE`` is
  1,000 QSC and use it for Mode 1/2, promotion and reward tables;
  ``docs/usage.rst`` says the validator bond is 1,000 QSC; ``docs/production.rst``
  and ``docs/consensus-spec.rst`` describe 50 QSC / generic ``MIN_STAKE``
  without the 100,000 QSC floor.
* ``docs/staking.rst`` says the liveness penalty is 10% of ``MIN_STAKE`` (100
  QSC) and eviction occurs below ``MIN_STAKE``; the code charges 10% of the
  100,000 QSC floor (10,000 QSC) from height 4,800 and evicts below the 50%
  buffer (``LIVENESS_EVICTION_BUFFER_BPS=5000``), not below
  ``MIN_STAKE``. ``docs/attesters.rst`` has the same stale eviction wording.
* ``docs/pos-production.rst`` lists the parity table with ``MIN_STAKE`` 1,000
  QSC and ``pos.MIN_DELEGATION`` 10 QSC; the code uses 100,000 QSC and
  1,000 QSC after height 4,800.
* ``docs/attesters.rst`` reward-split section says the attester share goes to
  ``pending_reward`` and auto-stakes at 1,000 QSC, while the code has paid it
  to spendable balance since ``ATTESTER_REWARD_ACTIVATION_HEIGHT`` (1,460) and
  never auto-stakes it.
* ``docs/fee-market.rst`` and ``docs/roadmap.rst`` deny tail emission as noted
  in D-25, and the certificate size figures in ``docs/attesters.rst``,
  ``docs/configuration.rst`` and ``docs/finality.rst`` are understated as
  noted in D-22.

**Impact:** operators following the docs can register with a 1,000 QSC bond
and fail validation, expect a 100 QSC liveness charge when the real charge is
10,000 QSC, under-delegate, or mis-size certificate storage and bandwidth.

**Suggested fix:** update the documentation set from the height-aware
accessors (`min_stake_at`, `liveness_penalty`, `min_delegation_at`,
`attester_stake_required`, `certificate_size`), state the 4,800 cutover in the
consensus spec and staking/tokenomics pages, correct the tail-emission and
certificate-size statements, and add a docs consistency test that checks the
quoted constants against the code.

Nineteenth review - live chain monitoring
-----------------------------------------

This pass checked the live mainnet node on 127.0.0.1:19009 from 08:02 to 08:10
HKT on 25 December 2026. The node ran the main checkout at ``3e67e48``. The
review used only read-only public gRPC queries, block certificate decode, peer
status and the local logs. No transaction was sent and no node configuration
was changed. Height and finalized height matched at every check, from 10678 at
08:02 to 10684 at 08:09. The node was SYNCED with 5 connections and 4 known
peers. No reorg, conflicting finality or equivocation event appeared in the
log. The pass found six open issues:

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
LC-01     High        Fixed     Round-0 proposer misses about 85% of slots
LC-02     High        Fixed     Liveness penalty rule exposes all bonded validators
LC-03     Medium      Fixed     ``node-a`` uses retired ``validator-a`` key
LC-04     Medium      Partial   Peer 151.145.54.229 is unstable and behind
LC-05     Low         Fixed     Duplicate gossip resets sync and logs a failure
LC-06     Medium      Open      Finality quorum has one bonded validator of margin
========  ==========  ========  ==================================================

LC-01 - Round-0 proposer misses about 85% of slots
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the target block interval is 60 s. In blocks 10481 to 10680, 170
were round 1, 19 were round 0, 9 were round 2 and 2 were round 3. The median
gap was 70 s, the average 73.5 s, and the maximum 213 s. The same pattern held
in 100-block samples at heights 8000, 9000, 10000 and 10400 (about 80-87% round
1 or later). Round-1 blocks are timestamped parent + 70 s (60 s interval plus
10 s grace). ``GetStakingInfo`` reported 66, 60, 60 and 70 missed proposals in
the 288-block window for validator-e, validator-f, validator-b and
validator-tencent. After the parent block arrives, the round-0 proposer builds
at once and may hold only its own finality vote. ``Miner._certificate_for``
then returns "Finality certificate for #... is short of the quorum; not
proposing" and the miner does not appear to retry when the remaining votes
arrive.

**Impact:** the effective block time is about 70 s, not 60 s. All four bonded
validators collect missed round-0 proposals and become liable under LC-02.

**Recommendation:** retry or reschedule the round-0 candidate when the parent
finality quorum becomes available. Confirm on the active validators' logs that
"short of the quorum; not proposing" and "No finality votes for block" stop.
This is a new finding after the D-15 to D-18 timing follow-up; the live chain
shows the same round-1 cadence as the fourteenth pass.

**Fix (follow-up after the nineteenth pass):** ``Miner`` now polls the parent
finality certificate without blocking the reactor. When the quorum is short,
or while attester votes are still inside the existing grace, it schedules a
0.25 s retry within the same round. The retry cancels on a new tip or round
change. ``ChainManager.validate_pos_certificate`` has a ``log_failure`` switch
so the poll is quiet. This is local miner behavior and changes no consensus
rule. Deploy it and confirm on the active validator logs that round-0 blocks
return and that the short-quorum warnings stop.

LC-02 - Liveness penalty rule exposes all bonded validators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT`` is 0 and
``LIVENESS_REPORTER_ACTIVATION_HEIGHT`` is 1460. The window is 288 blocks.
From height 4,800 the charge is 10,000 QSC per missed height, capped at the
validator's balance. Ten misses exhaust a 100,000 QSC bond, and a charge that
takes the bond below the 50% eviction buffer deregisters the key. All four
bonded validators have 60-70 misses in the current window. Recent blocks
contain only the coinbase transaction, so no penalty has been applied yet.
``PenalizeLivenessTransaction`` validates the missed count from the parent
chain and lets any account report it.

**Impact:** a valid penalty transaction could burn the full 100,000 QSC bond
and deregister a bonded validator. Penalizing all four would leave no bonded
proposer set and could halt the chain.

**Recommendation:** fix LC-01 before any penalty report lands. Watch for
``PenalizeLivenessTransaction`` in the mempool and blocks, and verify that no
validator is evicted while round-0 misses continue.

**Follow-up after the nineteenth pass:** no consensus change is made now. The
penalty rule changes stake and the registry, so nodes with different rules
would compute different state roots. The mitigation is to deploy the LC-01
fix and watch the mempool and blocks for ``PenalizeLivenessTransaction`` for
one 288-block window. A rule change, if needed, must use a shared activation
height.

**Fix (working tree):** from ``pos.LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT`` =
10,950, one window's charge is capped at 20% of the bond floor, so a
100,000 QSC validator loses at most 20,000 QSC per window. A penalized
validator stays eligible down to the 50% eviction floor, so it remains in the
proposer and finality set until the registry deregisters it. Every node must
run the new build before height 10,950.

LC-03 - ``node-a`` uses retired ``validator-a`` key
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the on-chain registry has 7 entries. ``validator-a`` has
``deregistered_height = 936`` and is not active at the current height. Its key
still has 100,000 QSC staked. ``node-a`` still sets ``pos_proposer_id:
validator-a``, ``finality_key_file: .../pos-a.json`` and ``mining_enabled:
true``. It signs and broadcasts a finality vote for every new block, and every
node rejects it. Today's log has 451 "Ignoring invalid finality vote from
validator-a" warnings. The node never proposes a block.

**Impact:** no consensus fault, but wasted signing work, gossip and log noise,
and an operator may think node-a participates in consensus when it does not.
The 100,000 QSC stake is idle.

**Recommendation:** run node-a with an active validator key, or remove the
finality key and mining settings if node-a should only follow the chain.

**Operational note (follow-up after the nineteenth pass):** ``validator-a`` is
deregistered, not slashed. Its 100,000 QSC stake remains. No code change is
needed. The operator changes the ``node-a`` configuration in the deployment
project: either set ``mining_enabled: false`` and remove the retired finality
key and ``pos_proposer_id``, or use an active validator key. Confirm the
rejected vote warnings stop.

**Live status at 11:50 HKT:** fixed operationally. ``node-a`` now sets
``mining_enabled: false``. The last "Ignoring invalid finality vote from
validator-a" warning on the four remote validators was at 02:07:42 UTC
(10:07:42 HKT). No new warning appeared after that. The 100,000 QSC stake is
still idle.

LC-04 - Peer 151.145.54.229 is unstable and behind
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** today the node logged 15 PQ P2P handshake timeouts and 10
successful handshakes with 151.145.54.229. After 08:02:04 the handshake stayed
connected, but at 08:09 the peer was at height 10682 while other peers and
node-a were at 10684. At 08:04:12 it sent block #10679 with hash
``68ccaa1a...``, while the canonical block #10679 is ``d9ff5df4...``. node-a
rejected it as below finalized height and gave the peer misbehavior score
50/100. Similar events occurred on 22, 23 and 24 December; one reached 78/100.

**Impact:** one of five connections is unreliable and behind the tip. More
stale blocks or more failed peers would slow propagation and sync. Scoring a
stale or alternate block below finality as 50 misbehavior may ban a peer that
is only catching up.

**Recommendation:** check the Oracle node's sync state and network path.
Review whether a stale block below the finalized height should carry a
misbehavior score.

**Fix (code part, follow-up after the nineteenth pass):**
``P2PChainManager._penalise_rejected_block`` gives no misbehavior score to a
block at or below the finalized height, because that block is stale, not
malicious. The Oracle peer 151.145.54.229 still needs an operational check of
its sync state and network path.

LC-05 - Duplicate gossip resets sync and logs a failure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** at 07:29, 07:32, 07:50 and 08:03 the node received the same block
from two peers. The second copy produced "Duplicate Block #...", "Block
Validation failed for #..." and "Syncing Failed: Block Validation Failed
(resetting sync)".

**Impact:** sync state churn and false error logs. The chain kept moving and
finality was not lost in the observed events.

**Recommendation:** treat a duplicate block as benign. Do not log a validation
failure or reset the sync state for a block that is already in the chain.

**Fix (follow-up after the nineteenth pass):** a duplicate block is ignored
before validation in ``node.py``, and the sync download loop in
``p2pfactory.py`` skips a block that is already known. A duplicate is logged
at debug level and does not reset sync.

LC-06 - Finality quorum has one bonded validator of margin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the active keyring has 6 entries. The bonded set has four
validators: validator-b, validator-e, validator-f and validator-tencent, each
with 100,000 QSC. ``attester-1`` has 0 QSC stake; ``join-test1`` has 50 QSC and
is attester-only. Recent certificates carry 3 bonded signers plus attester-1.
The quorum needs more than two thirds of 400,000 QSC, that is 266,667 QSC.
Three bonded validators give 300,000 QSC; two give 200,000 QSC, below the
threshold.

**Impact:** with four bonded validators at 100,000 QSC each, three can
finalize (300,000 QSC against the 266,667 QSC threshold). If two stop
signing, only 200,000 QSC remain and finality stalls until the live-set rule
applies after the liveness window. The quorum has one validator of margin.

**Recommendation:** keep or add online bonded validators to restore margin.
Six bonded validators give two validators of quorum margin. Track the bonded
validator count and the certificate signer set.

**Follow-up after the nineteenth pass:** no code change. The operator must add
or restore online bonded validators. The live registry has four bonded
validators at 100,000 QSC each; a fifth raises the quorum to 4 of 5 and still
leaves one spare validator. Six bonded validators (two more) give two spare
validators.



Twentieth review - 2-2 precommit split at height 10688
------------------------------------------------------

On 25 December 2026 the live chain stalled at height 10688 from about 08:14
HKT to 09:50 HKT. Two different valid blocks existed at the same height:
``4ff6a7...`` from validator-f and ``60257b...`` from tencent-node. The
finalized height stayed at 10687 until the manual recovery. This review used
the read-only validator logs on validator-f, validator-b, validator-e,
tencent-node, node-a and attester-1, the node-a gRPC API, and the finality,
miner and fork-choice code. No node or configuration was changed.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
VS-01     High        Fixed     2-2 precommit split has no automatic recovery
VS-02     High        Fixed     Cross-round prevotes can build two precommit sets
VS-03     Medium      Fixed     Late round block races the next proposer
========  ==========  ========  ==================================================

VS-01 - 2-2 precommit split has no automatic recovery
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** two bonded validators precommitted ``4ff6a7...`` and two
precommitted ``60257b...`` (2-2, from the incident record). The four bonded
validators are the whole quorum set; two give 200,000 QSC of 400,000, below
the 266,667 QSC threshold. Each precommit sets ``FinalityManager._lock``, and
``vote_tip`` never sends a second precommit at the height. A locked validator
only prevotes its locked hash. ``_unlock_for_prevote`` clears the lock only
after a prevote quorum for the other block in a higher round. It calls
``_quorum_met``, which requires ``get_block_by_number(height)`` to return that
other hash. With two locked validators on each side, neither side can produce
a third prevote for the other block, and fork choice sees equal two-vote
precommit support, so no node switches.

The logs show no "Unlocking vote" line on any node from 00:14 to 01:50 UTC.
validator-f logged "Waiting for attester votes on #10688" and "Finality
certificate for #10688 is short of the quorum; not proposing" from 00:15:54
UTC through 01:18 UTC and later. The chain stayed at height 10688 until the
manual recovery. ``finality.json`` was reset to #10687 (backup at 09:41 HKT),
nodes restarted, and a new block ``361b156e...`` at height 10688 (header round
64) finalized with 4/6 votes at 09:50:18 HKT.

**Impact:** a 2-2 precommit split is a permanent liveness stop. Finality and
the chain cannot move without an operator reset that erases the last-vote
lock. With four bonded validators, two validators on each side are enough to
stop the chain.

**Recommendation:** add an automatic liveness escape for a 2-2 or similar
precommit lock. For example, unlock a locked validator after a higher-round
prevote quorum for a sibling even when that sibling is not the canonical tip
(check the side block, not only ``get_block_by_number``), or define a
deterministic tie-break that moves all nodes and all locks to one sibling. Add
a devnet scenario that actually forms two precommit sets and verifies recovery
without a restart or ``finality.json`` reset. The claim in
``docs/vote-split-fix.rst`` that this state cannot form from the vote rules
alone is not true (see VS-02).

**Fix (working tree):** from ``pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT`` =
10,950, a height with precommits for two different blocks chooses the higher
header hash as the deterministic winner. A locked validator can prevote that
winner in a higher round, and a validator that already precommitted the loser
may precommit the winner after the winner has a same-round prevote quorum.
Old precommits for the loser are replaced. Unlock checks accept a stored side
block, not only the canonical block. A node that receives a prevote for the
split winner joins that round, and a validator that already precommitted the
block sends a same-round prevote so the round can reach quorum. Every node
must run the new build before height 10,950. The devnet scenario
``deadlock_split`` forms two precommit sets and checks recovery without a
restart or a ``finality.json`` reset.

VS-02 - Cross-round prevotes can build two precommit sets
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``FinalityManager._maybe_precommit`` calls
``self._prevote_signers(height, headerhash)`` with the default
``round_number=None`` and ``min_round=-1``. This counts every prevote for the
hash from all rounds and also counts precommit votes, without excluding a
validator that later prevoted or precommitted another block. A validator may
legally prevote block A in one round and block B in a later round before it
locks. With four validators, the union of one round's three prevotes for A
and another round's three prevotes for B can overlap in two validators. The
overlapping prevotes let up to two validators on each side see a
three-prevote quorum and precommit their own tip block, producing the 2-2
split in VS-01.

**Impact:** the prevote rule does not stop two blocks from each holding a
blocking precommit set, so the core safety assumption in the split fix does
not hold in a four-validator set with staggered rounds or messages.

**Recommendation:** count a prevote quorum for a round only from prevotes in
that round (or the highest round seen), and exclude validators that already
precommitted a different hash at the height. Add a unit or devnet test with
four validators and adjacent proposal rounds that asserts that only one block
can reach a precommit quorum, or that the losing side can recover.

**Fix (working tree):** from ``pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT`` =
10,950, ``_maybe_precommit`` counts prevotes only from the current round and
excludes a validator that already precommitted another block at the height.
The deterministic split-recovery winner is exempt so a 2-2 split can recover.
Regression tests are in ``tests/core/test_AuditPass19.py``.

VS-03 - Late round block races the next proposer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** parent block #10687 has timestamp 00:12:36 UTC. With the 60 s
interval and 10 s grace, round 1 starts at 00:13:46 and round 2 at 00:14:46.
validator-f logged "Mining Block #10688" at 00:14:13 (round 1), then locked
``pre_block_logic`` at 00:14:14.627 and did not add its own block until
00:14:38.818, 24.2 s later. Peers received ``4ff6a7...`` at 00:14:47.
tencent-node logged "Mining Block #10688" at 00:14:48.255 and added
``60257b...`` at 00:14:48.344, after the round-2 boundary and before it saw
the round-1 block (fetch at 00:14:48.258). Both blocks are valid for their
own rounds, so the height had two proposals in adjacent rounds. The stale
round check in ``Miner._submit_pos_block`` runs before the slow
``_pre_block_logic`` path and does not run again after block validation,
apply and broadcast.

**Impact:** a slow proposer can publish a block for a round that has already
ended while the next round's proposer publishes another block. This is the
trigger for the vote split.

**Recommendation:** re-check the current proposal round after block creation
and before broadcast; drop a block whose round has passed. Remove or shorten
the 24 s add/validate delay on validator-f (check CPU load, disk I/O and lock
contention), and add a test for a slow proposer whose round ends before
broadcast.

**Fix (working tree):** ``Miner._proposal_stale`` checks the round again after
validation, before the block is added and before broadcast. ``BlockProcessor``
drops a stale local proposal and skips its broadcast. Peer blocks are not
dropped by this check.


Live recheck - LC-01 to LC-06 on 25 December 2026
-------------------------------------------------

The chain recovered at 09:50 HKT and finalized block 10805 at 11:50 HKT. This
check used the four remote validator logs, the public gRPC API on
151.145.54.229, block headers, ``GetStakingInfo`` on ``node-a``, and local
logs. All four remote validators run the new image. They log
"Ignoring duplicate block" and "Block at or below finalized height ... is
stale" at debug level, which are lines from the working-tree fixes. No node
was changed by this check.

* **LC-01 - fixed and active.** Blocks 10689 to 10778 were 79 round 0, 10
  round 1 and 1 round 2. Blocks 10779 to 10805 were 26 round 0 and 1 round 1.
  The median gap was 60 s and the average gap was 61.3 s from 10689 to 10778,
  then 60.5 s from 10779 to 10805. After 01:30 UTC no remote validator logged
  "short of the quorum; not proposing" or "Waiting for attester votes" (last
  at 01:18 UTC). The round-0 fix works on the live chain.
* **LC-02 - open, risk lower.** No block from 10689 to 10805 has a
  non-coinbase transaction, so no ``PenalizeLivenessTransaction`` landed.
  All four bonded validators keep 100,000 QSC each. At height 10778,
  ``missed_proposals`` in the 288-block window was 46 (validator-e), 52
  (validator-f), 41 (validator-b) and 52 (validator-tencent), down from
  66, 60, 60 and 70 at 08:10. The window still includes pre-fix blocks.
  Keep watching as the window rolls forward.
* **LC-03 - fixed on ``node-a``.** See the live status under LC-03. The
  rejected ``validator-a`` vote warnings stopped after 10:07:42 HKT.
* **LC-04 - code part live, peer still unstable.** validator-b, validator-e
  and tencent-node log stale blocks at or below the finalized height at debug
  level and add no misbehavior score. The Oracle peer 151.145.54.229 still
  sent stale blocks after finality (for example at 02:55 and 03:13 UTC). Its
  sync and network path still need an operational check.
* **LC-05 - fixed and active.** After 01:30 UTC the four remote validators
  logged 36, 25, 26 and 24 "Ignoring duplicate block" debug lines. They had
  zero "Duplicate Block" warnings and zero "Syncing Failed: Block Validation
  Failed" messages in that time. Duplicate gossip no longer resets sync.
* **LC-06 - open, unchanged.** The bonded set still has four validators of
  100,000 QSC each. No fifth validator was added, so the quorum still has one
  validator of margin.

**New issue at height 10779 (VS-07):** at 11:23 HKT validator-b proposed
``280c7e...`` for height 10779. A second block ``f32cc3...`` also appeared at
height 10779, and the four remote validators and attester-1 finalized it with
3/6 votes at 11:23:49 HKT. Local ``node-a`` accepted both blocks but kept
``280c7e...`` as its tip. It stayed at finalized height 10778, logs "Refusing
to finalize unknown/fork block #10779", and rejects every #10780 with "No
bonded proposer is registered for block #10780" because it validates on the
wrong branch. At 11:50 HKT the remote chain was still live; it stalled again
at height 10807 (see below). This is not an LC issue; it is a fork-choice
switch failure on ``node-a`` after two blocks at one height. It is the same
failure class as VS-07. ``node-a`` needs a resync.


Height 10807 stall - 25 December 2026
--------------------------------------

The chain finalized block 10806 at 11:50:55 HKT and then stalled at height
10807. At 12:38 HKT validator-b and tencent-node were at height 10807 with
finalized height 10806. validator-f was at height 10806 on its own block
``70bc79...`` with finalized height 10805. validator-e was at height 10807
with finalized height 10806 and had no connected peers. The chain did not
move.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
VS-04     High        Fixed     Download hash mismatch hard-bans a recovering peer
VS-05     High        Open      Block processing holds the reactor for 10 minutes
VS-06     High        Fixed     Queued handshakes expire and ban all peers after a stall
VS-07     High        Fixed     Losing same-height block does not switch to finality
========  ==========  ========  ==================================================

VS-04 - Download hash mismatch hard-bans a recovering peer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** validator-f started fork recovery at 11:49:56 HKT and finished
at 11:50:17 HKT. It added canonical block #10805 ``32a02d...`` at 11:50:17
HKT. While it recovered, validator-b still held old header hash
``cb155e...`` for #10805 from an earlier advertisement. At 11:50:21 HKT
validator-b fetched #10805 from 151.145.54.229. validator-f sent the canonical
block. validator-b logged "Did not match headerhash" at 11:50:22.030 HKT and
"Banned 151.145.54.229" at 11:50:22.073 HKT. tencent-node banned the same
address at 11:50:22 HKT. validator-f lost all validator peers by 11:50:24 HKT.

The code path is ``p2p/p2pfactory.py`` ``block_received``. It compares the
block hash with ``_target_node_header_hash`` and calls ``ban_channel`` on a
mismatch. It does not check the finalized height and does not use the
misbehavior score. The LC-04 fix only changed ``_penalise_rejected_block``
for invalid gossip blocks, so it did not cover this path. The default ban is
20 minutes (``config.py`` ``ban_minutes``).

**Impact:** a normal fork recovery can isolate a validator just before its
proposal slot. The validator then builds on an old fork and its block reaches
no peer.

**Recommendation:** do not ban on a download header mismatch while the peer
is recovering a fork. Abort the download, clear the target, and re-read the
peer's current chain state. Ban only after repeated bad responses.

**Fix (working tree):** ``P2PFactory.block_received`` aborts the download on a
header mismatch and asks the peer for a fresh header list. It counts mismatches
per peer address and bans only on the third mismatch. Regression test in
``tests/core/test_AuditPass19.py``.

VS-05 - Block processing holds the reactor for 10 minutes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** validator-f was isolated, so its round-0 block ``70bc79...`` at
height 10806 was made at 11:50:42 HKT and added at 11:50:48 HKT. No other
validator received it. validator-b produced ``e525...`` at 11:50:54 HKT, and
validator-b, validator-e and tencent-node finalized it with 3/6 votes at
11:50:55 HKT.

At height 10807, validator-b and tencent-node added ``555c67...`` at 11:51:54
HKT. validator-e received it at 11:52:41 HKT, added it at 11:56:07 HKT, and
released ``pre_block_logic`` at 12:03:27 HKT. The node was blocked for about
10 minutes. Block validation and apply run in the node process under the
reactor lock (L-05); this is the same slow path that took 24.2 s on
validator-f at height 10688.

**Impact:** during the stall the node does not process votes, new blocks or
peer handshakes. The delay turns a slow block into a network fault.

**Recommendation:** move block validation and apply off the reactor lock, or
yield between steps. Measure the block-add time on all validators and find
why validator-e took 10 minutes.

VS-06 - Queued handshakes expire and ban all peers after a stall
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``p2p/pq_handshake.py`` rejects a peer when
``abs(time.time() - hello.timestamp) > HANDSHAKE_SKEW_SECONDS`` and
``HANDSHAKE_SKEW_SECONDS`` is 300. Peer hello messages arrived while
validator-e held its 10-minute lock. When the node resumed at 12:05:39 HKT,
it rejected them as "handshake timestamp outside allowed skew". It banned
validator-b, tencent-node and the observer peer at 12:05:39 to 12:05:40 HKT.
The ban lasts 20 minutes. validator-e logged "No Connected Peer Found" from
12:06 to 12:26 HKT.

**Impact:** one long block processing stall marks every peer as malicious and
isolates the node. The node then cannot send or receive finality votes.

**Recommendation:** do not ban a peer for a handshake timestamp that expired
while the local node was stalled. Check skew at receive time, or allow a
grace period after the event loop resumes. Drop stale pending handshakes
without adding bans.

**Fix (working tree):** a hello outside the timestamp skew now raises
``PQHandshakeStaleError``. ``P2PProtocol._handle_pq_message`` drops that
connection without adding a ban. Invalid keys, pins and signatures still ban
as before. Regression test in ``tests/core/test_AuditPass19.py``.

VS-07 - Losing same-height block does not switch to finality
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** validator-f added its own block ``70bc79...`` at height 10806
at 11:50:48 HKT. The other three validators finalized ``e525...`` at the same
height at 11:50:55 HKT. validator-f kept ``70bc79...``. Its logs show
"Local chain (finalized=10805, height=10806), remote best
(finalized=10805, height=10806)" and "Got better chain None". It did not
fetch ``e525...`` and could not vote on height 10807. Local ``node-a`` showed
the same failure at height 10779, where it kept ``280c7e...`` after the chain
finalized ``f32cc3...``.

The same-height rule in ``p2p/p2pPeerManager.py`` only asks for a competing
block when it receives a chain state with a higher tip hash. The sync path
ranks by finalized height and then height, so equal heights look like "no
better chain". A finalized block at the same height must replace the losing
block.

**Impact:** one validator on a losing fork reduces the bonded set from four
to three. With validator-e isolated, only validator-b and tencent-node could
vote on 10807: 200,000 QSC of 400,000, below the 266,667 quorum.

**Recommendation:** when a peer reports a finalized block at the local
height, fetch it by hash and switch to that branch. Also make
``ChainManager.set_finalized`` and ``FinalityManager._try_finalize`` switch
the mainchain to a stored certified sibling at the same height instead of
refusing it. Add a test with an isolated round-0 proposer and a finalized round-1 block at the same height.

**Fix (working tree):** ``FinalityManager._try_finalize`` accepts a stored side
block. ``ChainManager.set_finalized`` switches the mainchain to a stored
certified sibling through fork recovery instead of refusing it. The P2P
same-height fetch now asks for a different tip block when the peer reports a
finalized height or higher finality. Regression tests are in
``tests/core/test_AuditPass19.py``.


Review of pass-20 fixes - 25 December 2026
-------------------------------------------

This pass read the uncommitted pass-20 changes in 19 files and the new
``tests/core/test_AuditPass20.py``. The new test file passed 24 of 25 tests.
The related existing tests passed 193 of 194. The live chain had recovered and
finalized block #11384 by 22:39 HKT. No code or node was changed by this
review.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
P20-01    Medium      Fixed     New snapshot test closes its buffer before reading
P20-02    High        Fixed     Prevote round limit rejects valid or issued rounds
P20-03    Medium      Fixed     Prevote memory bound skips unknown blocks
P20-04    Medium      Fixed     Wallet key access repeats Scrypt decrypt and encrypt
P20-05    Medium      Fixed     Liveness penalty is exempt from nonce conflict
========  ==========  ========  ==================================================

P20-01 - New snapshot test closes its buffer before reading
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``tests/core/test_AuditPass20.py:343-346`` passes an
``io.BytesIO`` to ``zstd.ZstdCompressor().stream_writer(io_buf)``, calls
``streamed.close()``, and then calls ``io_buf.getvalue()``. The close also
closes ``io_buf``, so the test fails with
``ValueError: I/O operation on closed file``. The production
``decode_snapshot`` function worked on the same frame when the stream used
``closefd=False``.

**Impact:** the new regression test fails before it checks the code.

**Recommendation:** use ``stream_writer(io_buf, closefd=False)``, or read the
bytes before closing the stream.

**Fix (working tree):** the test now calls
``stream_writer(io_buf, closefd=False)`` so the buffer stays readable after
close.

P20-02 - Prevote round limit rejects valid or issued rounds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``finality._on_prevote`` now drops a prevote when its round is
greater than the local ``_vote_round(block)`` plus
``MAX_PREVOTE_ROUND_SLACK`` (4 rounds, about 4 minutes at 60 s per round).
This breaks the existing test
``tests/core/test_AuditPass19.py::TestFinalitySplitFixes::
test_two_two_precommit_split_recovers_to_higher_hash``. In that test the
precommits call ``_recover_split`` under real wall time and create a prevote
at round 29,970,144. The test then patches NTP to 2000, where the local round
is 16. The new check rejects the prevote.

**Impact:** a node whose prevote round is ahead of a peer's local NTP time by
more than 4 rounds will have its votes ignored. A backward clock step of more
than 4 minutes, or a node whose round advances through repeated retries, can
make valid votes fail. The node also rejects its own prevote through
``on_vote``.

**Recommendation:** patch NTP for the whole split test. Make the round bound
allow observed and persisted rounds, and do not reject the node's own issued
prevote. Add tests for clock steps and round escalation.

**Fix (working tree):** ``_on_prevote`` accepts the node's own issued prevote.
The round bound also allows the highest observed prevote round at the height,
the persisted last-voted round, and the last issued prevote round. That keeps
votes valid after a backward clock step or a restart. The split test now
patches NTP for its whole body. New tests cover a backward clock step, a
persisted round after restart, and round escalation.

P20-03 - Prevote memory bound skips unknown blocks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the new check in ``finality._on_prevote`` only runs when the
block hash resolves to a known block. For an unknown hash, any round is
accepted. The entry is stored in ``_prevote_first``, which has no
``MAX_PENDING_VOTES`` cap. ``_prune_vote_history`` only removes entries below
the finalized height.

**Impact:** while finality is stalled, a validator can grow
``_prevote_first`` without limit with prevotes for unknown blocks and
arbitrary rounds.

**Recommendation:** cap ``_prevote_first`` like ``_prevotes`` and
``_prevote_objs``, or reject prevotes for unknown blocks.

**Fix (working tree):** ``_prevote_first`` now has the same
``MAX_PENDING_VOTES`` cap as ``_prevotes`` and ``_prevote_objs``. Pruning applies
the same cap. A test sends prevotes for unknown blocks over the cap and checks
all three maps stay bounded.

P20-04 - Wallet key access repeats Scrypt decrypt and encrypt
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the change removes ``lru_cache`` from
``Wallet.get_key_by_index`` and the copy in ``DaemonHelper``. Every call with
a passphrase now calls ``decrypt_item`` and ``encrypt_item``. In the new
AESHelper v4 format each item has two fields, ``hexseed`` and ``mnemonic``,
and each field uses Scrypt with N = 2**15. Each key access therefore runs four
Scrypt derivations. The call also changes the in-memory ciphertext and
``encrypted`` flag while it runs. The comment in ``walletd.py`` still
describes the old LRU cache.

**Impact:** wallet operations that read a key become much slower and the
shared address item is exposed to races between threads.

**Recommendation:** do not keep plaintext keys in an unbounded cache. Cache
the derived key under a lock, or avoid decrypting and re-encrypting the item
on every access. Update the ``walletd.py`` comment.

**Fix (working tree):** ``Wallet.get_key_by_index`` and the daemon copy now
decrypt one item into a temporary copy under a lock. They do not change the
stored ciphertext or the ``encrypted`` flag. A key access now runs two Scrypt
derivations instead of four, and concurrent reads no longer race on the shared
item. The ``walletd.py`` comment no longer refers to the removed LRU cache.
A test checks that an encrypted item keeps its ciphertext and that encrypt is
not called.

P20-05 - Liveness penalty is exempt from nonce conflict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``TransactionPool._conflicting_tx`` now skips
``SlashTransaction`` and ``PenalizeLivenessTransaction``. The comment says
evidence transactions do not consume sender nonces. That is true for
``SlashTransaction.apply``, but ``PenalizeLivenessTransaction.apply`` ends
with ``_apply_state_changes_for_PK(state_container)``, which calls
``increase_nonce()``. A normal transaction with the same sender and nonce can
now sit in the pool with a penalty transaction.

**Impact:** conflicting transactions can stay in the pool together and be
selected for a block. The block producer must then reject one while building
or validating the block.

**Recommendation:** keep the nonce-conflict exemption for
``SlashTransaction`` only, unless the liveness penalty nonce rule is changed.

**Fix (working tree):** ``_conflicting_tx`` now exempts only
``SlashTransaction``. A penalty transaction conflicts with another transaction
from the same sender and nonce. The regression test checks that two slash
transactions coexist, a second penalty with the same nonce is rejected, and a
normal transaction replaces the first penalty.

Smaller points:

* ``p2pfactory._download_header_mismatches`` is bounded to 1024 entries, but
  the per-peer counts never expire. Two old mismatches and one new mismatch
  can ban a peer later. Fixed: counts now expire after 600 seconds.
* ``state_tree.py`` adds a cache limit to ``PersistentStateTree``, but
  production uses ``ContentAddressedStateTree``, which already has a limit.
* ``pos.py:135`` says "height > 11,348", while the constant was 13,000. Fixed:
  the comment now matches the constant at height >= 11,500.
* The pass-20 Dockerfile change uses ``--require-hashes`` with the x86_64
  Linux lock file. I did not test a non-x86_64 Docker build.
* Some unrelated tests fail during genesis validation in this environment
  (``test_state_snapshot`` and ``test_FinalityVotes``). The cause was commit
  ``564cd05``: it used the legacy merkle root for both pinned legacy genesis
  blocks, but the packaged mainnet genesis uses the current root. Fixed in the
  working tree: the two pinned legacy hashes accept either merkle root, and
  all other genesis blocks require the current root.

**Deployment note:** the pass-20 consensus changes activate at height 11,500
(``FINALITY_V2_ACTIVATION_HEIGHT`` and
``SLASH_REPORTER_FIX_ACTIVATION_HEIGHT``). The chain was at #11384 at 22:39
HKT, so all nodes must run one build before height 11,500.


Review of commit 407090f - 28 December 2026
-------------------------------------------

This pass reviewed commit ``407090f`` after pulling ``main`` on 28 December
2026. The focused test set passed 63 tests, including the pass-19 and pass-20
regression files, the REST proxy tests and the vote-round tests. The full
suite was not run, and no live node was checked.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
P22-01    Medium      Fixed     Bare hex takes priority over base64 in REST parser
P22-02    Low         Fixed     Unknown-block round fallback is untested
P22-03    Low         Fixed     Rejected far-future prevotes stay in seen cache
========  ==========  ========  ==================================================

P22-01 - Bare hex takes priority over base64 in REST parser
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``src/qsc/proxy/app.py:_parse_bytes`` now checks ``_is_hex``
before it tries base64. A base64 value that has only hex characters and an
even length is decoded as hex. For example, ``_parse_bytes('AAAA')`` returns
``b'\xaa\xaa'``, while base64 ``'AAAA'`` means ``b'\x00\x00\x00'``. The
tests cover base64 values with ``=`` or ``+/``, but not an all-hex base64
value.

**Impact:** a REST caller that sends protobuf JSON base64 bytes can get wrong
bytes for some values. Many hash fields are 32 or 64 bytes, so their base64
form has padding. Other byte fields, and lengths that are a multiple of 3,
have no padding and can hit this case.

**Recommendation:** require a marker for hex, such as an ``0x`` prefix or a
separate argument, and keep bare values as base64. If bare hex must stay,
document the rule and add a test for all-hex base64.

**Fix (working tree):** ``_parse_bytes`` now requires the ``0x`` prefix for
hex, or the ``Q``/``q`` address prefix. All other values are strict base64.
The tests cover all-hex base64 ``AAAA``, bare ``deadbeef`` as base64, marked
hex, and rejection of an unmarked hex value. REST callers that send an
unprefixed hex hash must add ``0x``.

P22-02 - Unknown-block round fallback is untested
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``finality._local_prevote_round`` first calls
``get_block_by_number(height)`` and then falls back to the parent at
``height - 1``. The new test ``test_on_prevote_rejects_far_future_round_for_
unknown_block`` uses ``_setup``, which always has a local block at the tested
height, so the parent fallback is not used. The fallback also copies the round
formula from ``_vote_round``.

**Impact:** a later change can break or change one copy of the formula and
leave the other copy in place. The fallback path can fail without a test.

**Recommendation:** add a test where no local block exists at the tested
height. Move the round formula into one helper.

**Fix (working tree):** the round formula now lives in
``_round_from_parent_timestamp``, and ``_vote_round`` and
``_local_prevote_round`` both call it. New tests remove the local block at the
tested height, use the parent fallback, check both round paths agree, and
check the far-future prevote limit uses the parent round.

P22-03 - Rejected far-future prevotes stay in seen cache
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``FinalityManager.on_vote`` inserts the vote identity into
``_seen_votes`` before ``_on_prevote``. When the far-future round check
rejects a valid prevote, the identity stays in ``_seen_votes`` until
``MAX_SEEN_VOTES`` prunes it. A later copy of the same vote returns False at
the seen-vote check.

**Impact:** if a valid prevote arrives while the local clock is behind by more
than 4 rounds, the node drops it and ignores a later copy after its clock
catches up. This can delay finality during clock skew.

**Recommendation:** do not keep the seen-vote entry when only the local round
check rejects the vote, or check the round before adding the identity.

**Fix (working tree):** ``_on_prevote`` returns a private marker when only the
far-future round check rejects a prevote. ``on_vote`` then removes that vote
identity from ``_seen_votes``, so a later copy can pass after the clock catches
up. Other rejections stay in the seen cache. A new test sends the same prevote
before and after the clock catches up and checks that the second copy is
accepted.

Verified without findings: ``docker/entrypoint.sh`` is executable and sets
``QSC_ALLOW_INSECURE_API=1`` only outside mainnet. The Compose file, changelog
and Docker documentation match that rule. ``Message.py`` and
``MessageRequest.py`` changed only line endings.


Review of snapshot and sync revisions - 2 January 2027
------------------------------------------------------


This pass reviewed commits ``53a5567`` through ``7d9daf1`` and the uncommitted
snapshot and sync changes on 2 January 2027. It rechecked the pass-22 fixes
and the height-19230 stale-proposal changes. The focused set ran 103 tests:
102 passed and 1 failed. The full suite was not run. No live node was checked,
and this review changed no code.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
P23-01    High        Fixed     File fast sync calls the dictionary apply path
P23-02    Medium      Fixed     File snapshot import is not atomic
P23-03    Medium      Fixed     Archived snapshot page loads the full state
P23-04    Low         Fixed     Incident sync test has a stale assertion
P23-05    Low         Fixed     Docs give wrong download window default
========  ==========  ========  ==================================================


P23-01 - File fast sync calls the dictionary apply path
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~


**Evidence:** ``P2PFactory._apply_fast_sync`` calls
``fast_sync.apply_checkpoint(self._chain_manager, block, snapshot, record,
prior)``. The new fetch path stores the snapshot in a file and passes its path
as a string. ``apply_checkpoint`` calls ``verify_snapshot``, which expects a
dictionary. The new ``apply_checkpoint_file`` function exists, but no caller
uses it. A direct call confirmed ``AttributeError: 'str' object has no
attribute 'get'``.

**Impact:** every fast-sync attempt downloads the snapshot file, then fails at
apply and falls back to full sync. The new streaming fast-sync path cannot
complete.

**Recommendation:** call ``fast_sync.apply_checkpoint_file`` from
``_apply_fast_sync``. Add a test that runs the file fast-sync path end to end.


P23-02 - File snapshot import is not atomic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~


**Evidence:** ``ChainManager._bootstrap_from_checkpoint_locked`` now calls
``import_snapshot_file``, which commits one batch per account chunk. With
``replace=True``, it deletes the genesis state in a committed batch first.
The block and metadata writes then use a second batch. If a later write fails,
cleanup removes account and special keys, but not the state-tree nodes written
by ``tree.commit()``. The old dictionary import shared one batch with the
block and metadata writes.

**Impact:** a failed import can leave a partial state DB, missing genesis rows
or orphan tree nodes. The fallback to full sync can then fail on a non-empty
state DB. The cleanup docstring says a failed write leaves the import rows
deleted again, which is not true for the tree nodes or the replace deletion.

**Recommendation:** stage the import or save enough state to restore it on
failure. Delete all tree rows written by the failed import, and keep the
snapshot state, blocks and metadata in one atomic commit where possible.


P23-03 - Archived snapshot page loads the full state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~


**Evidence:** ``read_snapshot_file`` reads the whole file before it checks
``SNAPSHOT_BINARY_MAGIC``. For a binary file it then builds the full account
list in memory. ``QRLNode.get_state_snapshot_page`` calls
``read_snapshot_file`` for every page request on an archived height.

**Impact:** each archived page request reads and parses the whole snapshot.
Memory and CPU grow with state size, and a client can trigger the full load
repeatedly by asking for more pages. This defeats the bounded-memory goal of
the streaming binary format.

**Recommendation:** check the magic with a short prefix read. Serve archived
pages directly from the file, or cache the account offsets and read only the
requested range.


P23-04 - Incident sync test has a stale assertion
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~


**Evidence:** ``test_historical_sync_still_accepts_old_proposal_rounds`` in
``tests/core/test_Incident19230.py`` expects
``add_block(block, check_stale=False)``. Commit ``7485902`` added the
``prevalidated`` keyword to that call. The focused run produced one failure in
this test: expected ``add_block(..., check_stale=False)``, actual
``add_block(..., check_stale=False, prevalidated=False)``.

**Impact:** the focused test set fails after the sync speed-up commit, even
though the code path is correct.

**Recommendation:** update the expected call to include ``prevalidated``.


P23-05 - Docs give wrong download window default
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~


**Evidence:** ``docs/configuration.rst`` says ``block_download_window``
defaults to 16. ``src/qsc/core/config.py`` sets it to 64. The new settings
``block_download_max_buffered_bytes``, ``checkpoint_archive_interval_blocks``
and ``checkpoint_archive_keep`` are not documented there.

**Impact:** an operator who reads the configuration guide sees the wrong
pipeline depth and cannot find the controls for the new memory cap or snapshot
archive.

**Recommendation:** update the default and document the three new settings.

Verified without findings: the pass-22 fixes in ``6e3b482`` match the earlier
findings and their tests pass. The height-19230 grace, stale-proposal and
prevote-split tests pass apart from the stale assertion in P23-04.


Re-audit of the pass-23 fixes (working tree)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

All five P23 findings are fixed. ``_apply_fast_sync`` calls
``apply_checkpoint_file`` for a file path, with a test for that path. A direct
file bootstrap on a genesis-only state applied block 2 correctly.

``SnapshotFileImport`` logs keys to a temporary file and restores a replaced
genesis-only state on failure. The checkpoint bootstrap rolls the import back
if the block or metadata batch fails, including tree nodes written by
``tree.commit()``. A rollback test restores the genesis state exactly.

``get_state_snapshot_page`` now uses ``snapshot_page_from_file``. The reader
checks only the magic prefix before streaming records, so memory stays bounded
to one account and one page. ``read_snapshot_file`` no longer reads a binary
file into memory just to detect its format. The incident test now expects
``prevalidated=False``, and ``docs/configuration.rst`` matches the 64-block
window, 8 MiB buffer and archive settings. The focused set passed 116 tests.


Follow-up review of snapshot and sync fixes - 2 January 2027
------------------------------------------------------------

This short re-audit reviewed the P23 fixes on 2 January 2027. It confirmed the
five fixes and found two remaining performance issues. No live node was
checked, and this review changed no code.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
P24-01    Low         Fixed     Fast sync verifies the same snapshot four times
P24-02    Medium      Fixed     Archived pages rescan the file from the start
========  ==========  ========  ==================================================

P24-01 - Fast sync verifies the same snapshot four times
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the file fast-sync path calls ``verify_snapshot_file`` in
``fetch_checkpoint_to_file``, in ``apply_checkpoint_file``, in
``ChainManager._bootstrap_from_checkpoint_locked`` and again in
``SnapshotFileImport.__init__``. Each call decompresses the file and rebuilds
the state tree.

**Impact:** a large snapshot is read and verified four times before the node
can start applying blocks. This is wasted disk and CPU time, but it does not
change correctness.

**Recommendation:** keep one verification at the file entry point and pass the
verified root to the later steps, or verify and import in one pass.

P24-02 - Archived pages rescan the file from the start
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``snapshot_page_from_file`` opens the compressed file and reads
records from the first account for every request. It skips records until
``after`` and stops when the page is full. Memory is bounded, but a request for
a late page reads the whole prefix first. A full multi-page download repeats
that work for every page.

**Impact:** serving a large archived snapshot takes CPU time that grows with
the page offset, and a full download costs roughly quadratic work. A client
can trigger repeated prefix scans with late-page requests.

**Recommendation:** store an account offset index when the archive is written,
or decompress to a seekable cache and read only the requested range.

Re-audit of the pass-24 fixes (HEAD 09e8e53)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Both P24 findings are fixed. ``fetch_checkpoint_to_file`` no longer verifies,
``apply_checkpoint_file`` verifies once and passes the verified root to
``bootstrap_from_checkpoint``, and ``SnapshotFileImport`` rechecks the metadata
expectations without a second full scan. Archived pages use the ``.pages``
cache and the ``.pages.idx`` offset index built on the first request, then seek
by address. The 10 snapshot stream tests passed on 2 January 2027. No live
node was checked.


Review of commits e55aca2 and 09e8e53 - 2 January 2027
-------------------------------------------------------

This pass reviewed commits ``e55aca2`` and ``09e8e53`` and the issues in the
review report of 2 January 2027. The working tree at ``09e8e53`` was clean.
The checks ran ``mypy --config-file mypy.ini`` and the snapshot stream tests.
No full suite was run. No live node was checked, and this review changed no
code.

========  ==========  ========  ==================================================
ID        Severity    Status    Finding
========  ==========  ========  ==================================================
P25-01    Medium      Fixed     Quality gate fails with six mypy errors
P25-02    Medium      Fixed     Binary snapshot format breaks downgrade
P25-03    Medium      Fixed     keep=1 pruning and old archives never pruned
P25-04    Medium      Fixed     Chunked snapshot import is not crash-safe
P25-05    Medium      Fixed     Snapshot download has no total-byte limit
P25-06    Low         Fixed     Page cache does not rebuild after corruption
P25-07    Low         Fixed     Archive worker has no retry and unbounded queue
P25-08    Low         Fixed     Prevote support wiring changes fork choice
P25-09    Low         Fixed     verified_root path skips raw account checks
P25-10    Low         Fixed     Fast-sync temp file uses the system temp dir
========  ==========  ========  ==================================================

P25-01 - Quality gate fails with six mypy errors
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``mypy --config-file mypy.ini`` reports six errors in
``state_snapshot.py``: missing annotations for ``accounts`` (line 294),
``_PAGE_CACHE_LOCKS`` (line 454) and ``page`` (line 663), ``None`` assigned to
``str`` variables ``idx_tmp`` and ``cache_tmp`` (lines 594 and 596), and the
return type of ``import_snapshot_file`` (line 1542). The review report also
said ``import_snapshot_file`` always returns ``None``. That runtime bug did
not reproduce: ``SnapshotFileImport.__init__`` sets ``self.root`` before it
returns, and ``test_streaming_import_file`` passes and checks the root. Only
the static type is wrong.

**Impact:** the quality CI job fails before merge. The wrapper function is
correct at run time.

**Recommendation:** add the missing annotations, type the temp paths as
``Optional[str]``, and type ``self.root`` as ``Optional[bytes]`` with a check
before the return.

P25-02 - Binary snapshot format breaks downgrade
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``write_snapshot_file`` writes the ``QSCSNP3\n`` binary format
for paths that end in ``.json.zst``. The old ``read_snapshot_file`` calls
``decode_snapshot``, which accepts only zstd or JSON, and ``snapshot_path``
prefers ``.json.zst`` over legacy ``.json``. A downgraded node cannot read or
serve a binary archive and any legacy ``.json`` file is shadowed.

**Impact:** a rollback after a node writes a binary archive breaks archived
snapshot serving until the binary files and their ``.pages`` and ``.pages.idx``
sidecars are removed.

**Recommendation:** document the rollback rule, or write binary snapshots
under a new suffix. On rollback, delete binary archives and sidecars first.

P25-03 - keep=1 pruning and old archives never pruned
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``config.py`` sets ``checkpoint_archive_keep = 1``.
``ChainManager._prune_interval_snapshots`` deletes recorded interval heights
except the newest one, including their sidecars. Heights not in
``interval_snapshots.json``, including pre-upgrade archives, are never pruned.

**Impact:** a publisher that reads the previous interval file can lose it
during a publish. There is no fallback if the newest archive is corrupt. Old
unrecorded archives stay on disk and can fill it.

**Recommendation:** keep at least the previous snapshot until the new one is
verified and published, and clean up old unrecorded archives by hand or with a
bounded rule.

P25-04 - Chunked snapshot import is not crash-safe
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``SnapshotFileImport`` commits one LevelDB batch per 500
accounts. The rollback log is a ``TemporaryFile`` and the replaced genesis
state is kept in RAM. A process kill or power loss loses both.

**Impact:** a crash during import leaves a partial state DB with no journal to
finish or restore it. A later import or full sync can fail on the non-empty
state.

**Recommendation:** write a persistent import marker and journal, finish or
restore the import on startup, or import into a staging DB and swap it.

P25-05 - Snapshot download has no total-byte limit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``fetch_snapshot_to_file`` caps pages at 200,000 and accounts at
20,000,000, but writes raw entries to disk without a total-byte cap.
``_read_packed_bytes`` reads a 4-byte length and then reads that many bytes
without a field-size cap, up to 4 GiB. ``verify_snapshot_file`` keeps a
``seen`` set of every address.

**Impact:** a malicious peer can fill disk during fetch or verify, force a
large allocation from a crafted file, and grow the seen set to the account
limit.

**Recommendation:** cap total snapshot bytes and packed field lengths, and
bound the seen set or stream the duplicate check.

P25-06 - Page cache does not rebuild after corruption
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** the first request for an archived snapshot builds
``<file>.pages`` and ``<file>.pages.idx`` beside the archive. A corrupt cache
that still matches the size and mtime in its header is accepted by
``_page_cache_matches``. Parsing then raises ``ValueError``, which
``get_state_snapshot_page`` catches and returns ``None``. Nothing deletes the
cache.

**Impact:** any archived-snapshot request can trigger a full decompression and
disk copy. A corrupt cache keeps serving ``None`` until an operator removes
the files.

**Recommendation:** delete and rebuild the cache on a parse error, and limit
when the cache build can run.

P25-07 - Archive worker has no retry and unbounded queue
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``ChainManager._submit_snapshot_archive`` puts jobs on an
unbounded ``queue.Queue`` and starts a daemon thread. A failed job logs a
warning and is not retried. Queued LevelDB snapshots are lost on shutdown.

**Impact:** a slow or failed export can build up pinned LevelDB snapshots,
and a restart during the archive window loses queued archives. A corrupt or
missing archive has no fallback.

**Recommendation:** bound the queue, retry failed jobs, and close pending
LevelDB snapshots on shutdown.

P25-08 - Prevote support wiring changes fork choice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``qrlnode.py`` now calls ``set_prevote_support`` on the chain
manager, and ``ChainManager`` uses it for the sibling fork tie-break. This
changes the local fork choice in a 3-2 prevote split. It does not change
block validity.

**Impact:** validators on the new build can choose a different sibling than
older nodes during a split. The report describes this as the intended split
recovery, but it is a behaviour change on validators.

**Recommendation:** treat the wiring as a deliberate consensus-adjacent
change, document it, and roll it out to validators with a warning about mixed
builds.

P25-09 - verified_root path skips raw account checks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** when ``verified_root`` is passed, ``SnapshotFileImport`` skips
``verify_snapshot_file`` and its per-account raw checks. It still rebuilds the
state tree and compares the result with ``verified_root`` before it writes the
state root and metadata. A swapped file fails that check and rolls back.

**Impact:** the root rebuild catches a changed file, so the path is safe while
``apply_checkpoint_file`` verifies the same file. The raw checks are skipped,
and a caller that passes a wrong ``verified_root`` gets a late failure after
writing chunks.

**Recommendation:** keep the raw checks on this path, or document the root
rebuild check as the guard and verify the caller contract.

P25-10 - Fast-sync temp file uses the system temp dir
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Evidence:** ``P2PFactory._run_fast_sync`` creates the fast-sync snapshot
file with ``tempfile.mkstemp`` in the system temp directory, not under the
node data directory.

**Impact:** on small VMs the system temp directory can be RAM-backed, so a
large snapshot download uses memory, and the file is outside the node disk
quota.

**Recommendation:** place the temp file under the node data directory and
apply the same size cap as the snapshot download.

Re-audit of the pass-25 fixes (working tree)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

All ten P25 findings are fixed in the working tree on 2 January 2027. The
checks ran ``mypy --config-file mypy.ini`` (no issues in 13 source files),
23 tests in ``test_StateSnapshotStream.py`` and
``test_CheckpointArchiveInterval.py``, and 15 tests in ``test_fast_sync.py``,
``test_state_snapshot.py`` and ``test_state_snapshot_codec.py``. All passed.
The full devnet regression suite later passed 8 tests in 337.83s. The full
non-integration suite was not run and no live node was checked.

========  ==========  ========  ==================================================
ID        Severity    Status    Fix verified
========  ==========  ========  ==================================================
P25-01    Medium      Fixed     mypy passes with no errors
P25-02    Medium      Fixed     New ``.snapshot`` suffix; legacy files still read
P25-03    Medium      Fixed     Keep defaults to 2 and is at least 2; old files pruned
P25-04    Medium      Fixed     Persistent journal and startup recovery
P25-05    Medium      Fixed     File, field and raw limits; sorted duplicate check
P25-06    Low         Fixed     Corrupt page cache is rebuilt once with a cooldown
P25-07    Low         Fixed     Queue is bounded to 4; failed jobs retried twice
P25-08    Low         Fixed     Consensus spec documents the fork-choice change
P25-09    Low         Fixed     Raw account check runs on the ``verified_root`` path
P25-10    Low         Fixed     Fast-sync temp file is under the node data directory
========  ==========  ========  ==================================================

Details:

* P25-01: ``state_snapshot.py`` has the missing annotations and temp-path
  types, ``self.root`` is ``Optional[bytes]``, and ``import_snapshot_file``
  raises if the root is missing.
* P25-02: interval and checkpoint archives now use the ``.snapshot`` suffix.
  ``snapshot_path`` prefers it, then falls back to ``.json.zst`` and ``.json``.
  ``docs/configuration.rst`` and ``docs/production.rst`` give the rollback
  rule. A test writes both formats and checks the legacy file stays readable.
* P25-03: ``checkpoint_archive_keep`` defaults to 2. The prune keeps at least
  two interval snapshots, includes unrecorded archive files by height, removes
  legacy suffixes and their sidecars, and never removes configured
  checkpoints. Tests cover the default, ``keep=1`` and untracked files.
* P25-04: ``SnapshotFileImport`` writes a persistent
  ``snapshot_import.journal``. In replace mode it logs old values before it
  deletes them. It fsyncs the journal before each synced batch write.
  ``recover_snapshot_import`` runs at node load and at the start of a new
  import, deletes logged keys and restores backups. A crash test recovers the
  pre-import state.
* P25-05: snapshot writes and downloads cap the total at 512 MiB, raw account
  data at 16 MiB and raw entries at 4096. ``_read_packed_bytes`` caps a packed
  field at 16 MiB. ``verify_snapshot_file`` checks strictly increasing
  addresses instead of a ``seen`` set. Tests cover the packed field cap.
* P25-06: ``snapshot_page_from_file`` deletes and rebuilds a corrupt cache on
  a parse error, at most once a minute per file. A test corrupts the cache and
  checks the next page matches the dictionary page.
* P25-07: the archive queue has a maximum of 4 jobs. A failed job is tried up
  to 3 times with a short backoff. A full queue drops the job, closes the
  LevelDB snapshot and logs a warning. ``close_snapshot_archives`` drains the
  queue at shutdown. Tests cover retry.
* P25-08: ``docs/consensus-spec.rst`` documents the prevote-support tie-break
  from height 19,230 and warns that mixed builds can pick different siblings.
  The code matches the text. No code change was made.
* P25-09: the import loop calls ``_validate_account_raw`` for every account
  before it writes the rows, so the check also runs when ``verified_root`` is
  passed.
* P25-10: the fast-sync temp file is created under ``<qsc data>/fast_sync``
  with the ``.snapshot`` suffix. It is removed on failure and after apply.
  Snapshot download limits apply.

Residual notes (not new findings): the archive retry reuses the same LevelDB
snapshot, so a failure after a successful export (for example in the index or
prune step) retries with a closed snapshot and the file is already written.
The prune counts recorded heights even if the file is missing, which can lower
the number of real archives kept to one in that case. ``_wait_snapshot_archives``
is a test helper and can block if the bounded queue is full. The journal file
uses the default file mode, unlike the snapshot files which use 0600.

Verified without findings: the block-download byte cap (``_buffer_full``,
``block_download_max_buffered_bytes`` 8 MiB) matches the configuration doc.
No block-validity or consensus change was found; txs, proto, finality and pos
files did not change. The publish-script ``--height`` issue in the review
report is in ``QSC_deploy`` outside this repository and was not checked here.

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
* Most consensus changes land with an activation height, so old and new nodes
  agree on which rule applies at which block. The C-20/C-21 policy approval
  changes are gated at the same 4,800 activation (D-05).


Attacker's view
---------------

This section lists where an attacker would aim, in the order that pays first.
It comes from reading the code and the findings above, not from an attack run.
No exploit was executed.

The eleventh review below adds higher-priority targets before the older list:
two ordinary transactions from one account can make block validation reject
every mined block (C-01); a side branch can never win the GHOST comparison
(C-02); fast sync still fails before authentication (C-03); an exited
validator stays in finality weight (C-06); one shor sent to a timelock escrow
locks it permanently (C-08); a minimum delegation captures almost all of a
validator's reward (C-09); and the wallet daemon has nonce and unlock/auth
bugs (C-10, C-11). The twelfth review adds the remaining rollback, withdraw
revert, fast-sync bootstrap, 4,800 reward boundary and policy-replay issues
(D-01 to D-12), and the thirteenth review adds the timelock-sweep revert
(D-13) and failed-branch finality side-effect (D-14) regressions; the follow-up
fixes both. The fourteenth review adds the round-0 skip and liveness-accounting
timing defect D-15; the fifteenth review adds the boundary race (D-16),
liveness-grace/config issue (D-17) and monitor busy-loop (D-18), all fixed in
the follow-up. The seventeenth review adds the ML-DSA transaction-size
allowance issue D-19; the eighteenth review adds parameter issues D-20 to
D-28, including genesis supply accounting, the 100,000 QSC capacity mismatch,
certificate sizing, attester committee behavior, missing-attester rewards,
tail emission and fee-market defaults. The nineteenth review adds live
operational risks: the active liveness penalty rule (LC-02) lets any reporter
charge all four bonded validators for the systematic round-0 misses (LC-01),
and the finality quorum has only one bonded validator of margin (LC-06). The
twentieth review adds the 2-2 precommit split at height 10688 (VS-01 to
VS-03): two validators on each side of a split can stop finality permanently
under the current lock rules, and a slow round-1 proposer can create the two
blocks. The live recheck and height 10807 stall add a fork-choice switch
failure (VS-07) and three communication failures (VS-04 to VS-06): a download
mismatch bans a recovering peer, block processing holds the reactor for 10
minutes, queued handshakes expire and ban all peers, and a losing same-height
block does not switch to finality. The twenty-first review adds a
clock-sensitive prevote limit (P20-02), an unbounded prevote map for unknown
blocks (P20-03), repeated Scrypt work on wallet key access (P20-04), an
overbroad nonce exemption (P20-05) and a broken new snapshot test (P20-01).
The twenty-second review of commit ``407090f`` found ambiguous REST
bytes decoding (P22-01), an untested round fallback (P22-02) and a seen-vote
cache entry that survives a rejected prevote (P22-03).
The twenty-third review found a failing file fast-sync path (P23-01), a
non-atomic snapshot file import (P23-02), and repeated full-state loads when
serving archived snapshots (P23-03). The follow-up fixes all five P23 findings.
The re-audit adds repeated snapshot verification (P24-01) and repeated prefix
scans for archived pages (P24-02).
The twenty-fourth review adds a failing quality gate (P25-01), a binary
snapshot format that breaks downgrade (P25-02), ``keep=1`` pruning and disk
accumulation (P25-03), a crash-unsafe chunked import (P25-04), snapshot
download and verification resource limits (P25-05), a page cache that does not
self-heal (P25-06), the archive worker queue (P25-07), the prevote-support
wiring change (P25-08), a skipped raw-account check on the pre-verified path
(P25-09), and fast-sync temp files in the system temp directory (P25-10).
Read all sections together.

1. **Fast sync from a malicious peer (F-01).** A node that starts or catches up
   through checkpoint fast sync accepted a peer-supplied block header whose
   ``hash_header`` field merely claimed the trusted checkpoint hash, plus an
   arbitrary snapshot matching its unauthenticated ``state_root``. The passed
   fixes now recompute the header hash, bind the snapshot and prior blocks to
   the signed checkpoint and use one atomic import. Fast sync is safe only
   after the new build is deployed and every signed checkpoint record carries
   ``total_coin_supply``.
2. **Buying finality or halting it (E-01).** With four validators at the
   1,000 QSC bond floor, just over 2,000 QSC can block certificates and 8,000
   QSC can reach two thirds against 4,000 honest stake. The bond is refundable
   and withholding is not slashed; delegated weight is not slashable. If the
   live validators hold only the minimum, the attacker's capital cost is
   0.005% to 0.02% of the 40M genesis supply. The 100,000 QSC floor at height
   4,800 raises the honest cost, the delegated-weight cap limits the
   amplification (E-03), and vote replacement is removed so vote-equivocation
   slashing stays effective after 4,800 (S-01). The 4,800 cutover is still a
   hard transition: every live validator's 100,000 QSC own-stake top-up must
   be verified before block 4,799. The node-start warning and
   ``pos.cutover_shortfall`` check own stake, including delegated-out
   principal. All nodes must deploy the same build before height 4,800.
3. **The chain below height 1,460 (R-01).** The delegated-weight fix starts at
   ``pos.AUDIT_FIX_ACTIVATION_HEIGHT``. Below that height the old rule stays, so
   one coin still counts twice. An attacker who runs two bonded validators and
   delegates one to the other gets up to twice the weight its capital pays for.
   Do not count the fix as live until the chain passes 1,460.
4. **The mixed-build windows at the forks.** The six second-pass fixes start at
   1,460 and the Keccak-512 hash/state-tree change starts at 3,200. If one node
   still runs the old build when either block arrives, it computes a different
   state root and the chain splits. Restart every node on the same build before
   each height is reached.
5. **Deployment lag.** A fix that is committed but not yet running on every node
   is not a fix for an attacker, because the attacker reads the repository and
   the deployed tag. The same holds for the CI gates: a gate outside the
   pipeline stops nothing.
6. **A heavy block against one node (L-05).** Validation runs in the node
   process and holds the GIL. H-03 caps the work. The measured worst case is
   about 0.5 s against a 60 s block interval, so this is accepted; measure again
   if the cap, block size or interval changes.
7. **The free attester tier (R-04).** Before the fix, 1,000 keys needed no
   capital and a share grew into a bond by itself. Test both edges of the fix:
   the minimum stake at registration, and the draw of a key below that line.
8. **The P2P layer.** Earlier passes did not cover ``src/qsc/core/p2p`` beyond
   the fast-sync call sites. The eleventh review now covers the block-download
   and handshake paths and finds multiple sync-state-machine and authentication
   issues (C-13 to C-18, C-27). Fork choice (R-02), votes and attester draws all
   read data that arrives over the network, so a node can be fed a wrong view
   without receiving a wrong block. P-02 was one such path: votes filled a map
   that was never pruned. It is now pruned below the finalized height and
   capped.

The rest of the surface is not worth the effort. Signatures are bound to the
chain ID, one-time-signature index reuse is blocked, a node refuses to reorg
below the finalized height, checkpoints fail stop on the normal block path, and
the state root is checked on every applied block. The checkpoint fast-sync path
above is committed in ``25c257a``; the working tree fixes the runtime fast-sync
and block-download defects found by the eleventh review (C-03, C-13 to C-18,
C-27). The strict single-vote lock (S-01 to S-03), committed-vote fork choice
(S-04), E-01/E-03/E-04/E-05 changes, the E-02 top-up path and the T-01 to T-05
fixes are present; T-06 is accepted and documented. The eleventh review found
C-01 to C-32; the follow-up fixes them and D-01 to D-12 with regression
tests. Commit the changes in logical groups, deploy one build to every node,
and run the full suite in an environment with the project dependencies. Before
height 4,800, verify every live validator's 100,000 QSC own stake with the
node-start warning or ``pos.cutover_shortfall``.


Verification
------------

* The audit-fix test set (``tests/core``, ``tests/services``, ``tests/tools``,
  ``tests/daemon`` and ``tests/test_network_manifest.py``): 1292 passed and
  7 subtests passed in 96.34s on the rerun after the D-16 to D-18 follow-up
  fixes. The same set passed 1290 tests in 95.09s after the first D-15
  follow-up, and 1285 tests in 90.45s after the D-13 and D-14 follow-up
  fixes. The same set passed 1281 tests in 90.98s on the thirteenth-pass rerun
  after the D-01 to D-12 follow-up fixes (the developer reported 92.43s). The
  same set passed 1266 tests in 86.73s on the twelfth-pass rerun after the
  eleventh-pass fixes (the developer's earlier run reported 90.50s). The earlier
  core/services/tools set passed 1222 passed and 7 subtests before these fixes;
  the earlier set passed 1209 tests before the post-tenth fixes, and the wider
  set passed 1249 tests after the audit-fix commit.
  The unrelated failing test ``TestWalletAPI.test_relayTransferTokenTxn`` was
  removed because it passes a 32-byte token hash to a version-2 transaction
  that requires 64 bytes. The twelfth-pass review reproduced the 1266-test
  count in a Python 3.12 virtualenv with the project dependencies.
* The focused follow-up regression set (the new tests plus the touched core,
  delegation, policy, miner and staking-API suites) passed before the wider
  run; the post-tenth tests are included in the 1222-test run above.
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
* E-01 is an economic analysis of the bond constants and quorum thresholds, not
  a live attack test. The stated percentages use the 40M QSC genesis supply.
* The twelfth-pass follow-up adds ``tests/core/test_AuditPass12.py`` and
  ``tests/daemon/test_AuditPass12Wallet.py``, covering the rollback restore,
  fresh-container withdrawal and staking reverts, genesis-only fast-sync
  bootstrap, child-height coinbase rewards, policy activation and replay,
  dry-run validation, timelock escrow sweep, peer-keyed fast-sync backoff,
  signed-size wallet fees, ``transfer_all`` and ``slh_transfer`` envelope
  binding.
* The eleventh-pass follow-up adds ``tests/core/test_AuditPass11.py`` (22
  tests) and ``tests/daemon/test_AuditPass11Wallet.py`` (2 tests), plus updated
  policy and P2P assertions. They cover ordered block validation with two
  sequential nonces and a recipient spend, the ``add_block`` economics boundary,
  GHOST root selection, the attester-cache hash boundary, the 4,800 delegated
  weight rule, exit filtering and parent-state finality weights, timelock dust
  overpayment, the owner-only delegation reward split, zero-fee protocol base
  fee exemptions, governance approval weight, IP claims until exit, withdraw and
  slash revert symmetry, registry cache keys, the locally computed
  ``slh_transfer`` digest, genesis validation, public API rate limits and pool
  rejection, startup security for empty or remote hosts, and wallet nonce and
  unlock failure handling. No live node was restarted and no live-network test
  was run.
* The eleventh review was read-only. It used code inspection and a static
  undefined-name check; ``fast_sync.py:97,100`` is reported directly as
  ``F821 Undefined name record``. Project tests were not run in this review
  environment because its dependencies are incomplete (``structlog`` and the
  native ``plyvel`` binding are unavailable). The developer-reported test
  counts above predate the eleventh-review findings and do not cover them.
* The twelfth-pass review also ran direct code checks for the findings: a
  fresh-container full-withdrawal revert left ``unbonding_height`` at zero and
  passed the parent block hash where a state root is required; a zero-amount
  ``TransferTransaction`` probe raised ``Custom validation failed``; a child
  4,800 coinbase calculation used the pre-cutover delegated weights; old and
  new policy ``apply_update`` produced different record bytes; and a signed
  ML-DSA transaction with base fee 1 set fee 1389 while the signed size
  required 3854. These were read-only or in-memory repros; no live node or
  live network was changed.
* The thirteenth-pass review verified the D fixes in a Python 3.12 virtualenv:
  1281 passed and 7 subtests passed in 90.98s. Direct repros confirmed the child
  4,800 coinbase split now uses the new delegated weights and the signed-size
  base-fee estimate matches actual signed transaction sizes for ML-DSA-44/65
  and SLH-DSA. A real-chain repro also showed the D-13 regression: a block with
  a transfer to a timelock escrow followed by its claim applies, but
  ``rollback_to_block`` fails its parent state-root check and leaves the node at
  height 2. The follow-up fixes D-13 and D-14 and adds four regression tests:
  real-chain claim and refund rollbacks with a same-block escrow transfer, a
  failed two-block competing batch that leaves no finality calls, and a refused
  rollback that skips old-chain restore. The full suite passes 1285 tests with
  7 subtests. No live node was changed.
* The fourteenth-pass review inspected live node-a read-only through its
  public gRPC API at height 5,699: over the last 300 blocks, 208 were round 1,
  93 were round 2 and none were round 0; header timestamp gaps averaged 112.5 s
  overall (round 1: 96.1 s, round 2: 149.0 s, range 65-180 s). Receive logs
  were 60-63 s after each block's header timestamp, matching the 60 s
  post-creation broadcast delay. No live node or network configuration was
  changed. The report's 1285-test result remains from the developer's rerun
  after the D-13/D-14 follow-up.
* The fifteenth-pass review read the D-15 timing follow-up and ran the focused
  timing, miner and PoS integration tests: 23 passed. It reproduced the capped
  round-boundary calculation (``parent.timestamp=1000``, ``now=7000`` gives
  ``next_round_boundary=4960`` and a 0.05 s monitor delay) and confirmed the
  round-1 selection at the exact round-0 broadcast slot. No live node was
  changed. The report's 1290-test result remains from the developer's full
  run after the D-15 follow-up.
* The sixteenth-pass review read the D-16 to D-18 timing follow-up and ran the
  focused timing, miner and PoS integration tests: 25 passed in 2.12s. Direct
  calculations confirmed round 0 through timestamp 1061 and round 1 at 1062
  for a parent at 1000 with a 60 s interval, a 60 s capped-round boundary at
  now=7000, and identical liveness counts for local block intervals 5 and 600.
  No live node was changed; the report's 1290-test full result remains the
  developer's run after the D-16 to D-18 follow-up.
* The seventeenth-pass review verified the PQ signature sizes and live block
  5,699 read-only: signatures were 2,420/3,309/4,627 B for ML-DSA-44/65/87 and
  29,792 B for SLH-DSA-SHA2-256s; live header and certificate entries were
  2,420 B each. Direct transaction checks showed current transfer limits of
  35,149 B for all stateless schemes rather than the scheme-specific 7,777
  (ML-DSA-44), 8,666 (ML-DSA-65), 9,984 (ML-DSA-87) and 35,149 (SLH-DSA)
  limits. No live node was changed.
* The eighteenth-pass review verified parameter values directly read-only:
  mainnet genesis balances plus staked balances total 100,003,000 QSC against
  a 100M cap, testnet totals 100,050,000 QSC against the same cap, while the
  tracked supply starts at 40M; measured certificate wire sizes were 243,180 B
  for 100 ML-DSA-44 signers, 158,094 B for 64 ML-DSA-44 attesters, 398,754 B
  for the combined ML-DSA-44 case, and 4,888,090 B for 100 SLH-DSA signers plus
  64 SLH-DSA attesters; a direct ``build_certificate`` call confirmed that a
  non-``None`` committee drops a drawn attester; a direct reward split gave
  7,500 bonded rewards and 2,500 proposer residual from a 10,000 pool with no
  attester; and the 2% tail model reached about 45.9M QSC after year 1, passed
  100M during year 14, overtook main emission in year 13, and reached about
  4.65B after 200 years. No live node was
  changed.
* The D-19 follow-up verified the live-chain size history from a copy of the
  node-a state: 8 SLH-DSA and 26 ML-DSA-44 transactions across blocks 0 to
  5,736, none over the new per-scheme limit. After the follow-up, the
  audit-fix test set passed 1297 tests and 7 subtests in 99.09s. The focused
  rerun of the message, multisig vote, P2P and API tests passed 72 tests and
  4 subtests in 15.38s. No live node was changed.
* The D-20 to D-28 follow-up adds ``tests/core/test_AuditPass18.py`` (10 tests)
  and passes 10 tests in 0.19s. It covers over-cap and staked genesis
  allocation rejection, the legacy mainnet exemption, the 400-slot validator
  capacity, a drawn attester surviving the committee filter, the 1 MiB
  certificate cap, the no-attester reward split before and after height 6,000,
  the base-fee floor, the aligned future-timestamp tolerance and the ignored
  unbonding YAML field. The full audit-fix set then passed 1,307 tests and 7
  subtests in 96.32s. No live node was changed.
* The E-01, split-prevention and post-tenth follow-up fixes are committed in
  the repository. The tests cover the strict single-vote lock, both arrival
  orders, justified-height conflict,
  known-block equivocation and PoSState purge, real post-4,800
  ``SlashTransaction`` validation with no block-store read, a real chain and
  real ``StakeTransaction`` top-up across 4,800, cutover shortfall reporting
  with delegated-out principal and warning, liveness eviction at the new floor
  and gradual burn, height 4,800 boundary, scaled liveness rules,
  delegated-weight cap, child-height coinbase and proposer reward thresholds,
  policy validation-container rollback, zero-fee protocol relay exemption,
  fork-choice committed-vote path and helper math, post-4,800 RPC/API and
  run-node bond output, and the ``tools/qsc_keyrotate.py`` bond path. T-06 is
  documented as an accepted rule in ``docs/consensus-spec.rst``.
* The nineteenth-pass live check was read-only on node-a at heights 10678 to
  10684. Two live samples over about 10 minutes showed height = finalized at
  every sample, round 1 blocks every 70 s, 3 bonded signers plus attester-1,
  451 rejected validator-a votes today, 15 PQ handshake failures for
  151.145.54.229 today, and peer 151.145.54.229 two blocks behind the tip. No
  transaction was sent and no node was changed.
* The twentieth-pass review read the live validator logs and code read-only
  for the height-10688 split. Logs from validator-f, validator-b,
  validator-e, tencent-node, node-a and attester-1 show two proposals in
  adjacent rounds (validator-f at 00:14:13 UTC, tencent-node at 00:14:48
  UTC), a 24.2 s validation/apply delay on validator-f, no "Unlocking vote"
  line during the stall, and finality returning at 09:50:18 HKT after the
  manual reset with block 361b156e... at round 64. Vote contents are not
  logged, so the 2-2 precommit split uses the incident record. No node
  configuration was changed by this review.
* The live recheck at 11:50 HKT read the four remote validator logs, the public
  gRPC API, block headers, ``GetStakingInfo`` on ``node-a`` and local logs. It
  confirmed LC-01 and LC-05 active on all four remote validators, the LC-04
  code part active, and LC-03 fixed on ``node-a``. No node was changed. The
  LC-01, LC-04 and LC-05 code fixes are uncommitted in this checkout.
* The height-10807 stall review read the validator-f, validator-b, validator-e
  and tencent-node logs read-only, plus the local ``node-a`` logs. The logs
  show the download mismatch ban at 11:50:22 HKT, the block-processing lock
  and handshake bans on validator-e, and the same-height fork states at 10806
  and 10779. No node or configuration was changed.
* The nineteenth-pass follow-up fixes passed 281 focused tests. The full suite
  passed 1,572 tests with 7 subtests.
* The VS follow-up adds ``tests/core/test_AuditPass19.py`` (10 tests) and fixes
  LC-02, VS-01 to VS-04, VS-06 and VS-07. It covers same-round prevote
  quorums, exclusion of other-block precommit signers, 2-2 split recovery to
  the higher hash, stale proposal drop, download mismatch retry without
  immediate ban, stale handshake drop without ban, switching the mainchain to
  a stored finalized sibling, and the LC-02 penalty cap. The focused finality,
  miner, node, liveness and P2P set passed 429 tests in 11.31s. VS-05 remains
  open. No live node was changed.
* The devnet regression file ``tests/integration/test_devnet_regression.py``
  starts four real nodes on a throwaway devnet and checks balanced split,
  losing-block lock, 2-2 precommit deadlock, sync after outage and quorum
  loss. Each scenario checks that the split forms and that all nodes finalize
  the same hash after heal. The devnet sets the vote rounds and the 10,950
  split and liveness fixes from genesis. The 2-2 deadlock scenario found and
  fixed a missing split-recovery prevote. The five devnet tests passed in
  235.57s. After the fix the full non-integration suite passed 1,582 tests
  with 7 subtests in 557.87s. No live node was changed.
* The pass-21 follow-up fixes P20-01 to P20-05 and the smaller points. The
  full non-integration suite passed 1,612 tests with 7 subtests in 278.14s.
  The five devnet regression tests passed in 193.00s. No live node was
  changed.
* The pass-22 review of commit ``407090f`` ran 63 focused tests; all passed.
  It found P22-01 to P22-03 and changed no code or live node.
* The pass-22 follow-up fixes P22-01 to P22-03 and adds
  ``tests/core/test_AuditPass22.py``. The focused REST proxy, finality and
  audit tests passed 56 tests in 2.22s. The full non-integration suite passed
  1,625 tests with 7 subtests in 277.38s. No live node was changed.
* The pass-23 review ran 103 focused tests: 102 passed and 1 failed in
  ``tests/core/test_Incident19230.py``. It confirmed the file fast-sync call
  raises ``AttributeError``. The full suite was not run. No live node or code
  was changed.
* The pass-23 re-audit ran 116 focused tests across the snapshot, bootstrap,
  archive, sync, incident, REST proxy and config files; all passed. A direct
  file bootstrap on a genesis-only state applied block 2. It found P24-01 and
  P24-02. The full suite was not run. No live node was changed.
* The pass-24 review of commits ``e55aca2`` and ``09e8e53`` ran
  ``mypy --config-file mypy.ini`` (six errors in ``state_snapshot.py``) and
  10 snapshot stream tests (all passed). It confirmed P24-01 and P24-02 are
  fixed and found P25-01 to P25-10. The full suite was not run. No live node
  or code was changed.
* The pass-25 re-audit of the working tree ran ``mypy --config-file mypy.ini``
  (no errors in 13 source files) and 38 focused snapshot, archive and fast-sync
  tests (all passed). It confirmed P25-01 to P25-10 are fixed and found no new
  issue. The full devnet regression suite passed 8 tests in 337.83s. The full
  non-integration suite was not run. No live node or code was changed.
* The live 100,000 QSC stake check was not run. ``pos.cutover_shortfall`` and
  the node-start warning now check own stake, including delegated-out
  principal; the operator must still confirm every deployed validator's own
  stake before block 4,799.
* The tenth-pass review was read-only. It found no regression that restores the
  vote-replacement split risk, and recorded T-01 to T-06. The follow-up after
  it fixes T-01 to T-05 and accepts/documents T-06; E-02 and E-06 are fixed in
  code and tests, with live stake verification still a deployment condition.


Next steps
----------

1. Deploy one build containing ``25c257a`` to every node. Add
   ``total_coin_supply`` to every signed checkpoint record before enabling
   fast sync on production nodes; records without it are skipped.
2. Restart all four nodes on one build before block 1,460, and again before
   block 3,200 for the Keccak-512 migration. A mixed build at either fork
   computes two state roots and splits the chain.
3. Watch one full epoch after 1,460, then confirm that the weights, the
   coinbase and the delegation book agree on every node.
4. Commit the E-01, split-prevention and post-tenth follow-up fixes in
   reviewable commits, including separate commits for the unrelated P2P,
   checkpoint and signing edits. Rerun the test suites in an environment with
   the project dependencies. Before deploying the 4,800 activation, verify
   every live validator holds at least 100,000 QSC of own stake by block 4,799
   with the node-start warning or ``pos.cutover_shortfall``, and confirm the
   default checkpoint supply against its signed snapshot. All nodes must run
   the same build before height 4,800.
5. Measure L-05 again on a live node only if the signature cap, block size
   limit or block interval changes.
6. Measure the P fixes on a live node before the validator set grows. The
   development numbers are small, but a slower disk and a larger set multiply
   them. Check the block time at the next epoch boundary.
7. Ask for an independent second review before the first release that claims
   these fixes.
8. Commit the C-01 to C-32 and D-01 to D-14 fixes in logical groups before
   deploying one build to every node; rerun the full suite in an environment
   with the project dependencies. The D-01, D-11, D-13 and D-14 restore paths
   are fixed and covered by regression tests. The 4,800 activation carries
   the minimum-stake cutover, delegated-weight cap, delegation reward-split and
   policy approval changes together; mixed builds at 4,800 split the chain.
9. Fast sync can now bootstrap a normally started genesis-only node, and one
   failed peer no longer disables a checkpoint height. Keep the wallet daemon
   off on non-loopback interfaces until C-03, C-10 to C-18 and C-27 are
   deployed and tested on one build, and do not run mixed builds at 4,800.
10. Test reorg recovery for withdrawal/staking blocks, timelock settlement
    blocks and policy replay on a non-live node before relying on them on the
    live chain. Regression coverage for D-13 and D-14 is now in
    ``tests/core/test_AuditPass12.py``.
11. Deploy one build with the verified D-15 to D-18 timing fixes before
    treating the 60-second block target or liveness penalties as reliable on
    the live network. Round 0 now has a protocol propagation grace before
    round 1 is eligible, later-round blocks count as missed round-0 slots, and
    the capped monitor horizon waits one interval instead of busy-looping.
    Confirm on a live node that blocks use round 0 and arrive about 60 s apart,
    and disable or remove the stale ``validator-a`` mining configuration on
    ``node-a``.
12. D-19 is fixed in the working tree: ``Transaction._max_size_limit`` uses
    the per-scheme signature size, and a chain scan found no historical
    transaction above the narrower limit, so no activation height is needed.
    Regression tests are in ``tests/core/txs/test_TxSizeLimits.py``. Deploy one
    build with the fix before relying on the narrowed limits. Keep the actual
    FIPS signature sizes unchanged; they are correct.
13. D-20 is fixed in the working tree for new genesis builds: stakes are
    debited from the max-supply account, allocations over ``max_coin_supply``
    are rejected, and non-legacy genesis supply tracks the full allocation. The
    packaged mainnet/testnet genesis keeps its documented 3,000/50,000 QSC
    legacy gap; it cannot be rewritten without a new chain.
14. D-21 is partial: ``MAX_VALIDATORS`` is now 1,400 (1,000 free attester
    slots plus 400 bonded slots) and the docs use the height-aware bond. The
    height-4,800 floor is still a hardcoded live-chain migration constant; make
    it a genesis parameter before a fresh network is launched.
15. D-22, D-23 and D-24 are fixed in the working tree. The certificate cap
    (1 MiB), the no-attester reward split and the base-fee floor activate at
    ``pos.PARAMETER_FIX_ACTIVATION_HEIGHT`` = 6,000. Deploy one build to every
    node before height 6,000; the live chain was at 5,834. The drawn-attester
    certificate fix applies immediately because the live set is below 100
    bonded validators.
16. D-25 and D-26 are resolved: the 2% tail emission from block 1 is confirmed
    as the policy and the docs are corrected; the base fee has a nonzero floor
    (``pos.BASE_FEE_MIN`` = 1 shor per byte) from height 6,000.
17. D-27 and D-28 are fixed in the working tree: the block-size window reads
    ``number_of_blocks_to_analyze``, the unbonding YAML field is ignored, the
    legacy proposal delay matches the reorg limit, future-block deferral uses
    ``block_lead_timestamp``, the liveness comment is corrected, and the docs
    use height-aware parameters and measured certificate sizes.
18. LC-01 is fixed and live: 79 of 90 blocks after the recovery were round 0,
    the median gap is 60 s, and short-quorum warnings stopped after 01:18 UTC.
    Keep watching the missed proposal counts as the 288-block window rolls.
19. LC-02 is fixed in the working tree. Deploy one build to every node before
    height 10,950. The per-window cap and the 50% eligibility buffer keep a
    penalized validator active until the registry evicts it. Keep watching
    ``PenalizeLivenessTransaction`` in blocks 10689 to 10805 until then.
20. LC-03 is fixed operationally: ``node-a`` has mining disabled and the
    rejected ``validator-a`` vote warnings stopped after 10:07:42 HKT. The
    100,000 QSC stake is still idle.
21. LC-04's code part is live: a stale block at or below the finalized height
    adds no misbehavior score. The Oracle peer 151.145.54.229 still sends
    stale blocks; check its sync and network stability.
22. LC-05 is fixed and live: duplicate gossip is ignored at debug level on all
    four validators, with no duplicate validation failures after 01:30 UTC.
23. LC-06 needs no code change. Add or restore two online bonded validators
    (six bonded in total) so the finality quorum has two validators of margin.
24. VS-01 and VS-02 are fixed in the working tree. Deploy one build to every
    node before height 10,950. The new rule counts prevotes per round,
    excludes other-block precommit signers, and recovers a 2-2 precommit split
    to the higher header hash. Unit tests are in
    ``tests/core/test_AuditPass19.py`` and the real 4-node devnet scenario is
    ``deadlock_split`` in ``tests/integration/test_devnet_regression.py``.
25. VS-03 is fixed in the working tree: a stale local proposal is dropped
    before add and before broadcast. The 24 s block-add delay on validator-f
    still needs a live measurement.
26. Keep the manual reset procedure ready, but note that it erases the saved
    last-vote lock. Do not use it as the normal recovery path after VS-01 is
    deployed.
27. Resync local ``node-a`` after the height-10779 split. VS-07 fixes the
    same-height finality switch in code.
28. VS-04 is fixed in the working tree: a download header mismatch aborts the
    download and bans only on the third mismatch.
29. VS-05 is still open: take block validation and apply off the reactor
    thread, or yield between steps. Find why validator-e held
    ``pre_block_logic`` for about 10 minutes at height 10807.
30. VS-06 is fixed in the working tree: a stale handshake timestamp drops the
    connection without a ban.
31. VS-07 is fixed in the working tree: a certified same-height sibling now
    switches the mainchain, and P2P fetches a competing same-height block when
    the peer reports finality or a higher tip.
32. Recover the current stall: clear the banned peers on validator-e so it can
    reconnect, and resync validator-f to canonical blocks #10806 and #10807.
    Confirm a 3/6 certificate for #10807 before clearing any finality lock.
33. P20-01 is fixed in the working tree: the snapshot test uses
    ``stream_writer(io_buf, closefd=False)``.
34. P20-02 is fixed in the working tree: the split test patches NTP for its
    whole body, and the prevote round limit allows own, observed and persisted
    rounds. New tests cover clock steps and restart rounds.
35. P20-03 is fixed in the working tree: ``_prevote_first`` is capped at
    ``MAX_PENDING_VOTES``.
36. P20-04 is fixed in the working tree: wallet key access decrypts a temporary
    copy under a lock and does not decrypt and re-encrypt the stored item. The
    ``walletd.py`` note is updated.
37. P20-05 is fixed in the working tree: only ``SlashTransaction`` is exempt
    from the nonce conflict check.
38. The smaller points are fixed: download mismatch counts expire after 600
    seconds and the ``pos.py`` activation comment is correct. Deploy one build
    with the pass-20 and pass-21 changes to every node before height 11,500.
39. P22-01 is fixed in the working tree: the REST parser requires ``0x`` or
    the ``Q``/``q`` prefix for hex, and bare values are strict base64.
40. P22-02 is fixed in the working tree: the round formula has one helper, and
    a test covers the parent fallback for an unknown block.
41. P22-03 is fixed in the working tree: a far-future prevote rejected by the
    local round check is removed from the seen-vote cache and can be retried.
    Deploy one build with the pass-22 fixes to every node.
42. P23-01 is fixed in the working tree: ``_apply_fast_sync`` calls
    ``apply_checkpoint_file`` for file paths, with a test. A direct file
    bootstrap on a genesis-only state applied block 2.
43. P23-02 is fixed in the working tree: ``SnapshotFileImport`` keeps a
    rollback log and restores replaced genesis state. Checkpoint bootstrap
    rolls back the import if the block or metadata batch fails.
44. P23-03 is fixed for memory in the working tree: archived pages stream from
    the file and memory stays bounded to one page. The CPU cost remains as
    P24-02.
45. P23-04 is fixed in the working tree: the incident sync test expects
    ``prevalidated=False``.
46. P23-05 is fixed in the working tree: ``docs/configuration.rst`` matches the
    64-block window, 8 MiB buffer and archive settings.
47. P24-01 is fixed: ``fetch_checkpoint_to_file`` no longer verifies,
    ``apply_checkpoint_file`` verifies once and passes ``verified_root``, and
    bootstrap and ``SnapshotFileImport`` recheck expectations without a second
    full scan.
48. P24-02 is fixed: archived pages use the ``.pages`` cache and offset index
    built on the first request, then seek by binary search.
49. P25-01 is fixed in the working tree: mypy passes with no errors.
50. P25-02 is fixed in the working tree: archives use the ``.snapshot`` suffix,
    legacy files stay readable, and the rollback rule is documented.
51. P25-03 is fixed in the working tree: keep defaults to 2 with a minimum of
    2, and old recorded and unrecorded archives are pruned.
52. P25-04 is fixed in the working tree: a persistent import journal is
    recovered at node load and before a new import.
53. P25-05 is fixed in the working tree: snapshot file, field, raw and account
    limits are enforced, and verify checks sorted addresses without a set.
54. P25-06 is fixed in the working tree: a corrupt page cache is deleted and
    rebuilt at most once a minute.
55. P25-07 is fixed in the working tree: the archive queue is bounded to 4 and
    failed jobs are retried twice.
56. P25-08 is fixed in the working tree by documentation: the consensus spec
    gives the prevote tie-break and warns about mixed builds. Deploy one build
    to all validators.
57. P25-09 is fixed in the working tree: raw account checks also run on the
    ``verified_root`` path.
58. P25-10 is fixed in the working tree: fast-sync temp files use the node
    data directory.
59. Check ``QSC_deploy`` ``tools/publish_checkpoint.sh`` before the next
    checkpoint publish. The review report says ``--height`` is ignored and
    the script fetches the live tip. This is outside this repository and was
    not checked here.
