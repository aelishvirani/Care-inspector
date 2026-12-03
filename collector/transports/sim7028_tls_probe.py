"""Experimental Raspberry Pi-managed TLS probe over SIM7028."""

import ssl
import serial
import time
import sys


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: sim7028_tls_probe.py HOSTNAME")

    host = sys.argv[1]

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2

    incoming = ssl.MemoryBIO()
    outgoing = ssl.MemoryBIO()

    tls = context.wrap_bio(
        incoming,
        outgoing,
        server_hostname=host,
    )

    try:
        tls.do_handshake()
    except ssl.SSLWantReadError:
        pass

    packet = outgoing.read()
    print("TLS ClientHello:", len(packet), "bytes")

    if not 1 <= len(packet) <= 1500:
        raise RuntimeError("Invalid packet size")

    with serial.Serial(
        "/dev/ttyACM0", 115200, timeout=1
    ) as modem:
        modem.reset_input_buffer()

        modem.write(b'AT+CIPCLOSE=0\r')
        time.sleep(2)
        modem.reset_input_buffer()

        modem.write(b'AT+CIPOPEN=0,"TCP","104.16.231.132",443\r')

        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            line = modem.readline().decode(errors="replace").strip()
            if line:
                print(line)
            if line == "+CIPOPEN: 0,0":
                break
            if line == "ERROR":
                raise RuntimeError("TCP connection failed")
        else:
            raise TimeoutError("TCP connection timeout")

        modem.write(f"AT+CIPSEND=0,{len(packet)}\r".encode())
        response = modem.read_until(b">")
        print("Modem prompt:", response)

        if b">" not in response:
            raise RuntimeError("Send prompt not received")

        modem.write(packet)
        modem.flush()
        deadline = time.monotonic() + 120

        while time.monotonic() < deadline:
            line = modem.readline().decode(errors="replace").strip()
            if line:
                print(line)
            if line.startswith("+CIPSEND:"):
                return
            if line == "ERROR":
                raise RuntimeError("TCP transmission failed")
        raise TimeoutError("No send acknowledgement")


if __name__ == "__main__":
    main()
