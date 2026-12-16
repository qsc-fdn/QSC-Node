Post-fork timelock escrow address defect
========================================

Status: fixed on 2026-12-16 in the main checkout. Confirmed at commit 43484a7.
Fork height: ``KECCAK512_ACTIVATION_HEIGHT = 3200``.

Defect
------

``timelock.escrow_address(timelock, height)`` builds its seed as the sum of
two ``hash_for_height`` results::

    seed = hash_for_height(ESCROW_DOMAIN + timelock, height) +
           hash_for_height(b'QSC-TIMELOCK-ESCROW-KEY' + timelock, height)
    return address_from_pk(seed)

Before the fork each hash is 32 bytes, so the seed is 64 bytes. Then
``address_from_pk`` takes its stateless-key branch and returns a 64-byte
address. This is the working path.

At and after height 3200 each hash is 64 bytes, so the seed is 128 bytes.
``address_from_pk`` does not accept 128 bytes:

* It raises ``ValueError: unsupported public key type for address derivation:
  128 bytes`` when the first byte of the seed does not start with hex 1.
  In a 100-lock sample this happened in 96 cases.
* When the first byte starts with hex 1, it takes the legacy descriptor
  branch and returns a wrong 39-byte address. In the same sample this
  happened in 4 cases.

``CreateTimelockTransaction`` calls ``escrow_address`` with the block height.
So new timelocks stop working at the fork.

Check output
------------

Lock id ``0x11`` repeated 32 times::

    3199 -> 64-byte address 78535fa6cf526b56f7ee...
    3200 -> ValueError unsupported public key type for address derivation: 128 bytes

Fix
---

``escrow_address`` now folds a seed that is not 64 bytes with one more
``hash_for_height`` call. The result is 64 bytes at every height.
Pre-fork escrow addresses stay the same. Post-fork escrow addresses change
once, at the fork height, and use the normal 64-byte account address.

Test: ``TestTimelockSet.test_escrow_address_at_and_after_keccak_fork`` in
``tests/core/test_Timelock.py`` checks heights ``fork - 1`` and ``fork``.
All 11 tests in that file pass.


Live chain check (2026-12-16)
-----------------------------

The public API seed ``151.145.54.229:19009`` reports height 3369 and
finalized height 3369. The fork at 3200 is already active. Blocks 3200 to
3369 contain no timelock transactions, so no escrow address was derived
under the old post-fork rule. The history in that range is unchanged by
this fix.

Because the fix changes the post-fork rule, every node must run a build
with the fix before a new timelock transaction is sent. A node with the
old code will reject a block that contains a fixed timelock, and the fixed
node will reject the old form.
