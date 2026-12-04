"""Máy chủ cho bản web: phục vụ app và lưu tiến độ học của từng tài khoản.

Chạy:  python server.py            (mở http://localhost:8000)
       python server.py --host 0.0.0.0 --port 8000   (cho máy khác trong mạng truy cập)

Tiến độ lưu trong thư mục data/ cạnh file này, nên xóa app / xóa dữ liệu trình duyệt
vẫn còn: đăng nhập lại là tải về. Chỉ dùng thư viện chuẩn của Python.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
USERS_FILE = DATA / "users.json"
MAX_BODY = 2 * 1024 * 1024  # tiến độ thật chỉ vài chục KB
USER_RE = re.compile(r"^[a-z0-9_]{3,32}$")
# thầy giáo AI miễn phí: Ollama chạy mô hình trên chính máy này; app gọi qua /api/ai để
# không vướng CORS và để điện thoại trong cùng mạng cũng dùng được
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
_tts_cache = {}  # câu → mp3, để bấm lại không phải tải lại
OLLAMA_DOWN ="Chưa bật Ollama trên máy tính. Hãy mở ứng dụng Ollama (hoặc chạy: ollama serve) rồi thử lại."
_lock = threading.Lock()


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def _hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # ghi file tạm rồi thay, không hỏng file khi đang ghi bị tắt


def _load_users():
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _progress_file(user):
    return DATA / "progress" / f"{user}.json"


class Handler(SimpleHTTPRequestHandler):
    # ---------- tiện ích ----------
    def _json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(n))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _auth_user(self):
        """Tài khoản ứng với token trong header Authorization: Bearer <token>, hoặc None."""
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        h = _hash_token(auth[7:].strip())
        for user, info in _load_users().items():
            if any(hmac.compare_digest(h, t) for t in info.get("tokens", [])):
                return user
        return None

    def end_headers(self):
        # app tự kiểm tra bản mới qua service worker; không để trình duyệt giữ bản cũ của sw.js
        if self.path.split("?")[0].endswith("sw.js"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def translate_path(self, path):
        # không cho tải dữ liệu tài khoản / mã nguồn máy chủ qua đường dẫn tĩnh
        clean = path.split("?")[0].split("#")[0]
        if clean.startswith("/data") or clean.startswith("/.") or clean.endswith(".py"):
            return str(ROOT / "__not_found__")
        return super().translate_path(path)

    def _ollama(self, method, path, body=None):
        """Chuyển yêu cầu tới Ollama và trả nguyên kết quả (kể cả lỗi như chưa tải mô hình)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(OLLAMA_URL + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            r = urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            return self._json(502, {"error": OLLAMA_DOWN})
        # chuyển tiếp từng đoạn ngay khi Ollama viết ra (stream): app hiện chữ dần, không phải chờ hết câu.
        # Không có Content-Length: HTTP/1.0 đóng kết nối là hết dữ liệu.
        with r:
            self.send_response(r.status)
            self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while chunk := r.read1(4096):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, TimeoutError):
                pass  # người dùng rời màn hình giữa chừng / Ollama ngắt

    def _tts(self):
        """Giọng đọc tiếng Trung dự phòng cho máy không cài giọng zh (lấy từ Google Dịch)."""
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0].strip()
        if not q or len(q) > 100:
            return self._json(400, {"error": "Câu cần đọc trống hoặc quá dài"})
        audio = _tts_cache.get(q)
        if audio is None:
            url = "https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=zh-CN&q=" + urllib.parse.quote(q)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as r:
                    audio = r.read()
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                return self._json(502, {"error": "Không lấy được giọng đọc, hãy kiểm tra mạng"})
            if len(_tts_cache) >= 500:
                _tts_cache.clear()  # shortcut: xóa cả bộ nhớ đệm khi đầy, đủ cho vài trăm câu mẫu
            _tts_cache[q] = audio
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(audio)))
        self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(audio)

    # ---------- API ----------
    def do_POST(self):
        if self.path == "/api/ai":
            body = self._body()
            if body is None:
                return self._json(400, {"error": "Dữ liệu gửi lên không hợp lệ"})
            return self._ollama("POST", "/api/chat", body)
        if self.path not in ("/api/register", "/api/login"):
            return self._json(404, {"error": "Không có đường dẫn này"})
        body = self._body()
        if body is None:
            return self._json(400, {"error": "Dữ liệu gửi lên không hợp lệ"})
        user = str(body.get("user", "")).strip().lower()
        password = str(body.get("password", ""))
        if not USER_RE.match(user):
            return self._json(400, {"error": "Tên đăng nhập 3–32 ký tự, chỉ gồm chữ thường không dấu, số và _"})
        if not 6 <= len(password) <= 200:
            return self._json(400, {"error": "Mật khẩu cần ít nhất 6 ký tự"})
        with _lock:
            users = _load_users()
            info = users.get(user)
            if self.path == "/api/register":
                if info:
                    return self._json(409, {"error": "Tên đăng nhập đã có người dùng"})
                salt = secrets.token_hex(16)
                info = users[user] = {"salt": salt, "hash": _hash_password(password, salt), "tokens": []}
            elif not info or not hmac.compare_digest(info["hash"], _hash_password(password, info["salt"])):
                time.sleep(0.5)  # làm chậm việc dò mật khẩu
                return self._json(401, {"error": "Sai tên đăng nhập hoặc mật khẩu"})
            token = secrets.token_urlsafe(32)
            info["tokens"] = (info.get("tokens", []) + [_hash_token(token)])[-10:]  # giữ 10 máy gần nhất
            _write_json(USERS_FILE, users)
        return self._json(200, {"user": user, "token": token})

    def do_GET(self):
        if self.path == "/api/ai/models":  # danh sách mô hình đã tải, để app kiểm tra kết nối
            return self._ollama("GET", "/api/tags")
        if self.path.startswith("/api/tts?"):
            return self._tts()
        if self.path.split("?")[0] != "/api/progress":
            return super().do_GET()
        user = self._auth_user()
        if not user:
            return self._json(401, {"error": "Phiên đăng nhập hết hạn, hãy đăng nhập lại"})
        try:
            saved = json.loads(_progress_file(user).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return self._json(200, saved)

    def do_PUT(self):
        if self.path != "/api/progress":
            return self._json(404, {"error": "Không có đường dẫn này"})
        user = self._auth_user()
        if not user:
            return self._json(401, {"error": "Phiên đăng nhập hết hạn, hãy đăng nhập lại"})
        body = self._body()
        if body is None or not isinstance(body.get("data"), dict) or not isinstance(body.get("updatedAt"), (int, float)):
            return self._json(400, {"error": "Dữ liệu tiến độ không hợp lệ"})
        with _lock:
            _write_json(_progress_file(user), {"data": body["data"], "updatedAt": body["updatedAt"]})
        return self._json(200, {"ok": True})


def make_server(host="127.0.0.1", port=8000):
    return ThreadingHTTPServer((host, port), partial(Handler, directory=str(ROOT)))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    srv = make_server(args.host, args.port)
    print(f"Đang chạy tại http://localhost:{args.port}  (Ctrl+C để dừng)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
