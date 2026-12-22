# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""FIPS 204 ML-DSA key generation from a 32-byte seed.

``pqcrypto`` 0.3.4 exposes only the random ``crypto_sign_keypair`` call for
ML-DSA. This module implements ML-DSA.KeyGen_internal (FIPS 204, Algorithm 6)
for ML-DSA-44/65/87 so a wallet can derive keys from a fixed seed. Signing and
verification still use the ``pqcrypto`` code.
"""
import hashlib

Q = 8380417
N = 256
D = 13
ROOT_OF_UNITY = 1753

PARAMS = {
    'ml_dsa_44': {'k': 4, 'l': 4, 'eta': 2},
    'ml_dsa_65': {'k': 6, 'l': 5, 'eta': 4},
    'ml_dsa_87': {'k': 8, 'l': 7, 'eta': 2},
}

PUBLIC_KEY_SIZE = {'ml_dsa_44': 1312, 'ml_dsa_65': 1952, 'ml_dsa_87': 2592}
SECRET_KEY_SIZE = {'ml_dsa_44': 2560, 'ml_dsa_65': 4032, 'ml_dsa_87': 4896}


def _bitrev8(x):
    r = 0
    for _ in range(8):
        r = (r << 1) | (x & 1)
        x >>= 1
    return r


ZETAS = [pow(ROOT_OF_UNITY, _bitrev8(i), Q) for i in range(256)]
INV_N = pow(N, -1, Q)


def _ntt(a):
    coeffs = list(a)
    k = 0
    length = 128
    while length > 0:
        start = 0
        while start < N:
            k += 1
            zeta = ZETAS[k]
            for j in range(start, start + length):
                t = zeta * coeffs[j + length]
                coeffs[j + length] = coeffs[j] - t
                coeffs[j] = coeffs[j] + t
            start = start + 2 * length
        length >>= 1
    return [c % Q for c in coeffs]


def _inv_ntt(a):
    coeffs = list(a)
    k = 256
    length = 1
    while length < N:
        start = 0
        while start < N:
            k -= 1
            zeta = -ZETAS[k]
            for j in range(start, start + length):
                t = coeffs[j]
                coeffs[j] = t + coeffs[j + length]
                coeffs[j + length] = zeta * (t - coeffs[j + length])
            start = start + 2 * length
        length <<= 1
    return [(c * INV_N) % Q for c in coeffs]


def _rej_ntt_poly(rho, row, col):
    stream = hashlib.shake_128(rho + bytes([col, row])).digest(1024)
    coeffs = []
    pos = 0
    while len(coeffs) < N:
        if pos + 3 > len(stream):
            stream = hashlib.shake_128(rho + bytes([col, row])).digest(len(stream) * 2)
        b0, b1, b2 = stream[pos], stream[pos + 1], stream[pos + 2]
        pos += 3
        z = b0 | (b1 << 8) | ((b2 & 0x7F) << 16)
        if z < Q:
            coeffs.append(z)
    return coeffs


def _rej_bounded_poly(rho_prime, index, eta):
    seed = rho_prime + index.to_bytes(2, 'little')
    stream = hashlib.shake_256(seed).digest(1024)
    coeffs = []
    pos = 0
    while len(coeffs) < N:
        if pos >= len(stream):
            stream = hashlib.shake_256(seed).digest(len(stream) * 2)
        byte = stream[pos]
        pos += 1
        for nibble in (byte & 0x0F, byte >> 4):
            if eta == 2:
                if nibble < 15:
                    coeffs.append(2 - (nibble % 5))
            else:
                if nibble < 9:
                    coeffs.append(4 - nibble)
            if len(coeffs) == N:
                break
    return coeffs


def _expand_a(rho, k, l):
    return [[_rej_ntt_poly(rho, row, col) for col in range(l)] for row in range(k)]


def _expand_s(rho_prime, k, l, eta):
    polys = [_rej_bounded_poly(rho_prime, i, eta) for i in range(l + k)]
    return polys[:l], polys[l:]


def _pack(coeffs, bits, nbytes):
    value = 0
    for c in reversed(coeffs):
        value = (value << bits) | c
    return value.to_bytes(nbytes, 'little')


def _pack_t1(t1):
    return _pack(t1, 10, 320)


def _pack_t0(t0):
    return _pack([(1 << (D - 1)) - c for c in t0], 13, 416)


def _pack_s(s, eta):
    if eta == 2:
        return _pack([eta - c for c in s], 3, 96)
    return _pack([eta - c for c in s], 4, 128)


def keygen_from_seed(seed: bytes, scheme: str):
    """Return ``(public_key, secret_key)`` for a 32-byte FIPS 204 seed."""
    if scheme not in PARAMS:
        raise ValueError("Unsupported ML-DSA scheme: %s" % scheme)
    seed = bytes(seed)
    if len(seed) != 32:
        raise ValueError("ML-DSA key generation seed must be 32 bytes")
    p = PARAMS[scheme]
    k, l, eta = p['k'], p['l'], p['eta']

    expanded = hashlib.shake_256(seed + bytes([k, l])).digest(128)
    rho = expanded[:32]
    rho_prime = expanded[32:96]
    key_k = expanded[96:128]

    a_hat = _expand_a(rho, k, l)
    s1, s2 = _expand_s(rho_prime, k, l, eta)
    s1_hat = [_ntt(poly) for poly in s1]

    t1_all = []
    t0_all = []
    for row in range(k):
        acc = [0] * N
        for col in range(l):
            a = a_hat[row][col]
            b = s1_hat[col]
            for n in range(N):
                acc[n] = (acc[n] + a[n] * b[n]) % Q
        w = _inv_ntt(acc)
        w = [(w[n] + s2[row][n]) % Q for n in range(N)]
        t1 = []
        t0 = []
        for c in w:
            r = c % Q
            hi = (r + (1 << (D - 1)) - 1) >> D
            t1.append(hi)
            t0.append(r - (hi << D))
        t1_all.append(t1)
        t0_all.append(t0)

    pk = rho + b''.join(_pack_t1(t1) for t1 in t1_all)
    tr = hashlib.shake_256(pk).digest(64)
    sk = (rho + key_k + tr +
          b''.join(_pack_s(s, eta) for s in s1) +
          b''.join(_pack_s(s, eta) for s in s2) +
          b''.join(_pack_t0(t0) for t0 in t0_all))
    if len(pk) != PUBLIC_KEY_SIZE[scheme] or len(sk) != SECRET_KEY_SIZE[scheme]:
        raise RuntimeError("ML-DSA key generation produced a wrong key size")
    return pk, sk
