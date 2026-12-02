"""Bang Bang Private — HTTP + login + static + start policy/socket threads."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from contextlib import ExitStack, suppress
import datetime
import email.utils
from functools import lru_cache
import gzip
from http import HTTPStatus
import io
import os
import json
import logging
import posixpath
import re
import ssl
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass

ROOT = Path(__file__).resolve().parents[1]
WWW = ROOT / "www"
_WWW_ROOT = WWW.resolve()
DATA = ROOT / "data"

sys.path.insert(0, str(Path(__file__).resolve().parent))


from auth_store import Store
import godot_api
import player_chat
from storage_import import initialize
from storage import connection, SCHEMA_VERSION
from server_logging import configure, get_logger, LEVELS
import admin_buff
import capi
import characters
from character_info import HTTP_ROUTES as CHARACTER_ROUTES
from cpp_backend import initialize as initialize_acceleration, status as acceleration_status
from guild_protocol import HTTP_ROUTES as GUILD_ROUTES
import offline_mail
import profile_http

log = get_logger('http')


def _origin_urlparse(target: str):
    if target.startswith('/'):
        target = '/' + target.lstrip('/')
    return urlparse(target)

STORE = Store()
CAPI_ROUTES = GUILD_ROUTES | CHARACTER_ROUTES
_EMPTY_XML = b'<?xml version="1.0" encoding="utf-8"?><config><localDatas></localDatas></config>'
_ADMIN_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
)
_MIRROR_SSL = ssl.create_default_context()
_MAX_MIRROR_BYTES = 16 * 1024 * 1024
_MAX_JSON_BODY = 1024 * 1024
_COMPRESSIBLE_EXTS = frozenset({".html", ".js", ".mjs", ".css", ".json", ".xml", ".svg", ".txt", ".wasm"})
_GZIP_MIN_BYTES = 512
_GZIP_MAX_RAW_BYTES = 128 * 1024 * 1024
_GZIP_CACHE_MAX_BYTES = 48 * 1024 * 1024
_GZIP_LEVEL = 4


class _GzipCache:
    """Bounded thread-safe LRU cache for gzipped static responses."""

    def __init__(self, max_bytes: int = _GZIP_CACHE_MAX_BYTES) -> None:
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, int, int], bytes | None] = OrderedDict()
        self._inflight: dict[tuple[str, int, int], threading.Event] = {}
        self._total_bytes = 0

    def get(self, path_str: str, st: os.stat_result) -> bytes | None:
        if st.st_size < _GZIP_MIN_BYTES or st.st_size > _GZIP_MAX_RAW_BYTES:
            return None
        key = (path_str, st.st_mtime_ns, st.st_size)
        while True:
            with self._lock:
                if key in self._entries:
                    self._entries.move_to_end(key)
                    return self._entries[key]
                event = self._inflight.get(key)
                if event is None:
                    event = threading.Event()
                    self._inflight[key] = event
                    break
            event.wait()

        try:
            raw = Path(path_str).read_bytes()
            compressed = gzip.compress(raw, compresslevel=_GZIP_LEVEL, mtime=0)
            value = compressed if len(compressed) < len(raw) else None
        except BaseException:
            with self._lock:
                self._inflight.pop(key, None)
                event.set()
            raise

        with self._lock:
            self._inflight.pop(key, None)
            if key not in self._entries and (value is None or len(value) <= self._max_bytes):
                self._entries[key] = value
                if value is not None:
                    self._total_bytes += len(value)
                while self._total_bytes > self._max_bytes and self._entries:
                    _, evicted = self._entries.popitem(last=False)
                    if evicted is not None:
                        self._total_bytes -= len(evicted)
            event.set()
        return value


_GZIP_CACHE = _GzipCache()


def _accepts_gzip(header_value: str | None) -> bool:
    if not header_value:
        return False
    wildcard_ok = False
    for item in header_value.split(","):
        coding, _, params = item.strip().lower().partition(";")
        if coding not in ("gzip", "*"):
            continue
        q = 1.0
        for param in params.split(";"):
            k, _, v = param.strip().partition("=")
            if k == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if coding == "gzip":
            return q > 0.0
        wildcard_ok = q > 0.0
    return wildcard_ok


def _etag_matches(header_value: str | None, etag: str) -> bool:
    if not header_value:
        return False
    if header_value.strip() == "*":
        return True
    for candidate in header_value.split(","):
        tag = candidate.strip()
        if tag.startswith("W/"):
            tag = tag[2:].strip()
        if tag == etag:
            return True
    return False


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    offline_assets = False
    godot_assets_dir: Path | None = None
    secure_web_session = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WWW), **kwargs)

    def end_headers(self) -> None:
        path = urlparse(getattr(self, 'path', '')).path
        if admin_buff.page_path(path):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', _ADMIN_CSP)
        elif (
            path.endswith(('.html', '.js', '.css', '.json'))
            and not path.startswith(('/api/', '/capi'))
            and path != '/health'
            and not any(b'cache-control:' in line.lower() for line in getattr(self, '_headers_buffer', ()))
        ):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def send_head(self):
        raw_path = self.translate_path(self.path)
        if os.path.isdir(raw_path):
            parts = _origin_urlparse(self.path)
            safe_path = "/" + parts.path.lstrip("/")
            if not safe_path.endswith('/'):
                self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                new_url = parts._replace(scheme='', netloc='', path=safe_path + '/').geturl()
                self.send_header('Location', new_url)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return None
            for index in self.index_pages:
                candidate = os.path.join(raw_path, index)
                if os.path.isfile(candidate):
                    raw_path = candidate
                    break
            else:
                self.send_error(HTTPStatus.FORBIDDEN, 'Directory listing disabled')
                return None

        if raw_path.endswith('/'):
            self.send_error(HTTPStatus.NOT_FOUND, 'File not found')
            return None

        try:
            resolved = Path(raw_path).resolve()
        except OSError:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return None
        if not resolved.is_relative_to(_WWW_ROOT):
            self.send_error(HTTPStatus.FORBIDDEN)
            return None

        try:
            f = open(resolved, 'rb')
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, 'File not found')
            return None

        try:
            fs = os.fstat(f.fileno())
            url_path = urlparse(self.path).path
            is_admin = admin_buff.page_path(url_path)
            ext = resolved.suffix.lower()
            compressible = ext in _COMPRESSIBLE_EXTS and fs.st_size >= _GZIP_MIN_BYTES
            want_gzip = compressible and 'Range' not in self.headers and _accepts_gzip(self.headers.get('Accept-Encoding'))
            raw_etag = f'"{fs.st_mtime_ns:x}-{fs.st_size:x}"'
            gzip_etag = f'"{fs.st_mtime_ns:x}-{fs.st_size:x}-gzip"'

            if not is_admin:
                inm = self.headers.get('If-None-Match')
                if inm is not None:
                    matched_etag = gzip_etag if (want_gzip and _etag_matches(inm, gzip_etag)) else raw_etag if _etag_matches(inm, raw_etag) else None
                    if matched_etag is not None:
                        f.close()
                        self.send_response(HTTPStatus.NOT_MODIFIED)
                        if compressible:
                            self.send_header('Vary', 'Accept-Encoding')
                        self.send_header('ETag', matched_etag)
                        self.send_header('Last-Modified', self.date_time_string(fs.st_mtime))
                        self.end_headers()
                        return None
                elif 'If-Modified-Since' in self.headers:
                    try:
                        ims = email.utils.parsedate_to_datetime(self.headers['If-Modified-Since'])
                    except (TypeError, IndexError, OverflowError, ValueError):
                        ims = None
                    if ims is not None:
                        if ims.tzinfo is None:
                            ims = ims.replace(tzinfo=datetime.timezone.utc)
                        if ims.tzinfo is datetime.timezone.utc:
                            last_modif = datetime.datetime.fromtimestamp(fs.st_mtime, datetime.timezone.utc).replace(microsecond=0)
                            if last_modif <= ims:
                                f.close()
                                self.send_response(HTTPStatus.NOT_MODIFIED)
                                if compressible:
                                    self.send_header('Vary', 'Accept-Encoding')
                                if not want_gzip:
                                    self.send_header('ETag', raw_etag)
                                self.send_header('Last-Modified', self.date_time_string(fs.st_mtime))
                                self.end_headers()
                                return None

            ctype = self.guess_type(str(resolved))
            compressed = _GZIP_CACHE.get(str(resolved), fs) if (want_gzip and not is_admin) else None
            if compressed is not None:
                f.close()
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-type', ctype)
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Vary', 'Accept-Encoding')
                self.send_header('ETag', gzip_etag)
                self.send_header('Content-Length', str(len(compressed)))
                self.send_header('Last-Modified', self.date_time_string(fs.st_mtime))
                self.end_headers()
                return io.BytesIO(compressed)

            self.send_response(HTTPStatus.OK)
            self.send_header('Content-type', ctype)
            if ext in _COMPRESSIBLE_EXTS and not is_admin:
                self.send_header('Vary', 'Accept-Encoding')
            if not is_admin:
                self.send_header('ETag', raw_etag)
            self.send_header('Content-Length', str(fs.st_size))
            self.send_header('Last-Modified', self.date_time_string(fs.st_mtime))
            self.end_headers()
            return f
        except BaseException:
            f.close()
            raise

    def _serve_godot_asset(self, head_only: bool) -> bool:
        path = urlparse(self.path).path
        if not path.startswith("/godot/") or self.godot_assets_dir is None:
            return False
        status, file_path = godot_api.resolve_asset(path, self.godot_assets_dir)
        if status != 200 or file_path is None:
            self.send_error(status)
            return True
        fs = file_path.stat()
        ext = file_path.suffix.lower()
        compressible = ext in _COMPRESSIBLE_EXTS and fs.st_size >= _GZIP_MIN_BYTES
        want_gzip = compressible and _accepts_gzip(self.headers.get('Accept-Encoding'))
        raw_etag = f'"{fs.st_mtime_ns:x}-{fs.st_size:x}"'
        gzip_etag = f'"{fs.st_mtime_ns:x}-{fs.st_size:x}-gzip"'
        inm = self.headers.get('If-None-Match')
        if inm is not None:
            matched_etag = gzip_etag if (want_gzip and _etag_matches(inm, gzip_etag)) else raw_etag if _etag_matches(inm, raw_etag) else None
            if matched_etag is not None:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                if compressible:
                    self.send_header('Vary', 'Accept-Encoding')
                self.send_header('ETag', matched_etag)
                self.send_header('Cache-Control', 'public, max-age=3600')
                self.end_headers()
                return True
        ctype = self.guess_type(str(file_path))
        if head_only:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(fs.st_size))
            self.send_header("ETag", raw_etag)
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            return True
        compressed = _GZIP_CACHE.get(str(file_path), fs) if want_gzip else None
        payload = compressed if compressed is not None else file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if compressed is not None:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("ETag", gzip_etag)
        else:
            self.send_header("ETag", raw_etag)
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        return True

    def do_HEAD(self) -> None:
        path = _origin_urlparse(self.path).path
        if path.startswith('/api/admin/'):
            return admin_buff.handle(self)
        if admin_buff.page_path(path):
            if not admin_buff.protect_page(self):
                return
        if self._serve_godot_asset(head_only=True):
            return
        super().do_HEAD()

    def log_message(self, fmt: str, *args) -> None:
        log.info('[http] ' + fmt, *args)

    def log_request(self, code='-', size='-') -> None:
        status = int(code) if str(code).isdigit() else 0
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        if not log.isEnabledFor(level):
            return
        # Log status failures, including JSON responses that do not call send_error.
        # Avoid copying query tokens into persistent diagnostics.
        log.log(level, '[http] %s %s %s %s', self.command,
                urlparse(getattr(self, 'path', '')).path, code, size)

    def log_error(self, fmt: str, *args) -> None:
        # The status/path is recorded once by log_request().
        log.debug('[http] ' + fmt, *args)

    def _json(self, code: int, obj: dict, set_cookie: str | None = None, clear_cookie: bool = False) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=UTF-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        cookie_security = '; Secure' if self.secure_web_session else ''
        if clear_cookie:
            for cname in ("bb_web_session", "bb_session"):
                self.send_header(
                    "Set-Cookie",
                    f"{cname}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" + cookie_security,
                )
        elif set_cookie:
            for cname in ("bb_web_session", "bb_session"):
                self.send_header(
                    "Set-Cookie",
                    f"{cname}={set_cookie}; Path=/; Max-Age=86400; HttpOnly; SameSite=Lax" + cookie_security,
                )
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None) -> None:
        self.close_connection = True
        super().send_error(code, message, explain)

    def _read_chunked(self) -> bytes:
        buf = bytearray()
        while True:
            line = self.rfile.readline(4096)
            if not line.endswith(b'\n'):
                self.close_connection = True
                raise ValueError("Invalid chunked header")
            size_hex = line.split(b';', 1)[0].strip()
            try:
                chunk_len = int(size_hex, 16)
            except ValueError as exc:
                self.close_connection = True
                raise ValueError("Invalid chunk size") from exc
            if chunk_len < 0 or len(buf) + chunk_len > _MAX_JSON_BODY:
                self.close_connection = True
                raise ValueError("Request body size out of range")
            if chunk_len == 0:
                while True:
                    trailer = self.rfile.readline(4096)
                    if not trailer or trailer in (b'\r\n', b'\n'):
                        break
                return bytes(buf)
            data = self.rfile.read(chunk_len)
            if len(data) != chunk_len or self.rfile.read(2) != b'\r\n':
                self.close_connection = True
                raise ValueError("Incomplete chunked body")
            buf.extend(data)

    def _read_json(self) -> dict:
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te:
            if te != "chunked":
                self.close_connection = True
                raise ValueError("Unsupported Transfer-Encoding")
            raw = self._read_chunked()
        else:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.strip():
                return {}
            try:
                n = int(raw_len)
            except ValueError as exc:
                self.close_connection = True
                raise ValueError("Invalid Content-Length header") from exc
            if n < 0 or n > _MAX_JSON_BODY:
                self.close_connection = True
                raise ValueError("Request body size out of range")
            if n == 0:
                return {}
            raw = self.rfile.read(n)
            if len(raw) != n:
                self.close_connection = True
                raise ValueError("Incomplete request body")
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Malformed JSON request body") from exc
        if not isinstance(parsed, dict):
            raise ValueError("JSON object expected")
        return parsed

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        cookies = {}
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                cookies[k] = v
        return cookies.get("bb_session") or cookies.get("bb_web_session")

    def _send_bytes(self, code: int, body: bytes, ctype: str, cache_control: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = _origin_urlparse(self.path).path
        if path.startswith('/api/admin/'):
            return admin_buff.handle(self)
        if admin_buff.page_path(path):
            if not admin_buff.protect_page(self):
                return
        if path == "/health":
            with connection() as db:
                db.execute('SELECT 1 FROM worlds LIMIT 1').fetchone()
            return self._json(200, {"ok": True, "service": "bangbang-private",
                                    "storage": "sqlite", "schema": SCHEMA_VERSION, "instance": os.environ.get("BB_LAUNCH_ID", ""),
                                    "combat_acceleration": acceleration_status()})
        if path == "/reputation.xml":
            rep_xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<reputation score="100" max="100" status="idle" tip="" notice="">'
                '<threshold value="40"/><threshold value="70"/><threshold value="90"/>'
                '<rule>Điểm uy tín tối đa là 100. Giữ uy tín cao để tham gia Xếp Hạng và nhận thưởng tuần.</rule>'
                '<rule>Thoát trận giữa chừng hoặc AFK sẽ bị trừ điểm uy tín.</rule>'
                '</reputation>'
            ).encode("utf-8")
            return self._send_bytes(200, rep_xml, "application/xml; charset=utf-8", "no-store")
        if path == "/territory/map.txt":
            lines = ["TMAP1", "Lãnh Thổ Chiến", "Chưa có gia tộc chiếm giữ."]
            for i in range(1, 16):
                lines.append(f"{i}\tpeace\t0\tThành {i}\tChưa chiếm\tBình yên")
            return self._send_bytes(200, ("\n".join(lines)).encode("utf-8"), "text/plain; charset=utf-8", "no-store")
        if path in (
            "/tri-an.xml", "/dice-board.xml", "/noel.xml", "/onet.xml", "/pumpkin-night.xml",
            "/fortune-wheel.xml", "/mission-book.xml", "/chess.xml", "/cannon.xml", "/ctp.xml",
            "/zero-pack.xml", "/savings-bank.xml", "/duck-race.xml", "/farm.xml", "/phoenix-flight.xml",
        ):
            return self._send_bytes(200, b'<?xml version="1.0" encoding="utf-8"?><root visible="0"/>', "application/xml; charset=utf-8", "no-store")
        if path.startswith("/xml/") and path.endswith(".xml"):
            table_name = path.rsplit("/", 1)[-1]
            xml_bytes = _cached_table_xml(table_name)
            if xml_bytes is not None:
                return self._send_bytes(200, xml_bytes, "application/xml; charset=utf-8", "public, max-age=3600")
        if path.startswith("/capi") or path.lower().endswith(".php") or path.lstrip('/').lower() in CAPI_ROUTES:
            hit = capi.handle(self.path)
            if hit is None:
                self.send_error(404)
                return
            body, ctype = hit
            return self._send_bytes(200, body, ctype, "no-store")
        if godot_api.handle_get(self, STORE):
            return
        if self._serve_godot_asset(head_only=False):
            return
        if path in ("/", "/index.html"):
            self.path = "/index.html"
            return super().do_GET()

        rel_path = unquote(path).lstrip("/")
        try:
            file_path = (WWW / rel_path).resolve()
        except OSError:
            self.send_error(400)
            return
        if not file_path.is_relative_to(_WWW_ROOT):
            self.send_error(403)
            return
        if not file_path.exists():
            data = _mirror_asset(path, file_path) if not self.offline_assets else None
            if data is not None:
                return self._send_bytes(200, data, self.guess_type(str(file_path)))
            if path.endswith(".xml"):
                log.warning("[http] Missing XML fallback for %s", path)
                return self._send_bytes(200, _EMPTY_XML, "application/xml; charset=utf-8")

        return super().do_GET()

    def do_POST(self) -> None:
        path = _origin_urlparse(self.path).path
        if path.startswith('/api/admin/'):
            return admin_buff.handle(self)
        try:
            payload = self._read_json()
        except ValueError as exc:
            return self._json(400, dict(success=False, message=str(exc)))
        if profile_http.handle_profile_post(self, path, payload, STORE):
            return
        if godot_api.handle_post(self, path, payload, STORE):
            return
        if profile_http.handle_legacy_post(self, path, payload, STORE):
            return
        self.send_error(404)


def _mirror_asset(path: str, file_path: Path) -> bytes | None:
    if not (path.startswith("/rez/") or path.endswith((".swf", ".png", ".jpg", ".dat", ".cub", ".xml"))):
        return None
    import urllib.request

    try:
        request = urllib.request.Request(
            f"https://netzone.id.vn{path}", headers={"User-Agent": "Mozilla/5.0 BB-private-mirror"}
        )
        with urllib.request.urlopen(request, context=_MIRROR_SSL, timeout=5) as response:
            if response.status != 200:
                return None
            data = response.read(_MAX_MIRROR_BYTES + 1)
        if len(data) > _MAX_MIRROR_BYTES:
            return None
        file_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=file_path.parent, prefix=".mirror_")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp_name, file_path)
        finally:
            with suppress(OSError):
                Path(tmp_name).unlink()
    except (OSError, ValueError) as exc:
        log.debug("[http] Mirror fetch skipped for %s: %s", path, exc)
        return None
    log.info("[http] Proxy-cached %s (%s bytes) from netzone", path, len(data))
    return data


@lru_cache(maxsize=64)
def _table_xml_bytes(table_name: str, db_path_str: str, dev: int, ino: int) -> bytes | None:
    import xml.etree.ElementTree as ET
    from storage import quote
    with connection(db_path_str) as db:
        row = db.execute("SELECT sql_table FROM template_sources WHERE filename=?", (table_name,)).fetchone()
        if row is None:
            return None
        cur = db.execute(f'SELECT * FROM {quote(row[0])} ORDER BY _ordinal')
        cols = [d[0] for d in cur.description if d[0] != "_ordinal"]
        idx = [i for i, d in enumerate(cur.description) if d[0] != "_ordinal"]
        root_el = ET.Element("root")
        for r in cur:
            entry = ET.SubElement(root_el, "entry")
            for c_name, i in zip(cols, idx):
                if r[i] is not None:
                    sub = ET.SubElement(entry, c_name)
                    sub.text = str(r[i])
        return ET.tostring(root_el, encoding="utf-8", xml_declaration=True)


def _cached_table_xml(table_name: str) -> bytes | None:
    from storage import database_path
    target = database_path()
    st = target.stat()
    return _table_xml_bytes(table_name, str(target), st.st_dev, st.st_ino)


class Server(ThreadingHTTPServer):
    request_queue_size = 256
    daemon_threads = True

    def handle_error(self, request, client_address):
        log.exception('[http] Request failed from %s', client_address)


class LanHandler(Handler):
    secure_web_session = True

    def parse_request(self):
        if not super().parse_request():
            return False
        host = self.server.authority
        if self.headers.get_all('Host') != [host]:
            self.send_error(403, 'Use the LAN URL printed on the host Mac')
            return False
        path = posixpath.normpath(unquote(_origin_urlparse(self.path).path))
        if path in ('/admin', '/api/admin') or path.startswith(('/admin/', '/api/admin/')):
            self.send_error(404)
            return False
        if self.command == 'POST' and self.headers.get_all('Origin') != ['https://' + host]:
            self.send_error(403, 'Same-origin page required')
            return False
        return True


class _TLSServer(Server):
    def __init__(self, server_address, handler_cls, cert, key):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(str(cert), str(key))
        super().__init__(server_address, handler_cls)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(5)
            secure = self.context.wrap_socket(request, server_side=True)
        except OSError:
            request.close()
            return
        secure.settimeout(None)
        super().process_request_thread(secure, client_address)


class LanServer(_TLSServer):
    def __init__(self, bind, port, cert, key):
        self.authority = f'{bind}:{port}'
        super().__init__((bind, port), LanHandler, cert, key)


def start_side_servers(local_only=False, native_port=49119) -> None:
    from policy import start_policy_servers
    from sixcube_server import start_sixcube

    if local_only:
        import sixcube_server
        sixcube_server.LISTEN_PORT = native_port
        start_sixcube(bind="127.0.0.1")
    else:
        start_policy_servers()
        start_sixcube()


def start_https(bind: str, port: int):
    cert = DATA / "certs" / "cert.pem"
    key = DATA / "certs" / "key.pem"
    if not cert.exists() or not key.exists():
        log.warning("[https] missing certs, skip")
        return None
    httpd = _TLSServer((bind, port), Handler, cert, key)
    log.info(f"[https] https://{bind}:{port}/")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-only", action="store_true", help="Loopback only; no Flash policy or HTTPS services")
    parser.add_argument("--offline-assets", action="store_true", help="Serve bundled assets without fetching missing assets from the mirror")
    default_godot_dir = ROOT / "server" / "public" / "godot"
    env_godot_dir = os.environ.get("BB_GODOT_ASSETS_DIR")
    parser.add_argument(
        "--godot-assets-dir",
        type=Path,
        default=Path(env_godot_dir) if env_godot_dir else (default_godot_dir if default_godot_dir.is_dir() else None),
        help="Optional directory to serve under /godot/ (or set BB_GODOT_ASSETS_DIR)",
    )
    parser.add_argument("--native-port", type=int, default=49119)
    parser.add_argument("--port", type=int, default=18083)
    parser.add_argument("--https-port", type=int, default=18443)
    parser.add_argument('--lan-bind')
    parser.add_argument('--lan-port', type=int)
    parser.add_argument('--lan-cert', type=Path)
    parser.add_argument('--lan-key', type=Path)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument('--enable-admin-buff', action='store_true',
                        help='Explicitly enable loopback-only gift-mail admin; never grants on startup')
    parser.add_argument('--admin-key-file', type=Path,
                        help='Private key file outside www; contents are never printed or logged')
    parser.add_argument("--log-level", choices=LEVELS, default="WARNING", type=str.upper,
                        help="WARNING by default; DEBUG also records raw TCP packets")
    args = parser.parse_args(argv)
    Handler.offline_assets = args.offline_assets
    Handler.godot_assets_dir = args.godot_assets_dir.resolve() if args.godot_assets_dir else None
    lan = (args.lan_bind, args.lan_port, args.lan_cert, args.lan_key)
    if any(lan):
        from lan_tls import private_address
        if not (all(lan) and args.local_only and args.offline_assets and args.bind == '127.0.0.1'):
            parser.error('LAN HTTPS requires --local-only, --offline-assets, --bind 127.0.0.1, and all four LAN options')
        try:
            private_address(args.lan_bind)
        except ValueError as exc:
            parser.error(str(exc))
    if args.admin_key_file and not args.enable_admin_buff:
        parser.error('--admin-key-file requires --enable-admin-buff')
    configure(args.log_level)
    initialize_acceleration()
    DATA.mkdir(parents=True, exist_ok=True)
    WWW.mkdir(parents=True, exist_ok=True)
    initialize()
    characters.initialize()
    import guilds
    guilds.initialize()
    player_chat.initialize()
    offline_mail.initialize()
    import world_boss_store
    world_boss_store.initialize()
    import battle_stats
    battle_stats.initialize()
    if args.enable_admin_buff:
        key_path = admin_buff.enable(args.admin_key_file)
        print('[admin] Local gift-mail admin: http://127.0.0.1:' + str(args.port) + '/admin/buff/')
        print('[admin] Operator key file (open locally, never share): ' + str(key_path))
    start_side_servers(args.local_only, args.native_port)
    with ExitStack() as servers:
        if not args.local_only:
            https_server = start_https(args.bind, args.https_port)
            if https_server is not None:
                servers.enter_context(https_server)
                servers.callback(https_server.shutdown)
        if all(lan):
            lan_server = servers.enter_context(LanServer(*lan))
            threading.Thread(target=lan_server.serve_forever, daemon=True).start()
            servers.callback(lan_server.shutdown)

        Server.allow_reuse_address = True
        for attempt in range(5):
            try:
                httpd = servers.enter_context(Server((args.bind, args.port), Handler))
                break
            except OSError as exc:
                log.warning("[http] bind attempt %s failed: %s, retrying...", attempt + 1, exc)
                time.sleep(1)
        else:
            log.error("[http] ERROR: Could not bind port %s!", args.port)
            return

        log.info("[http] http://%s:%s/  www=%s", args.bind, args.port, WWW)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            log.info("[http] stop")


if __name__ == "__main__":
    main()
