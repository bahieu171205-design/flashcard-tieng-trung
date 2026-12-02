"""Kiểm tra máy chủ lưu tiến độ:  python test_server.py"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import server


def call(base, method, path, body=None, token=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        server.DATA = Path(self.tmp.name)
        server.USERS_FILE = server.DATA / "users.json"
        self.srv = server.make_server("127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def test_register_save_load(self):
        st, body = call(self.base, "POST", "/api/register", {"user": "Lan_01", "password": "matkhau1"})
        self.assertEqual(st, 200)
        token = json.loads(body)["token"]
        self.assertEqual(json.loads(call(self.base, "GET", "/api/progress", token=token)[1]), {})
        data = {"data": {"progress": {"known": ["a"]}}, "updatedAt": 123}
        self.assertEqual(call(self.base, "PUT", "/api/progress", data, token)[0], 200)
        # đăng nhập từ "máy khác" lấy lại đúng dữ liệu
        st, body = call(self.base, "POST", "/api/login", {"user": "lan_01", "password": "matkhau1"})
        self.assertEqual(st, 200)
        token2 = json.loads(body)["token"]
        self.assertEqual(json.loads(call(self.base, "GET", "/api/progress", token=token2)[1]), data)

    def test_rejects_bad_input(self):
        self.assertEqual(call(self.base, "POST", "/api/register", {"user": "a", "password": "matkhau1"})[0], 400)
        self.assertEqual(call(self.base, "POST", "/api/register", {"user": "lan", "password": "123"})[0], 400)
        call(self.base, "POST", "/api/register", {"user": "lan", "password": "matkhau1"})
        self.assertEqual(call(self.base, "POST", "/api/register", {"user": "lan", "password": "khac1234"})[0], 409)
        self.assertEqual(call(self.base, "POST", "/api/login", {"user": "lan", "password": "saimatkhau"})[0], 401)
        self.assertEqual(call(self.base, "GET", "/api/progress", token="token-bia")[0], 401)
        self.assertEqual(call(self.base, "PUT", "/api/progress", {"data": {}, "updatedAt": 1})[0], 401)

    def test_ai_proxy_reports_ollama_down(self):
        server.OLLAMA_URL = "http://127.0.0.1:9"  # cổng không có gì chạy
        st, body = call(self.base, "POST", "/api/ai", {"model": "qwen2.5:7b", "messages": []})
        self.assertEqual(st, 502)
        self.assertIn("Ollama", json.loads(body)["error"])
        self.assertEqual(call(self.base, "GET", "/api/ai/models")[0], 502)

    def test_data_not_served_statically(self):
        call(self.base, "POST", "/api/register", {"user": "lan", "password": "matkhau1"})
        self.assertEqual(call(self.base, "GET", "/data/users.json")[0], 404)
        self.assertEqual(call(self.base, "GET", "/server.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
