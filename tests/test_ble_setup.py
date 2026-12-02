import hashlib
import os

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

from pi.dashboard import ble_setup as b  # noqa: E402


class FakeBoard:
    """The device side of protocomm security 1, as the firmware's network_provisioning does it."""

    def __init__(self, pop=b"wificare"):
        self.priv = X25519PrivateKey.generate()
        self.pub = self.priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.random = os.urandom(16)
        self.pop = pop

    def session(self, data):
        sec1 = b.unpb(b.unpb(data)[11])
        if sec1.get(1, 0) == 0:  # Session_Command0
            self.client_pub = b.unpb(sec1[20])[1]
            shared = self.priv.exchange(X25519PublicKey.from_public_bytes(self.client_pub))
            shared = bytes(x ^ y for x, y in zip(shared, hashlib.sha256(self.pop).digest()))
            self.cipher = Cipher(algorithms.AES(shared), modes.CTR(self.random)).encryptor()
            return b.pb((2, 1), (11, b.pb((1, 1), (21, b.pb((1, 0), (2, self.pub), (3, self.random))))))
        verify = b.unpb(sec1[22])[2]
        ok = self.cipher.update(verify) == self.pub
        proof = self.cipher.update(self.client_pub)
        return b.pb((2, 1), (11, b.pb((1, 3), (23, b.pb((1, 0 if ok else 6), (3, proof))))))

    def config(self, data):
        msg = b.unpb(self.cipher.update(data))
        if msg.get(1) == 2:  # set Wi-Fi
            cfg = b.unpb(msg[12])
            self.wifi = (cfg[1].decode(), cfg[2].decode())
            reply = b.pb((1, 3), (13, b.pb((1, 0))))
        else:  # status: connected
            reply = b.pb((1, 1), (11, b.pb((1, 0), (2, 0))))
        return self.cipher.update(reply)


def test_protobuf_roundtrip():
    msg = b.pb((1, 300), (2, b"abc"), (3, b.pb((1, 7))))
    d = b.unpb(msg)
    assert d[1] == 300 and d[2] == b"abc" and b.unpb(d[3]) == {1: 7}


def test_session_and_wifi_config_with_a_fake_board():
    board, s = FakeBoard(), b.Session()
    s.resp1(board.session(s.resp0(board.session(s.cmd0()))))  # raises if the proofs don't match
    reply = b.unpb(s.crypt(board.config(s.crypt(b.set_wifi("Home WiFi", "p@ss word")))))
    assert b.unpb(reply[13]).get(1, 0) == 0 and board.wifi == ("Home WiFi", "p@ss word")
    assert b.parse_status(s.crypt(board.config(s.crypt(b.GET_STATUS)))) == ("connected", None)


def test_wrong_code_fails_the_handshake():
    board, s = FakeBoard(pop=b"other"), b.Session()
    with pytest.raises(RuntimeError):
        s.resp1(board.session(s.resp0(board.session(s.cmd0()))))


def test_names_map_to_receiver_numbers():
    assert b.rx_of("PROV_CARE_A") == 1 and b.rx_of("PROV_CARE_C") == 3 and b.rx_of("PROV_1234") is None
