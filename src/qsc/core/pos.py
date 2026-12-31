# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Stake-weighted PoS proposer primitives.

Provides the deterministic validator-set, proposer-selection and signed-header
layer used by block production (``Miner``) and block validation
(``ChainManager._validate_pos_proposer``).
"""
from dataclasses import dataclass
from typing import Iterable, Mapping

from qsc.crypto.misc import (sha256, hash_for_height,
                             KECCAK512_ACTIVATION_HEIGHT)
from qsc.crypto import slhdsa
from qsc.core.misc.helper import parse_qaddress

# Protocol constants. These decide who may propose and when a proposer
# signature is required, so they must not be read from a node's local config:
# two nodes with different values would disagree about block validity.
#
# One bond buys one registry slot: REGISTRATION_BOND is this value, so entry and
# eligibility are the same number and cannot drift apart. From height 4,800 the
# bond is 100,000 QSC. The registry cap is 1,400 entries: 1,000 free attester
# slots and 400 bonded validator slots. 400 bonds need 40M QSC, the full genesis
# premine; 1,024 bonds would need 102.4M QSC, more than the 100M main cap.
# It is a consensus constant and is therefore frozen at genesis.
#
# A schedule that decayed the number with height was considered and rejected:
# the bond is what gates entry (a fresh registrant's staked balance starts at
# exactly the bond), so a decaying *threshold* alone can never admit anyone new,
# and a decaying *bond* only makes the registry cheaper to spam later, when it
# is fullest.
MIN_STAKE = 1_000 * 10 ** 9  # 1,000 QSC (legacy value before activation)
# From MIN_STAKE_100K_ACTIVATION_HEIGHT the bonded threshold rises to 100,000
# QSC. Every node must apply the same value at the same height, so this is a
# protocol constant and not a local setting. Old blocks keep the old threshold
# so their proposer and certificate rules still validate.
MIN_STAKE_100K = 100_000 * 10 ** 9  # 100,000 QSC
MIN_STAKE_100K_ACTIVATION_HEIGHT = 4800
# A validator gets this share of the floor as a buffer before liveness eviction,
# so one missed block at the exact floor does not permanently deregister it.
LIVENESS_EVICTION_BUFFER_BPS = 5000


def min_stake_at(height) -> int:
    """Minimum bonded stake in force at ``height``."""
    try:
        h = int(height)
    except (TypeError, ValueError):
        return MIN_STAKE
    if h >= int(MIN_STAKE_100K_ACTIVATION_HEIGHT):
        return MIN_STAKE_100K
    return MIN_STAKE


def registration_bond_at(height) -> int:
    """Registration bond in force at ``height``."""
    return min_stake_at(height)


def eligibility_min_stake_at(height) -> int:
    """Stake floor for a validator's weight and rewards at ``height``.

    From ``LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT`` a penalized validator stays
    eligible down to the eviction floor until the registry deregisters it.
    """
    floor = min_stake_at(height)
    try:
        if int(height) >= int(LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT):
            return floor * (10000 - int(LIVENESS_EVICTION_BUFFER_BPS)) // 10000
    except (TypeError, ValueError):
        pass
    return floor
SIGNED_ACTIVATION_HEIGHT = 0

# Liveness rule for finality: a bonded validator that produced no block in this
# many heights is treated as offline and its stake no longer counts toward the
# finality threshold, so the validators that are actually running can still
# finalize when part of the set is down. At the 60 s target a 288-block window
# is about 4.8 hours.
LIVE_WINDOW_BLOCKS = 288
# Protocol constant, not a local setting: nodes that disagree about when the
# rule starts would compute different thresholds for the same certificate.
#
# Zero: this chain starts with the rule, so there is no fleet on an older binary
# to keep in step. It is still self-limiting early in a chain -- live_stake_weights
# keeps the full bonded set until a whole window of history exists and backs off
# whenever fewer than two validators look live, so nothing shrinks the
# denominator to nothing while the chain is young.
LIVE_SET_ACTIVATION_HEIGHT = 0

# Proposal rounds: liveness fallback for when the scheduled proposer is down.
#
# Each height has a round-0 proposer as before. If it has not produced a block
# one interval after the parent, the right to propose moves to the round-1
# signer, then round 2, and so on. The round is a header field
# (``BlockHeader.round``) committed in the header hash, so two proposals at one
# height can never share a block identity by differing only in their round.
#
# A validating node accepts any round up to ``MAX_PROPOSAL_ROUND`` as long as the
# round's own signer signed it; the ordering between two blocks at the same
# height is left to fork choice (attestations), not to validity. The point is
# only that a missing proposer no longer halts the chain.
#
# The bound is finite on purpose: an uncapped round would let any bonded
# validator pick a round far in the future and sign a block for a height that is
# not its turn, so a header's round has to stop somewhere. That same bound is
# what limits the fallback, though: once a height is overdue by more rounds than
# the cap, the round (and with it the proposer) stops moving, so a height whose
# capped proposer is offline can never be produced. Pinning one takes every drawn
# round landing on that validator, so the cap has to be wide enough that the draw
# is effectively certain to find a live one: at 64 rounds a three-validator set
# pins a height with probability (1/3)**65, where the eight rounds this replaced
# needed a single unlucky height to halt the chain. At this chain's 60s interval
# the horizon is a full hour of silence.
MAX_PROPOSAL_ROUND = 64
# Round 1 waits this long after the round-0 broadcast slot, so an on-time
# round-0 block can propagate before a backup proposer starts. This is a
# protocol constant, not a local setting.
ROUND_BOUNDARY_GRACE_SECONDS = 10

# Incident at height 19,230 (2026-12-31): a slow round-0 proposer took about
# 12 s to add its block. Round 1 starts 10 s after the round-0 slot, so a
# round-1 block arrived first. The late round-0 block stayed in the proposer's
# chain, peers downloaded it, and the prevotes split 3-2.
#
# From this height, round 1 waits longer, a late round-0 block is rejected on
# live paths, a stale local proposal is removed from the tip, and fork choice
# can move to the sibling with more prevote support when both have no
# precommit. Every node must run the new build before height 19,230.
ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT = 19230
ROUND_BOUNDARY_GRACE_SECONDS_V2 = 30


def round_boundary_grace(height) -> int:
    """Seconds after the round-0 slot before round 1 may start."""
    try:
        if int(height) >= int(ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT):
            return int(ROUND_BOUNDARY_GRACE_SECONDS_V2)
    except (TypeError, ValueError):
        pass
    return int(ROUND_BOUNDARY_GRACE_SECONDS)


def round_one_start(parent_timestamp, height, interval) -> int:
    """Unix time when round 1 starts for the child of ``parent_timestamp``."""
    interval = max(1, int(interval))
    base = (int(parent_timestamp) + interval +
            int(round_boundary_grace(height)))
    if is_state_tree_upgrade_height(int(height)):
        # The first block in a new tree format can be slower than usual.
        base += interval * max(1, int(UPGRADE_HEIGHT_ROUND_GRACE_INTERVALS))
    return base


def current_proposal_round(parent_timestamp, height, interval, now) -> int:
    """Proposal round reached for ``height`` at ``now``."""
    height = int(height)
    if height < int(PROPOSAL_ROUND_ACTIVATION_HEIGHT):
        return 0
    interval = max(1, int(interval))
    overdue = int(now) - int(round_one_start(parent_timestamp, height, interval))
    if overdue < 0:
        return 0
    return min(int(MAX_PROPOSAL_ROUND), int(overdue // interval) + 1)


# Finality prevote/precommit rounds. Below this height validators send the old
# single precommit vote; from this height they send a prevote first and then one
# precommit after a two-thirds prevote quorum. The live chain was at block
# 7,079 when this was set, so every node must run the new build before height
# 7,150.
VOTE_ROUNDS_ACTIVATION_HEIGHT = 7150
# Finality split fixes: count a prevote quorum only within one round, exclude
# validators that already precommitted another block at the height, unlock on
# a side-block prevote quorum, and recover a 2-2 precommit split by choosing
# the higher header hash. Every node must run the new build before height
# 10,950.
FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT = 10950
# Finality v2 (height >= 11,500): retires the unsafe dual-precommit split
# recovery from FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT and restores strict
# one-precommit-per-height safety with prevote-round unlocking, while keeping
# cross-round prevote isolation, precommit exclusion, and side-block quorum
# checks active. Blocks in [10950, 11500) keep their historical rules for replay.
# Every node must run the new build before height 11,500.
FINALITY_V2_ACTIVATION_HEIGHT = 11500
# Slash reporter address fix: switches SlashTransaction.reporter validation from
# the broken 32-byte check to address_is_well_formed() (64-byte stateless or
# 39-byte multisig) from height 11,500 onward.
SLASH_REPORTER_FIX_ACTIVATION_HEIGHT = 11500
# Registry slot fixes: expired voluntary-exit tombstones return their slot
# and IP, a bonded key must deregister before unstaking or undelegating below
# the bond, and an exited key may rejoin with a fresh key_id. These change
# state roots and transaction validity, so they start at a separate height.
# Every node must run the new build before height 9,000.
REGISTRY_FIX_ACTIVATION_HEIGHT = 9000
# Voting round length is a protocol constant, not a local setting, so every
# node computes the same round for a height. Nodes need synchronized clocks.
VOTE_ROUND_INTERVAL_SECONDS = 60

# Validator exit. A registered validator signs a deregistration transaction and
# leaves the proposer and finality sets ``EXIT_DELAY_BLOCKS`` later. The delay is
# a protocol constant rather than a transaction field: the sender must not be
# able to choose when the set changes, and every node has to derive the same
# effective height from the same block. It is long enough that an exit is seen
# by the rest of the set before it bites (roughly five hours at 60 s blocks) and
# short enough that an operator can leave in a maintenance window.
EXIT_DELAY_BLOCKS = 288

# Validator reinstatement. A slashed key may ask to rejoin after a cooldown.
# The slash already burned its stake and removed its delegations; reinstatement
# restores the key identity only, and the validator must bond stake again.
# The cooldown gives an operator time to stop a faulty node before the key can
# sign again. It does not undo the slash penalty.
REINSTATEMENT_ACTIVATION_HEIGHT = 3100
SLASH_REINSTATEMENT_DELAY_BLOCKS = 144

# Liveness accounting. A validator that was the round-0 proposer for a height
# and did not produce that block is counted as having missed it. The count is
# *derived* from the headers rather than committed: the header records who
# signed and which round, and the round-0 proposer is recomputable from the
# parent's registry, so every node gets the same answer from the same chain and
# a reorg needs no bookkeeping. Penalties that change state must build on this
# definition, but they are not implemented yet.
LIVENESS_WINDOW_BLOCKS = 288

# Liveness penalty. The accounting above says *who* missed; this says what it
# costs. A validator is charged ``LIVENESS_PENALTY_PER_MISS`` (10% of the minimum
# bond) for every height it was scheduled to propose and did not, charged once per
# window. Ten misses therefore exhaust a whole bond, so a validator down for ten
# of its slots loses its place instead of drawing rewards for work it did not do.
# The price is sized against the reward it withholds: at 1% a miss cost about one
# block of proposer reward, which is cheaper than showing up. The charge is paid
# from the validator's own stake, never from delegated principal, which is staked
# on the delegators' own accounts.
LIVENESS_PENALTY_PER_MISS = MIN_STAKE // 10
# One charge per window per validator. Without it the same missed heights could
# be charged again at the next block by anyone.
LIVENESS_PENALTY_INTERVAL_BLOCKS = LIVENESS_WINDOW_BLOCKS
# Its own boundary, and zero here: the misses it charges are derived from the
# headers, so every node computes the same count from the first block. On a
# chain that already had history this had to be a fork height, because a node
# that charged a penalty its peers did not would burn stake they still hold and
# the state roots would diverge immediately.
LIVENESS_PENALTY_ACTIVATION_HEIGHT = 0
# Liveness penalty fix: cap one window's charge at 20% of the floor and keep a
# penalized validator eligible down to the 50% eviction floor. A full bond
# therefore needs several bad windows before eviction, not one report. Every
# node must run the new build before height 10,950.
LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT = 10950

# Timelocked, optionally hash-conditional payments. A lock commits a new
# reserved leaf, so nodes that disagree about the boundary compute different
# state roots from the first lock onward -- which is why the rule has to belong
# to the chain rather than be switched on over one that already exists.
TIMELOCK_ACTIVATION_HEIGHT = 0


def liveness_penalty(missed: int, available: int, height=None) -> int:
    """Stake to burn for ``missed`` heights, capped at what the account holds.

    From the activation height the charge is 10% of the new floor.
    """
    missed = max(0, int(missed))
    available = max(0, int(available))
    floor = int(MIN_STAKE_100K) if (
        height is not None and int(height) >= int(MIN_STAKE_100K_ACTIVATION_HEIGHT)
    ) else int(MIN_STAKE)
    per_miss = int(LIVENESS_PENALTY_PER_MISS)
    if height is not None and int(height) >= int(MIN_STAKE_100K_ACTIVATION_HEIGHT):
        per_miss = floor // 10
    charge = min(available, missed * per_miss)
    if height is not None and int(height) >= int(LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT):
        charge = min(charge, floor // 5)
    return charge
# Separate activation boundary from the hardening batch and from finality
# certificates: a node that applied exits early would compute a different
# proposer set for the same height than its peers.
#
# Zero: the chain starts with the rule, so there is no older binary to keep in
# step and no window in which part of the fleet is on the wrong side. The exit
# delay still applies -- a deregistration takes effect EXIT_DELAY_BLOCKS later,
# so the rest of the set sees it before it bites.
DEREGISTRATION_ACTIVATION_HEIGHT = 0
# Zero like the rest: the fallback is part of the chain from the first block, so
# no height has to be argued about. It stays a protocol constant because a node
# that accepted a later round while its peers did not would accept blocks they
# reject.
PROPOSAL_ROUND_ACTIVATION_HEIGHT = 0

# The hardening rules that change block or transaction validity (committed
# proposer randomness, the registration bond, median-time-past, the
# free-transaction budget and the slashed-key tombstone). They share one height
# so a rule cannot be live for one node and not another: several heights would
# mean several windows in which part of the fleet is on the wrong side. Zero
# because this chain starts with them -- median-time-past simply has nothing to
# compare against until it has ancestors, and the rest apply from block one.
HARDENING_ACTIVATION_HEIGHT = 0

# Epoch seed. The proposer draw used only ``parent_hash`` for entropy, and the
# parent is assembled by the previous proposer, who can build many candidates
# and keep the one that makes itself (or a chosen validator) next. From the
# activation height the draw is instead seeded by a hash buried at least
# ``EPOCH_SEED_DELAY`` blocks deep and shared by every height of an epoch, so a
# proposer cannot vary it, and ``parent_hash`` is dropped from the seed: two
# blocks at the same height with different parents now select the same signer.
EPOCH_LENGTH = 288
EPOCH_SEED_DELAY = 8
EPOCH_SEED_DOMAIN = b'QSC-POS-EPOCH-SEED-V1'

# Block space that zero-fee transactions may take: at most this many per block.
# Slash and validator-registration transactions must carry ``fee == 0`` (their
# evidence and key are self-authenticating), so before this rule anyone willing
# to sign could fill a 16 MB block for free and force every node through several
# extra signature verifications. The cap keeps them possible without letting
# them displace paying traffic.
MAX_FREE_TXS_PER_BLOCK = 2

# Finality certificates (C-2). From this height every block commits the quorum
# certificate that finalised its parent, and every node verifies it against the
# validator set and stake the parent's parent committed. Before it, finality was
# a node-local opinion: two groups could finalise different blocks at one height
# with no object anyone else ever saw.
#
# Two, and this is the one gate that cannot be zero: a certificate attests that
# its own height was finalised, and FinalityManager.certificate returns nothing
# for height 0 because genesis is never voted on. The first block that can
# certify a parent is therefore block 2, certifying block 1.
CERTIFICATE_ACTIVATION_HEIGHT = 2

# Bounded finality committees. A certificate carries one full signature per
# signer — 2.4 kB for ML-DSA-44, 4.6 kB for ML-DSA-87 — so its size grows
# linearly with the validator set and the same bytes ride in every block. Past
# CERTIFICATE_COMMITTEE_THRESHOLD registered validators, only a deterministic
# sample of CERTIFICATE_COMMITTEE_SIZE signs for a given height, and the quorum
# is counted over that sample, so the certificate (and every block header) stops
# growing with the set. At or below the threshold the eligible set is the whole
# keyring, so certificates stay byte-identical to the pre-committee form.
#
# The sample is drawn uniformly over key ids, which tracks stake here because
# every registered validator posts REGISTRATION_BOND. It assumes the sampled set
# is at least two thirds available: an offline committee member cannot be
# excused, it only shrinks the margin at that height, and the sample is redrawn
# for the next one.
CERTIFICATE_COMMITTEE_THRESHOLD = 100
CERTIFICATE_COMMITTEE_SIZE = 100

# Certificate storage. The header hash commits the certificate by digest
# (``H('QSC-POS-CERT-V1' + certificate)``), so the header carries that
# digest and the certificate itself rides in the block body. Header hashes are
# unchanged: a header holding the digest and a header holding the certificate
# hash to the same value. The point is size and retention: a header is ~3.9 kB
# instead of ~160 kB at a full committee, and the certificate bytes are ordinary
# block data a node may drop (``certificate_retention_blocks``) without touching
# the header hash or the proposer signature.
#
# This is the same height certificates themselves start at, so no chain ever
# writes a certificate into a header: blocks below it carry none at all, and
# blocks from it carry the digest in the header and the bytes in the body.
CERTIFICATE_DIGEST_ACTIVATION_HEIGHT = CERTIFICATE_ACTIVATION_HEIGHT

# Explicit signature-scheme tagging in the transaction envelope.
#
# A transaction must name its scheme (``Transaction.signature_scheme``), the id
# is bound into both the signed digest and the transaction hash, and the verifier
# uses the id instead of measuring the public-key length (SLH-DSA 64 B; ML-DSA
# 1312/1952/2592 B). The length table is unambiguous only while no two registered
# schemes share a key length, so without this the first scheme to collide would
# silently change how an already-signed transaction is checked.
#
# Zero, not a fork height: this rule belongs to the chain that starts with it.
# Requiring the tag is a hard fork for wallets -- an untagged transaction is
# rejected from here on, and a tagged one fails on a node that predates the
# rule -- so it cannot be switched on over a chain whose users are running the
# old client. A chain generated from height 0 with this constant has no legacy
# transaction to be compatible with and no wallet to break.
SCHEME_TAG_ACTIVATION_HEIGHT = 0

# Refundable bond required to register a proposer key. Registration used to be
# free, so an attacker could fill the 1024-entry registry with keys generated
# offline and make every validator read thousands of state proofs per block.
# The bond is credited to the registrant's staked balance, so it is refundable
# through the normal unbonding path and counts toward consensus weight.
REGISTRATION_BOND = MIN_STAKE

# Share of the block reward reserved for the bonded validator set, in basis
# points. The coinbase is checked against this value, so it is a consensus
# constant rather than a local setting: changing it is a hard fork.
ATTESTER_FRACTION_BPS = 2000

# Attester tier: bond-free finality signers.
#
# A new chain has no coin in circulation, so no new address can post
# REGISTRATION_BOND and the finality set can never grow. An attester registers
# its key with no bond and no balance, signs the same finality vote as a
# proposer with zero weight, and is paid an equal share of the attester-only
# slice of the block reward. Zero weight is what makes a free key safe: it can
# earn, but it cannot move finality. The slice bounds the cost of the tier.
#
# These gate block validity, so they are protocol constants, not settings.
ATTESTER_ONLY_ACTIVATION_HEIGHT = 0

# Bond-free registry entries allowed. The tier is open: any key may join, so
# the cap and the one-IP rule are what bound it. The cap is a registration
# limit only: the chain does not pay every entry, it pays the drawn committee.
MAX_FREE_ATTESTERS = 1000

# Parameter fixes from the eighteenth audit pass. They share one activation
# height so the fleet switches rules once. The live chain was at block 5,834
# when this height was set. Every node must run the new build before 6,000.
PARAMETER_FIX_ACTIVATION_HEIGHT = 6000
# Below the main-supply cap the first half of the minimum block size is free
# space. From the parameter activation the base fee has a nonzero floor.
BASE_FEE_MIN = 1  # shor per byte
# Largest certificate accepted from the parameter activation (bytes).
MAX_CERTIFICATE_BYTES = 1024 * 1024
# Consensus finality keys are limited to schemes whose combined 100-signer and
# 64-attester certificate fits the byte cap (ML-DSA-44/65/87 and ed25519).
CERTIFICATE_SIGNING_SCHEMES = frozenset(('ml_dsa_44', 'ml_dsa_65', 'ml_dsa_87',
                                          'ed25519'))

# Attesters drawn to sign and earn in one epoch. The tier holds far more keys
# than an epoch pays, so each epoch draws this many from the active entries and
# only those keys sign. The draw reads the committed epoch seed (see
# ``epoch_seed_for``), which is anchored at least ``EPOCH_SEED_DELAY`` blocks
# back, so no proposer can steer it with the block it is building.
ATTESTER_COMMITTEE_SIZE = 64

# Height from which the epoch draw applies. Before it every active attester may
# sign, which is the rule a chain with history was built under. Raising this is
# a fork: a node that applies the draw earlier than its peers rejects their
# certificates.
ATTESTER_DRAW_ACTIVATION_HEIGHT = 0

# Attester entries in one certificate. A certificate pays one entry per signer,
# so the cap keeps the certificate (and the coinbase) bounded.
MAX_ATTESTER_SIGNERS = 64

# Eviction. A key that stops working is removed from the registry instead of
# keeping its slot, and the rule covers both roles. The activation height is a
# hard fork: a node that does not run it computes a different registry leaf and
# a different state root from this block on, so every node must upgrade before
# it. Like the other hardening boundaries, it is a protocol constant and not a
# setting.
#
# * A free attester that is drawn and does not sign is paid nothing, which was
#   the whole penalty: a key could stay registered and never work. One block is
#   one drawn slot, and a key that misses more than ATTESTER_EVICTION_MISS_BPS of
#   its slots in a window is deregistered by that block, on the spot: the slot
#   returns to the pool and the IP is free again, while the entry stays as a
#   tombstone so the key cannot rejoin. A window is 35 epochs, about a week at
#   60 s blocks, so a reboot or a short outage costs nothing. The floor stops a
#   barely-drawn key from being judged on one or two slots.
# * A bonded validator that loses the bond to liveness charges leaves the set the
#   moment its stake drops below MIN_STAKE. From this height that block also
#   deregisters the key, so the entry cannot sit in the registry holding an IP
#   for a key that can no longer propose. A voluntary unstake still is not an
#   eviction: the key stays registered and may restake.
EVICTION_ACTIVATION_HEIGHT = 1200
# The second audit pass (docs/audit-report.rst, R-01 to R-06) keeps its own
# boundary. The eviction rules above already run from block 1,200 on this
# chain, so those blocks are committed under the old reward and reporter
# rules. A pass that also started at 1,200 would only change the coinbase of
# blocks that already have a state root, so it starts at a height the live
# chain had not reached when the image was built.
AUDIT_FIX_ACTIVATION_HEIGHT = 1460
ATTESTER_EVICTION_WINDOW_BLOCKS = 35 * EPOCH_LENGTH
ATTESTER_EVICTION_MIN_SLOTS = 10
ATTESTER_EVICTION_MISS_BPS = 9000

# Per-block ceiling on signature checks. A 16 MiB block can hold thousands of
# post-quantum signatures, and verifying them all in Python can take longer than
# the block interval, which stalls the chain. The budget counts one check per
# transaction envelope plus one per certificate signer, so a block that packs
# tiny transactions cannot force unbounded verification work. It is a
# consensus rule (a block above the budget is invalid), so it shares the
# audit-pass fork height and every node must apply it from the same block.
MAX_BLOCK_SIGNATURE_CHECKS = 8192
SIGNATURE_BUDGET_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT

# Equivocation evidence pays the reporter a share of the burned stake, capped
# so publishing a real offence is worth the fee and block space while faking
# one stays unprofitable. Empty reporter means the historical behaviour: burn it
# all. The reward is paid from the burn, never minted, so supply still falls.
SLASH_REPORTER_REWARD_BPS = 500
SLASH_REPORTER_REWARD_CAP = MIN_STAKE // 10
SLASH_REPORTER_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT


def slash_reporter_reward(burned: int, height: int) -> int:
    """Stake paid to the reporter at ``height`` for ``burned`` stake."""
    if int(height) < SLASH_REPORTER_ACTIVATION_HEIGHT:
        return 0
    burned = max(0, int(burned))
    cap = int(min_stake_at(height)) // 10
    return min(cap, burned * int(SLASH_REPORTER_REWARD_BPS) // 10000)


# Downtime evidence pays a reporter the same way equivocation evidence does: a
# capped share of the charge, paid from the charge and never minted. Without a
# reward, reporting a miss costs block space and pays nothing, so the rule
# depends on goodwill. Empty reporter keeps the historical behaviour: burn it
# all.
LIVENESS_REPORTER_REWARD_BPS = 500
LIVENESS_REPORTER_REWARD_CAP = MIN_STAKE // 10
LIVENESS_REPORTER_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT


def liveness_reporter_reward(charge: int, height: int) -> int:
    """Stake paid to the reporter at ``height`` for a ``charge``."""
    if int(height) < LIVENESS_REPORTER_ACTIVATION_HEIGHT:
        return 0
    charge = max(0, int(charge))
    cap = int(min_stake_at(height)) // 10
    return min(cap, charge * int(LIVENESS_REPORTER_REWARD_BPS) // 10000)


# Share of the attester pool paid to the attesters that signed, in basis points.
# 25% of the pool, that is 5% of the block reward. Equal shares are the only
# fair split without stake.
ATTESTER_ONLY_SHARE_BPS = 2500

# Seconds a proposer waits for attester votes before certifying the parent.
# Local timing, not a consensus rule: it only decides which votes are included
# in the certificate. It exists because a proposer whose own stake already
# meets the quorum would otherwise certify the instant it sees the parent, and
# a vote from another machine cannot arrive that fast, so attesters that are
# eligible to be paid would never be paid.
ATTESTER_VOTE_GRACE = 1.5

# Stake delegation. A delegator keeps its coin staked on its own account and the
# delegation book records which validator that stake backs; the validator's
# weight, and therefore its share of the attester pool, includes it. Zero: the
# book starts empty on a new chain, so there is no older state root or coinbase
# to stay compatible with. On a chain that already had history this had to be a
# fork height, because a node that counted a delegation its peers did not would
# compute a different coinbase for the same block.
DELEGATION_ACTIVATION_HEIGHT = 0
# Commission the validator keeps from the share its delegated stake earned, in
# basis points. A protocol constant, not a per-validator choice: every node has
# to split a coinbase identically, and a validator that could set its own
# commission could change it after a delegated block was built.
DELEGATION_COMMISSION_BPS = 1000

# A delegator keeps its coin staked on its own account. When that account is
# also a validator, the same coin would count in its own weight and in the
# weight of the validator it backed. From this height a validator's weight is
# its own stake minus what it delegated out, plus capped incoming stake, so
# every coin counts once. The cap starts at the 4,800 hard cutover so it does
# not change weights of blocks already built under the old rule; below it the
# historical ``own + delegated_in`` weight applies.
DELEGATED_WEIGHT_ACTIVATION_HEIGHT = MIN_STAKE_100K_ACTIVATION_HEIGHT
# Second audit follow-up consensus changes start here: timelock escrow
# settlement, withdrawal unbonding-height cleanup, policy approval rule and
# delegation reward split. All nodes must run this build before height 4,900
# so a mixed build cannot compute two state roots.
AUDIT_FOLLOWUP_ACTIVATION_HEIGHT = 4900
# The governance approval-rule encoding, height-gated rule lookup and
# active/delegated approval weight changes start at the follow-up height, so
# historical policy replay keeps the old rule.
POLICY_APPROVAL_ACTIVATION_HEIGHT = AUDIT_FOLLOWUP_ACTIVATION_HEIGHT

# Smallest delegation the book accepts from the audit fork on. Every entry is
# a plausible coinbase recipient, so a book filled with dust would cost block
# space and lock real stake out: at 1% of the bond, filling all 1,024 slots
# costs more than ten bonds.
MIN_DELEGATION = MIN_STAKE // 100
MIN_DELEGATION_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT


def min_delegation_at(height) -> int:
    """Smallest delegation accepted at ``height``."""
    return int(min_stake_at(height)) // 100

# A charge that burns a delegator's stake below the principal it delegated out
# leaves weight behind coin that no longer exists. From this height the charge
# cuts the book in the same block, and carries the cut so a revert restores it.
DELEGATION_TRIM_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT

# Smallest stake a bond-free attester must hold to join and to be drawn, from
# ATTESTER_REWARD_ACTIVATION_HEIGHT until ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT
# (see attester_stake_required). In that range it costs real coin to enter the
# tier, so an operator cannot fill it with keys that hold nothing, and the
# reward for a drawn slot cannot turn a key into a proposer by itself. It is
# below ``MIN_STAKE`` by design: the key is still an attester, not a proposer.
ATTESTER_MIN_STAKE = MIN_STAKE // 20


def attester_min_stake_at(height) -> int:
    """Stake a bond-free attester must hold at ``height``."""
    return int(min_stake_at(height)) // 20
# From this height an attester share is paid to the spendable balance instead
# of auto-staking in the pending pool. The key must stake on purpose to become
# a proposer.
ATTESTER_REWARD_ACTIVATION_HEIGHT = AUDIT_FIX_ACTIVATION_HEIGHT
# Height from which a free attester needs no stake again. Above
# ATTESTER_REWARD_ACTIVATION_HEIGHT a new key had to hold ATTESTER_MIN_STAKE
# before it could join or be drawn. An ordinary user holds no QSC, so from this
# height the tier is free again: any active registered key below MIN_STAKE may
# join and be drawn. Its reward still goes to the spendable balance and never
# auto-stakes it into a proposer. Below this height the old rule stays, so the
# blocks already committed keep their validity.
ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT = 2420


# Consensus hash migration: at and after this height block headers,
# transactions, Merkle/state trees, PoS draws and certificates use legacy
# Keccak-512 (64-byte digests). Older blocks keep SHA-256.
# The value is defined in qsc.crypto.misc and re-exported here.

# State-tree pre-build. A state-tree hash change replaces every leaf key and
# every node hash, so the new tree cannot be derived from the old one step by
# step: a node has to rebuild it from the full state. At height 3,200 that
# rebuild took longer than a block slot and split the proposers. A node now
# starts the new-format tree in a background thread this many heights before
# the boundary and keeps it in step with each block, so the upgrade block
# only applies its own changes. Local policy only: it changes when a node
# prepares, never what is valid.
STATE_TREE_PREBUILD_LEAD_BLOCKS = 288

# Extra time the round-0 proposer keeps the slot at a state-tree upgrade
# height. During this time no later round is selected, so one proposer makes
# the first block in the new format instead of several racing. Local policy
# only: block validity accepts any round.
UPGRADE_HEIGHT_ROUND_GRACE_INTERVALS = 12


def state_tree_upgrade_heights():
    """Heights where the state-tree hash rule changes."""
    return (int(KECCAK512_ACTIVATION_HEIGHT),)


def next_state_tree_upgrade_height(height):
    """First state-tree upgrade height above ``height``, or None."""
    height = int(height)
    for boundary in state_tree_upgrade_heights():
        if height < boundary:
            return boundary
    return None


def is_state_tree_upgrade_height(height):
    """True when the block at ``height`` is the first in a new tree format."""
    return int(height) in state_tree_upgrade_heights()


def attester_stake_required(height: int) -> bool:
    """Whether a free attester must hold ``ATTESTER_MIN_STAKE`` at ``height``."""
    return (int(ATTESTER_REWARD_ACTIVATION_HEIGHT) <= int(height) <
            int(ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT))


DELEGATED_WEIGHT_CAP_MULTIPLE = 1


def delegated_weight(staked: int, delegated_in: int, delegated_out: int,
                     height: int) -> int:
    """Consensus weight of a validator, with each coin counted once.

    ``staked`` is the account's own staked balance, which already holds the
    principal it delegated out. Below the activation height the historical
    rule applies: the own stake plus everything delegated in. From activation,
    incoming weight is capped at ``DELEGATED_WEIGHT_CAP_MULTIPLE`` times the
    validator's own slashable stake.
    """
    staked = max(0, int(staked))
    delegated_in = max(0, int(delegated_in))
    delegated_out = max(0, int(delegated_out))
    if int(height) < DELEGATED_WEIGHT_ACTIVATION_HEIGHT:
        return staked + delegated_in
    own = max(0, staked - delegated_out)
    cap = own * int(DELEGATED_WEIGHT_CAP_MULTIPLE)
    return own + min(delegated_in, cap)


PROPOSER_DOMAIN = b'QSC-POS-PROPOSER-V1'


@dataclass(frozen=True)
class Validator:
    key_id: str
    address: bytes
    stake: int
    public_key: bytes = b''
    algorithm: str = ''
    # Weight from the validator's own stake, kept separate from delegated
    # weight so reward split pays delegators only the part their stake earned.
    own_stake: int = None


def active_validators(stakes: Mapping[str, int], addresses: Mapping[str, bytes] = None,
                      min_stake: int = 0) -> list:
    """Return the deterministic active validator set filtered by stake."""
    addresses = addresses or {}
    result = []
    for key_id, stake in stakes.items():
        stake = int(stake)
        if stake < min_stake or stake <= 0:
            continue
        address = addresses.get(key_id, b'')
        result.append(Validator(key_id=key_id, address=bytes(address), stake=stake))
    return sorted(result, key=lambda validator: validator.key_id)


def validators_from_chain(chain_manager, records, height: int, min_stake: int = 0) -> list:
    """Build the active set from configured validator records and chain stake."""
    result = []
    for record in records or []:
        key_id = str(record.get('key_id', '')).strip()
        address_text = record.get('address', '')
        if not key_id or not address_text:
            continue
        try:
            address = parse_qaddress(address_text) if isinstance(address_text, str) else bytes(address_text)
            stake = int(chain_manager.get_staked_balance_at(int(height), address))
        except Exception:
            continue
        if stake >= int(min_stake) and stake > 0:
            try:
                public_key = bytes.fromhex(record.get('public_key', '')) if record.get('public_key') else b''
            except (TypeError, ValueError):
                public_key = b''
            result.append(Validator(key_id=key_id, address=address, stake=stake,
                                    public_key=public_key,
                                    algorithm=str(record.get('algorithm', ''))))
    return sorted(result, key=lambda validator: validator.key_id)


def validators_from_registry(chain_manager, height: int, min_stake: int = 0,
                             parent_hash: bytes = b'', active_height: int = None) -> list:
    """Active proposer set as of the state a block is built on.

    When ``parent_hash`` is supplied the registry and stakes are read from that
    block's committed state root, which is what a fork-aware caller needs: two
    blocks at the same height can have different parents and therefore different
    validator sets. Otherwise the canonical block at ``height`` is used.

    The result is cached per (block, registry digest): converting the registry
    needs one state proof per entry, and the same set is requested by header
    validation, mining and finality for every block.
    """
    from qsc.core.delegation import delegated_out_totals, delegated_totals
    from qsc.core.validator_registry import to_validators
    parent_hash = bytes(parent_hash or b'')
    if parent_hash:
        registry = chain_manager.get_validator_registry_at_hash(parent_hash)
        book = chain_manager.get_delegation_book_at_hash(parent_hash)
        staked_lookup = (lambda _height, address:
                         chain_manager.get_staked_balance_at_hash(parent_hash, address))
    else:
        registry = chain_manager.get_validator_registry_at(height)
        book = chain_manager.get_delegation_book_at(height)
        staked_lookup = None
    # Delegated stake is weight the validator was given, not weight it owns: it
    # is added after the ``min_stake`` filter (which stays an own-bond rule) so
    # a validator cannot enter the set on other people's money.
    totals = delegated_totals(book)
    outgoing = delegated_out_totals(book)
    delegated_lookup = totals.get
    digest = hash_for_height(registry.SerializeToString(deterministic=True), height)
    book_digest = hash_for_height(book.SerializeToString(deterministic=True), height)
    cache = getattr(chain_manager, '_validator_cache', None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            chain_manager._validator_cache = cache
        except AttributeError:
            pass
    key = (int(height), digest, book_digest, int(min_stake), parent_hash.hex(),
           None if active_height is None else int(active_height))
    if key in cache:
        return cache[key]
    validators = to_validators(registry, chain_manager, height, min_stake=min_stake,
                               staked_lookup=staked_lookup,
                               active_height=active_height,
                               delegated_lookup=(lambda address: int(delegated_lookup(bytes(address)) or 0)),
                               delegated_out_lookup=(
                                   lambda address: int(outgoing.get(bytes(address)) or 0)))
    cache[key] = validators
    while len(cache) > 64:
        cache.pop(next(iter(cache)))
    return validators


def cutover_shortfall(chain_manager, height: int, parent_hash: bytes = b'',
                      min_stake: int = None) -> list:
    """Active validators below the own-stake floor at a parent state.

    Returns ``[(key_id, address, own_stake), ...]`` for the registry and stakes
    at ``height - 1`` (or at ``parent_hash`` when supplied). Own stake is the
    staked balance minus any stake delegated out, the same rule used by
    ``validator_registry.to_validators``. An operator can use this before
    ``MIN_STAKE_100K_ACTIVATION_HEIGHT`` to verify that every live validator has
    topped up to 100,000 QSC; the activation itself stays a hard cutover when
    the list is empty.
    """
    from qsc.core.delegation import delegated_out_totals
    from qsc.core.validator_registry import entry_is_active
    floor = int(min_stake if min_stake is not None else min_stake_at(height))
    parent_hash = bytes(parent_hash or b'')
    lookup_height = max(0, int(height) - 1)
    if parent_hash:
        parent = chain_manager.get_block(parent_hash)
        if parent is not None:
            lookup_height = int(parent.block_number)
        registry = chain_manager.get_validator_registry_at_hash(parent_hash)
        staked_lookup = (lambda address:
                         chain_manager.get_staked_balance_at_hash(parent_hash, address))
        book = chain_manager.get_delegation_book_at_hash(parent_hash)
    else:
        registry = chain_manager.get_validator_registry_at(lookup_height)
        staked_lookup = (lambda address:
                         chain_manager.get_staked_balance_at(lookup_height, address))
        book = chain_manager.get_delegation_book_at(lookup_height)
    try:
        outgoing = delegated_out_totals(book)
    except Exception:
        outgoing = {}
    subtract_delegated = int(height) >= int(DELEGATED_WEIGHT_ACTIVATION_HEIGHT)
    short = []
    for entry in getattr(registry, 'entries', []) or []:
        if not entry_is_active(entry, lookup_height):
            continue
        address = bytes(entry.address)
        try:
            stake = int(staked_lookup(address) or 0)
        except Exception:
            stake = 0
        if subtract_delegated:
            stake = max(0, stake - int(outgoing.get(address, 0) or 0))
        if stake < floor:
            short.append((str(entry.key_id), address, stake))
    return sorted(short, key=lambda item: item[0])


def proposal_round(blockheader) -> int:
    """Round claimed by a block header, or 0 where the rule does not apply.

    Accepts either the ``BlockHeader`` wrapper or the protobuf header.
    """
    height = int(getattr(blockheader, 'block_number', 0) or 0)
    if height < PROPOSAL_ROUND_ACTIVATION_HEIGHT:
        return 0
    round_number = getattr(blockheader, 'round_number', None)
    if round_number is None:
        round_number = getattr(blockheader, 'round', 0)
    try:
        round_number = int(round_number or 0)
    except (TypeError, ValueError):
        return -1
    if round_number < 0 or round_number > MAX_PROPOSAL_ROUND:
        return -1
    return round_number


def proposer_for(chain_manager, height: int, parent_hash: bytes = b'',
                 round_number: int = 0, epoch_seed: bytes = None):
    """Stake-weighted proposer for ``height`` using the registry at its parent.

    Validators below ``MIN_STAKE`` are not eligible: registering a key is free,
    but consensus power requires an actual bond. Selection is deterministic
    (key_id order) and weighted by stake, so an attacker cannot take turns with
    a zero-stake identity.

    ``parent_hash`` also selects the state the validator set is read from, so a
    side-branch block is judged against *its* parent rather than whatever block
    happens to be canonical at the previous height.
    """
    height = int(height)
    parent_hash = bytes(parent_hash or b'')
    lookup_height = max(0, height - 1)
    if parent_hash:
        parent = chain_manager.get_block(parent_hash)
        if parent is not None:
            lookup_height = parent.block_number
    validators = validators_from_registry(chain_manager, lookup_height,
                                          min_stake=eligibility_min_stake_at(height),
                                          parent_hash=parent_hash,
                                          active_height=height)
    if not validators:
        return None
    if epoch_seed is None:
        epoch_seed = epoch_seed_for(chain_manager, height, parent_hash)
    return select_proposer(validators, height, parent_hash,
                           epoch_seed=epoch_seed,
                           round_number=round_number)


def missed_proposals(chain_manager, address: bytes,
                     window: int = LIVENESS_WINDOW_BLOCKS,
                     tip_hash: bytes = b'') -> int:
    """Count heights where ``address`` was the round-0 proposer and missed.

    A height counts when the block at that height was signed in a later round
    than the one ``address`` held. The comparison is derived from the header and
    the parent's registry, so every node computes the same number from the same
    chain and nothing has to be committed or reverted on a reorg.

    Only heights that were actually missed need a proposer recomputation, so the
    common case (an online validator) costs a walk over headers and nothing else.
    """
    address = bytes(address)
    window = max(1, int(window))
    try:
        block = (chain_manager.get_block(bytes(tip_hash)) if tip_hash
                 else chain_manager.last_block)
    except Exception:
        return 0
    if block is None:
        return 0
    misses = 0
    checked = 0
    while block is not None and checked < window:
        height = int(block.block_number)
        if height >= PROPOSAL_ROUND_ACTIVATION_HEIGHT:
            try:
                round_number = proposal_round(block.blockheader)
            except Exception:
                round_number = 0
            if round_number > 0:
                try:
                    selected = proposer_for(chain_manager, height,
                                            block.prev_headerhash, 0)
                except Exception:
                    selected = None
                if selected is not None and bytes(selected.address) == address:
                    misses += 1
        checked += 1
        if height <= 0:
            break
        try:
            block = chain_manager.get_block(bytes(block.prev_headerhash))
        except Exception:
            break
    return misses


def live_stake_weights(chain_manager, height: int, weights: Mapping[str, int],
                        window: int = LIVE_WINDOW_BLOCKS, tip_hash: bytes = b''):
    """Weights restricted to validators that proposed a block recently.

    Liveness is read from the header chain, so every node computes the same
    set from the same blocks: a bonded validator that is online is selected and
    proposes inside ``window`` heights with overwhelming probability, while one
    whose machine is down never does. Votes are not used because they are not
    part of the chain and different nodes would count different signers.

    ``tip_hash`` names the block at ``height - 1`` and walks that branch back
    through the window instead of the canonical chain by number. Certificate
    validation passes the parent's parent this way so a side branch judges its
    own proposers and registry. The walk has to reach ``height - window`` on
    the branch; a branch that does not is treated as having no live set.

    Returns ``None`` -- meaning "keep the full bonded set" -- before the
    activation height, while the window is still short of history, and whenever
    fewer than two bonded validators are live: a stalled or freshly started
    chain must not shrink its denominator to nothing.
    """
    if not weights:
        return None
    height = int(height)
    if height < LIVE_SET_ACTIVATION_HEIGHT:
        return None
    start = height - int(window)
    if start < 0:
        return None
    tip_hash = bytes(tip_hash or b'')
    try:
        if tip_hash:
            registry = chain_manager.get_validator_registry_at_hash(tip_hash)
        else:
            registry = chain_manager.get_validator_registry_at(max(0, height - 1))
        entries = list(getattr(registry, 'entries', []))
    except Exception:
        return None
    by_public_key = {}
    for entry in entries:
        key_id = str(getattr(entry, 'key_id', '') or '')
        public_key = getattr(entry, 'public_key', b'')
        try:
            public_key = (bytes.fromhex(public_key) if isinstance(public_key, str)
                          else bytes(public_key))
        except (TypeError, ValueError):
            continue
        if key_id and public_key:
            by_public_key[public_key] = key_id
    if not by_public_key:
        return None
    live = set()
    if tip_hash:
        try:
            block = chain_manager.get_block(tip_hash)
        except Exception:
            block = None
        if block is None or int(getattr(block, 'block_number', -1)) != height - 1:
            return None
        checked = 0
        while block is not None and checked < int(window):
            try:
                proposer = bytes(block.blockheader.proposer_public_key)
            except Exception:
                proposer = b''
            key_id = by_public_key.get(proposer)
            if key_id:
                live.add(key_id)
            checked += 1
            if int(block.block_number) <= start:
                break
            try:
                block = chain_manager.get_block(bytes(block.prev_headerhash))
            except Exception:
                block = None
        if checked < int(window) and (block is None or
                                      int(block.block_number) > start):
            return None
    else:
        for block_number in range(start, height):
            block = chain_manager.get_block_by_number(block_number)
            if block is None:
                continue
            try:
                proposer = bytes(block.blockheader.proposer_public_key)
            except Exception:
                continue
            key_id = by_public_key.get(proposer)
            if key_id:
                live.add(key_id)
    filtered = {key_id: stake for key_id, stake in weights.items() if key_id in live}
    if len(filtered) < 2 or sum(filtered.values()) <= 0:
        return None
    return filtered


def total_stake(validators: Iterable[Validator]) -> int:
    return sum(validator.stake for validator in validators)


def threshold_stake(validators: Iterable[Validator]) -> int:
    total = total_stake(validators)
    return (2 * total + 2) // 3 if total else 0


def epoch_seed_for(chain_manager, height: int, parent_hash: bytes = b'') -> bytes:
    """Committed randomness for the proposer draw at ``height``.

    Returns a hash of the block at the last epoch boundary at least
    ``EPOCH_SEED_DELAY`` blocks below ``height``, read along the branch the block
    is being built on. Because the seed anchor is buried that deep and is fixed
    by the height alone, no proposer can vary it by choosing among candidate
    parents: the ancestor it commits to is identical no matter which parent they
    pick. Before the activation height it returns ``b''`` so selection keeps
    reproducing history exactly.
    """
    height = int(height)
    if height < HARDENING_ACTIVATION_HEIGHT:
        return b''
    anchor_height = ((height - EPOCH_SEED_DELAY) // EPOCH_LENGTH) * EPOCH_LENGTH
    if anchor_height < 0:
        return b''
    cache = getattr(chain_manager, '_epoch_seed_cache', None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            chain_manager._epoch_seed_cache = cache
        except AttributeError:
            pass
    block = None
    parent_hash = bytes(parent_hash or b'')
    if parent_hash:
        try:
            block = chain_manager.get_block(parent_hash)
        except Exception:
            block = None
        steps = 0
        # The walk can be up to EPOCH_LENGTH + EPOCH_SEED_DELAY long, so a
        # limit of EPOCH_LENGTH cut it short near the start of an epoch. Below
        # the fork the old limit and the canonical fallback stay, so an older
        # block keeps the proposer it had.
        new_rule = int(height) >= int(AUDIT_FIX_ACTIVATION_HEIGHT)
        limit = int(EPOCH_LENGTH) + (int(EPOCH_SEED_DELAY) if new_rule else 0)
        while block is not None and block.block_number > anchor_height and steps < limit:
            try:
                block = chain_manager.get_block(block.prev_headerhash)
            except Exception:
                block = None
            steps += 1
        if block is None or int(block.block_number) != anchor_height:
            if new_rule:
                # The anchor is fixed by the height alone. If the branch cannot
                # reach it, do not judge that branch by the canonical chain's
                # seed: two nodes would then disagree about the proposer.
                return b''
            block = None
    if block is None:
        try:
            block = chain_manager.get_block_by_number(anchor_height)
        except Exception:
            block = None
    if block is None:
        return b''
    headerhash = bytes(block.headerhash)
    key = (anchor_height, headerhash)
    if key not in cache:
        cache[key] = hash_for_height(
            EPOCH_SEED_DOMAIN + anchor_height.to_bytes(8, 'big') + headerhash,
            anchor_height)
        while len(cache) > 64:
            cache.pop(next(iter(cache)))
    return cache[key]


def median_time_past(chain_manager, parent_block, window: int = 11):
    """Median timestamp of the last ``window`` headers up to the parent.

    A timestamp below this is not something an honest clock produces, and it
    stops a proposer from walking the clock backwards to make a block look older
    than its ancestors (which also removes timestamp grinding from the proposer
    draw). Returns ``None`` when history is too short to be meaningful.
    """
    if parent_block is None:
        return None
    times = []
    block = parent_block
    while block is not None and len(times) < int(window):
        times.append(int(block.timestamp))
        if int(block.block_number) == 0:
            break
        try:
            block = chain_manager.get_block(block.prev_headerhash)
        except Exception:
            block = None
    if len(times) < int(window):
        return None
    times.sort()
    return times[len(times) // 2]


def select_proposer(validators: Iterable[Validator], height: int,
                    parent_hash: bytes, epoch_seed: bytes = b'',
                    round_number: int = 0) -> Validator:
    """Select a proposer with probability proportional to active stake.

    When an ``epoch_seed`` is supplied the draw no longer reads the parent hash:
    that is what makes the selection ungrindable, at the cost of every fork at a
    height sharing one proposer (which is also what a slot means). Without a
    seed the historical draw is reproduced byte for byte.
    """
    ordered = sorted(validators, key=lambda validator: validator.key_id)
    total = total_stake(ordered)
    if not ordered or total <= 0:
        raise ValueError('no active validators')
    seed = PROPOSER_DOMAIN + bytes(epoch_seed) + int(height).to_bytes(8, 'big')
    if not epoch_seed:
        seed += bytes(parent_hash)
    if int(round_number):
        # Only appended for later rounds: round 0 must keep selecting exactly
        # the validator it selected before this rule existed.
        seed += int(round_number).to_bytes(4, 'big')
    for validator in ordered:
        seed += validator.key_id.encode() + validator.stake.to_bytes(16, 'big')
    draw = int.from_bytes(hash_for_height(seed, height), 'big') % total
    cumulative = 0
    for validator in ordered:
        cumulative += validator.stake
        if draw < cumulative:
            return validator
    return ordered[-1]


def signed_stake(validators: Iterable[Validator], signers: Iterable[str]) -> int:
    signer_set = set(signers)
    return sum(validator.stake for validator in validators
               if validator.key_id in signer_set)


def has_stake_quorum(validators: Iterable[Validator], signers: Iterable[str]) -> bool:
    validators = list(validators)
    return signed_stake(validators, signers) >= threshold_stake(validators)


PROPOSER_SIGNING_DOMAIN = b'QSC-POS-PROPOSER-V1'


def proposer_message(chain_id: bytes, header_hash: bytes, round_number: int = 0) -> bytes:
    """Proposer signature payload.

    The header hash commits the round itself, so the suffix below is a second
    binding rather than the only one: a signature cannot be presented under a
    different round even if a header hash were ever reused. Round 0 appends
    nothing, so the shortest payload is the plain ``domain || chain_id || hash``.
    """
    message = PROPOSER_SIGNING_DOMAIN + bytes(chain_id) + bytes(header_hash)
    if int(round_number):
        message += int(round_number).to_bytes(4, 'big')
    return message


def _verify_signature(algorithm: str, public_key: bytes, message: bytes,
                      signature: bytes, policy_record=None, height=None) -> bool:
    """Verify one consensus-role signature.

    ``policy_record`` retires the scheme for consensus as well as for
    transactions: a signature under a disabled algorithm fails here, which is
    what stops a validator whose key uses a retired scheme from proposing or
    attesting. ``None`` means the caller has no record to judge with and keeps
    the algorithm enabled (see ``policy.is_scheme_disabled``).
    """
    from qsc.core import policy

    if not slhdsa.scheme_active(algorithm, height):
        return False
    if policy.is_scheme_disabled(policy_record, algorithm, height):
        return False
    try:
        if algorithm == 'ed25519':
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(bytes(public_key)).verify(
                bytes(signature), bytes(message))
            return True
        if algorithm in slhdsa.SCHEMES:
            return bool(slhdsa.SCHEMES[algorithm].verify(bytes(public_key), bytes(message),
                                                         bytes(signature)))
    except Exception:
        return False
    return False


def load_signing_key(path: str) -> dict:
    import json
    import os
    if os.name != 'nt' and os.stat(path).st_mode & 0o077:
        raise ValueError('proposer key file must not be group/other readable')
    with open(path) as key_file:
        data = json.load(key_file)
    algorithm = data.get('algorithm')
    if algorithm not in slhdsa.SUPPORTED_ALGORITHMS:
        raise ValueError('unsupported proposer algorithm')
    return {
        'algorithm': algorithm,
        'public_key': bytes.fromhex(data['public_key']),
        'secret_key': bytes.fromhex(data['secret_key']),
    }


def sign_header(key: dict, header_hash: bytes, chain_id: bytes,
                round_number: int = 0) -> bytes:
    message = proposer_message(chain_id, header_hash, round_number)
    if key['algorithm'] == 'ed25519':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(key['secret_key']).sign(message)
    return bytes(slhdsa.SCHEMES[key['algorithm']].sign(key['secret_key'], message))


def verify_header(public_key: bytes, algorithm: str, header_hash: bytes,
                  signature: bytes, chain_id: bytes, round_number: int = 0,
                  policy_record=None, height=None) -> bool:
    return _verify_signature(algorithm, public_key,
                             proposer_message(chain_id, header_hash, round_number),
                             signature, policy_record, height)


ATTESTATION_DOMAIN = b'QSC-POS-ATTESTATION-V1'


def attestation_message(chain_id: bytes, height: int, header_hash: bytes) -> bytes:
    return ATTESTATION_DOMAIN + bytes(chain_id) + int(height).to_bytes(8, 'big') + bytes(header_hash)


def sign_attestation(key: dict, height: int, header_hash: bytes, chain_id: bytes) -> bytes:
    message = attestation_message(chain_id, height, header_hash)
    if key['algorithm'] == 'ed25519':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(key['secret_key']).sign(message)
    return bytes(slhdsa.SCHEMES[key['algorithm']].sign(key['secret_key'], message))


def verify_attestation(public_key: bytes, algorithm: str, height: int,
                       header_hash: bytes, signature: bytes, chain_id: bytes,
                       policy_record=None) -> bool:
    return _verify_signature(algorithm, public_key,
                             attestation_message(chain_id, height, header_hash),
                             signature, policy_record, height)


class PoSState:
    """Stake-weighted justification, finalization and fork-choice state."""

    # Upper bound on remembered vote sets. Entries below the finalized height
    # are dropped as finality advances; the cap only matters when finality is
    # stalled, and it drops the oldest heights first.
    MAX_ATTESTATIONS = 4096

    def __init__(self):
        self.justified = (0, b'')
        self.finalized = (0, b'')
        self.justified_heights = {}
        self.latest_votes = {}
        self.attestations = {}
        # Keys touched since the last justification pass, and the stake total
        # that pass used. ``attempt_justify`` then revisits only those keys
        # instead of rescanning every vote ever seen (P-02).
        self._pending_keys = set()
        self._judged_total = None

    def add_attestation(self, validator: Validator, height: int, header_hash: bytes,
                        signature: bytes, public_key: bytes, algorithm: str,
                        chain_id: bytes, skip_verify: bool = False) -> bool:
        if not skip_verify and not verify_attestation(public_key, algorithm, height, header_hash,
                                                      signature, chain_id):
            return False
        previous = self.latest_votes.get(validator.key_id)
        if previous is not None:
            if previous[0] > height:
                return False
            if previous[0] == height and previous[1] != header_hash:
                return False
        self.latest_votes[validator.key_id] = (height, header_hash)
        key = (height, header_hash)
        self.attestations.setdefault(key, set()).add(validator.key_id)
        self._pending_keys.add(key)
        return True

    def remove_attestations(self, key_id: str) -> None:
        """Drop every local attestation from ``key_id`` after equivocation.

        The key is banned locally, so its earlier votes must no longer count
        toward justification or fork choice. Justification already reached is
        not undone; only the mutable vote sets and the latest-vote map change.
        """
        self.latest_votes.pop(key_id, None)
        empty = []
        for key, signers in self.attestations.items():
            if key_id in signers:
                signers.discard(key_id)
                if not signers:
                    empty.append(key)
        for key in empty:
            del self.attestations[key]
            self._pending_keys.discard(key)

    def attempt_justify(self, validators: Mapping[str, Validator], chain_id: bytes = b''):
        """Justify every vote set that can now reach two thirds of the stake.

        Only vote sets that gained a signer since the last pass are scored. A
        pass over every set is still needed when the total stake changed: an
        older set can cross the threshold because the total fell, not because
        it gained a vote.
        """
        total = total_stake(validators.values())
        if total <= 0:
            return
        if total != self._judged_total:
            keys = [key for key in self.attestations if key[0] not in self.justified_heights]
            self._judged_total = total
        else:
            keys = [key for key in self._pending_keys
                    if key in self.attestations and key[0] not in self.justified_heights]
        self._pending_keys.clear()
        for height, header_hash in keys:
            signers = self.attestations.get((height, header_hash)) or ()
            stake = sum(int(validators[signer].stake) for signer in signers
                        if signer in validators)
            if stake * 3 >= total * 2:
                self.justified_heights[height] = header_hash
        if self.justified_heights:
            max_height = max(self.justified_heights)
            self.justified = (max_height, self.justified_heights[max_height])
            if max_height - 1 in self.justified_heights and max_height - 1 > self.finalized[0]:
                self.finalized = (max_height - 1, self.justified_heights[max_height - 1])
        self.prune_attestations()

    def prune_attestations(self):
        """Drop vote sets that can no longer change the result.

        Votes arrive over P2P, so without a drop the map grows with every
        height a peer sends. Nothing below the finalized height can justify or
        finalize again, and the cap keeps a stalled chain bounded too.
        """
        floor = int(self.finalized[0])
        for key in [key for key in self.attestations if key[0] < floor]:
            del self.attestations[key]
        self._pending_keys = {key for key in self._pending_keys if key in self.attestations}
        if len(self.attestations) > self.MAX_ATTESTATIONS:
            for key in sorted(self.attestations, key=lambda item: item[0])[:len(self.attestations)
                             - self.MAX_ATTESTATIONS]:
                del self.attestations[key]

    def stake_for(self, validators: Mapping[str, Validator], height: int,
                  header_hash: bytes) -> int:
        signers = self.attestations.get((height, header_hash), set())
        return signed_stake((validators.get(signer) for signer in signers
                             if signer in validators), signers)

    def head(self, validators: Mapping[str, Validator], blocks) -> bytes:
        """LMD-GHOST head over a ``{header_hash: parent_hash}`` block map."""
        return ghost_head(validators, blocks, self.latest_votes)


def ghost_head(validators: Mapping[str, Validator], blocks: Mapping,
               latest_votes: Mapping) -> bytes:
    """LMD-GHOST head over a ``{header_hash: parent_hash}`` block map.

    ``latest_votes`` maps a key id to ``(height, header_hash)``. Fork choice
    passes votes read from committed certificates there, so every node derives
    the same head from the same chain instead of from the votes it happened to
    receive.
    """
    blocks = dict(blocks)
    if not blocks:
        return b''
    scores = {}
    for validator in validators.values():
        vote = latest_votes.get(validator.key_id)
        if vote is None:
            continue
        node = bytes(vote[1])
        while node in blocks:
            scores[node] = scores.get(node, 0) + validator.stake
            node = blocks[node]
    # Start from the root of the map, not an arbitrary insertion-order key:
    # callers insert the canonical tip first, which has no children in the map
    # and would always win.
    roots = [candidate for candidate, parent in blocks.items() if parent not in blocks]
    if roots:
        head = max(roots, key=lambda candidate: (scores.get(candidate, 0), candidate))
    else:
        head = next(iter(blocks))
    while True:
        children = {child: scores.get(child, 0)
                    for child, parent in blocks.items() if parent == head}
        if not children:
            return head
        head = max(children, key=lambda child: (children.get(child, 0), child))


def split_reward(amount: int, attester_fraction: int = 0) -> tuple:
    """Split a block reward between the proposer and the attester pool.

    ``attester_fraction`` is expressed in basis points (0..10000).
    """
    fraction = max(0, min(10000, int(attester_fraction)))
    attesters = amount * fraction // 10000
    return amount - attesters, attesters


def distribute_attester_rewards(pool: int, validators: Mapping[str, Validator],
                                signers: Iterable[str]) -> dict:
    """Divide an attester reward pool by signed stake."""
    total = signed_stake((validators.get(signer) for signer in signers
                          if signer in validators), signers)
    if total <= 0:
        return {}
    return {signer: pool * validators[signer].stake // total
            for signer in signers if signer in validators}


ATTESTER_DRAW_DOMAIN = b'QSC-ATTESTER-DRAW-V1'


def attester_epoch_start(height: int) -> int:
    """First height of the attester draw epoch that holds ``height``."""
    return (int(height) // int(EPOCH_LENGTH)) * int(EPOCH_LENGTH)


def attester_eviction_window(height: int) -> int:
    """Index of the liveness window that holds ``height``."""
    return int(height) // int(ATTESTER_EVICTION_WINDOW_BLOCKS)


def attester_is_evictable(signed: int, missed: int) -> bool:
    """Whether a drawn attester missed enough of its slots to be removed.

    ``signed`` and ``missed`` are the counters of one window. A key is judged
    only after ``ATTESTER_EVICTION_MIN_SLOTS`` drawn slots, so a key that was
    rarely drawn is not removed on one bad block.
    """
    signed = max(0, int(signed))
    missed = max(0, int(missed))
    total = signed + missed
    if total < int(ATTESTER_EVICTION_MIN_SLOTS):
        return False
    return missed * 10000 >= total * int(ATTESTER_EVICTION_MISS_BPS)


def attester_committee(key_ids: Iterable[str], seed: bytes,
                       size: int = None, height=None) -> set:
    """The attesters drawn to sign and earn in one epoch.

    A pure function of the committed epoch seed and the active key ids, so
    every node draws the same keys from a tier that holds up to
    ``MAX_FREE_ATTESTERS``. Each key is ranked by
    ``H(domain + seed + key_id)``, which the seed fixes an epoch ahead, and
    every key has the same chance. A tier smaller than ``size`` gives every key
    a place.
    """
    if size is None:
        size = int(ATTESTER_COMMITTEE_SIZE)
    if int(size) <= 0:
        return set()
    seed = bytes(seed or b'')
    ranked = []
    for key_id in key_ids:
        key_id = str(key_id or '')
        if not key_id:
            continue
        ranked.append((hash_for_height(ATTESTER_DRAW_DOMAIN + seed + key_id.encode(), height),
                       key_id))
    ranked.sort()
    return {key_id for _, key_id in ranked[:int(size)]}


def attester_only_split(pool: int) -> tuple:
    """Divide the attester pool into its bonded and its unstaked part.

    Returns ``(bonded_pool, attester_slice)``. The bonded part keeps the
    existing stake-weighted split. Callers pay the full pool to the bonded set
    when no attester signed from ``PARAMETER_FIX_ACTIVATION_HEIGHT``.
    """
    pool = max(0, int(pool))
    attester_slice = pool * int(ATTESTER_ONLY_SHARE_BPS) // 10000
    return pool - attester_slice, attester_slice


def attester_only_distribution(addresses: Iterable[bytes], amount: int,
                               seen: Iterable[bytes] = (), pending_lookup=None,
                               min_stake: int = None, height: int = None) -> list:
    """Equal split of the attester slice over the signers of one certificate.

    Returns ``[(address, share, payout, stake), ...]`` sorted by address, in the
    same shape as ``attester_distribution``. Below
    ``ATTESTER_REWARD_ACTIVATION_HEIGHT`` an attester share goes into the
    pending pool and auto-stakes in one block once it reaches ``min_stake``, so
    a key could become a proposer with no capital of its own. From that height
    the share is paid to the spendable balance instead: the key must stake on
    purpose, and an attester reward alone never makes it a proposer. Dust from
    the division is not paid here; the caller credits it to the proposer.

    ``pending_lookup(address)`` reads the pool from the parent's committed
    state, so a validating node derives the same ``stake`` as the proposer.
    ``seen`` holds addresses already paid by the same coinbase (the bonded
    split), so one address cannot be paid twice.
    """
    if min_stake is None:
        if height is None:
            raise ValueError('height or min_stake is required')
        min_stake = min_stake_at(height)
    amount = max(0, int(amount))
    if amount <= 0:
        return []
    taken = {bytes(address) for address in seen}
    unique = []
    for address in sorted({bytes(address) for address in addresses or []}):
        if address in taken:
            continue
        taken.add(address)
        unique.append(address)
    if not unique:
        return []
    share = amount // len(unique)
    if share <= 0:
        return []
    entries = []
    for address in unique:
        pending = 0
        if pending_lookup is not None:
            try:
                pending = int(pending_lookup(address) or 0)
            except Exception:
                pending = 0
        if height is not None and int(height) >= ATTESTER_REWARD_ACTIVATION_HEIGHT:
            payout, stake = int(share), 0
        else:
            payout, stake = reward_allocation(0, pending, share, min_stake)
        entries.append((address, share, int(payout), int(stake)))
    return entries


def attester_distribution(validators: Iterable[Validator], pool: int,
                          pending_lookup, min_stake: int = None,
                          delegators_lookup=None,
                          commission_bps: int = 0,
                          height: int = None) -> list:
    """Deterministic split of the attester pool over the bonded validator set.

    The distribution is a pure function of committed parent state (registry,
    stake and pending rewards), so a validating node can recompute it exactly
    and reject a coinbase that pays a different split. Voting records are
    deliberately not consulted: they are local P2P state, not chain state, and
    a reward rule that depends on them cannot be validated by peers.

    ``delegators_lookup(address)`` supplies the stake delegated to a validator
    at the parent's committed state. When it does, the validator's share is
    split into a protocol commission it keeps and pro-rata payments to its
    delegators, emitted as further entries. Every entry's ``amount`` still adds
    up to the validator's share, so the proposer credit is unchanged.

    Returns ``[(address, amount, payout, stake), ...]`` sorted by address.
    """
    if min_stake is None:
        if height is None:
            raise ValueError('height or min_stake is required')
        min_stake = min_stake_at(height)
    pool = int(pool)
    active = sorted((validator for validator in validators
                     if int(validator.stake) >= int(min_stake) and int(validator.stake) > 0),
                    key=lambda validator: bytes(validator.address))
    total = sum(int(validator.stake) for validator in active)
    if pool <= 0 or total <= 0:
        return []
    distribution = []
    for validator in active:
        share = pool * int(validator.stake) // total
        if share <= 0:
            continue
        # Delegated stake earned part of this share, so part of it is paid to
        # the delegators. Rounding dust stays with the validator, which keeps
        # the split a closed sum: no coin is minted or dropped by the division.
        credit = int(share)
        delegators = []
        if delegators_lookup is not None and int(commission_bps) > 0:
            try:
                delegators = list(delegators_lookup(validator.address) or [])
            except Exception:
                delegators = []
        if delegators:
            delegated_total = sum(int(amount) for _, amount in delegators)
            # Only the share earned by delegated weight is passed on. The
            # validator keeps the share earned by its own stake plus its
            # commission on the delegated part. The correct split starts at
            # the audit follow-up height; older blocks keep the historical
            # split so replaying history still validates.
            split_share = int(share)
            if height is not None and int(height) >= int(AUDIT_FOLLOWUP_ACTIVATION_HEIGHT):
                own_weight = getattr(validator, 'own_stake', None)
                if own_weight is None:
                    own_weight = int(validator.stake)
                total_weight = max(1, int(validator.stake))
                delegated_weight_part = max(0, total_weight - int(own_weight))
                split_share = int(share) * delegated_weight_part // total_weight
            remainder = split_share * (10000 - int(commission_bps)) // 10000
            paid = 0
            if delegated_total > 0 and remainder > 0:
                for delegator, amount in sorted(delegators,
                                                key=lambda pair: bytes(pair[0])):
                    part = remainder * int(amount) // delegated_total
                    if part <= 0:
                        continue
                    distribution.append((bytes(delegator), part, part, 0))
                    paid += part
            credit = int(share) - paid
        payout, stake = reward_allocation(validator.stake,
                                          pending_lookup(validator.address),
                                          credit, min_stake)
        distribution.append((bytes(validator.address), credit, int(payout), int(stake)))
    return distribution


def reward_allocation(staked: int, pending: int, credit: int, min_stake: int) -> tuple:
    """Return ``(payout, stake)`` for a reward credit under two-mode PoS.

    Mode 1 (``staked >= min_stake``): the reward is paid to the spendable
    balance immediately (``payout == credit``).

    Mode 2 (``staked < min_stake``): the reward accumulates in the pending pool;
    once the pending pool reaches ``min_stake`` it is auto-staked in full
    (``stake == pending + credit``), otherwise nothing is paid out yet.
    """
    if int(staked) >= int(min_stake):
        return int(credit), 0
    total = int(pending) + int(credit)
    if total >= int(min_stake):
        return 0, total
    return 0, 0


def apply_slash(validators: Mapping[str, Validator], offender: str,
                penalty_fraction: int = 10000) -> dict:
    """Return a validator map with one validator's stake reduced."""
    fraction = max(0, min(10000, int(penalty_fraction)))
    updated = dict(validators)
    validator = updated.get(offender)
    if validator is not None:
        new_stake = validator.stake - (validator.stake * fraction // 10000)
        updated[offender] = Validator(validator.key_id, validator.address,
                                      max(0, new_stake))
    return updated
