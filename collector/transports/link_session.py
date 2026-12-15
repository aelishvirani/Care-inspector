"""Kept-open HTTPS connections for the Pi link.

Opening a TCP + TLS connection through the SIM7028 costs about 13 s over
NB-IoT. The link opens it once and sends every exchange over it (HTTP/1.1
keep-alive), so a request costs one network round trip. If the connection
breaks it is closed and the next request opens a new one, resuming the TLS
session (no certificate download) when the server allows it.

The same checks as every other Pi request apply: certificate verification
against the system CA store, TLS 1.2, hostname check. Nothing is re-sent
here; the link protocol decides what is safe to send again.
"""

from __future__ import annotations

import json
import re
import ssl
from contextlib import nullcontext
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 262144


def _host_from_url(base_url, *, allow_local_http=False):
    parsed = urlsplit(base_url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}

    if not (
        parsed.scheme == "https"
        or (allow_local_http and parsed.scheme == "http" and local)
    ):
        raise ValueError("HTTPS is required")

    if (
        not parsed.hostname
        or parsed.username or parsed.password
        or parsed.query or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("Invalid backend URL")

    return parsed


def _validate_path(path):
    if not path.startswith("/") or any(c.isspace() for c in path):
        raise ValueError("Invalid request path")


def request_bytes(host, path, payload):
    body = json.dumps(payload).encode()
    return (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Content-Type: application/json\r\n"
        "Accept: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: keep-alive\r\n"
        "\r\n"
    ).encode() + body


def decode_body(status, body):
    try:
        return json.loads(body) if body else {}
    except ValueError:
        # Cloudflare answers tunnel errors with HTML.
        if status >= 500:
            return {}
        raise ConnectionError("Invalid HTTPS response body")


class HttpResponseReader:
    """Incremental HTTP/1.1 response parser (Content-Length or chunked)."""

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer.extend(data)
        if len(self.buffer) > MAX_RESPONSE_BYTES:
            raise ConnectionError("Response too large")

    def _head(self):
        end = self.buffer.find(b"\r\n\r\n")
        if end < 0:
            return None

        lines = bytes(self.buffer[:end]).decode("latin-1").split("\r\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            raise ConnectionError("Invalid HTTPS status line")

        headers = {}
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            if sep:
                headers[name.strip().lower()] = value.strip()

        return status, headers, end + 4

    def _chunked(self, start):
        body = bytearray()
        position = start

        while True:
            line_end = self.buffer.find(b"\r\n", position)
            if line_end < 0:
                return None

            size_text = bytes(self.buffer[position:line_end]).split(b";")[0]
            try:
                size = int(size_text.strip(), 16)
            except ValueError:
                raise ConnectionError("Invalid chunked response")

            position = line_end + 2

            if size == 0:
                # Skip optional trailers up to the closing empty line.
                while True:
                    trailer_end = self.buffer.find(b"\r\n", position)
                    if trailer_end < 0:
                        return None
                    if trailer_end == position:
                        return bytes(body)
                    position = trailer_end + 2

            if len(self.buffer) < position + size + 2:
                return None

            body.extend(self.buffer[position:position + size])
            position += size + 2

    def result(self, eof=False):
        """(status, headers, body) once complete, else None."""
        head = self._head()

        if head is None:
            if eof:
                raise ConnectionError(
                    f"Incomplete HTTPS response ({len(self.buffer)} bytes)"
                )
            return None

        status, headers, start = head

        if status in (204, 304):
            return status, headers, b""

        if "chunked" in headers.get("transfer-encoding", "").lower():
            body = self._chunked(start)
            if body is None and eof:
                raise ConnectionError("Incomplete HTTPS response body")
            return None if body is None else (status, headers, body)

        length = headers.get("content-length")
        if length is not None:
            if not re.fullmatch(r"\d+", length):
                raise ConnectionError("Invalid Content-Length")
            if len(self.buffer) - start >= int(length):
                return status, headers, bytes(
                    self.buffer[start:start + int(length)]
                )
            if eof:
                raise ConnectionError("Incomplete HTTPS response body")
            return None

        # No length: the body ends when the server closes the connection.
        if eof:
            headers["connection"] = "close"
            return status, headers, bytes(self.buffer[start:])
        return None


class Sim7028Session:
    """One kept-open TLS connection through the SIM7028 (raw TCP + AT)."""

    def __init__(self, base_url, port="/dev/ttyACM0", *,
                 serial_factory=None, tcp_factory=None, context=None,
                 lock=None, poll_interval=0.1):
        self.host = _host_from_url(base_url).hostname
        self.port = port
        self.serial_factory = serial_factory
        self.tcp_factory = tcp_factory
        self.lock = lock or nullcontext
        self.poll_interval = poll_interval

        if context is None:
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.maximum_version = ssl.TLSVersion.TLSv1_2
        self.context = context

        self.modem = None
        self.tcp = None
        self.tls = None
        self.incoming = None
        self.outgoing = None
        self.address = None
        self.tls_session = None
        self.connections_opened = 0
        self.resumed = False

    # --- connection -----------------------------------------------------

    def _make_tcp(self):
        if self.tcp_factory is not None:
            return self.tcp_factory()

        from .sim7028_https import ModemTCP

        if self.modem is None:
            if self.serial_factory is None:
                import serial
                self.serial_factory = serial.Serial
            self.modem = self.serial_factory(self.port, 115200, timeout=1)

        self.modem.reset_input_buffer()
        tcp = ModemTCP(self.modem)
        tcp.poll_interval = self.poll_interval
        return tcp

    def _flush(self):
        while self.outgoing.pending:
            self.tcp.send(self.outgoing.read())

    def _pump(self, timeout):
        self.incoming.write(self.tcp.receive(timeout=timeout))

    def _open(self, timeout):
        from .sim7028_https import (
            RECEIVE_TIMEOUT_SECONDS,
            RetryableConnectionError,
        )

        timeout = min(timeout, RECEIVE_TIMEOUT_SECONDS)

        self.tcp = self._make_tcp()
        try:
            self.tcp.ensure_network()
            if self.address is None:
                self.address = self.tcp.resolve(self.host)
            try:
                self.tcp.connect(self.address)
            except (RuntimeError, TimeoutError, ConnectionError):
                # Resolve again next time in case the address changed.
                self.address = None
                raise

            self.incoming = ssl.MemoryBIO()
            self.outgoing = ssl.MemoryBIO()
            self.tls = self.context.wrap_bio(
                self.incoming, self.outgoing,
                server_hostname=self.host, session=self.tls_session,
            )

            while True:
                try:
                    self.tls.do_handshake()
                    self._flush()
                    break
                except ssl.SSLWantReadError:
                    self._flush()
                    self._pump(timeout)
        except ssl.SSLError:
            self.close()
            raise
        except (TimeoutError, ConnectionError, RuntimeError) as exc:
            self.close()
            raise RetryableConnectionError(str(exc)) from exc

        self.resumed = bool(self.tls.session_reused)
        self.tls_session = self.tls.session
        self.connections_opened += 1
        print(
            "Link connected (TLS %s%s)" % (
                self.tls.version(), ", resumed" if self.resumed else "",
            ),
            flush=True,
        )

    def close(self):
        if self.tcp is not None:
            try:
                self.tcp.close()
            except Exception:
                pass
        self.tcp = None
        self.tls = None
        self.incoming = None
        self.outgoing = None

    def shutdown(self):
        self.close()
        if self.modem is not None:
            try:
                self.modem.close()
            except Exception:
                pass
        self.modem = None

    @property
    def connected(self):
        return self.tls is not None

    # --- requests -------------------------------------------------------

    def _write(self, data, timeout):
        remaining = data
        while remaining:
            try:
                written = self.tls.write(remaining)
                remaining = remaining[written:]
                self._flush()
            except ssl.SSLWantReadError:
                self._flush()
                self._pump(timeout)

    def _read_response(self, timeout):
        from .sim7028_https import ModemConnectionClosed

        reader = HttpResponseReader()

        while True:
            try:
                data = self.tls.read(16384)
                if not data:
                    return reader.result(eof=True)
                reader.feed(data)
                complete = reader.result()
                if complete is not None:
                    return complete
            except ssl.SSLWantReadError:
                try:
                    self._pump(timeout)
                except ModemConnectionClosed:
                    return reader.result(eof=True)
            except ssl.SSLZeroReturnError:
                return reader.result(eof=True)

    def post_json(self, path, payload, timeout):
        """POST JSON on the kept-open connection: (status, body)."""
        _validate_path(path)

        with self.lock():
            if self.tls is None:
                self._open(timeout)

            try:
                self._write(
                    request_bytes(self.host, path, payload), timeout,
                )
                status, headers, body = self._read_response(timeout)
            except BaseException:
                self.close()
                raise

            if headers.get("connection", "").lower() == "close":
                self.close()

        return status, decode_body(status, body)


class HttpsSession:
    """Kept-open connection over the Pi's normal network (no modem)."""

    def __init__(self, base_url, *, context=None):
        parsed = _host_from_url(base_url, allow_local_http=True)
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port
        self.context = context or ssl.create_default_context()
        self.connection = None

    def _connect(self, timeout):
        import http.client

        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host, self.port or 443,
                timeout=timeout, context=self.context,
            )
        return http.client.HTTPConnection(
            self.host, self.port or 80, timeout=timeout,
        )

    def close(self):
        if self.connection is not None:
            self.connection.close()
        self.connection = None

    shutdown = close

    @property
    def connected(self):
        return self.connection is not None

    def post_json(self, path, payload, timeout):
        import http.client

        _validate_path(path)

        if self.connection is None:
            self.connection = self._connect(timeout)

        self.connection.timeout = timeout
        if self.connection.sock is not None:
            self.connection.sock.settimeout(timeout)

        try:
            self.connection.request(
                "POST", path, body=json.dumps(payload).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            response = self.connection.getresponse()
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ConnectionError("Response too large")
            status = response.status
            if response.will_close:
                self.close()
        except http.client.HTTPException as exc:
            self.close()
            raise ConnectionError(str(exc)) from exc
        except BaseException:
            self.close()
            raise

        return status, decode_body(status, body)


def open_link_session(backend_url, environ):
    """The kept-open session for the configured transport."""
    mode = environ.get("CARE_INSPECTOR_TRANSPORT", "https").strip().lower()

    if mode == "sim7028":
        from pathlib import Path
        from .modem_lock import DEFAULT_LOCK_PATH, modem_lock

        lock_path = Path(environ.get(
            "CARE_INSPECTOR_MODEM_LOCK", str(DEFAULT_LOCK_PATH),
        ))
        return Sim7028Session(
            backend_url,
            environ.get("CARE_INSPECTOR_SIM7028_PORT", "/dev/ttyACM0"),
            lock=lambda: modem_lock(lock_path),
        )

    if mode == "https":
        return HttpsSession(backend_url)

    raise ValueError(f"Unsupported cloud transport: {mode}")
