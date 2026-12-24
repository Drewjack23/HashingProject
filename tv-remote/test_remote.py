"""Runs the real server against a fake Roku.  python3 -m unittest"""
import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import remote


class FakeRoku(BaseHTTPRequestHandler):
    presses, limited, power = [], False, "PowerOn"

    def log_message(self, *a):
        pass

    def answer(self, status, body=b"", ctype="text/xml"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        cls = FakeRoku
        if self.path == "/query/device-info":
            self.answer(200, ("<device-info><user-device-name>Living Room</user-device-name>"
                              "<model-name>Test TV</model-name><is-tv>true</is-tv><power-mode>%s</power-mode>"
                              "<ecp-setting-mode>%s</ecp-setting-mode></device-info>"
                              % (cls.power, "limited" if cls.limited else "enabled")).encode())
        elif self.path == "/query/apps":
            self.answer(200, b'<apps><app id="12" type="appl">Netflix</app><app id="837" type="appl">YouTube</app>'
                             b'<app id="tvinput.hdmi1" type="tvin">HDMI 1</app></apps>')
        else:
            self.answer(404)

    def do_POST(self):
        if FakeRoku.limited:
            return self.answer(403)
        FakeRoku.presses.append(self.path)
        self.answer(200)


def start(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class RemoteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tv, cls.app = start(FakeRoku), start(remote.Handler)
        remote.ROKU_PORT = cls.tv.server_port

    @classmethod
    def tearDownClass(cls):
        for s in (cls.tv, cls.app):
            s.shutdown()
            s.server_close()

    def setUp(self):
        FakeRoku.presses, FakeRoku.limited, FakeRoku.power = [], False, "PowerOn"

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.app.server_port)
        c.request(method, path, json.dumps(body) if body else None,
                  {"X-TV-Remote": "1"} if headers is None else headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data)

    def post(self, path, value="", ip="127.0.0.1"):
        return self.call("POST", path, {"ip": ip, "value": value})

    def test_every_page_button_is_a_known_key(self):
        import re
        keys = set(re.findall(r'data-key="(\w+)"', remote.PAGE))
        self.assertTrue(keys and keys <= remote.KEYS)
        for k in keys:
            self.assertEqual(self.post("/api/key", k)[0], 200)
        self.assertEqual(len(FakeRoku.presses), len(keys))

    def test_text_is_encoded_in_order(self):
        self.post("/api/text", "a /é")
        self.assertEqual(FakeRoku.presses, ["/keypress/Lit_" + c for c in ("a", "%20", "%2F", "%C3%A9")])

    def test_power_goes_both_ways(self):
        self.post("/api/power")
        FakeRoku.power = "Ready"
        self.post("/api/power")
        self.assertEqual(FakeRoku.presses, ["/keypress/PowerOff", "/keypress/PowerOn"])

    def test_apps_and_launch(self):
        self.assertEqual([a["name"] for a in self.call("GET", "/api/apps?ip=127.0.0.1")[1]], ["Netflix", "YouTube"])
        self.post("/api/launch", "12")
        self.assertEqual(FakeRoku.presses, ["/launch/12"])

    def test_limited_mode_is_reported(self):
        FakeRoku.limited = True
        self.assertEqual(self.post("/api/key", "Home")[1]["error"], "blocked")
        self.assertEqual(self.call("GET", "/api/info?ip=127.0.0.1")[1]["mode"], "limited")

    def test_bad_requests_never_reach_a_tv(self):
        self.assertEqual(self.post("/api/key", "../launch/12")[0], 400)
        self.assertEqual(self.post("/api/key", "Home", ip="8.8.8.8")[1]["error"], "bad_ip")
        body = {"ip": "127.0.0.1", "value": "Home"}
        self.assertEqual(self.call("POST", "/api/key", body, {})[0], 403)
        self.assertEqual(self.call("POST", "/api/key", body, {"X-TV-Remote": "1", "Host": "evil.example"})[0], 403)
        self.assertEqual(FakeRoku.presses, [])

    def test_discover(self):
        with mock.patch.object(remote, "ssdp_search", return_value={"127.0.0.1"}):
            self.assertEqual(self.call("GET", "/api/discover")[1][0]["name"], "Living Room")


if __name__ == "__main__":
    unittest.main()
