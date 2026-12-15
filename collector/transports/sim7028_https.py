"""Reusable experimental HTTPS transport over SIM7028 raw TCP."""

import ssl
import serial
import time
import re
import json
import ipaddress


# Longest wait for the next incoming TCP data. A healthy reply over NB-IoT
# arrives within seconds; a stalled connection is dropped after this long so
# it does not hold the shared modem lock for minutes (handshake stalls are
# retried, a POST that was already sent is never re-sent).
RECEIVE_TIMEOUT_SECONDS = 30


class RetryableConnectionError(ConnectionError):
    """Connection failed before HTTP request transmission."""


class ModemConnectionClosed(ConnectionError):
    """The server closed the TCP connection and no data is left to read."""


class ModemTCP:

    # Pause between empty receive-buffer checks. Each check is a local
    # AT command; a kept-open link polls faster to cut reply latency.
    poll_interval = 1.0

    def __init__(self, modem):
        self.modem = modem

    def line(self, deadline):
        while time.monotonic() < deadline:
            line = self.modem.readline().decode(
                "ascii", errors="replace"
            ).strip()
            if line:
                return line
        raise TimeoutError("Modem response timeout")

    def command(self, command, expected="OK", timeout=120):
        self.modem.write((command + "\r").encode())
        deadline = time.monotonic() + timeout
        lines = []

        while True:
            line = self.line(deadline)
            lines.append(line)

            if line == "ERROR" or line.startswith("+CME ERROR"):
                raise RuntimeError(f"{command}: {lines}")

            if line == expected:
                return lines

    def ensure_network(self, timeout=180):
        print("Checking modem network", flush=True)

        self.command("AT", timeout=10)
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            lines = self.command("AT+CEREG?", timeout=15)
            registered = False

            for line in lines:
                match = re.match(
                    r"^\+CEREG:\s*\d+,(\d+)", line
                )

                if match:
                    status = int(match.group(1))

                    if status in (1, 5):
                        registered = True
                        break

                    if status == 3:
                        raise ConnectionError(
                            "Network registration denied"
                        )

            if registered:
                break

            print("Waiting for network registration", flush=True)
            time.sleep(5)

        else:
            raise TimeoutError("Network registration timeout")

        print("Mobile network registered", flush=True)

        lines = self.command("AT+NETOPEN?", timeout=15)

        if "+NETOPEN: 1" in lines:
            print("Network already active", flush=True)
            return

        if "+NETOPEN: 0" not in lines:
            raise RuntimeError(f"Unexpected network state: {lines}")

        self.command(
            "AT+NETOPEN",
            expected="+NETOPEN: 0",
            timeout=130
        )

        lines = self.command("AT+NETOPEN?", timeout=15)

        if "+NETOPEN: 1" not in lines:
            raise ConnectionError("Network activation failed")

        print("Network initialized successfully", flush=True)

    def resolve(self, host):
        if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
            raise ValueError("Invalid DNS hostname")

        self.modem.write(
            f'AT+CDNSGIP="{host}"\r'.encode()
        )

        deadline = time.monotonic() + 70
        address = None
        acknowledged = False

        while time.monotonic() < deadline:
            line = self.line(deadline)

            if line == "ERROR" or line.startswith("+CME ERROR"):
                raise RetryableConnectionError(f"DNS failed: {line}")

            if line == "OK":
                acknowledged = True

            if line.startswith("+CDNSGIP:"):
                fields = line.split(":", 1)[1].split(",")

                if fields[0].strip() != "1":
                    raise RetryableConnectionError(f"DNS failed: {line}")

                if len(fields) == 3:
                    name = fields[1].strip().strip('"')
                    if name.lower() != host.lower():
                        raise RuntimeError("DNS hostname mismatch")

                    value = fields[2].strip().strip('"')
                    try:
                        address = str(ipaddress.IPv4Address(value))
                    except ValueError:
                        continue

            if address and acknowledged:
                print("DNS resolved:", host, "->", address, flush=True)
                return address

        raise TimeoutError("DNS resolution timeout")

    def connect(self, ip):
        try:
            self.command("AT+CIPCLOSE=0", timeout=10)
        except (RuntimeError, TimeoutError):
            pass

        time.sleep(2)
        self.modem.reset_input_buffer()

        self.command("AT+CIPRXGET=1")

        self.command(
            f'AT+CIPOPEN=0,"TCP","{ip}",443',
            expected="+CIPOPEN: 0,0"
        )

        print("TCP connected", flush=True)

    def send(self, data):
        for offset in range(0, len(data), 1500):
            chunk = data[offset:offset + 1500]

            self.modem.write(
                f"AT+CIPSEND=0,{len(chunk)}\r".encode()
            )

            deadline = time.monotonic() + 30
            prompt = b""

            while time.monotonic() < deadline:
                prompt += self.modem.read(1)

                if b">" in prompt:
                    break
                if b"+IPCLOSE:" in prompt or b"+CIPERROR" in prompt:
                    raise ConnectionError("SIM7028 TCP connection interrupted")
                if b"ERROR" in prompt:
                    raise RuntimeError(repr(prompt))
            else:
                raise TimeoutError("No send prompt")

            self.modem.write(chunk)
            self.modem.flush()

            deadline = time.monotonic() + 120

            while True:
                line = self.line(deadline)

                if line.startswith("+CIPSEND:"):
                    values = [
                        int(x.strip())
                        for x in line.split(":")[1].split(",")
                    ]

                    if values != [0, len(chunk), len(chunk)]:
                        raise RuntimeError(line)

                    print("TCP sent:", len(chunk), flush=True)
                    break

                if line.startswith(("+IPCLOSE:", "+CIPERROR")):
                    raise ConnectionError("SIM7028 TCP connection interrupted")

                if line == "ERROR":
                    raise ConnectionError("SIM7028 TCP send failed")

    def receive(self, timeout=None):
        if timeout is None:
            timeout = RECEIVE_TIMEOUT_SECONDS
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            lines = self.command(
                "AT+CIPRXGET=4,0", timeout=15
            )

            available = None

            for line in lines:
                match = re.fullmatch(
                    r"\+CIPRXGET:\s*4,0,(\d+)", line
                )
                if match:
                    available = int(match.group(1))

            if available is None:
                if any(line.startswith("+IPCLOSE") for line in lines):
                    raise ModemConnectionClosed("Server closed the connection")
                raise RuntimeError(f"Invalid buffer reply: {lines}")

            if not available and any(
                line.startswith("+IPCLOSE") for line in lines
            ):
                raise ModemConnectionClosed("Server closed the connection")

            if available:
                count = min(available, 750)

                lines = self.command(
                    f"AT+CIPRXGET=3,0,{count}",
                    timeout=30
                )

                for index, line in enumerate(lines):
                    match = re.fullmatch(
                        r"\+CIPRXGET:\s*3,0,(\d+),(\d+)",
                        line
                    )

                    if match:
                        size = int(match.group(1))
                        data = bytes.fromhex(lines[index + 1])

                        if len(data) != size:
                            raise RuntimeError("RX length mismatch")

                        print("TCP received:", size, flush=True)
                        return data

                raise RuntimeError("Missing hexadecimal payload")

            time.sleep(self.poll_interval)

        raise TimeoutError("No incoming TCP data")

    def close(self):
        try:
            self.command("AT+CIPCLOSE=0", timeout=15)
        except (RuntimeError, TimeoutError):
            pass


def _post_json_once(host, ip, path, payload, port="/dev/ttyACM0"):
    """Send JSON using Raspberry Pi-managed TLS over SIM7028."""

    if ip is not None:
        ipaddress.IPv4Address(ip)

    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Invalid hostname")

    if not path.startswith("/") or any(c.isspace() for c in path):
        raise ValueError("Invalid request path")

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2

    incoming = ssl.MemoryBIO()
    outgoing = ssl.MemoryBIO()

    tls = context.wrap_bio(
        incoming,
        outgoing,
        server_hostname=host
    )

    with serial.Serial(
        port, 115200, timeout=1
    ) as modem:

        modem.reset_input_buffer()
        tcp = ModemTCP(modem)

        def flush_tls():
            while outgoing.pending:
                tcp.send(outgoing.read())

        def receive_tls():
            incoming.write(tcp.receive())

        request_started = False

        try:
            tcp.ensure_network()
            tcp.connect(ip if ip is not None else tcp.resolve(host))

            print("Starting TLS handshake", flush=True)

            while True:
                try:
                    tls.do_handshake()
                    flush_tls()
                    break
                except ssl.SSLWantReadError:
                    flush_tls()
                    receive_tls()
                except ssl.SSLWantWriteError:
                    flush_tls()

            print("TLS handshake successful:", tls.version())
            print("Server certificate verified")
            print("Cipher:", tls.cipher())

            body = json.dumps(payload).encode()

            request = (
                f"POST {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode() + body

            request_started = True
            remaining = request

            while remaining:
                try:
                    written = tls.write(remaining)
                    remaining = remaining[written:]
                    flush_tls()
                except ssl.SSLWantReadError:
                    flush_tls()
                    receive_tls()
                except ssl.SSLWantWriteError:
                    flush_tls()

            print("Encrypted HTTPS POST sent", flush=True)

            response = bytearray()

            while True:
                try:
                    data = tls.read(4096)
                    if not data:
                        break
                    response.extend(data)

                    if b"\r\n\r\n" in response:
                        header, payload = response.split(
                            b"\r\n\r\n", 1
                        )

                        match = re.search(
                            rb"(?im)^content-length:\s*(\d+)",
                            header
                        )

                        if match and len(payload) >= int(match.group(1)):
                            break

                    if len(response) > 65536:
                        raise RuntimeError("Response too large")

                except ssl.SSLWantReadError:
                    flush_tls()
                    receive_tls()

                except ssl.SSLZeroReturnError:
                    break

            return parse_http_response(bytes(response))

        except ssl.SSLError:
            raise

        except (TimeoutError, ConnectionError) as exc:
            if request_started:
                raise

            if str(exc) == "Network registration denied":
                raise

            raise RetryableConnectionError(str(exc)) from exc

        finally:
            tcp.close()




def parse_http_response(response):
    """Parse a complete HTTP response; a cut-off one is a network fault.

    The request was already sent, so callers must not resend it blindly:
    ConnectionError lets each service apply its own recovery policy.
    """
    if b"\r\n\r\n" not in response:
        raise ConnectionError(
            f"Incomplete HTTPS response ({len(response)} bytes)"
        )

    header, body = response.split(b"\r\n\r\n", 1)

    try:
        status = int(header.splitlines()[0].split()[1])
    except (IndexError, ValueError):
        raise ConnectionError("Invalid HTTPS status line")

    match = re.search(rb"(?im)^content-length:\s*(\d+)", header)

    if match and len(body) < int(match.group(1)):
        raise ConnectionError("Incomplete HTTPS response body")

    try:
        return status, json.loads(body)
    except ValueError:
        # Cloudflare returns HTML for 5xx tunnel errors.
        if status >= 500:
            return status, {}
        raise ConnectionError("Invalid HTTPS response body")


def post_json(
    host, ip, path, payload,
    port="/dev/ttyACM0", attempts=3
):
    """Retry temporary failures before POST transmission."""

    if not 1 <= attempts <= 3:
        raise ValueError("Attempts must be between 1 and 3")

    for attempt in range(attempts):
        try:
            return _post_json_once(
                host, ip, path, payload, port
            )

        except RetryableConnectionError:
            if attempt + 1 == attempts:
                raise

            delay = 2 ** (attempt + 1)

            print(
                f"Connection interrupted. Retrying in {delay}s",
                flush=True
            )

            time.sleep(delay)
