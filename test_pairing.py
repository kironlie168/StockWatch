import socket
import ssl
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, MagicMock
import pairing
import live
import store


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.old = self.base / "old"
        self.host = "192.168.1.20"
        self.pem = ssl.DER_cert_to_PEM_cert(b"fixture").encode()
        self.other = ssl.DER_cert_to_PEM_cert(b"other").encode()
        self.name = self.host + ".dpapi"
        (self.old / "data").mkdir(parents=True)
        (self.old / "server.txt").write_text(self.host)
        (self.old / "i7.crt").write_bytes(self.pem)
        (self.old / "data" / self.name).write_bytes(b"ciphertext")
        for mock in (patch.object(pairing.routes, "PROFILE", {}), patch.object(store, "ROOT", self.base),
                     patch.object(store, "DATA", self.base / "data"),
                     patch.object(pairing, "legacy_dirs", return_value=[self.old])):
            mock.start()
            self.addCleanup(mock.stop)

    def test_beacon(self):
        with patch.object(socket, "socket") as udp, patch.object(pairing, "networks", return_value=[pairing.IPv4Network("192.168.1.0/24")]):
            udp.return_value.__enter__.return_value.recvfrom.side_effect = [
                (b"unrelated", ("192.168.1.99", 1)),
                (pairing.BEACON, ("192.168.2.1", 2)),
                (pairing.BEACON, (self.host, 3)), TimeoutError()]
            self.assertEqual(pairing.candidates(None), [self.host])

    def test_legacy_first(self):
        self.assertEqual(pairing.candidates(), [self.host])
        self.assertTrue(pairing.match(self.host, self.pem))
        self.assertFalse(pairing.match("192.168.1.21", self.pem))
        with self.assertRaises(ValueError):
            pairing.match(self.host, self.other)

    def test_pinned_rotation(self):
        (self.base / "i7.crt").write_bytes(self.other)
        (self.base / "server.txt").write_text(self.host)
        with self.assertRaises(ValueError):
            pairing.match(self.host, self.pem)

    def test_migrate_only_matching_device_once(self):
        with patch.object(live, "protect", return_value=b"1"*64) as decrypt:
            self.assertFalse(pairing.reuse(self.host, self.other))
            self.assertTrue(pairing.reuse(self.host, self.pem))
            self.assertFalse(pairing.reuse(self.host, self.pem))
            decrypt.assert_called_once_with(b"ciphertext", True)
            self.assertEqual((store.DATA / self.name).read_bytes(), b"ciphertext")

    def test_wrong_account(self):
        with patch.object(live, "protect", side_effect=OSError):
            with self.assertRaises(OSError):
                pairing.reuse(self.host, self.pem)
        self.assertFalse((store.DATA / self.name).exists())

    def test_handshake(self):
        with patch.object(pairing, "peer", side_effect=[b"fixture", b"changed"]) as peer, patch.object(store, "cert_context") as verifier:
            with self.assertRaises(ValueError):
                pairing.fetch(self.host)
            self.assertEqual(peer.call_args.args[1], verifier.return_value)
            verifier.assert_called_once_with(self.pem)
        with self.assertRaises(ValueError):
            pairing.fetch("203.0.113.1")

    def test_center_only_pairing(self):
        c = live.Client.__new__(live.Client)
        c.device = "abcd1234" + "0"*56
        c.call = MagicMock(return_value=dict(code="ABCD1234",paired=False))
        with self.assertRaisesRegex(live.Pairing,"ABCD1234"):
            c.check_pairing()
        c.call.assert_called_once_with("pair", {"worker": live.NAME})
        c.call.return_value["paired"] = True
        self.assertEqual(c.check_pairing(), "ABCD1234")
        c.call.return_value["code"] = "wrong"
        with self.assertRaises(ValueError):
            c.check_pairing()
