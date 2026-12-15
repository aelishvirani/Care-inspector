import ssl
import unittest
from unittest.mock import patch, MagicMock

from collector.transports.sim7028_https import post_json, ModemTCP, RetryableConnectionError


class SIM7028HTTPSTests(unittest.TestCase):

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_ip(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "invalid", "/test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_hostname(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("https://example.com", "1.1.1.1", "/test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_invalid_path(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "1.1.1.1", "test", {})
        serial_mock.assert_not_called()

    @patch("collector.transports.sim7028_https.serial.Serial")
    def test_header_injection_rejected(self, serial_mock):
        with self.assertRaises(ValueError):
            post_json("example.com", "1.1.1.1", "/test\r\n", {})
        serial_mock.assert_not_called()



    def test_dns_success(self):
        modem = MagicMock()
        tcp = ModemTCP(modem)

        with patch.object(tcp, "line", side_effect=[
            "OK",
            '+CDNSGIP: 1,"example.com","104.16.231.132"',
        ]):
            self.assertEqual(
                tcp.resolve("example.com"),
                "104.16.231.132"
            )

    def test_dns_failure(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "line", side_effect=[
            "OK",
            "+CDNSGIP: 0,8",
        ]):
            with self.assertRaises(RetryableConnectionError):
                tcp.resolve("example.com")

    def test_dns_hostname_mismatch(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "line", side_effect=[
            "OK",
            '+CDNSGIP: 1,"other.com","1.1.1.1"',
        ]):
            with self.assertRaises(RuntimeError):
                tcp.resolve("example.com")

    def test_dns_timeout(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(
            tcp, "line", side_effect=TimeoutError
        ):
            with self.assertRaises(TimeoutError):
                tcp.resolve("example.com")



    def test_network_already_active(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", side_effect=[
            ["OK"],
            ["+CEREG: 0,5", "OK"],
            ["+NETOPEN: 1", "OK"],
        ]) as command:
            tcp.ensure_network()
            self.assertEqual(command.call_count, 3)

    def test_network_automatic_activation(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", side_effect=[
            ["OK"],
            ["+CEREG: 0,5", "OK"],
            ["+NETOPEN: 0", "OK"],
            ["OK", "+NETOPEN: 0"],
            ["+NETOPEN: 1", "OK"],
        ]) as command:
            tcp.ensure_network()
            self.assertEqual(command.call_count, 5)

    def test_stalled_receive_gives_up_after_thirty_seconds(self):
        from collector.transports import sim7028_https

        tcp = ModemTCP(MagicMock())
        clock = {"now": 1000.0}

        def sleep(seconds):
            clock["now"] += seconds

        with patch.object(tcp, "command",
                          return_value=["+CIPRXGET: 4,0,0", "OK"]), \
             patch.object(sim7028_https.time, "monotonic",
                          side_effect=lambda: clock["now"]), \
             patch.object(sim7028_https.time, "sleep", side_effect=sleep):
            with self.assertRaises(TimeoutError):
                tcp.receive()

        self.assertEqual(sim7028_https.RECEIVE_TIMEOUT_SECONDS, 30)
        self.assertGreaterEqual(clock["now"] - 1000.0, 30)
        self.assertLess(clock["now"] - 1000.0, 32)

    def test_server_closed_connection_reported_at_once(self):
        from collector.transports.sim7028_https import ModemConnectionClosed

        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", return_value=[
            "+IPCLOSE: 0,1", "+CIPRXGET: 4,0,0", "OK",
        ]):
            with self.assertRaises(ModemConnectionClosed):
                tcp.receive()

    def test_data_left_after_close_is_still_read(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", side_effect=[
            ["+IPCLOSE: 0,1", "+CIPRXGET: 4,0,2", "OK"],
            ["+CIPRXGET: 3,0,2,0", "6869", "OK"],
        ]):
            self.assertEqual(tcp.receive(), b"hi")

    def test_network_registration_denied(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", side_effect=[
            ["OK"],
            ["+CEREG: 0,3", "OK"],
        ]):
            with self.assertRaises(ConnectionError):
                tcp.ensure_network()

    def test_network_activation_failed(self):
        tcp = ModemTCP(MagicMock())

        with patch.object(tcp, "command", side_effect=[
            ["OK"],
            ["+CEREG: 0,1", "OK"],
            ["+NETOPEN: 0", "OK"],
            ["OK", "+NETOPEN: 0"],
            ["+NETOPEN: 0", "OK"],
        ]):
            with self.assertRaises(ConnectionError):
                tcp.ensure_network()



    @patch("collector.transports.sim7028_https.time.sleep")
    @patch("collector.transports.sim7028_https._post_json_once")
    def test_retry_success(self, request, sleep):
        request.side_effect = [
            RetryableConnectionError("Connection timeout"),
            (200, {"received": True}),
        ]

        result = post_json("example.com", None, "/test", {})

        self.assertEqual(result, (200, {"received": True}))
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(2)

    @patch("collector.transports.sim7028_https.time.sleep")
    @patch("collector.transports.sim7028_https._post_json_once")
    def test_retry_limit(self, request, sleep):
        request.side_effect = RetryableConnectionError("Unavailable")

        with self.assertRaises(RetryableConnectionError):
            post_json("example.com", None, "/test", {})

        self.assertEqual(request.call_count, 3)
        self.assertEqual(
            [c.args for c in sleep.call_args_list],
            [(2,), (4,)]
        )

    @patch("collector.transports.sim7028_https._post_json_once")
    def test_certificate_failure_not_retried(self, request):
        request.side_effect = ssl.SSLCertVerificationError(
            "Invalid certificate"
        )

        with self.assertRaises(ssl.SSLCertVerificationError):
            post_json("example.com", None, "/test", {})

        self.assertEqual(request.call_count, 1)

    @patch("collector.transports.sim7028_https._post_json_once")
    def test_uncertain_post_not_retried(self, request):
        request.side_effect = TimeoutError("Response lost")

        with self.assertRaises(TimeoutError):
            post_json("example.com", None, "/test", {})

        self.assertEqual(request.call_count, 1)

    def test_invalid_attempts(self):
        for attempts in (0, 4):
            with self.assertRaises(ValueError):
                post_json(
                    "example.com", None, "/test", {},
                    attempts=attempts
                )




class HttpResponseParsingTests(unittest.TestCase):

    def test_complete_response(self):
        from collector.transports.sim7028_https import parse_http_response
        body = b'{"ok": true}'
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\n\r\n" + body
        )
        self.assertEqual(parse_http_response(response), (200, {"ok": True}))

    def test_cut_off_response_is_connection_error(self):
        from collector.transports.sim7028_https import parse_http_response
        for response in (
            b"HTTP/1.1 200 OK\r\nConte",
            b"",
            b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{\"ok\"",
            b"HTTP/1.1 200 OK\r\n\r\nnot json",
        ):
            with self.subTest(response=response):
                with self.assertRaises(ConnectionError):
                    parse_http_response(response)

    def test_cloudflare_html_error_keeps_status(self):
        from collector.transports.sim7028_https import parse_http_response
        self.assertEqual(
            parse_http_response(b"HTTP/1.1 530 \r\n\r\n<html>error</html>"),
            (530, {}),
        )


if __name__ == "__main__":
    unittest.main()
