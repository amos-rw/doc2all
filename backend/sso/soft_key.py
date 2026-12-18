"""A blockchain key in software, for tests: it signs codes as the key page does (secp256k1, the chain's own message
format). Never used by the app itself."""
import base64
import hashlib

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

MAGIC = b"MultiChain Signed Message:\n"
ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


class SoftKey:
    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256K1())
        self.public = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint).hex()

    def candidates(self, text):
        """The signature with each of the four "which public key" bytes: the node accepts one of them."""
        words = text.encode()
        digest = hashlib.sha256(hashlib.sha256(bytes([len(MAGIC)]) + MAGIC + bytes([len(words)]) + words).digest()).digest()
        r, s = utils.decode_dss_signature(self.key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256()))))
        s = min(s, ORDER - s)
        return [base64.b64encode(bytes([31 + n]) + r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode() for n in range(4)]

    def sign(self, node, text):
        address = node.call("validateaddress", self.public)["address"]
        return next(c for c in self.candidates(text) if self._right(node, address, c, text))

    @staticmethod
    def _right(node, address, signature, text):
        from .chain import ChainRefused
        try:
            return node.call("verifymessage", address, signature, text) is True
        except ChainRefused:
            return False
