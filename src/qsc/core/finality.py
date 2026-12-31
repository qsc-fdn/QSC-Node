# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Static-keyring finality attestations (phase 1).

Validators are the trusted keys in the network-manifest keyring. A validator
signs ``(height, headerhash)``; when valid votes from at least two thirds of the
keyring are seen for a mainchain block, its height becomes final. Bonded stake
and slashing are intentionally out of scope for this phase: the signer set is
the already-trusted manifest keyring, and votes are advisory attestations that
are checked against the local chain before finalization.
"""
import bisect
import json
import os
import struct
import time
from collections import OrderedDict

from google.protobuf.message import DecodeError

from qsc.core import chainid, delegation
from qsc.core.misc import logger, ntp
from qsc.crypto import slhdsa
from qsc.core import pos
from qsc.crypto.misc import address_from_pk, hash_for_height, keccak512
from qsc.generated import qsc_pb2, qsclegacy_pb2

DOMAIN = b'QSC-FINALITY-VOTE-V1'
PREVOTE_DOMAIN = b'QSC-FINALITY-PREVOTE-V1'
PRECOMMIT_PHASE = 0
PREVOTE_PHASE = 1
FINALITY_VOTE_WINDOW = 100
MAX_PREVOTE_ROUND_SLACK = 4
MAX_PENDING_VOTES = 8192
MAX_SEEN_VOTES = 8192
_PREVOTE_ROUND_REJECTED = object()
MAX_STAKE_CACHE = 256


class FinalityError(Exception):
    pass


def vote_message(chain_id: bytes, height: int, headerhash: bytes) -> bytes:
    return (DOMAIN + bytes(chain_id) + struct.pack('>Q', int(height)) + bytes(headerhash))


def vote_bytes(height: int, headerhash: bytes) -> bytes:
    """Bytes a vote for ``height`` signs with the chain ID active there."""
    return vote_message(chainid.signing_chain_id(height), height, headerhash)


def prevote_message(chain_id: bytes, height: int, round_number: int,
                    headerhash: bytes) -> bytes:
    return (PREVOTE_DOMAIN + bytes(chain_id) + struct.pack('>Q', int(height)) +
            struct.pack('>Q', int(round_number)) + bytes(headerhash))


def prevote_bytes(height: int, round_number: int, headerhash: bytes) -> bytes:
    return prevote_message(chainid.signing_chain_id(height), height,
                           round_number, headerhash)


def vote_rounds_active(height) -> bool:
    """Whether finality uses prevote/precommit rounds at ``height``."""
    try:
        return int(height) >= int(pos.VOTE_ROUNDS_ACTIVATION_HEIGHT)
    except (TypeError, ValueError):
        return True


def split_fix_active(height) -> bool:
    """Whether finality split fixes apply at ``height``."""
    try:
        return int(height) >= int(pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT)
    except (TypeError, ValueError):
        return False


def dual_precommit_recovery_active(height) -> bool:
    """Legacy [10950, FINALITY_V2) dual-precommit split recovery window.

    Retained strictly so historical blocks in [10950, 11500) replay under the
    same rules live mainnet ran. From ``FINALITY_V2_ACTIVATION_HEIGHT`` onward
    finality enforces strict one-precommit-per-height safety again.
    """
    try:
        h = int(height)
        return (int(pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT) <= h
                < int(pos.FINALITY_V2_ACTIVATION_HEIGHT))
    except (TypeError, ValueError):
        return False


def quorum_threshold(keyring: dict) -> int:
    count = len(keyring or {})
    if count == 0:
        return 0
    return max(1, (2 * count + 2) // 3)


COMMITTEE_DOMAIN = b'QSC-FINALITY-COMMITTEE-V2'
COMMITTEE_SLOT_DOMAIN = b'QSC-FINALITY-COMMITTEE-SLOT-V1'


def committee_applies(keyring: dict, height: int, weights: dict = None) -> bool:
    """Whether ``height`` certifies with a bounded committee rather than the set.

    The count is the bonded set, not the registry: an unstaked attester takes no
    committee slot, so it must not push the chain into bounded certification
    either.
    """
    count = len(keyring or {}) if weights is None else len(weights or {})
    return (int(height) >= int(pos.CERTIFICATE_ACTIVATION_HEIGHT) and
            count > int(pos.CERTIFICATE_COMMITTEE_THRESHOLD))


def committee_draws(keyring: dict, weights: dict, height: int, seed_hash: bytes,
                    slots: int = None):
    """Slots each validator holds in the committee certifying ``height``.

    A certificate carries one full signature per signer, so its size is linear
    in the validator set and every block repeats it. Above
    ``pos.CERTIFICATE_COMMITTEE_THRESHOLD`` registered validators, the right to
    certify a height is decided by a deterministic draw of
    ``pos.CERTIFICATE_COMMITTEE_SIZE`` slots among the bonded validators, seeded
    by the height and the hash the certified block builds on: every node derives
    the same committee from the same committed state without exchanging
    anything.

    The seed must not be the hash of the block being certified. Its proposer
    picks that hash (the timestamp, and one of its own transactions in the state
    root), so it could retry until the draw favours it: at half the stake a
    single draw almost never reaches two thirds of the slots, but thousands of
    tries make it likely and cost only fees. The ancestor hash is fixed before
    the certified block is proposed, so the proposer cannot choose it.

    Draws are weighted by stake and the quorum is counted in slots, so a
    validator's influence is its stake and nothing else. A count-based sample
    would be sybil-able: stake split across many minimum-bond keys would take
    most of the committee while holding a minority of the coin.

    Returns ``{key_id: slots}``, or ``None`` when the whole keyring is eligible
    and callers must use the unbounded rule.
    """
    keyring = keyring or {}
    if not committee_applies(keyring, height, weights):
        return None
    seed_hash = bytes(seed_hash)
    expected_seed_len = 64 if int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
    if len(seed_hash) != expected_seed_len:
        raise FinalityError('committee seed hash must be %d bytes' % expected_seed_len)
    weights = {str(key_id): int(stake) for key_id, stake in (weights or {}).items()
               if int(stake) > 0 and str(key_id) in keyring}
    if not weights:
        return None
    if slots is None:
        slots = int(pos.CERTIFICATE_COMMITTEE_SIZE)
    seed = hash_for_height(COMMITTEE_DOMAIN + struct.pack('>Q', int(height))
                           + bytes(seed_hash), height)
    ordered = sorted(weights)
    cumulative = []
    running = 0
    for key_id in ordered:
        running += weights[key_id]
        cumulative.append(running)
    total = running
    counts = {}
    for index in range(int(slots)):
        draw = int.from_bytes(
            hash_for_height(COMMITTEE_SLOT_DOMAIN + seed + struct.pack('>I', index), height),
            'big') % total
        key_id = ordered[bisect.bisect_right(cumulative, draw)]
        counts[key_id] = counts.get(key_id, 0) + 1
    return counts


def committee_threshold(committee: dict) -> int:
    """Slots that must sign, out of the slots drawn for this height."""
    return (2 * sum(int(v) for v in (committee or {}).values()) + 2) // 3


def committee_signed(committee: dict, signers) -> int:
    """Slots covered by ``signers``; ids outside the committee count for none."""
    return sum(int(committee.get(str(key_id), 0)) for key_id in (signers or ()))


def _verify_one(algorithm: str, public_key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        if algorithm == 'ed25519':
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        if algorithm in slhdsa.SCHEMES:
            return bool(slhdsa.SCHEMES[algorithm].verify(public_key, message, signature))
    except Exception:
        return False
    return False


def verify_vote_signature(public_key: bytes, algorithm: str, height: int,
                          headerhash: bytes, signature: bytes,
                          policy_record=None, phase: int = PRECOMMIT_PHASE,
                          round_number: int = 0) -> bool:
    """Verify a vote signature against every chain ID valid at ``height``.

    Only the derived ID is accepted once the chain-ID fork height is reached;
    the legacy constant is still accepted for pre-fork history. ``policy_record``
    retires a scheme from voting too; ``None`` means no record to judge with.
    """
    from qsc.core import policy

    if not slhdsa.scheme_active(algorithm, height):
        return False
    if policy.is_scheme_disabled(policy_record, algorithm, height):
        return False
    if int(phase) == PREVOTE_PHASE:
        message_for = lambda chain_id: prevote_message(
            chain_id, height, int(round_number), headerhash)
    elif int(phase) == PRECOMMIT_PHASE:
        message_for = lambda chain_id: vote_message(chain_id, height, headerhash)
    else:
        return False
    for chain_id in chainid.verification_chain_ids(height):
        if _verify_one(algorithm, bytes(public_key),
                       message_for(chain_id), bytes(signature)):
            return True
    return False


def verify_vote(vote: qsclegacy_pb2.FinalityVote, keyring: dict, policy_record=None) -> bool:
    expected_len = 64 if int(vote.height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
    phase = int(getattr(vote, 'phase', PRECOMMIT_PHASE) or 0)
    round_number = int(getattr(vote, 'round', 0) or 0)
    if phase not in (PRECOMMIT_PHASE, PREVOTE_PHASE):
        return False
    if len(bytes(vote.headerhash)) != expected_len or not vote.signature:
        return False
    entry = (keyring or {}).get(vote.key_id)
    if not isinstance(entry, dict):
        return False
    if entry.get('algorithm') != vote.algorithm:
        return False
    try:
        public_key = bytes.fromhex(entry.get('public_key', ''))
    except (TypeError, ValueError):
        return False
    return verify_vote_signature(public_key, vote.algorithm, vote.height,
                                 vote.headerhash, vote.signature,
                                 policy_record=policy_record,
                                 phase=phase, round_number=round_number)


def _sign_bytes(algorithm: str, secret_key: bytes, message: bytes) -> bytes:
    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(bytes(secret_key)).sign(message)
    if algorithm in slhdsa.SCHEMES:
        return bytes(slhdsa.SCHEMES[algorithm].sign(bytes(secret_key), message))
    raise FinalityError('unsupported algorithm: %s' % algorithm)


def make_vote(key_id: str, algorithm: str, secret_key: bytes, height: int,
              headerhash: bytes, round_number: int = 0):
    message = vote_bytes(height, headerhash)
    signature = _sign_bytes(algorithm, secret_key, message)
    return qsclegacy_pb2.FinalityVote(height=int(height),
                                      headerhash=bytes(headerhash),
                                      key_id=key_id,
                                      algorithm=algorithm,
                                      signature=bytes(signature),
                                      timestamp=int(time.time()),
                                      phase=PRECOMMIT_PHASE,
                                      round=int(round_number))


def make_prevote(key_id: str, algorithm: str, secret_key: bytes, height: int,
                 headerhash: bytes, round_number: int):
    message = prevote_bytes(height, round_number, headerhash)
    signature = _sign_bytes(algorithm, secret_key, message)
    return qsclegacy_pb2.FinalityVote(height=int(height),
                                      headerhash=bytes(headerhash),
                                      key_id=key_id,
                                      algorithm=algorithm,
                                      signature=bytes(signature),
                                      timestamp=int(time.time()),
                                      phase=PREVOTE_PHASE,
                                      round=int(round_number))


CERTIFICATE_DOMAIN = b'QSC-FINALITY-CERT-V1'
CERTIFICATE_VERSION = 1
MAX_CERTIFICATE_SIGNERS = 4096


def certificate_bytes(cert: dict) -> bytes:
    """Canonical encoding of a quorum certificate: sorted signers, no padding.

    The wire form is a ``FinalityCertificate`` protobuf behind a domain tag. The
    signer's algorithm is not carried: it is the registry entry for ``key_id``,
    which a verifier has to look up anyway to get the public key, so encoding it
    here would only create a second copy that can disagree.

    ``attesters`` (field 5) lists the unstaked signers. The field is written only
    when the list is not empty, so a certificate with no attester signature is
    byte-identical to one built before the attester tier existed.
    """
    message = qsc_pb2.FinalityCertificate(version=CERTIFICATE_VERSION,
                                          height=int(cert['height']),
                                          headerhash=bytes(cert['headerhash']))
    signers = sorted(cert.get('signers') or [], key=lambda entry: str(entry.get('key_id', '')))
    for entry in signers:
        message.signers.add(key_id=str(entry.get('key_id', '')).encode(),
                            signature=bytes(entry.get('signature', b'')))
    attesters = sorted(cert.get('attesters') or [],
                       key=lambda entry: str(entry.get('key_id', '')))
    for entry in attesters:
        message.attesters.add(key_id=str(entry.get('key_id', '')).encode(),
                              signature=bytes(entry.get('signature', b'')))
    return CERTIFICATE_DOMAIN + message.SerializeToString(deterministic=True)


def encode_certificate(cert: dict) -> bytes:
    """Wire form of a certificate, as committed in a block header."""
    return certificate_bytes(cert)


def decode_certificate(raw: bytes):
    """Parse the wire form of a certificate, or return ``None``.

    Strict: a missing domain tag, an unknown version, an empty or oversized
    signer list, or any encoding other than the canonical one is a malformed
    certificate, not something to be repaired. Rejecting non-canonical bytes
    keeps ``certificate_id`` a digest of the certificate rather than of one of
    its encodings.
    """
    try:
        raw = bytes(raw)
    except (TypeError, ValueError):
        return None
    if not raw.startswith(CERTIFICATE_DOMAIN):
        return None
    message = qsc_pb2.FinalityCertificate()
    try:
        message.ParseFromString(raw[len(CERTIFICATE_DOMAIN):])
    except DecodeError:
        return None
    headerhash = bytes(message.headerhash)
    expected_len = 64 if int(message.height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
    if int(message.version) != CERTIFICATE_VERSION or len(headerhash) != expected_len:
        return None
    if not message.signers or len(message.signers) > MAX_CERTIFICATE_SIGNERS:
        return None
    if len(raw) > int(pos.MAX_CERTIFICATE_BYTES):
        return None
    if len(message.attesters) > pos.MAX_ATTESTER_SIGNERS:
        return None
    signers = []
    for entry in message.signers:
        try:
            key_id = bytes(entry.key_id).decode('utf-8')
        except UnicodeDecodeError:
            return None
        if not key_id:
            return None
        signers.append({'key_id': key_id, 'signature': bytes(entry.signature)})
    attesters = []
    for entry in message.attesters:
        try:
            key_id = bytes(entry.key_id).decode('utf-8')
        except UnicodeDecodeError:
            return None
        if not key_id:
            return None
        attesters.append({'key_id': key_id, 'signature': bytes(entry.signature)})
    cert = {'height': int(message.height), 'headerhash': headerhash,
            'signers': signers}
    if attesters:
        cert['attesters'] = attesters
    if certificate_bytes(cert) != raw:
        return None
    return cert


def certificate_size(cert: dict) -> int:
    """Wire size of the certificate in bytes."""
    return len(certificate_bytes(cert))


def certificate_id(cert: dict) -> str:
    """Stable digest over the canonical encoding."""
    return hash_for_height(certificate_bytes(cert), cert.get('height')).hex()


def build_certificate(height: int, headerhash: bytes, votes, keyring: dict,
                      verify: bool = True, committee: dict = None,
                      weights: dict = None,
                      attester_set: set = None) -> dict:
    """Collect valid votes for ``(height, headerhash)`` into a certificate.

    ``weights`` is the bonded stake of each key. With it, a signer below
    ``pos.MIN_STAKE`` is recorded in the attester list instead of the quorum
    list: it signed the same message, but its vote cannot count. Without it, or
    when a committee applies, every vote is a quorum vote, as before.

    ``attester_set`` is the draw for this block (``pos.attester_committee``). A
    vote from a free key outside the draw is left out: the block does not pay
    it, so listing it would grow the certificate for nothing.
    """
    height = int(height)
    headerhash = bytes(headerhash)
    expected_len = 64 if int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
    if len(headerhash) != expected_len:
        raise FinalityError('certificate header hash must be %d bytes' % expected_len)
    eligible = committee if committee is not None else keyring

    signers = {}
    attesters = {}
    for vote in votes:
        if int(getattr(vote, 'phase', PRECOMMIT_PHASE) or 0) != PRECOMMIT_PHASE:
            continue
        if int(getattr(vote, 'height', -1)) != height:
            continue
        if bytes(getattr(vote, 'headerhash', b'')) != headerhash:
            continue
        key_id = str(getattr(vote, 'key_id', ''))
        entry = (keyring or {}).get(key_id)
        if not isinstance(entry, dict) or entry.get('algorithm') != vote.algorithm:
            continue
        if key_id in signers or key_id in attesters:
            continue
        unstaked = (weights is not None
                    and int(weights.get(key_id, 0)) < int(pos.eligibility_min_stake_at(height)))
        # Drawn free attesters are sampled by attester_committee, not by the
        # bonded committee. Above CERTIFICATE_COMMITTEE_THRESHOLD they must
        # still be listed and paid; only non-committee bonded signers are left
        # out to keep the certificate bounded.
        if unstaked:
            if attester_set is not None and key_id not in attester_set:
                continue
        elif committee is not None and key_id not in eligible:
            continue
        if verify:
            try:
                public_key = bytes.fromhex(entry.get('public_key', ''))
            except (TypeError, ValueError):
                continue
            if not verify_vote_signature(public_key, vote.algorithm, height, headerhash,
                                         bytes(vote.signature)):
                continue
        record = {'key_id': key_id, 'signature': bytes(vote.signature)}
        if unstaked:
            # Zero weight: the vote is a signal, and the coinbase pays for it.
            # Only a key drawn for this block is paid, so only it is listed.
            if len(attesters) < int(pos.MAX_ATTESTER_SIGNERS):
                attesters[key_id] = record
            continue
        signers[key_id] = record
        if len(signers) >= MAX_CERTIFICATE_SIGNERS:
            break

    if not signers:
        raise FinalityError('certificate has no valid signers')
    cert = {'height': height, 'headerhash': headerhash,
            'signers': [signers[key_id] for key_id in sorted(signers)]}
    if attesters:
        cert['attesters'] = [attesters[key_id] for key_id in sorted(attesters)]
    if (height >= int(pos.PARAMETER_FIX_ACTIVATION_HEIGHT) and
            certificate_size(cert) > int(pos.MAX_CERTIFICATE_BYTES)):
        raise FinalityError('certificate exceeds size cap')
    return cert


def _quorum_reached(signer_count: int, signed_stake: int, threshold: int,
                    need_stake: int) -> bool:
    if need_stake:
        return signed_stake >= need_stake
    return signer_count >= int(threshold)


def verify_certificate(cert: dict, keyring: dict, stake_weights: dict = None,
                       threshold: int = None, early_exit: bool = False,
                       committee: dict = None, policy_record=None,
                       eligible_attesters=None, live_weights: dict = None) -> bool:
    """Verify a quorum certificate.

    By default every signer is checked. ``early_exit=True`` stops once a count
    or stake quorum is reached, which is only safe for locally built
    certificates: a certificate carrying invalid signatures after the quorum
    would otherwise verify.

    ``eligible_attesters`` is the set of key ids that may appear as unstaked
    signers at this height (registered, not slashed, not exited and below
    ``pos.MIN_STAKE``). The attester list never changes the quorum: it is
    checked for shape and signature only, so a free key cannot move finality.
    An empty set makes any attester entry invalid.

    ``live_weights`` is the reduced bonded set derived from recent proposers
    (``pos.live_stake_weights``). It may replace the denominator only under
    the same two rules local finalisation applies: the live signers reach two
    thirds of the live stake, and the signers still hold more than one third
    of the total bonded stake. Without it only the full bonded set qualifies.
    """
    try:
        height = int(cert['height'])
        headerhash = bytes(cert['headerhash'])
    except (KeyError, TypeError, ValueError):
        return False
    expected_len = 64 if height >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
    if len(headerhash) != expected_len:
        return False

    keyring = keyring or {}
    signers = cert.get('signers') or []
    if not signers or len(signers) > MAX_CERTIFICATE_SIGNERS:
        return False

    weights = {str(k): int(v) for k, v in (stake_weights or {}).items() if int(v) > 0}
    total_stake = sum(weights.values())
    need_stake = (2 * total_stake + 2) // 3 if total_stake else 0
    live = {}
    live_total = 0
    live_need = 0
    slots = dict(committee) if committee is not None else None
    if slots is not None:
        # The committee is already a stake-weighted sample, so its votes are
        # counted in drawn slots: a head count would let a validator split its
        # stake across many keys and outvote its real weight.
        weights = {}
        need_stake = 0
        threshold = committee_threshold(slots)
    else:
        if threshold is None:
            threshold = quorum_threshold(keyring)
        if total_stake > 0 and live_weights:
            live = {str(k): int(v) for k, v in live_weights.items() if int(v) > 0}
            live_total = sum(live.values())
            live_need = (2 * live_total + 2) // 3 if live_total else 0

    def reached():
        if slots is not None:
            return signed_slots >= threshold
        if _quorum_reached(signed, signed_stake, threshold, need_stake):
            return True
        if live_total > 0 and signed_stake * 3 > total_stake:
            return signed_live >= live_need
        return False

    if (height >= int(pos.PARAMETER_FIX_ACTIVATION_HEIGHT) and
            certificate_size(cert) > int(pos.MAX_CERTIFICATE_BYTES)):
        return False

    attesters = cert.get('attesters') or []
    if len(attesters) > int(pos.MAX_ATTESTER_SIGNERS):
        return False

    signed = 0
    signed_stake = 0
    signed_live = 0
    signed_slots = 0
    seen = set()
    for entry in sorted(signers, key=lambda item: str(item.get('key_id', ''))):
        key_id = str(entry.get('key_id', ''))
        if not key_id or key_id in seen:
            continue
        seen.add(key_id)
        if slots is not None and key_id not in slots:
            # Only the committee may certify this height; an extra signature is
            # a certificate that does not follow the rule, not a bonus vote.
            return False
        known = keyring.get(key_id)
        if not isinstance(known, dict) or not known.get('algorithm'):
            return False
        try:
            public_key = bytes.fromhex(known.get('public_key', ''))
        except (TypeError, ValueError):
            return False
        if not verify_vote_signature(public_key, known['algorithm'], height, headerhash,
                                     bytes(entry.get('signature', b'')),
                                     policy_record=policy_record):
            return False
        signed += 1
        signed_stake += weights.get(key_id, 0)
        signed_live += live.get(key_id, 0)
        if slots is not None:
            signed_slots += int(slots.get(key_id, 0))
        if early_exit and reached():
            return True

    # The unstaked signers are listed apart and paid from the attester slice.
    # They are checked strictly (no early exit): a bad entry makes the block
    # invalid, it does not merely go unpaid.
    seen_attesters = set()
    for entry in sorted(attesters, key=lambda item: str(item.get('key_id', ''))):
        key_id = str(entry.get('key_id', ''))
        if not key_id or key_id in seen_attesters or key_id in seen:
            return False
        seen_attesters.add(key_id)
        if eligible_attesters is not None and key_id not in eligible_attesters:
            return False
        known = keyring.get(key_id)
        if not isinstance(known, dict) or not known.get('algorithm'):
            return False
        try:
            public_key = bytes.fromhex(known.get('public_key', ''))
        except (TypeError, ValueError):
            return False
        if not verify_vote_signature(public_key, known['algorithm'], height, headerhash,
                                     bytes(entry.get('signature', b'')),
                                     policy_record=policy_record):
            return False
    return reached()


def load_finality_key(path: str, keyring: dict, require_member: bool = True) -> dict:
    """Load a local signing key and check it against the manifest keyring.

    ``require_member=False`` accepts a key the manifest does not list. That is
    what lets an attester sign: its key is registered on chain, with no bond and
    no balance, and the on-chain registry -- not the manifest -- decides whether
    its votes count. An unregistered key still signs, and every peer drops its
    votes.
    """
    if os.name != 'nt' and os.stat(path).st_mode & 0o077:
        raise FinalityError('finality key file must not be readable by group/others')
    with open(path) as key_file:
        data = json.load(key_file)
    key_id = data.get('key_id')
    algorithm = data.get('algorithm')
    if not isinstance(key_id, str) or not key_id:
        raise FinalityError('finality key_id is required')
    if algorithm not in slhdsa.SUPPORTED_ALGORITHMS:
        raise FinalityError('unsupported finality algorithm: %r' % (algorithm,))
    try:
        secret_key = bytes.fromhex(data.get('secret_key', ''))
    except (TypeError, ValueError):
        raise FinalityError('finality secret_key must be hex')
    entry = (keyring or {}).get(key_id)
    if not isinstance(entry, dict):
        if require_member:
            raise FinalityError('finality key %s is not in the manifest keyring' % key_id)
        entry = None
    elif entry.get('algorithm') != algorithm:
        raise FinalityError('finality key %s uses a different algorithm' % key_id)
    expected_public = None
    if entry is not None:
        try:
            expected_public = bytes.fromhex(entry.get('public_key', ''))
        except (TypeError, ValueError):
            raise FinalityError('invalid manifest public key for %s' % key_id)

    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        public_key = Ed25519PrivateKey.from_private_bytes(secret_key).public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw)
    elif algorithm.startswith('ml_dsa'):
        try:
            public_key = bytes.fromhex(data.get('public_key', ''))
        except (TypeError, ValueError):
            raise FinalityError('ML-DSA finality keys need public_key')
    else:
        public_key = secret_key[64:]

    if expected_public is not None and public_key != expected_public:
        raise FinalityError('finality key does not match the manifest public key')
    return {'key_id': key_id, 'algorithm': algorithm, 'secret_key': secret_key}


class FinalityManager:
    """Collect finality votes and persist the finalized height through the chain."""

    def __init__(self, chain_manager, keyring: dict, key: dict = None):
        self._chain_manager = chain_manager
        registry_keyring = self._registry_keyring(chain_manager)
        # An on-chain keyring is an open membership set, so finality there must
        # be weighted by bonded stake. A keyring supplied by the signed network
        # manifest is a closed, locally-trusted trust anchor; it may use the
        # documented phase-1 head-count quorum until staking is live.
        self._uses_registry_keyring = bool(registry_keyring)
        self._keyring = registry_keyring or dict(keyring or {})
        self._threshold = quorum_threshold(self._keyring)
        self._votes = OrderedDict()
        self._stake_weights_cache = OrderedDict()
        # The live set costs one scan of the liveness window per height, and a
        # height is retried on every vote that arrives for it.
        self._live_weights_cache = OrderedDict()
        self._first_vote = {}
        self._first_vote_obj = {}
        # Prevotes are free to move at one height: they do not finalize and are
        # not slashable evidence. A precommit (the old final vote) still locks.
        self._prevotes = OrderedDict()
        self._prevote_first = {}
        self._prevote_objs = OrderedDict()
        self._last_prevote = None
        self._lock = None
        self._seen_votes = OrderedDict()
        self._equivocated = set(getattr(chain_manager, 'get_equivocated_keys', lambda: set())())
        self._on_equivocation = None
        self._pos_state = pos.PoSState()
        # Whether attestations drive finalization follows the on-chain registry,
        # not local configuration: two nodes must not apply different finality
        # rules to the same votes.
        self._pos_enabled = self._uses_registry_keyring
        self._key = key
        self._broadcast = None
        self._last_voted = None
        self._last_vote_message = None
        self._last_voted_height = 0
        self._last_voted_round = 0
        self._voted_this_run = False
        self._load_last_vote()

    @property
    def threshold(self):
        return self._threshold

    @staticmethod
    def _registry_keyring(chain_manager, height=None, active_height=None) -> dict:
        """Build the signer keyring from the on-chain validator registry."""
        try:
            if height is None:
                registry = chain_manager.get_validator_registry()
            else:
                registry = chain_manager.get_validator_registry_at(int(height))
        except Exception:
            return {}
        try:
            entries = iter(getattr(registry, 'entries', None))
        except TypeError:
            return {}
        if active_height is None:
            if height is not None:
                active_height = int(height) + 1
            else:
                try:
                    active_height = int(chain_manager.height) + 1
                except Exception:
                    active_height = None
        from qsc.core.validator_registry import entry_is_active
        keyring = {}
        for entry in entries:
            if not entry.key_id or not entry.public_key:
                continue
            # A slashed key is tombstoned and its votes stop counting. A
            # voluntary exit removes the key from the height it takes effect.
            if bool(getattr(entry, 'slashed', False)):
                continue
            if (active_height is not None and
                    int(active_height) >= int(pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT) and
                    not entry_is_active(entry, int(active_height))):
                continue
            # Registry entries are unique by key_id, but a malformed or legacy
            # registry must not let a later entry shadow an earlier signer.
            if str(entry.key_id) in keyring:
                continue
            keyring[str(entry.key_id)] = {
                'algorithm': str(entry.algorithm),
                'public_key': bytes(entry.public_key).hex(),
            }
        return keyring

    def _key_reinstated(self, key_id: str) -> bool:
        """True when the chain registry holds ``key_id`` and it is not slashed."""
        try:
            registry = self._chain_manager.get_validator_registry()
        except Exception:
            return False
        for entry in getattr(registry, 'entries', []):
            if str(entry.key_id) == str(key_id):
                return not bool(getattr(entry, 'slashed', False))
        return False

    def _keyring_at(self, height) -> dict:
        """Signer keyring as of ``height``'s committed state (on-chain registry)."""
        return self._registry_keyring(self._chain_manager, height) or self._keyring

    def _registry_keyring_for_parent(self, parent_hash: bytes) -> dict:
        """Signer keyring committed by a specific parent block (fork-aware)."""
        try:
            registry = self._chain_manager.get_validator_registry_at_hash(bytes(parent_hash))
        except Exception:
            return {}
        try:
            entries = iter(getattr(registry, 'entries', None))
        except TypeError:
            return {}
        from qsc.core.validator_registry import entry_is_active
        active_height = None
        try:
            parent = self._chain_manager.get_block(bytes(parent_hash))
            if parent is not None:
                active_height = int(parent.block_number) + 1
        except Exception:
            active_height = None
        keyring = {}
        for entry in entries:
            if not entry.key_id or not entry.public_key:
                continue
            if bool(getattr(entry, 'slashed', False)):
                continue
            if (active_height is not None and
                    int(active_height) >= int(pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT) and
                    not entry_is_active(entry, active_height)):
                continue
            if str(entry.key_id) in keyring:
                continue
            keyring[str(entry.key_id)] = {
                'algorithm': str(entry.algorithm),
                'public_key': bytes(entry.public_key).hex(),
            }
        return keyring

    @property
    def pos_state(self):
        return self._pos_state

    def set_key(self, key: dict):
        self._key = key
        self._last_vote_message = None
        self._load_last_vote()

    def _load_last_vote(self):
        """Reload the last signed vote so a restart cannot equivocate."""
        self._last_voted = None
        self._last_voted_height = 0
        self._last_voted_round = 0
        self._voted_this_run = False
        self._lock = None
        getter = getattr(self._chain_manager, 'get_last_vote', None)
        if not callable(getter):
            return
        try:
            saved = getter()
        except Exception:
            return
        if not saved:
            return
        try:
            height = int(saved[0])
            headerhash = bytes(saved[1])
        except (TypeError, ValueError, IndexError):
            return
        expected_len = 64 if height >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
        if height > 0 and len(headerhash) == expected_len:
            self._last_voted = (height, headerhash)
            self._last_voted_height = height
            round_number = 0
            round_getter = getattr(self._chain_manager, 'get_last_vote_round', None)
            if callable(round_getter):
                try:
                    round_number = int(round_getter())
                except Exception:
                    round_number = 0
            self._last_voted_round = round_number
            self._lock = (height, headerhash, round_number)

    def set_broadcast(self, func):
        self._broadcast = func

    def set_on_equivocation(self, func):
        self._on_equivocation = func

    def _policy_at(self, height: int):
        """Committed policy record below ``height``, or None when unavailable.

        Only a real record gates a vote: a stub or a pruned/unknown block leaves
        the scheme enabled here, and the certificate check in the child block is
        what actually decides validity.
        """
        getter = getattr(self._chain_manager, 'get_policy_at', None)
        if not callable(getter):
            return None
        try:
            record = getter(int(height))
        except Exception:
            return None
        return record if isinstance(record, qsc_pb2.PolicyRecord) else None

    def on_vote(self, vote: qsclegacy_pb2.FinalityVote) -> bool:
        """Accept a finality vote and return whether it was new and valid.

        The return value is an *acceptance* signal (used by the P2P layer to
        decide whether to gossip the vote onward), not a finalization signal.
        Finalization is applied as a side effect via ``_try_finalize``.
        """
        if not self._keyring or self._threshold == 0:
            return False
        height = int(vote.height)
        keyring = self._keyring_at(max(0, height - 1))
        if not keyring:
            return False
        headerhash = bytes(vote.headerhash)
        phase = int(getattr(vote, 'phase', PRECOMMIT_PHASE) or 0)
        round_number = int(getattr(vote, 'round', 0) or 0)
        if phase not in (PRECOMMIT_PHASE, PREVOTE_PHASE) or round_number < 0:
            return False
        identity_round = round_number if phase == PREVOTE_PHASE else 0
        identity_digest = hash_for_height(
            struct.pack('>Q', height) + struct.pack('>II', phase, identity_round) +
            vote.key_id.encode() + headerhash + bytes(vote.signature), height)
        identity = (height, identity_digest)
        if identity in self._seen_votes:
            return False
        self._seen_votes[identity] = True
        while len(self._seen_votes) > MAX_SEEN_VOTES:
            self._seen_votes.popitem(last=False)
        if height > self._chain_manager.height + FINALITY_VOTE_WINDOW:
            return False
        finalized_height = int(self._chain_manager.finalized_height())
        if height < finalized_height:
            return False
        if height == finalized_height:
            # A vote for the finalized tip cannot change finality, but it is
            # still evidence the next proposer needs: the certificate for the
            # tip rides in the child's header. Dropping it is what leaves a
            # restarted proposer holding only its own vote and wedged one short
            # of quorum. Only the finalized hash is accepted here.
            finalized_block = self._chain_manager.get_block_by_number(finalized_height)
            if finalized_block is None or bytes(finalized_block.headerhash) != headerhash:
                return False
        if vote.key_id in self._equivocated:
            if self._key_reinstated(vote.key_id):
                # The chain cleared this key. Forget the old local ban so a
                # reinstated validator can vote again without a node restart.
                self._equivocated.discard(vote.key_id)
                clearer = getattr(self._chain_manager, 'clear_equivocation', None)
                if callable(clearer):
                    clearer(vote.key_id)
            else:
                return False
        if not verify_vote(vote, keyring, policy_record=self._policy_at(max(0, height - 1))):
            logger.warning('Ignoring invalid finality vote from %s', vote.key_id)
            return False
        self._prune_vote_history()
        if phase == PREVOTE_PHASE:
            if not vote_rounds_active(height):
                return False
            accepted = self._on_prevote(vote, height, headerhash, keyring,
                                        round_number)
            if accepted is _PREVOTE_ROUND_REJECTED:
                self._seen_votes.pop(identity, None)
                return False
            return accepted
        first = self._first_vote.setdefault((height, vote.key_id), headerhash)
        recovery = (self._split_recovery_hash(height)
                    if dual_precommit_recovery_active(height) else None)
        if first != headerhash and recovery is not None and headerhash == recovery:
            old_signers = self._votes.get((height, first))
            if old_signers is not None:
                old_signers.discard(vote.key_id)
                if not old_signers:
                    self._votes.pop((height, first), None)
            self._first_vote[(height, vote.key_id)] = headerhash
            self._first_vote_obj[(height, vote.key_id)] = vote
        elif first != headerhash:
            self._equivocated.add(vote.key_id)
            for signers in self._votes.values():
                signers.discard(vote.key_id)
            self._clear_prevotes_for(vote.key_id)
            if self._pos_state is not None:
                self._pos_state.remove_attestations(vote.key_id)
            logger.error('Validator %s equivocated at #%d; ignoring its votes',
                         vote.key_id, height)
            # An attester holds no stake, so there is nothing to slash and no
            # evidence worth a transaction: drop its votes and stop there.
            try:
                weighted = int(self._stake_weights(height).get(vote.key_id, 0))
            except Exception:
                weighted = 1
            if weighted <= 0:
                return False
            if hasattr(self._chain_manager, 'record_equivocation'):
                self._chain_manager.record_equivocation(vote.key_id)
            first_vote = self._first_vote_obj.get((height, vote.key_id))
            if first_vote is not None and hasattr(self._chain_manager, 'record_slash_evidence'):
                self._chain_manager.record_slash_evidence(first_vote, vote)
            if self._on_equivocation is not None and first_vote is not None:
                try:
                    self._on_equivocation(first_vote, vote)
                except Exception as exc:
                    logger.warning('Could not submit slashing evidence: %s', exc)
            return False
        self._first_vote_obj.setdefault((height, vote.key_id), vote)
        if self._pos_enabled or self._registry_keyring(self._chain_manager):
            entry = keyring.get(vote.key_id, {})
            chain_id = chainid.signing_chain_id(height)
            try:
                public_key = bytes.fromhex(entry.get('public_key', ''))
                algorithm = entry.get('algorithm', '')
                weights = self._stake_weights(height)
                validator = pos.Validator(vote.key_id, address_from_pk(public_key),
                                          weights.get(vote.key_id, 0))
                if not self._pos_state.add_attestation(validator, height, headerhash,
                                                       bytes(vote.signature), public_key,
                                                       algorithm, chain_id, skip_verify=True):
                    logger.debug('PoS attestation not added for %s at #%d',
                                 vote.key_id, height)
                self._pos_state.attempt_justify(
                    {key_id: pos.Validator(key_id, address_from_pk(bytes.fromhex(e['public_key'])),
                                           weights.get(key_id, 0))
                     for key_id, e in keyring.items()
                     if weights.get(key_id, 0) >= int(pos.min_stake_at(height))},
                    chain_id)
                finalized = self._pos_state.finalized
                if finalized[0] > self._chain_manager.finalized_height():
                    self._chain_manager.set_finalized(finalized[0], finalized[1])
            except Exception as exc:
                logger.debug('PoS attestation ignored: %s', exc)
        vote_key = (height, headerhash)
        if vote_key not in self._votes:
            while len(self._votes) >= MAX_PENDING_VOTES:
                self._votes.popitem(last=False)
            self._votes[vote_key] = set()
        self._votes[vote_key].add(vote.key_id)
        self._try_finalize(height, headerhash)
        if dual_precommit_recovery_active(height):
            self._recover_split(height)
        return True

    def _round_from_parent_timestamp(self, timestamp, height=0) -> int:
        """Voting round from a parent timestamp, capped to uint32."""
        try:
            interval = max(1, int(pos.VOTE_ROUND_INTERVAL_SECONDS))
            base = (int(timestamp) + interval +
                    int(pos.round_boundary_grace(height)))
            now = int(ntp.getTime())
            if now < base:
                return 0
            return min(0xFFFFFFFF, max(0, int((now - base) // interval) + 1))
        except Exception:
            return 0

    def _vote_round(self, block) -> int:
        """Shared voting round for a height, from its parent's timestamp."""
        try:
            parent = self._chain_manager.get_block(bytes(block.prev_headerhash))
            if parent is None:
                return 0
            return self._round_from_parent_timestamp(
                parent.timestamp, getattr(block, 'block_number', 0))
        except Exception:
            return 0

    def _local_prevote_round(self, height: int) -> int:
        """Best local voting round for ``height`` when its block is unknown.

        Uses the local block at ``height`` when one exists, otherwise the
        parent block at ``height - 1``. Returns 0 when neither is known.
        """
        getter = getattr(self._chain_manager, 'get_block_by_number', None)
        if not callable(getter):
            return 0
        try:
            block = getter(int(height))
        except Exception:
            block = None
        if block is not None:
            return self._vote_round(block)
        try:
            parent = getter(int(height) - 1)
        except Exception:
            parent = None
        if parent is None:
            return 0
        return self._round_from_parent_timestamp(parent.timestamp, height)

    def _is_own_prevote(self, height: int, headerhash: bytes,
                        round_number: int, key_id) -> bool:
        """True when this is the prevote the node just issued."""
        if self._key is None or self._last_prevote is None:
            return False
        if str(key_id) != str(self._key.get('key_id', '')):
            return False
        last_height, last_round, last_hash = self._last_prevote
        return (int(last_height) == int(height)
                and int(last_round) == int(round_number)
                and bytes(last_hash) == bytes(headerhash))

    def _clear_prevotes_for(self, key_id: str):
        """Drop prevote records from a validator that equivocated on precommit."""
        key_id = str(key_id)
        for slot, keys in list(self._prevotes.items()):
            keys.discard(key_id)
            if not keys:
                self._prevotes.pop(slot, None)
        for key in list(self._prevote_first):
            if str(key[2]) == key_id:
                self._prevote_first.pop(key, None)
        for key in list(self._prevote_objs):
            if str(key[2]) == key_id:
                self._prevote_objs.pop(key, None)

    def _prevote_signers(self, height: int, headerhash: bytes,
                         round_number: int = None, min_round: int = -1):
        signers = set()
        for (vote_height, vote_round, vote_hash), keys in self._prevotes.items():
            if int(vote_height) != int(height) or bytes(vote_hash) != bytes(headerhash):
                continue
            if round_number is not None and int(vote_round) != int(round_number):
                continue
            if int(vote_round) <= int(min_round):
                continue
            signers.update(keys)
        # A precommit is stronger than a prevote. Counting it as a round-0
        # prevote lets a node that runs the old single-vote rule join a new
        # node's prevote quorum, so a mixed fleet does not stall at upgrade.
        if (round_number is None or int(round_number) == 0) and int(min_round) < 0:
            signers.update(self._votes.get((int(height), bytes(headerhash)), ()))
        if split_fix_active(height):
            recovery = (self._split_recovery_hash(height)
                        if dual_precommit_recovery_active(height) else None)
            if recovery is None or bytes(headerhash) != recovery:
                other = set()
                for (vote_height, vote_hash), keys in self._votes.items():
                    if (int(vote_height) == int(height)
                            and bytes(vote_hash) != bytes(headerhash)):
                        other.update(keys)
                signers.difference_update(other)
        signers.difference_update(self._equivocated)
        return signers

    def _max_prevote_round_at(self, height: int) -> int:
        rounds = [int(vote_round) for (vote_height, vote_round, _), keys
                  in self._prevotes.items()
                  if int(vote_height) == int(height) and keys]
        return max(rounds) if rounds else 0

    def _prevote_max_round(self, height: int, headerhash: bytes) -> int:
        rounds = [int(vote_round) for (vote_height, vote_round, vote_hash), keys
                  in self._prevotes.items()
                  if int(vote_height) == int(height) and
                  bytes(vote_hash) == bytes(headerhash) and keys]
        return max(rounds) if rounds else 0

    def _quorum_met(self, height: int, headerhash: bytes, signers,
                    allow_side_block: bool = False) -> bool:
        block = self._chain_manager.get_block_by_number(height)
        if block is None or bytes(block.headerhash) != bytes(headerhash):
            side = None
            if allow_side_block:
                getter = getattr(self._chain_manager, 'get_block', None)
                try:
                    side = getter(bytes(headerhash)) if callable(getter) else None
                except Exception:
                    side = None
            if side is None or int(getattr(side, 'block_number', -1)) != int(height):
                return False
            block = side
        signers = set(signers or ())
        keyring = (self._registry_keyring_for_parent(block.prev_headerhash)
                   or self._keyring_at(max(0, int(height) - 1)))
        committee = self._committee_for(block, height, headerhash)
        if committee is not None:
            return committee_signed(committee, signers) >= committee_threshold(committee)
        weights = self._stake_weights(height, parent_hash=bytes(block.prev_headerhash))
        total_stake = sum(weights.values())
        if total_stake > 0:
            signed_stake = sum(weights.get(signer, 0) for signer in signers)
            if signed_stake >= (2 * total_stake + 2) // 3:
                return True
            live_weights = self._live_weights(height, weights,
                                              bytes(block.prev_headerhash))
            if live_weights is None:
                return False
            live_stake = sum(live_weights.values())
            signed_live = sum(live_weights.get(signer, 0) for signer in signers)
            if signed_live < (2 * live_stake + 2) // 3:
                return False
            return signed_stake * 3 > total_stake
        if self._uses_registry_keyring:
            return False
        return len(signers) >= quorum_threshold(keyring)

    def _on_prevote(self, vote, height: int, headerhash: bytes, keyring: dict,
                    round_number: int) -> bool:
        if height <= int(self._chain_manager.finalized_height()):
            return False
        block = None
        getter = getattr(self._chain_manager, 'get_block', None)
        if callable(getter):
            try:
                block = getter(bytes(headerhash))
            except Exception:
                block = None
        if block is None:
            try:
                candidate = self._chain_manager.get_block_by_number(height)
                if candidate is not None and bytes(candidate.headerhash) == bytes(headerhash):
                    block = candidate
            except Exception:
                block = None
        block_known = (block is not None
                       and int(getattr(block, 'block_number', height)) == int(height))
        if not self._is_own_prevote(height, headerhash, round_number, vote.key_id):
            current_round = (self._vote_round(block) if block_known
                             else self._local_prevote_round(height))
            limit = current_round + MAX_PREVOTE_ROUND_SLACK
            # Keep votes at a round this node already observed, issued or
            # persisted. A clock step back must not reject them. For an unknown
            # block, only local state raises the limit; injected votes must not
            # ratchet it upward.
            if block_known:
                limit = max(limit, self._max_prevote_round_at(height))
            if self._last_voted_height == int(height):
                limit = max(limit, int(self._last_voted_round))
            if (self._last_prevote is not None
                    and int(self._last_prevote[0]) == int(height)):
                limit = max(limit, int(self._last_prevote[1]))
            if int(round_number) > limit:
                logger.debug('Ignoring prevote for #%d with far-future round %d (local %d)',
                             height, round_number, current_round)
                return _PREVOTE_ROUND_REJECTED
        vote_key = (height, round_number, vote.key_id)
        if vote_key not in self._prevote_first:
            while len(self._prevote_first) >= MAX_PENDING_VOTES:
                self._prevote_first.pop(next(iter(self._prevote_first)), None)
            self._prevote_first[vote_key] = headerhash
        first = self._prevote_first[vote_key]
        if first != headerhash:
            return False
        key = (height, round_number, vote.key_id)
        if key not in self._prevote_objs:
            while len(self._prevote_objs) >= MAX_PENDING_VOTES:
                self._prevote_objs.popitem(last=False)
            self._prevote_objs[key] = vote
        slot = (height, round_number, headerhash)
        if slot not in self._prevotes:
            while len(self._prevotes) >= MAX_PENDING_VOTES:
                self._prevotes.popitem(last=False)
            self._prevotes[slot] = set()
        self._prevotes[slot].add(vote.key_id)
        if dual_precommit_recovery_active(height) and self._key is not None and block is not None:
            recovery = self._split_recovery_hash(height)
            same_precommit = (
                self._last_voted_height == height and
                self._last_voted is not None and
                int(self._last_voted[0]) == int(height) and
                bytes(self._last_voted[1]) == bytes(headerhash))
            if (recovery == bytes(headerhash) or same_precommit) and self._in_attester_draw(block):
                local_id = str(self._key.get('key_id', ''))
                if local_id not in self._prevote_signers(
                        height, headerhash, round_number=round_number):
                    self._send_prevote(height, headerhash, round_number)
        self._unlock_for_prevote(height, headerhash, round_number)
        self._maybe_precommit(height, headerhash, round_number)
        self._reconsider_prevote_split(height)
        return True

    def _maybe_precommit(self, height: int, headerhash: bytes,
                         round_number: int) -> bool:
        if self._key is None or not vote_rounds_active(height):
            return False
        if height <= int(self._chain_manager.finalized_height()):
            return False
        # One precommit per height. A locked validator already precommitted at
        # this height, so it cannot precommit another block without equivocating.
        # It may unlock and send a new prevote through ``vote_tip`` instead.
        recovery = self._split_recovery_hash(height)
        if self._last_voted_height > height:
            return False
        if self._last_voted_height == height:
            if (recovery is None or bytes(headerhash) != recovery
                    or self._last_voted == (height, bytes(headerhash))):
                return False
        local_id = str(self._key.get('key_id', ''))
        signer_round = round_number if split_fix_active(height) else None
        if local_id not in self._prevote_signers(height, headerhash,
                                                 round_number=signer_round):
            return False
        signers = self._prevote_signers(height, headerhash,
                                        round_number=signer_round)
        quorum_kwargs = {'allow_side_block': True} if split_fix_active(height) else {}
        if not self._quorum_met(height, headerhash, signers, **quorum_kwargs):
            return False
        max_round = self._prevote_max_round(height, headerhash)
        try:
            block = self._chain_manager.get_block(headerhash)
            if block is None:
                block = self._chain_manager.get_block_by_number(height)
        except Exception:
            block = None
        if block is None or bytes(block.headerhash) != headerhash:
            return False
        if not self._in_attester_draw(block):
            return False
        self._lock = (height, headerhash, max_round)
        vote = make_vote(self._key['key_id'], self._key['algorithm'],
                         self._key['secret_key'], height, headerhash,
                         round_number=max_round)
        self._last_voted = (height, headerhash)
        self._last_voted_height = height
        self._last_voted_round = max_round
        self._voted_this_run = True
        self._last_vote_message = vote
        self._remember_last_vote(height, headerhash, max_round)
        self.on_vote(vote)
        if self._broadcast is not None:
            self._broadcast(vote)
        return True

    def certificate(self, height: int = None, headerhash: bytes = None) -> dict:
        """Build a quorum certificate for a finalized height from collected votes."""
        if height is None:
            height = self._chain_manager.finalized_height()
        height = int(height)
        if height <= 0:
            return None
        if headerhash is None:
            block = self._chain_manager.get_block_by_number(height)
            if block is None:
                return None
            headerhash = bytes(block.headerhash)
        votes = [vote for (vote_height, _), vote in self._first_vote_obj.items()
                 if vote_height == height]
        if not votes:
            return None
        try:
            keyring = self._keyring_at(max(0, height - 1))
            committee = None
            # Stake weights decide signer from attester, so they must come from
            # the same committed state the validator checks the certificate
            # against: the state the certified block builds on.
            weights = None
            block = self._chain_manager.get_block_by_number(height)
            attester_set = None
            if block is not None:
                committee = self._committee_for(block, height, headerhash)
                draw = getattr(self._chain_manager, 'attester_committee', None)
                if (draw is not None and int(height) >=
                        int(pos.ATTESTER_ONLY_ACTIVATION_HEIGHT)):
                    try:
                        attester_set = draw(bytes(block.prev_headerhash),
                                            int(height),
                                            bytes(block.prev_headerhash))
                    except Exception:
                        attester_set = None
                derive = getattr(self._chain_manager, 'certificate_signers', None)
                # Below the attester fork every signer is a quorum vote, even
                # one below the bond: the split is a rule of that height.
                if (derive is not None and
                        int(height) >= int(pos.ATTESTER_ONLY_ACTIVATION_HEIGHT)):
                    try:
                        _, weights = derive(bytes(block.prev_headerhash), int(height))
                    except Exception:
                        weights = None
            return build_certificate(height, headerhash, votes, keyring,
                                     committee=committee, weights=weights,
                                     attester_set=attester_set)
        except FinalityError:
            return None

    def note_block(self, block):
        if block is None or not self._votes:
            return False
        return self._try_finalize(block.block_number, bytes(block.headerhash))

    def _in_attester_draw(self, block) -> bool:
        """Whether this node may vote for ``block`` as a free attester.

        A key below the bond carries no weight, so skipping its vote takes
        nothing from finality. Without the gate every registered key would sign
        every block, which a tier of up to ``pos.MAX_FREE_ATTESTERS`` keys
        cannot afford. A bonded validator always votes.
        """
        key_id = str(self._key.get('key_id', ''))
        draw = getattr(self._chain_manager, 'attester_committee', None)
        eligible = getattr(self._chain_manager, 'eligible_attesters', None)
        if not key_id or draw is None or eligible is None:
            return True
        try:
            parent_hash = bytes(block.prev_headerhash)
            height = int(block.block_number)
            if key_id not in eligible(parent_hash, height):
                return True
            drawn = draw(parent_hash, height, parent_hash)
        except Exception:
            return True
        return key_id in drawn

    def _send_prevote(self, height: int, headerhash: bytes, round_number: int):
        if self._last_prevote is not None:
            last_height, last_round, last_hash = self._last_prevote
            if height == last_height:
                if round_number < last_round:
                    return None
                if round_number == last_round:
                    if bytes(last_hash) != headerhash:
                        return None
                    return None
        vote = make_prevote(self._key['key_id'], self._key['algorithm'],
                            self._key['secret_key'], height, headerhash,
                            round_number)
        self._last_prevote = (height, round_number, headerhash)
        self._last_vote_message = vote
        self.on_vote(vote)
        if self._broadcast is not None:
            self._broadcast(vote)
        return vote

    def _unlock_for_prevote(self, height: int, headerhash: bytes,
                            round_number: int) -> bool:
        """Unlock a lock at ``height`` after a higher-round prevote quorum.

        A locked validator already sent its one precommit at this height, so it
        can only send a prevote for the new block. It never signs a second
        precommit at the same height.
        """
        if self._lock is None or int(self._lock[0]) != height:
            return False
        if bytes(self._lock[1]) == headerhash:
            return False
        lock_round = int(self._lock[2])
        if round_number <= lock_round:
            return False
        fresh = self._prevote_signers(height, headerhash, min_round=lock_round)
        quorum_kwargs = {'allow_side_block': True} if split_fix_active(height) else {}
        if not self._quorum_met(height, headerhash, fresh, **quorum_kwargs):
            return False
        logger.info('Unlocking vote at #%d round %d for %s',
                    height, lock_round, headerhash.hex())
        self._lock = None
        return True

    def _recover_split(self, height: int) -> bool:
        """Send a prevote for the deterministic winner of a precommit split."""
        winner = self._split_recovery_hash(height)
        if winner is None or self._key is None:
            return False
        if int(height) <= int(self._chain_manager.finalized_height()):
            return False
        getter = getattr(self._chain_manager, 'get_block', None)
        try:
            block = getter(winner) if callable(getter) else None
        except Exception:
            block = None
        if block is None or int(getattr(block, 'block_number', -1)) != int(height):
            return False
        if self._last_prevote is not None:
            last_height, _, last_hash = self._last_prevote
            if int(last_height) == int(height) and bytes(last_hash) == winner:
                return False
        recheck = getattr(self._chain_manager, 'reconsider_side_block', None)
        if callable(recheck):
            try:
                recheck(winner)
            except Exception:
                pass
        round_number = self._vote_round(block)
        if self._last_voted_height == height:
            round_number = max(round_number, self._last_voted_round + 1)
        if self._last_prevote is not None:
            last_height, last_round, _ = self._last_prevote
            if int(last_height) == int(height):
                round_number = max(round_number, int(last_round) + 1)
        return self._send_prevote(height, winner, round_number) is not None

    def _split_recovery_hash(self, height: int):
        """Deterministic winner of a 2-2 precommit split, or None.

        Active only in the legacy [10950, FINALITY_V2) window; disabled from
        ``FINALITY_V2_ACTIVATION_HEIGHT`` onward to preserve strict BFT
        one-precommit-per-height safety.
        """
        if not dual_precommit_recovery_active(height):
            return None
        if int(height) <= int(self._chain_manager.finalized_height()):
            return None
        hashes = []
        for (vote_height, vote_hash), signers in list(self._votes.items()):
            if int(vote_height) != int(height):
                continue
            active = [key_id for key_id in signers if key_id not in self._equivocated]
            if active:
                hashes.append(bytes(vote_hash))
        if len(set(hashes)) < 2:
            return None
        return max(set(hashes))

    def _preferred_precommit_hash(self, height: int):
        """Block at ``height`` with the most valid precommits seen locally.

        Under the one-precommit-per-height safety rule, a node that precommitted
        block A can never precommit a sibling B. So when precommits exist at an
        unfinalized height, the block with the most precommit support is the
        only block the chain can still finish. Keep the current tip when there
        is no precommit, or when the support is equal.
        """
        best = None
        best_key = None
        for (vote_height, vote_hash), signers in list(self._votes.items()):
            if int(vote_height) != int(height):
                continue
            active = [key_id for key_id in signers if key_id not in self._equivocated]
            if not active:
                continue
            support = 0
            try:
                weights = self._stake_weights(int(height))
                support = sum(int(weights.get(key_id, 0)) for key_id in active)
            except Exception:
                support = 0
            if support <= 0:
                support = len(active)
            rank = (support, len(active), bytes(vote_hash))
            if best_key is None or rank > best_key:
                best, best_key = bytes(vote_hash), rank
        return best

    def prevote_support(self, height: int, headerhash: bytes) -> int:
        """Stake, or signer count when unstaked, on this block's latest prevotes."""
        height = int(height)
        headerhash = bytes(headerhash)
        latest = {}
        for (vote_height, vote_round, vote_hash), keys in list(self._prevotes.items()):
            if int(vote_height) != height:
                continue
            for key_id in keys:
                if key_id in self._equivocated:
                    continue
                previous = latest.get(key_id)
                if previous is None or int(vote_round) > previous[0]:
                    latest[key_id] = (int(vote_round), bytes(vote_hash))
        signers = {key_id for key_id, (_round, vote_hash) in latest.items()
                   if vote_hash == headerhash}
        signers.update(self._votes.get((height, headerhash), ()))
        for (vote_height, vote_hash), keys in list(self._votes.items()):
            if int(vote_height) == height and bytes(vote_hash) != headerhash:
                signers.difference_update(keys)
        signers.difference_update(self._equivocated)
        if not signers:
            return 0
        support = 0
        try:
            weights = self._stake_weights(height)
            support = sum(int(weights.get(key_id, 0)) for key_id in signers)
        except Exception:
            support = 0
        return support if support > 0 else len(signers)

    def _reconsider_prevote_split(self, height: int) -> bool:
        """Move to the sibling with more prevote support when no quorum exists."""
        height = int(height)
        if height < int(pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT):
            return False
        if height <= int(self._chain_manager.finalized_height()):
            return False
        recheck = getattr(self._chain_manager, 'reconsider_side_block', None)
        getter = getattr(self._chain_manager, 'get_block_by_number', None)
        if not callable(recheck) or not callable(getter):
            return False
        try:
            tip = getter(height)
        except Exception:
            tip = None
        if tip is None:
            return False
        tip_hash = bytes(tip.headerhash)
        candidates = set()
        for (vote_height, _round, vote_hash), keys in list(self._prevotes.items()):
            if int(vote_height) == height and keys:
                candidates.add(bytes(vote_hash))
        for (vote_height, vote_hash), keys in list(self._votes.items()):
            if int(vote_height) == height and keys:
                candidates.add(bytes(vote_hash))
        candidates.discard(tip_hash)
        if not candidates:
            return False
        best_hash = None
        best_rank = None
        for candidate in candidates:
            support = self.prevote_support(height, candidate)
            if support <= 0:
                continue
            rank = (support, candidate)
            if best_rank is None or rank > best_rank:
                best_hash, best_rank = candidate, rank
        if best_hash is None:
            return False
        if best_rank[0] <= self.prevote_support(height, tip_hash):
            return False
        try:
            return bool(recheck(best_hash))
        except Exception as exc:
            logger.debug('Could not reconsider prevote split at #%d: %s', height, exc)
            return False

    def precommit_support(self, height: int, headerhash: bytes) -> int:
        """Stake, or signer count when unstaked, that precommitted this block."""
        signers = self._votes.get((int(height), bytes(headerhash))) or ()
        active = [key_id for key_id in signers if key_id not in self._equivocated]
        if not active:
            return 0
        support = 0
        try:
            weights = self._stake_weights(int(height))
            support = sum(int(weights.get(key_id, 0)) for key_id in active)
        except Exception:
            support = 0
        return support if support > 0 else len(active)

    def unfinalized_locked_block(self):
        """Block this node is locked on at an unfinalized height, or None.

        A sibling that lost fork choice still has the locked precommits. Give
        the block to peers again so they can move to it: only that block can
        still reach a precommit quorum.
        """
        if self._lock is None:
            return None
        height = int(self._lock[0])
        if not vote_rounds_active(height):
            return None
        if height <= int(self._chain_manager.finalized_height()):
            return None
        getter = getattr(self._chain_manager, 'get_block', None)
        if not callable(getter):
            return None
        try:
            return getter(bytes(self._lock[1]))
        except Exception:
            return None

    def _legacy_vote_tip(self, block):
        """Old single-vote path, used below ``VOTE_ROUNDS_ACTIVATION_HEIGHT``."""
        height = int(block.block_number)
        headerhash = bytes(block.headerhash)
        if height < self._last_voted_height:
            return None
        if height == self._last_voted_height:
            same_block = (self._last_voted is not None and
                          int(self._last_voted[0]) == height and
                          bytes(self._last_voted[1]) == headerhash)
            if not same_block:
                logger.warning('Refusing to vote for a different block at #%d: '
                               'already voted %s', height,
                               bytes(self._last_voted[1]).hex()
                               if self._last_voted is not None else 'unknown')
                return None
            if self._voted_this_run:
                return None
        if not self._in_attester_draw(block):
            return None
        vote = make_vote(self._key['key_id'], self._key['algorithm'],
                         self._key['secret_key'], height, headerhash)
        self._last_voted = (height, headerhash)
        self._last_voted_height = height
        self._last_voted_round = 0
        self._voted_this_run = True
        self._last_vote_message = vote
        self._remember_last_vote(height, headerhash)
        self.on_vote(vote)
        if self._broadcast is not None:
            self._broadcast(vote)
        return vote

    def vote_tip(self, block):
        if self._key is None or block is None:
            return None
        height = int(block.block_number)
        if not vote_rounds_active(height):
            return self._legacy_vote_tip(block)
        headerhash = bytes(block.headerhash)
        if height >= self._last_voted_height:
            preferred = self._preferred_precommit_hash(height)
            if preferred is not None and preferred != headerhash:
                recheck = getattr(self._chain_manager, 'reconsider_side_block', None)
                if callable(recheck):
                    try:
                        recheck(preferred)
                    except Exception as exc:
                        logger.warning('Could not reconsider block #%d: %s', height, exc)
                tip = None
                getter = getattr(self._chain_manager, 'get_block_by_number', None)
                if callable(getter):
                    try:
                        tip = getter(height)
                    except Exception:
                        tip = None
                if tip is not None and bytes(tip.headerhash) == preferred:
                    block = tip
                    headerhash = preferred
        if dual_precommit_recovery_active(height):
            split_hash = self._split_recovery_hash(height)
            if split_hash is not None and split_hash != headerhash:
                getter = getattr(self._chain_manager, 'get_block', None)
                try:
                    winner_block = getter(split_hash) if callable(getter) else None
                except Exception:
                    winner_block = None
                if winner_block is not None:
                    block = winner_block
                    headerhash = split_hash
        if height < self._last_voted_height:
            return None
        if height == self._last_voted_height:
            same_block = (self._last_voted is not None and
                          int(self._last_voted[0]) == height and
                          bytes(self._last_voted[1]) == headerhash)
            if not same_block:
                if not self._in_attester_draw(block):
                    return None
                # This validator already used its one precommit at this height
                # on another block. It must not precommit another block at this
                # height. While locked, it prevotes the locked block. A higher-
                # round prevote quorum for another block clears the lock in
                # _unlock_for_prevote; only then can it prevote that block.
                if self._lock is not None and int(self._lock[0]) == height:
                    locked_hash = bytes(self._lock[1])
                    if locked_hash != headerhash:
                        if self._split_recovery_hash(height) == headerhash:
                            round_number = max(self._vote_round(block),
                                               self._last_voted_round + 1,
                                               self._max_prevote_round_at(height) + 1)
                            return self._send_prevote(height, headerhash, round_number)
                        round_number = self._vote_round(block)
                        if (self._last_prevote is not None
                                and self._last_prevote[0] == height):
                            _, last_round, last_hash = self._last_prevote
                            round_number = max(round_number, int(last_round))
                            if (bytes(last_hash) != locked_hash
                                    and int(last_round) >= round_number):
                                round_number = int(last_round) + 1
                        return self._send_prevote(height, locked_hash, round_number)
                round_number = self._vote_round(block)
                if self._last_prevote is not None and self._last_prevote[0] == height:
                    _, last_round, last_hash = self._last_prevote
                    if bytes(last_hash) == headerhash:
                        round_number = max(round_number, int(last_round))
                    else:
                        round_number = max(round_number, int(last_round) + 1)
                else:
                    round_number = max(round_number,
                                       self._last_voted_round + 1,
                                       self._max_prevote_round_at(height) + 1)
                return self._send_prevote(height, headerhash, round_number)
            if self._voted_this_run:
                return None
            if not self._in_attester_draw(block):
                return None
            # A restart may re-send the same precommit; it never signs another
            # block at this height.
            vote = make_vote(self._key['key_id'], self._key['algorithm'],
                             self._key['secret_key'], height, headerhash)
            self._voted_this_run = True
            self._last_vote_message = vote
            self.on_vote(vote)
            if self._broadcast is not None:
                self._broadcast(vote)
            return vote
        if not self._in_attester_draw(block):
            return None
        round_number = self._vote_round(block)
        if self._last_prevote is not None and self._last_prevote[0] == height:
            _, last_round, last_hash = self._last_prevote
            if bytes(last_hash) != headerhash:
                round_number = max(round_number, int(last_round) + 1)
        return self._send_prevote(height, headerhash, round_number)

    def _remember_last_vote(self, height: int, headerhash: bytes,
                            round_number: int = 0):
        recorder = getattr(self._chain_manager, 'record_last_vote', None)
        if not callable(recorder):
            return
        try:
            try:
                recorder(int(height), bytes(headerhash), int(round_number))
            except TypeError:
                recorder(int(height), bytes(headerhash))
        except Exception as exc:
            logger.warning('Could not persist last finality vote: %s', exc)

    def confirm_loaded_tip(self, block) -> bool:
        """Make the loaded tip certifiable by this node.

        A certificate for height N is committed by the header of N+1, so the
        node that proposes N+1 must hold a quorum of votes for N. Those votes
        live in memory only, and ``on_vote`` drops anything at or below
        ``finalized_height`` (it cannot change finality) -- so a restarted
        validator would reload a finalized tip, have no votes for it, and wedge
        the chain behind a parent nobody can extend. Re-signing the same height
        and hash we already accepted is not equivocation; record it straight in
        the vote set the certificate builder reads.
        """
        if self._key is None or block is None:
            return False
        height = int(block.block_number)
        if height <= 0:
            return False
        if height > int(self._chain_manager.finalized_height()):
            return self.vote_tip(block) is not None
        headerhash = bytes(block.headerhash)
        key_id = self._key['key_id']
        if key_id in self._votes.get((height, headerhash), set()):
            return True
        vote = make_vote(key_id, self._key['algorithm'], self._key['secret_key'],
                         height, headerhash)
        self._first_vote.setdefault((height, key_id), headerhash)
        self._first_vote_obj.setdefault((height, key_id), vote)
        self._votes.setdefault((height, headerhash), set()).add(key_id)
        self._last_voted = (height, headerhash)
        self._last_voted_height = height
        self._last_voted_round = 0
        self._voted_this_run = True
        self._lock = (height, headerhash, 0)
        self._remember_last_vote(height, headerhash, 0)
        # Peers rebroadcast the vote they last signed when a connection opens.
        # A node restored from disk has just re-signed its tip, so it must be
        # able to answer the same way or a restart leaves every peer one vote
        # short of the certificate they need to build on that tip.
        self._last_vote_message = vote
        return True

    def rebroadcastable_vote(self):
        """The vote we already signed for the current tip, if any.

        A vote is gossiped once, so a peer that was disconnected when it was
        cast never sees it and a block can sit one vote short of quorum with
        the chain wedged behind it. Handing the stored message to a new peer
        cannot equivocate: it is the same height and hash we already voted for.
        """
        return self._last_vote_message

    def rebroadcastable_votes(self, limit: int = 32):
        """Recent valid votes this node holds, for a new or restarted peer.

        A restarted validator needs the quorum's votes for the finalized tip,
        and a relay that saw those votes before the restart must hand them over
        again. Sending the same signed message never creates a new vote.
        """
        votes = []
        seen = set()

        def add(vote):
            key = (int(getattr(vote, 'height', 0)),
                   int(getattr(vote, 'phase', PRECOMMIT_PHASE) or 0),
                   int(getattr(vote, 'round', 0) or 0),
                   str(getattr(vote, 'key_id', '')),
                   bytes(getattr(vote, 'headerhash', b'')))
            if key in seen:
                return
            seen.add(key)
            votes.append(vote)

        if isinstance(self._last_vote_message, qsclegacy_pb2.FinalityVote):
            add(self._last_vote_message)
        for vote in reversed(list(self._prevote_objs.values())):
            if len(votes) >= int(limit):
                break
            add(vote)
        try:
            finalized = int(self._chain_manager.finalized_height())
        except Exception:
            finalized = 0
        items = [(int(height), str(key_id), vote)
                 for (height, key_id), vote in self._first_vote_obj.items()
                 if int(height) >= finalized]
        items.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, vote in items:
            if len(votes) >= int(limit):
                break
            add(vote)
        return votes

    def _prune_vote_history(self):
        # Keep first votes for everything from the finalized height up: pruning
        # inside the un-finalized window destroys the evidence needed to punish
        # an equivocation that was only seen once, and pruning the finalized
        # height itself drops the votes the child's certificate is built from.
        cutoff = int(self._chain_manager.finalized_height())
        for key in list(self._first_vote):
            if key[0] < cutoff:
                self._first_vote.pop(key, None)
                self._first_vote_obj.pop(key, None)
        for key in list(self._votes):
            if key[0] < cutoff:
                self._votes.pop(key, None)
        for key in list(self._prevotes):
            if key[0] < cutoff:
                self._prevotes.pop(key, None)
        for key in list(self._prevote_first):
            if key[0] < cutoff:
                self._prevote_first.pop(key, None)
        for key in list(self._prevote_objs):
            if key[0] < cutoff:
                self._prevote_objs.pop(key, None)
        while len(self._prevotes) > MAX_PENDING_VOTES:
            self._prevotes.popitem(last=False)
        while len(self._prevote_objs) > MAX_PENDING_VOTES:
            self._prevote_objs.popitem(last=False)
        while len(self._prevote_first) > MAX_PENDING_VOTES:
            self._prevote_first.pop(next(iter(self._prevote_first)), None)
        for key in list(self._seen_votes):
            if key[0] < cutoff:
                self._seen_votes.pop(key, None)
        # A stalled finality must not turn the equivocation record into an
        # unbounded memory leak; drop the oldest entries beyond the cap.
        while len(self._first_vote) > MAX_SEEN_VOTES:
            oldest = next(iter(self._first_vote))
            self._first_vote.pop(oldest, None)
            self._first_vote_obj.pop(oldest, None)

    def _stake_weights(self, height: int, state_root: bytes = b'', parent_hash: bytes = b''):
        parent_hash = bytes(parent_hash or b'')
        cache_key = (height, parent_hash or bytes(state_root))
        if cache_key in self._stake_weights_cache:
            return self._stake_weights_cache[cache_key]
        weights = {}
        keyring = self._keyring_at(max(0, int(height) - 1))
        # Delegated stake counts toward the finality threshold exactly as it
        # counts toward the proposer draw; before the delegation activation the
        # book is empty and the weights are the pre-delegation ones. Read the
        # parent state of the certified block: certificate validation uses the
        # state before the block, so local finality must use the same snapshot.
        delegated = {}
        delegated_out = {}
        lookup_height = max(0, int(height) - 1)
        use_parent = bool(parent_hash)
        if use_parent:
            getter = getattr(self._chain_manager, 'get_block', None)
            try:
                if not callable(getter) or getter(parent_hash) is None:
                    use_parent = False
            except Exception:
                use_parent = False
        try:
            if use_parent:
                book = self._chain_manager.get_delegation_book_at_hash(parent_hash)
            else:
                book = self._chain_manager.get_delegation_book_at(lookup_height)
            delegated = delegation.delegated_totals(book)
            delegated_out = delegation.delegated_out_totals(book)
        except Exception:
            delegated = {}
            delegated_out = {}
        for key_id, entry in keyring.items():
            try:
                address = address_from_pk(bytes.fromhex(entry.get('public_key', '')))
                if use_parent:
                    staked = self._chain_manager.get_staked_balance_at_hash(parent_hash, address)
                else:
                    staked = self._chain_manager.get_staked_balance_at(lookup_height, address)
            except Exception:
                continue
            own = staked
            if int(height) >= int(pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT):
                own = max(0, staked - int(delegated_out.get(address, 0)))
            if own >= int(pos.eligibility_min_stake_at(height)):
                weights[key_id] = pos.delegated_weight(
                    staked, delegated.get(address, 0), delegated_out.get(address, 0),
                    height)
        self._stake_weights_cache[cache_key] = weights
        while len(self._stake_weights_cache) > MAX_STAKE_CACHE:
            self._stake_weights_cache.popitem(last=False)
        return weights

    def _live_weights(self, height: int, weights: dict, parent_hash: bytes = b''):
        parent_hash = bytes(parent_hash or b'')
        if not (callable(getattr(self._chain_manager, 'get_block', None)) and
                callable(getattr(self._chain_manager, 'get_validator_registry_at_hash', None))):
            # Minimal test doubles expose only the canonical readers.
            parent_hash = b''
        cache_key = (int(height), parent_hash)
        if cache_key in self._live_weights_cache:
            return self._live_weights_cache[cache_key]
        live = pos.live_stake_weights(self._chain_manager, cache_key[0], weights,
                                      tip_hash=cache_key[1])
        self._live_weights_cache[cache_key] = live
        while len(self._live_weights_cache) > 8:
            self._live_weights_cache.popitem(last=False)
        return live

    def _committee_for(self, block, height: int, headerhash: bytes):
        """Committee for a block, derived exactly as certificate validation does.

        Delegated to the chain manager so the two paths cannot drift: they read
        the same committed registry and stake snapshot through one function.
        """
        derive = getattr(self._chain_manager, 'finality_committee', None)
        if derive is None:
            return None
        try:
            return derive(bytes(block.prev_headerhash), int(height), bytes(headerhash))
        except Exception as exc:
            logger.warning('Could not derive the finality committee for #%s: %s',
                           height, exc)
            return None

    def _try_finalize(self, height: int, headerhash: bytes) -> bool:
        signers = self._votes.get((height, headerhash), set())
        block = self._chain_manager.get_block_by_number(height)
        if block is None or bytes(block.headerhash) != headerhash:
            getter = getattr(self._chain_manager, 'get_block', None)
            try:
                side = getter(bytes(headerhash)) if callable(getter) else None
            except Exception:
                side = None
            if side is None or int(getattr(side, 'block_number', -1)) != int(height):
                return False
            block = side
        # Votes for a block are weighted by the validator set committed by that
        # block's own parent, which is what a fork-aware node must use.
        keyring = (self._registry_keyring_for_parent(block.prev_headerhash)
                   or self._keyring_at(max(0, int(height) - 1)))
        threshold = quorum_threshold(keyring)
        committee = self._committee_for(block, height, headerhash)
        if committee is not None:
            # Above the committee threshold only the sampled set decides, and it
            # must be the same sample a certificate is verified against: both
            # come from ChainManager.finality_committee for this reason.
            signed_slots = committee_signed(committee, signers)
            if signed_slots < committee_threshold(committee):
                return False
            logger.info('Finalizing #%s with %d/%d committee slots of %d validators',
                        height, signed_slots, sum(committee.values()), len(keyring))
            if not self._chain_manager.set_finalized(height, headerhash):
                return False
            for key in list(self._votes):
                if key[0] < height:
                    del self._votes[key]
            return True
        weights = self._stake_weights(height, parent_hash=bytes(block.prev_headerhash))
        total_stake = sum(weights.values())
        if total_stake > 0:
            signed_stake = sum(weights.get(signer, 0) for signer in signers)
            if signed_stake < (2 * total_stake + 2) // 3:
                # Short of the full bonded set: validators whose machine is
                # down stop counting once they have missed the whole liveness
                # window, so the running validators can still finalize without
                # them (pos.live_stake_weights).
                live_weights = self._live_weights(height, weights,
                                                 bytes(block.prev_headerhash))
                if live_weights is None:
                    return False
                live_stake = sum(live_weights.values())
                signed_live = sum(live_weights.get(signer, 0) for signer in signers)
                if signed_live < (2 * live_stake + 2) // 3:
                    return False
                # Safety floor. The live set may only relax the *denominator* so
                # that running validators can still finalize; it must never let a
                # minority of the total bonded stake finalize. Without this a
                # small cartel could shrink the set by suppressing other
                # validators' blocks (or by exploiting a stalled proposer) and
                # then finalize on its own. Votes from validators outside the
                # live set still count towards this floor, so a partition that
                # leaves a genuine supermajority voting is unaffected.
                if signed_stake * 3 <= total_stake:
                    logger.warning('Refusing to finalize #%s on the live set: %d of %d '
                                   'bonded stake signed (needs more than one third)',
                                   height, signed_stake, total_stake)
                    return False
                logger.info('Finalizing #%s against the live set: %d of %d bonded '
                            'validators active, %d of %d bonded stake signing',
                            height, len(live_weights), len(weights), signed_stake, total_stake)
        elif self._uses_registry_keyring:
            # Registered validators with no bond can never finalize: a count
            # quorum over an open registry lets unbacked keys take the chain.
            logger.debug('No bonded stake at #%s; not finalizing', height)
            return False
        elif len(signers) < threshold:
            return False
        if not self._chain_manager.set_finalized(height, headerhash):
            return False
        logger.info('Finalized block #%d %s with %d/%d votes',
                    height, headerhash.hex(), len(signers), len(keyring))
        for key in list(self._votes):
            if key[0] < height:
                del self._votes[key]
        return True
