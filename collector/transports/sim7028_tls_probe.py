"""Experimental host-managed HTTPS over SIM7028 raw TCP."""

import ssl
import serial
import time
import sys
import re
import json
import ipaddress


class ModemTCP:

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

                if line == "ERROR":
                    raise RuntimeError("TCP send failed")

    def receive(self, timeout=180):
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
                raise RuntimeError(f"Invalid buffer reply: {lines}")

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

            time.sleep(1)

        raise TimeoutError("No incoming TCP data")

    def close(self):
        try:
            self.command("AT+CIPCLOSE=0", timeout=15)
        except (RuntimeError, TimeoutError):
            pass


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Usage: sim7028_tls_probe.py HOST [IP]")

    host = sys.argv[1]
    ip = sys.argv[2] if len(sys.argv) == 3 else "104.16.231.132"
    ipaddress.IPv4Address(ip)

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
        "/dev/ttyACM0", 115200, timeout=1
    ) as modem:

        modem.reset_input_buffer()
        tcp = ModemTCP(modem)

        def flush_tls():
            while outgoing.pending:
                tcp.send(outgoing.read())

        def receive_tls():
            incoming.write(tcp.receive())

        try:
            tcp.connect(ip)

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

            body = json.dumps({
                "device_id": "sim7028-test-001",
                "status": "READY"
            }).encode()

            request = (
                "POST /api/test/sim7028 HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode() + body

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

            print(response.decode(errors="replace"))

            header, payload = bytes(response).split(b"\r\n\r\n", 1)

            if header.splitlines()[0].split()[1] != b"200":
                raise RuntimeError("HTTPS request failed")

            result = json.loads(payload)

            if result != {
                "received": True,
                "device_id": "sim7028-test-001",
                "status": "READY"
            }:
                raise RuntimeError("Unexpected acknowledgement")

            print("SUCCESS: Verified HTTPS POST over SIM7028")

        finally:
            tcp.close()


if __name__ == "__main__":
    main()
