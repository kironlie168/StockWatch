import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import store
import ssl
import unittest
from unittest.mock import patch, MagicMock
import routes
import pairing

LAN = "192.168.3.8"
ALT = "100.70.1.9"
DER = b"leaf"


class Routing(unittest.TestCase):
    def setUp(self):
        profile = dict(lan=LAN, tail=ALT, dns="demo.example.ts.net", pin=hashlib.sha256(DER).hexdigest().upper())
        for p in [patch.object(routes, "PROFILE", profile), patch.object(routes, "_retry", {}),
                  patch.object(routes, "_last", {})]:
            p.start()
            self.addCleanup(p.stop)
        self.ctx = MagicMock()
        self.ctx.wrap_socket.return_value.getpeercert.return_value = DER

    def test_external_profile(self):
        with TemporaryDirectory() as folder, patch.object(store, "ROOT", Path(folder)), patch.object(
                store, "DATA", Path(folder) / "data"):
            (store.ROOT / "server.txt").write_text(LAN)
            (store.ROOT / "i7.crt").write_text(ssl.DER_cert_to_PEM_cert(DER))
            store.DATA.mkdir()
            key = store.DATA / (LAN + ".dpapi")
            key.write_bytes(b"paired")
            self.assertEqual(routes.load(), {})
            profile = dict(routes.PROFILE)
            routes.save(profile)
            self.assertEqual(routes.load(), profile)
            self.assertEqual(key.read_bytes(), b"paired")
            for change in (dict(pin="0"*64),dict(tail="8.8.8.8"),dict(dns="example.com"),
                           dict(lan="192.168.3.9"),dict(extra="unexpected")):
                with self.assertRaises(ValueError):
                    routes.save({**profile,**change})
                self.assertEqual(routes.load(), profile)
            (store.ROOT / "i7.crt").write_text(ssl.DER_cert_to_PEM_cert(b"changed"))
            self.assertEqual(routes.load(), {})
            (store.DATA / "atlas-site.json").write_text("{")
            self.assertEqual(routes.load(), {})

    def test_discovery_without_broadcast(self):
        with patch.object(pairing, "listen", return_value=[]):
            self.assertEqual(pairing.candidates(None), [LAN])

    @patch.object(routes, "tail_address", return_value=ALT)
    @patch.object(routes.socket, "create_connection")
    def test_switch_and_return(self, dial, tail):
        dial.side_effect = [TimeoutError(), MagicMock(), MagicMock(), MagicMock(), MagicMock()]
        routes.connect(LAN, 8794, self.ctx, 15)
        self.assertEqual(routes.channel(8794), "Tailscale")
        routes.connect(LAN, 8794, self.ctx, 15)
        routes.connect(LAN, 8795, self.ctx, 5)
        routes._retry[8794] = 0
        routes.connect(LAN, 8794, self.ctx, 15)
        self.assertEqual(routes.channel(8794), "局域网")
        self.assertEqual([c.args[0] for c in dial.call_args_list],
                         [(LAN,8794),(ALT,8795),(ALT,8795),(LAN,8795),(LAN,8794)])
        for c in self.ctx.wrap_socket.call_args_list:
            self.assertEqual(c.kwargs["server_hostname"], LAN)

    @patch.object(routes.socket, "create_connection")
    def test_wrong_pin(self, dial):
        self.ctx.wrap_socket.return_value.getpeercert.return_value = b"other"
        with self.assertRaises(ssl.SSLError):
            routes.connect(LAN,8795,self.ctx,5)
        dial.assert_called_once()
        self.ctx.wrap_socket.return_value.close.assert_called_once()

    @patch.object(routes, "tail_address", return_value=ALT)
    @patch.object(routes.socket, "create_connection")
    def test_no_replay_after_send(self, dial, tail):
        self.ctx.wrap_socket.return_value.sendall.side_effect = ConnectionResetError()
        c = routes.Connection(LAN,8794,context=self.ctx,timeout=5)
        with self.assertRaises(ConnectionResetError):
            c.request("POST", "/api/robot/claim?shop=CD1", b"{}")
        dial.assert_called_once()
        tail.assert_not_called()
        c.close()
