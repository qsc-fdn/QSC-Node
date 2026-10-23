
import hashlib
import os
import sys

# The compiled xmssmt_wrapper extension is built in-place next to this module;
# make it importable as a top-level module.
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
import xmssmt_wrapper as xmssmt  # noqa: E402

from pyqrllib.pyqrllib import XmssFast, QRLHelper, QRLDescriptor  # noqa: E402

################################################################
_param_str = "XMSSMT-SHA2_20/2_256" #2 layers of height 10: 2**20 OTS keys, half the signature of 20/4
_desc_bytes = b'\x10\x1a\x00' # XMSSMT, SHA2-256, height=20, 64-byte address hash

VERBOSE = False
##############################################################


class XMSSMTDescriptor(object):
    """
    Lightweight descriptor for XMSS^MT keys.

    The released pyqrllib has no dedicated XMSS^MT signature type (it reserves
    signature type 1 for MULTISIG), so ``QRLDescriptor.fromBytes`` rejects our
    descriptor byte. This exposes the same accessors without validating it.
    """

    def __init__(self, desc_bytes):
        self._descr = bytes(desc_bytes)

    def getHashFunction(self):
        return self._descr[0] & 0x0F

    def getSignatureType(self):
        return (self._descr[0] >> 4) & 0x0F

    def getHeight(self):
        return (self._descr[1] & 0x0F) << 1

    def getAddrFormatType(self):
        return (self._descr[1] & 0xF0) >> 4

    def getBytes(self):
        return self._descr


class XMSSMT(object):
    def __init__(self, seed, height=20, hash_function=None):        # Convert parameter string to OID
        try:
            oid = xmssmt.str_to_oid(_param_str)
            #if VERBOSE: print(f"OID for '{_param_str}': {oid}")
            self.params = xmssmt.XmssParams(oid)
            n = self.params.get_n()
            h_seed = hashlib.shake_256(bytes(seed)).digest(n*3) # 48 bytes to 32 bytes
            if VERBOSE: print(f'-> hashed seed: {h_seed}, length={len(h_seed)}')
            pk, sk = xmssmt.core_seed_keypair(self.params, h_seed)
            if VERBOSE: print(f'-> xmssmt-ref: pk size={len(pk)}, sk size={len(sk)}')
            # sk: index | sk_seed | sk_prf | root | pub_seed, 3 + 32 + 32 + 32 + 32 
            # pk: root | pub_seed, 32 + 32
            self.pk = _desc_bytes + pk
            self.sk = sk
            if VERBOSE: print(f'-> xmssmt: pk size={len(self.pk)}, sk size={len(self.sk)}')
            if VERBOSE: 
                print(f'-> pk={self.pk}')
                print(f'-> sk={self.sk}')

            self.seed = seed # NOTE: original seed uint8 tuple
            
        except ValueError as e:
            print(f"Error XMSSMT init: {e}")
            return


    def getDescriptor(self):
        return XMSSMTDescriptor(_desc_bytes)

    def getHeight(self):
        return 20

    def getSK(self):
        return self.sk

    def getPK(self):
        return self.pk

    def getNumberSignatures(self):
        return 2 ** self.params.get_height()


    def getRemainingSignatures(self):
        ots_idx, rs = XMSSMT.get_ots_index_and_remaining_signatures(self.params, self.sk)
        return rs

    @staticmethod
    def address_from_extended_pk(extended_pk: bytes) -> bytes:
        """
        Compute a QRL address from an extended public key without going through
        ``QRLHelper.getAddress`` (which parses - and rejects - the XMSS^MT
        descriptor).

        address = descriptor(3) + sha256(extended_pk)(32) + sha256(body)[-4:](4)
        """
        extended_pk = bytes(extended_pk)
        descr = extended_pk[:3]
        if (descr[1] >> 4) == 1:
            # 64-byte SHA-512 address hash (71-byte address)
            body = descr + hashlib.sha512(extended_pk).digest()
            checksum = hashlib.sha512(body).digest()[-4:]
        else:
            # legacy 32-byte SHA-256 address hash (39-byte address)
            body = descr + hashlib.sha256(extended_pk).digest()
            checksum = hashlib.sha256(body).digest()[-4:]
        return body + checksum

    def getAddress(self):
        return XMSSMT.address_from_extended_pk(self.getPK())

    def getIndex(self):
        ots_idx, rs = XMSSMT.get_ots_index_and_remaining_signatures(self.params, self.sk)
        return ots_idx

    def setIndex(self, new_index):

        """
        Set the OTS index in the secret key.

        Parameters:
            params (XmssParams): The XMSS parameters.
            sk (bytearray): The secret key as a mutable bytearray.
            new_index (int): The new OTS index to set.

        Raises:
            ValueError: If the new index is invalid.
        """
        self.sk = bytearray(self.sk)
        # Determine the number of bytes used for the index
        index_bytes = self.params.get_index_bytes()

        # Compute the maximum index (total number of signatures - 1)
        max_index = (2 ** self.params.get_height()) - 1

        # Extract the current index
        current_index = int.from_bytes(self.sk[:index_bytes], byteorder='big')

        # Validate the new index
        if new_index < current_index:
            raise ValueError("New index cannot be less than the current index to prevent OTS key reuse.")
        if new_index > max_index:
            raise ValueError(f"New index exceeds maximum index {max_index}.")

        # Convert the new index to bytes (big-endian)
        new_index_bytes = new_index.to_bytes(index_bytes, byteorder='big')

        # Update the index in the secret key
        self.sk[:index_bytes] = new_index_bytes
        

    def getExtendedSeed(self):
        # descriptor(3) + 48-byte seed, same layout as a standard XMSS extended seed
        return _desc_bytes + bytes(self.seed)

    def getSeed(self):
        return self.seed

    def sign(self, message: bytes):
        try:
            signature = xmssmt.core_sign(self.params, bytes(self.sk), bytes(message))
            if VERBOSE: print(f"Signature ({len(signature)} bytes): {signature.hex()}")
        except ValueError as e:
            print(f"Error signing message: {e}")
            return None
        
        return signature

    @staticmethod
    def validate_signature(message_hash, signature, pk):
        try:
            oid = xmssmt.str_to_oid(_param_str)
            if VERBOSE: print(f"OID for '{_param_str}': {oid}")
            params = xmssmt.XmssParams(oid)
            r_message = xmssmt.core_sign_open(params, pk, signature)
            if VERBOSE: 
                print(f"->Message hash: {bytes(message_hash)}")
                print(f"->Recovered message: {r_message}")
            if r_message == bytes(message_hash):
                return True
            else:
                return False
            
        except ValueError as e:
            print(f"Error verifying signature: {e}")
            return False
        

    @staticmethod
    def get_ots_index_and_remaining_signatures(params, sk):
        """
        Extract the OTS index from the secret key and compute remaining signatures.

        Parameters:
            params (XmssParams): The XMSS parameters.
            sk (bytes): The secret key.

        Returns:
            index (int): The current OTS index.
            remaining_signatures (int): The number of signatures remaining.
        """
        # Determine the number of bytes used for the index
        index_bytes = params.get_index_bytes()

        # Extract the index bytes from the secret key
        index_bytes_value = sk[:index_bytes]

        # Convert the bytes to an integer (assuming big-endian)
        index = int.from_bytes(index_bytes_value, byteorder='big')

        # Compute the total number of signatures
        total_signatures = 2 ** params.get_height()

        # Compute the number of remaining signatures
        remaining_signatures = total_signatures - index

        return index, remaining_signatures

