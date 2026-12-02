"""HTTP endpoints and static asset resolution for the Godot client."""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
import re
import secrets
import struct
import threading
import time
from urllib.parse import parse_qs, unquote, urlparse
import zlib

import storage
import player_chat
from pve_catalog import map_drop_items

log = logging.getLogger("bangbang.godot_api")

_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_HONOR_ICON_RE = re.compile(r"^l/hn/[A-Za-z0-9_-]{1,64}\.webp$")
_MAP_ICON_RE = re.compile(r"^l/map/(?:m|s|mini)(\d+)\.webp$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MODES = frozenset({"", "normal", "ranked", "happy", "team", "pve"})
_PAGE_SIZE = 10
_MAX_FACES = 40
_CAPTCHA_TTL = 300.0
_CAPTCHA_MAX = 256

# Minimal 5x7 uppercase bitmap font for pure-stdlib registration captchas.
_FONT_5X7: dict[str, tuple[str, ...]] = {
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
}
_ALPHABET = tuple(_FONT_5X7.keys())


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _captcha_png(code: str) -> bytes:
    w, h = 120, 40
    bg = (18, 16, 36)
    fg = (57, 255, 148)
    grid = (42, 38, 72)
    rows = [bytearray([0] + [bg[0], bg[1], bg[2]] * w) for _ in range(h)]
    for x in range(0, w, 12):
        for y in range(h):
            off = 1 + x * 3
            rows[y][off:off + 3] = bytes(grid)
    scale = 3
    for idx, ch in enumerate(code):
        glyph = _FONT_5X7[ch]
        ox = 14 + idx * 24
        oy = 9 + (idx % 2) * 2
        for gy, bits in enumerate(glyph):
            for gx, bit in enumerate(bits):
                if bit != "1":
                    continue
                for dy in range(scale):
                    for dx in range(scale):
                        px, py = ox + gx * scale + dx, oy + gy * scale + dy
                        if 0 <= px < w and 0 <= py < h:
                            off = 1 + px * 3
                            rows[py][off:off + 3] = bytes(fg)
    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", zlib.compress(raw, 6)) + _png_chunk(b"IEND", b"")


class _CaptchaStore:
    """Bounded, thread-safe single-use captcha store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[str, float]] = {}

    def issue(self) -> tuple[str, bytes]:
        code = "".join(secrets.choice(_ALPHABET) for _ in range(4))
        cid = secrets.token_hex(12)
        now = time.monotonic()
        with self._lock:
            expired = [k for k, (_, exp) in self._items.items() if exp <= now]
            for k in expired:
                del self._items[k]
            while len(self._items) >= _CAPTCHA_MAX:
                self._items.pop(next(iter(self._items)))
            self._items[cid] = (code.lower(), now + _CAPTCHA_TTL)
        return cid, _captcha_png(code)

    def verify(self, cid: str, answer: str) -> bool:
        if not cid or not answer:
            return False
        now = time.monotonic()
        with self._lock:
            entry = self._items.pop(cid, None)
        if entry is None:
            return False
        expected, exp = entry
        return exp > now and secrets.compare_digest(answer.strip().lower(), expected)


_CAPTCHAS = _CaptchaStore()

_NAME_STYLES_XML = b'<?xml version="1.0" encoding="utf-8"?><styles/>\n'
_CHAT_EMOTES_XML = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<emotes revision="1:0"><pack id="basic_v1" label="C\xc6\xa1 b\xe1\xba\xa3n" owned="1"/></emotes>\n'
)


def resolve_asset(url_path: str, godot_root: Path | None) -> tuple[int, Path | None]:
    """Resolve a /godot/* request safely, falling back av/<hex16>/rel -> a/rel."""
    if godot_root is None or not url_path.startswith("/godot/"):
        return 404, None
    rel = unquote(url_path[len("/godot/"):]).lstrip("/")
    if not rel or "\\" in rel:
        return 400, None
    try:
        root = godot_root.resolve()
        candidate = (root / rel).resolve()
    except OSError:
        return 400, None
    if not candidate.is_relative_to(root):
        return 403, None
    if candidate.is_file():
        return 200, candidate
    parts = rel.split("/", 2)
    a_rel = parts[2] if len(parts) == 3 and parts[0] == "av" and _HEX16.fullmatch(parts[1]) else (
        rel[2:] if rel.startswith("a/") else ""
    )
    if a_rel:
        try:
            a_root = (root / "a").resolve()
            if len(parts) == 3 and parts[0] == "av":
                fallback = (a_root / a_rel).resolve()
                if fallback.is_relative_to(a_root) and fallback.is_file():
                    return 200, fallback
            if _HONOR_ICON_RE.fullmatch(a_rel):
                placeholder = (a_root / "l/hn/_missing.webp").resolve()
                if placeholder.is_relative_to(a_root) and placeholder.is_file():
                    return 200, placeholder
            match = _MAP_ICON_RE.fullmatch(a_rel)
            if match:
                map_id = match.group(1)
                for prefix in ("s", "mini", "p"):
                    preview = (a_root / "l" / "map" / f"{prefix}{map_id}.webp").resolve()
                    if preview.is_relative_to(a_root) and preview.is_file():
                        return 200, preview
            if a_rel.startswith("l/h/") and a_rel.endswith(".webp"):
                av = (a_root / "l" / "av" / Path(a_rel).name).resolve()
                if av.is_relative_to(a_root) and av.is_file():
                    return 200, av
            if a_rel.startswith("l/gda/or/") and a_rel.endswith(".webp"):
                ornate = (a_root / "l" / "or" / Path(a_rel).name).resolve()
                if ornate.is_relative_to(a_root) and ornate.is_file():
                    return 200, ornate
            if a_rel in ("s/n/jiguanmenkaiqi.mp3", "s/n/daisuodamen_bufen.mp3"):
                sfx = (a_root / "s" / "n" / "tiejixie_bufen.mp3").resolve()
                if sfx.is_relative_to(a_root) and sfx.is_file():
                    return 200, sfx
            if a_rel.startswith("l/it/") and a_rel.endswith(".webp"):
                stem = a_rel[len("l/it/"):-len(".webp")]
                ornate = (a_root / "l" / "or" / f"{stem}.webp").resolve()
                if ornate.is_relative_to(a_root) and ornate.is_file():
                    return 200, ornate
                alias = _helper_icon_alias(stem)
                if alias:
                    alt = (a_root / "l" / "it" / f"{alias}.webp").resolve()
                    if alt.is_relative_to(a_root) and alt.is_file():
                        return 200, alt
        except OSError:
            return 400, None
    return 404, None


_HELPER_FANGYU_FALLBACKS = (
    "icon_zs_fangyu01", "icon_zs_fangyu201", "icon_zs_fangyu501", "icon_zs_fangyu601", "icon_zs_fangyu701",
)
_HELPER_FUZHU_FALLBACKS = (
    "icon_zs_fuzhu201", "icon_zs_fuzhu301", "icon_zs_fuzhu302", "icon_zs_fuzhu701",
)
_HELPER_GONGJI_FALLBACKS = (
    "icon_zs_gongji01", "icon_zs_gongji201", "icon_zs_gongji301", "icon_zs_gongji401",
    "icon_zs_gongji402", "icon_zs_gongji501", "icon_zs_gongji601", "icon_zs_gongji701",
)
_HELPER_ICON_EXACT = {
    "icon_zs_fangyu09": "icon_zs_fangyu701",
    "icon_zs_fangyu10": "icon_zs_fangyu701",
    "icon_zs_fuzhu09": "icon_zs_fuzhu701",
    "icon_zs_fuzhu10": "icon_zs_fuzhu701",
    "icon_zs_fuzhu202": "icon_zs_fuzhu201",
    "icon_zs_gongji09": "icon_zs_gongji701",
    "icon_zs_gongji10": "icon_zs_gongji701",
    "icon_zs_youling": "icon_zs_fuzhu201",
}


def _pick_variant(stem: str, pool: tuple[str, ...]) -> str:
    idx = sum(ord(ch) for ch in stem) % len(pool)
    return pool[idx]


def _helper_icon_alias(stem: str) -> str:
    if stem in _HELPER_ICON_EXACT:
        return _HELPER_ICON_EXACT[stem]
    if stem.startswith("js_"):
        return "nengliangshuijing"
    if stem.startswith("icon_zhushou_jinhua"):
        return "icon_zhushou_jinhua4"
    if stem.startswith("icon_zhushou_qianghua"):
        return "icon_zhushou_qianghua07"
    if stem == "jingpianhuobi":
        return "icon_jingpianzu"
    if stem.startswith(("icon_fangyu_", "icon_zs_fangyu")):
        return _pick_variant(stem, _HELPER_FANGYU_FALLBACKS)
    if stem.startswith(("icon_fuzhu_", "icon_zs_fuzhu")):
        return _pick_variant(stem, _HELPER_FUZHU_FALLBACKS)
    if stem.startswith(("icon_gongji_", "icon_zs_gongji")):
        return _pick_variant(stem, _HELPER_GONGJI_FALLBACKS)
    if stem.startswith("icon_zs_fenghuang"):
        return "icon_zs_gongji601"
    if stem == "icon_zs_jinji":
        return "icon_zs_gongji701"
    if stem == "icon_zs_jinsihou":
        return "icon_zs_gou"
    return ""


def _profile_for_user(username: str) -> int | None:
    with storage.connection() as db:
        row = db.execute("SELECT profile_id FROM characters WHERE username=?", (username,)).fetchone()
        return int(row[0]) if row else None


def _match_mode(row_summary: dict, ranked_flag: int) -> str:
    if ranked_flag:
        return "ranked"
    map_id = int(row_summary.get("map_id", 0) or 0)
    if map_id >= 200:
        return "pve"
    if map_id in (30, 40):
        return "happy"
    return "normal"


def _format_match(row, profile_id: int, include_players: bool) -> dict:
    summary = json.loads(row["summary"])
    roster = summary.get("roster") or []
    me = next((p for p in roster if int(p.get("account_id", 0)) == profile_id), None)
    if me is None and roster:
        me = roster[0]
    me = me or {}
    my_camp = int(me.get("camp", 1))
    mode = _match_mode(summary, int(row["ranked"]))
    ended_at = int(summary.get("ended_at") or int(row["ended_ms"]) // 1000)
    won = summary.get("outcome") == "win"
    item = {
        "key": row["match_uuid"],
        "at": ended_at,
        "mode": mode,
        "mapId": int(summary.get("map_id", 0) or 0),
        "tankId": int(me.get("tank_id", 0) or 0),
        "won": won,
        "kills": int(me.get("kills", 0) or 0),
        "deaths": int(me.get("deaths", 0) or 0),
        "assists": int(me.get("assists", 0) or 0),
        "score": int(summary.get("delta", 0) or 0) if mode == "ranked" else 0,
        "silver": 0,
        "exp": 0,
        "honors": 0,
        "camp": my_camp,
        "duration": int(summary.get("duration", 0) or 0),
    }
    if include_players:
        item["players"] = [
            {
                "name": str(p.get("name", "")),
                "camp": int(p.get("camp", 1)),
                "tankId": int(p.get("tank_id", 0) or 0),
                "kills": int(p.get("kills", 0) or 0),
                "deaths": int(p.get("deaths", 0) or 0),
                "assists": int(p.get("assists", 0) or 0),
                "score": 0,
                "honors": 0,
                "me": int(p.get("account_id", 0)) == profile_id,
            }
            for p in roster
        ]
    return item


def _handle_match_history(handler, path: str, query: dict, store) -> bool:
    session = store.session_from_cookie(handler._cookie())
    if session is None:
        handler._json(401, {"ok": False, "error": "Chưa đăng nhập."})
        return True
    profile_id = _profile_for_user(session["username"])
    if profile_id is None:
        handler._json(200, {"ok": True, "items": [], "total": 0, "wins": 0, "page": 1, "pages": 1})
        return True
    if path.startswith("/api/match-history/"):
        key = unquote(path[len("/api/match-history/"):]).strip()
        if not _KEY_RE.fullmatch(key):
            handler._json(404, {"ok": False, "error": "Không tìm thấy trận."})
            return True
        with storage.connection() as db:
            row = db.execute(
                "SELECT * FROM match_history WHERE profile_id=? AND match_uuid=?",
                (profile_id, key),
            ).fetchone()
        if row is None:
            handler._json(404, {"ok": False, "error": "Không tìm thấy trận."})
            return True
        handler._json(200, {"ok": True, "match": _format_match(row, profile_id, include_players=True)})
        return True

    mode = (query.get("mode", [""])[0] or "").strip()
    if mode not in _MODES:
        mode = ""
    try:
        page = max(1, int(query.get("page", ["1"])[0] or 1))
    except ValueError:
        page = 1
    with storage.connection() as db:
        rows = db.execute(
            "SELECT * FROM match_history WHERE profile_id=? ORDER BY ended_ms DESC",
            (profile_id,),
        ).fetchall()
    items = [_format_match(r, profile_id, include_players=False) for r in rows]
    if mode:
        items = [it for it in items if it["mode"] == mode]
    total = len(items)
    wins = sum(1 for it in items if it["won"])
    pages = max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = min(page, pages)
    start = (page - 1) * _PAGE_SIZE
    handler._json(200, {
        "ok": True,
        "items": items[start:start + _PAGE_SIZE],
        "total": total,
        "wins": wins,
        "page": page,
        "pages": pages,
    })
    return True


def _query_id(query, key, maximum):
    values = query.get(key, ())
    if len(values) != 1:
        return None
    raw = values[0]
    if not (0 < len(raw) <= len(str(maximum)) and raw.isascii() and raw.isdecimal()):
        return None
    ident = int(raw)
    return ident if 0 < ident <= maximum else None


def _handle_private_chat(handler, path, query, store):
    session = store.session_from_cookie(handler._cookie())
    owner = _profile_for_user(session['username']) if session else None
    if owner is None:
        handler._json(401, {'ok': False, 'error': 'Chưa đăng nhập.'})
        return True
    if path == '/api/chat-private/list':
        with storage.connection() as db:
            items = player_chat.conversations(db, owner)
        handler._json(200, {'ok': True, 'items': items})
        return True
    peer = _query_id(query, 'peer', 2**32 - 1)
    limit_key = 'upto' if path.endswith('/read') else 'before'
    limit = _query_id(query, limit_key, 2**63 - 1)
    if peer is None or (limit_key == 'upto' or limit_key in query) and limit is None:
        handler._json(400, {'ok': False, 'error': 'Thông tin hội thoại không hợp lệ.'})
        return True
    if limit_key == 'upto':
        with storage.connection(write=True) as db:
            player_chat.mark_read(db, owner, peer, limit)
        handler._json(200, {'ok': True})
    else:
        with storage.connection() as db:
            items = player_chat.history(db, owner, peer, limit)
        handler._json(200, {'ok': True, 'items': items})
    return True


def _handle_chat_faces(handler, query: dict) -> bool:
    raw_ids = (query.get("ids", [""])[0] or "").split(",")
    ids: list[int] = []
    for raw in raw_ids:
        raw = raw.strip()
        if 0 < len(raw) <= 10 and raw.isascii() and raw.isdecimal():
            val = int(raw)
            if 0 < val <= 2**32 - 1 and val not in ids:
                ids.append(val)
                if len(ids) >= _MAX_FACES:
                    break
    if not ids:
        handler._json(200, {})
        return True
    placeholders = ",".join("?" for _ in ids)
    out: dict[str, list[int]] = {}
    with storage.connection() as db:
        for row in db.execute(
            f"SELECT profile_id, json_extract(state, '$.avatar') AS avatar, "
            f"json_extract(state, '$.level') AS level FROM worlds WHERE profile_id IN ({placeholders})",
            ids,
        ):
            out[str(row["profile_id"])] = [int(row["avatar"] or 0), int(row["level"] or 1)]
    handler._json(200, out)
    return True


def handle_get(handler, store) -> bool:
    parsed = urlparse(handler.path)
    path = parsed.path
    query = parse_qs(parsed.query, keep_blank_values=True)

    if path == "/godot/ik3":
        handler._json(200, {"ok": False})
        return True
    if path == "/api/register/status":
        handler._json(200, {"ok": True, "state": "open", "quiz": False, "regcode": False})
        return True
    if path == "/api/register/captcha":
        cid, png = _CAPTCHAS.issue()
        handler._json(200, {
            "ok": True,
            "id": cid,
            "png": base64.b64encode(png).decode("ascii"),
            "email": False,
            "quiz": False,
            "regcode": False,
        })
        return True
    if path == "/api/name-styles.xml":
        handler._send_bytes(200, _NAME_STYLES_XML, "application/xml; charset=utf-8", "no-store")
        return True
    if path == "/chat-emotes.xml":
        handler._send_bytes(200, _CHAT_EMOTES_XML, "application/xml; charset=utf-8", "no-store")
        return True
    if path == "/api/couples.json":
        handler._json(200, {"ok": True, "on": False, "pairs": {}})
        return True
    if path == "/api/love/state":
        handler._json(200, {"ok": True, "on": False})
        return True
    if path == "/api/love/wed/theme":
        handler._json(200, {"ok": True, "theme": ""})
        return True
    if path == "/api/red-envelope/bag":
        handler._json(200, {"ok": True, "on": False})
        return True
    if path in ("/api/chat-private/list", "/api/chat-private/history"):
        return _handle_private_chat(handler, path, query, store)
    if path == "/api/forum/bell":
        handler._json(200, {"ok": True, "unread": 0})
        return True
    if path == "/api/chat-faces":
        return _handle_chat_faces(handler, query)
    if path == "/api/pve/map-drops":
        handler._json(200, {"maps": map_drop_items()})
        return True
    if path == "/api/match-history" or path.startswith("/api/match-history/"):
        return _handle_match_history(handler, path, query, store)
    return False


def _auth_response(handler, result: dict | None, failure_msg: str, failure_code: str) -> None:
    if result and result.get("success"):
        cookie = result.pop("cookie")
        username = result["username"]
        token = result["loginToken"]
        body = {
            "ok": True,
            "authToken": token,
            "account": {"username": username, "name": username, "nativeChat": True},
        }
        if isinstance(token, str) and 40 <= len(token) <= 64:
            body["resumeToken"] = token
        handler._json(200, body, set_cookie=cookie)
        return
    handler._json(200, {
        "ok": False,
        "error": (result or {}).get("message") or failure_msg,
        "code": failure_code,
    }, clear_cookie=True)


def handle_post(handler, path: str, payload: dict, store) -> bool:
    if path == "/api/chat-private/read":
        return _handle_private_chat(handler, path, parse_qs(urlparse(handler.path).query, keep_blank_values=True), store)
    if path == "/api/auth":
        if "resume" in payload:
            ticket = str(payload.get("resume") or "")
            res = store.resume(ticket) if ticket else None
            _auth_response(handler, res, "Phiên hết hạn, vui lòng đăng nhập lại.", "EXPIRED")
            return True
        res = store.login(str(payload.get("username") or ""), str(payload.get("password") or ""))
        _auth_response(handler, res, "Đăng nhập thất bại.", "AUTH")
        return True

    if path == "/api/register":
        cid = str(payload.get("captchaId") or "")
        code = str(payload.get("captcha") or "")
        if not _CAPTCHAS.verify(cid, code):
            handler._json(200, {
                "ok": False,
                "error": "Mã xác minh không đúng hoặc đã hết hạn.",
                "code": "CAPTCHA",
                "renew": True,
            })
            return True
        res = store.register(str(payload.get("username") or ""), str(payload.get("password") or ""))
        if res.get("success"):
            cookie = res.pop("cookie")
            handler._json(200, {"ok": True, "username": res["username"]}, set_cookie=cookie)
        else:
            handler._json(200, {
                "ok": False,
                "error": res.get("message") or "Không tạo được tài khoản.",
                "code": "REGISTER",
                "renew": True,
            })
        return True

    if path == "/api/voice/tea":
        handler._json(200, {"ok": False, "code": "off"})
        return True

    if path == "/api/client-error":
        items = payload.get("items")
        count = len(items) if isinstance(items, list) else 0
        summary = str(payload.get("state") or "")[:64]
        log.info("[godot] client-error report state=%s items=%d", summary, count)
        handler._json(200, {"ok": True})
        return True

    return False
