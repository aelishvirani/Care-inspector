"""Kept-open link connections against a real local TLS server."""

import datetime
import json
import os
import socket
import ssl
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from collector.transports.link_session import (
    HttpResponseReader,
    HttpsSession,
    Sim7028Session,
)
from collector.transports.sim7028_https import ModemConnectionClosed


def make_certificate(directory):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]),
            critical=False,
        )
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None), critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = os.path.join(directory, "cert.pem")
    key_path = os.path.join(directory, "key.pem")
    with open(cert_path, "wb") as handle:
        handle.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as handle:
        handle.write(key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
    return cert_path, key_path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        payload = json.loads(self.rfile.read(length))
        self.server.requests.append((self.client_address[1], payload))
        body = json.dumps({
            "echo": payload, "peer": self.client_address[1],
        }).encode()

        self.send_response(200)
        self.send_header("Content-Type", "application/json")

        if self.path == "/chunked":
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            middle = len(body) // 2
            for part in (body[:middle], body[middle:]):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.write(b"0\r\n\r\n")
            return

        if self.path == "/close":
            self.send_header("Connection", "close")
            self.close_connection = True

        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SocketTCP:
    """Stands in for ModemTCP: same methods, real socket underneath."""

    def __init__(self, port):
        self.port = port
        self.sock = None

    def ensure_network(self):
        pass

    def resolve(self, host):
        return "127.0.0.1"

    def connect(self, ip):
        self.sock = socket.create_connection((ip, self.port), timeout=5)

    def send(self, data):
        self.sock.sendall(data)

    def receive(self, timeout=None):
        self.sock.settimeout(timeout or 5)
        data = self.sock.recv(4096)
        if not data:
            raise ModemConnectionClosed("closed")
        return data

    def close(self):
        if self.sock is not None:
            self.sock.close()
        self.sock = None


class LinkSessionTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cert, key = make_certificate(cls.directory.name)
        cls.cert = cert

        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(cert, key)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.server.requests = []
        cls.server.socket = server_context.wrap_socket(
            cls.server.socket, server_side=True,
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True,
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.directory.cleanup()

    def client_context(self):
        context = ssl.create_default_context(cafile=self.cert)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        return context

    def session(self):
        tcp = []

        def factory():
            tcp.append(SocketTCP(self.port))
            return tcp[-1]

        session = Sim7028Session(
            "https://localhost", tcp_factory=factory,
            context=self.client_context(),
        )
        self.addCleanup(session.shutdown)
        return session, tcp

    def test_requests_share_one_connection(self):
        session, _ = self.session()

        first = session.post_json("/a", {"n": 1}, 5)
        second = session.post_json("/b", {"n": 2}, 5)

        self.assertEqual(first, (200, {"echo": {"n": 1},
                                       "peer": first[1]["peer"]}))
        self.assertEqual(second[1]["echo"], {"n": 2})
        self.assertEqual(first[1]["peer"], second[1]["peer"])
        self.assertEqual(session.connections_opened, 1)

    def test_chunked_reply(self):
        session, _ = self.session()
        status, body = session.post_json("/chunked", {"x": "y" * 300}, 5)
        self.assertEqual(status, 200)
        self.assertEqual(body["echo"], {"x": "y" * 300})
        # Still usable afterwards.
        self.assertEqual(session.post_json("/a", {}, 5)[0], 200)
        self.assertEqual(session.connections_opened, 1)

    def test_server_close_reconnects_with_resumed_tls(self):
        session, _ = self.session()

        session.post_json("/close", {}, 5)
        self.assertFalse(session.connected)

        status, _ = session.post_json("/a", {}, 5)
        self.assertEqual(status, 200)
        self.assertEqual(session.connections_opened, 2)
        self.assertTrue(session.resumed)

    def test_dropped_connection_fails_once_then_recovers(self):
        session, tcp = self.session()
        session.post_json("/a", {}, 5)

        # The network or another program closed the socket underneath.
        tcp[-1].sock.shutdown(socket.SHUT_RDWR)

        with self.assertRaises((ConnectionError, OSError)):
            session.post_json("/a", {}, 5)
        self.assertFalse(session.connected)

        self.assertEqual(session.post_json("/a", {}, 5)[0], 200)

    def test_untrusted_certificate_refused(self):
        session = Sim7028Session(
            "https://localhost",
            tcp_factory=lambda: SocketTCP(self.port),
        )
        with self.assertRaises(ssl.SSLCertVerificationError):
            session.post_json("/a", {}, 5)

    def test_plain_https_session_keeps_connection(self):
        session = HttpsSession(
            f"https://localhost:{self.port}", context=self.client_context(),
        )
        self.addCleanup(session.close)

        first = session.post_json("/a", {"n": 1}, 5)
        second = session.post_json("/chunked", {"n": 2}, 5)
        self.assertEqual(first[1]["peer"], second[1]["peer"])
        self.assertEqual(second[1]["echo"], {"n": 2})


class HttpResponseReaderTests(unittest.TestCase):

    def test_content_length_split_across_reads(self):
        reader = HttpResponseReader()
        reader.feed(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\n{\"a\"")
        self.assertIsNone(reader.result())
        reader.feed(b":1}")
        self.assertEqual(reader.result()[2], b'{"a":1}')

    def test_chunked_with_extension_and_trailer(self):
        reader = HttpResponseReader()
        reader.feed(
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"3;x=1\r\n{\"a\r\n4\r\n\":1}\r\n0\r\nX-T: 1\r\n"
        )
        self.assertIsNone(reader.result())
        reader.feed(b"\r\n")
        self.assertEqual(reader.result()[2], b'{"a":1}')

    def test_cut_off_body_is_a_network_fault(self):
        reader = HttpResponseReader()
        reader.feed(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{}")
        with self.assertRaises(ConnectionError):
            reader.result(eof=True)

    def test_close_delimited_body(self):
        reader = HttpResponseReader()
        reader.feed(b"HTTP/1.1 502 Bad Gateway\r\n\r\n<html>")
        self.assertIsNone(reader.result())
        status, headers, body = reader.result(eof=True)
        self.assertEqual((status, body), (502, b"<html>"))
        self.assertEqual(headers["connection"], "close")


if __name__ == "__main__":
    unittest.main()
