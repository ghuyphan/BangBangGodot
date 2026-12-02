"""Persistent VIP, monthly Xu Khoa card, and daily check-in (sign_in) state."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import secrets
import sqlite3
import struct
import time

import cosmetic_shop as shop
import crystals
import inventory
import storage
from native_protocol import unpad_request

VIP_SETTING = "vip_card"
MAX_INT = 0x7FFFFFFF
VN_TZ = timezone(timedelta(hours=7))
DAY_SECONDS = 86400
VIP_THRESHOLDS = (10, 250, 500, 2000, 7000, 15000, 40000, 70000, 100000, 150000, 200000, 300000)
VIP_CARDS = {
    2200001: (1, 10, False),
    2200002: (7, 50, False),
    2200003: (30, 200, False),
    2200004: (365, 2400, False),
    2200005: (1, 10, False),
    2200006: (90, 600, False),
    2200007: (3, 20, False),
    2200008: (5, 30, False),
    2200009: (7, 50, False),
    2200010: (10, 70, False),
    2200011: (20, 140, False),
    2200012: (30, 200, False),
    2200013: (40, 260, False),
    2200014: (50, 320, False),
    2200015: (60, 400, False),
    2200020: (30, 300, True),
}
VIP_POINT_ITEMS = {8410002: 100, 8410005: 200, 8410006: 50, 8410007: 20}
MONTHLY_CARD_ID = 2600008
MYSTIC_BALL_ID = 2600004
GROWTH_ITEM_ID = 2003166
GROWTH_LIMIT_ID = 1018
GROWTH_BONUS = ((3000001, 100), (3000052, 50))
GROWTH_QUESTS = frozenset(range(28016, 28024))
GROWTH_SETTING = "growth_quest"


def _vn_now() -> datetime:
    return datetime.now(VN_TZ)


def _vn_today_midnight(now_ts: int | None = None) -> int:
    dt = datetime.fromtimestamp(time.time() if now_ts is None else now_ts, VN_TZ)
    midnight = datetime(dt.year, dt.month, dt.day, tzinfo=VN_TZ)
    return int(midnight.timestamp())


def vip_level(points: int) -> int:
    level = 0
    for need in VIP_THRESHOLDS:
        if points >= need:
            level += 1
    return level


def load_vip(db, pid: int | None = None) -> dict:
    raw = storage.read_setting(db, VIP_SETTING, pid)
    today = _vn_now().strftime("%Y-%m-%d")
    base = {
        "vip_time": 0,
        "super_vip_time": 0,
        "vip_points": 0,
        "vip_points_today": 0,
        "vip_day": today,
        "cashback_times": 0,
        "cashback_picked": 0,
    }
    if raw:
        try:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                for k in base:
                    if k in saved:
                        base[k] = str(saved[k]) if k == "vip_day" else int(saved[k] or 0)
        except (TypeError, ValueError):
            pass
    if base["vip_day"] != today:
        base["vip_day"] = today
        base["vip_points_today"] = 0
    return base


def _save_vip(db, rec: dict, pid: int | None = None) -> None:
    storage.save_setting(db, VIP_SETTING, rec, pid)


def vip_packet(rec: dict) -> tuple[int, bytes]:
    return 1049, struct.pack(
        "<5I",
        int(rec["vip_points"]),
        int(rec["vip_time"]),
        0,
        int(rec["vip_points_today"]),
        int(rec["super_vip_time"]),
    )


def cashback_packet(rec: dict) -> tuple[int, bytes]:
    return 81, struct.pack("<2I", int(rec["cashback_times"]), int(rec["cashback_picked"]))


def login_payload(body: bytes, db, pid: int | None = None) -> bytes:
    """Patch CHAR_BASIC VIP + monthly card offsets into 1016 login frame."""
    rec = load_vip(db, pid)
    data = bytearray(body)
    struct.pack_into("<I", data, 6, int(rec["vip_time"]))
    struct.pack_into("<I", data, 46, int(rec["vip_points"]))
    struct.pack_into("<H", data, 50, min(65535, int(rec["vip_points_today"])))
    struct.pack_into("<I", data, 68, int(rec["super_vip_time"]))
    struct.pack_into("<2I", data, 104, int(rec["cashback_times"]), int(rec["cashback_picked"]))
    return bytes(data)


def sync_session_vip(state: dict, db) -> None:
    rec = load_vip(db)
    now = int(time.time())
    state["vip_level"] = vip_level(rec["vip_points"]) if rec["vip_time"] > now else 0


def activate_vip(db, state: dict, days: int, points: int, *, super_vip: bool = False, update_state: bool = True) -> list[tuple[int, bytes]]:
    rec = load_vip(db)
    now = int(time.time())
    rec["vip_time"] = max(now, rec["vip_time"]) + max(1, int(days)) * DAY_SECONDS
    if super_vip:
        rec["super_vip_time"] = max(now, rec["super_vip_time"]) + max(1, int(days)) * DAY_SECONDS
    add_pts = max(0, int(points))
    if add_pts == 0 and rec["vip_points"] < VIP_THRESHOLDS[0]:
        add_pts = VIP_THRESHOLDS[0]
    rec["vip_points"] += add_pts
    rec["vip_points_today"] += add_pts
    _save_vip(db, rec)
    if update_state:
        state["vip_level"] = vip_level(rec["vip_points"])
    return [vip_packet(rec)]


def add_vip_points(db, state: dict, points: int, *, update_state: bool = True) -> list[tuple[int, bytes]]:
    rec = load_vip(db)
    add_pts = max(0, int(points))
    rec["vip_points"] += add_pts
    rec["vip_points_today"] += add_pts
    _save_vip(db, rec)
    now = int(time.time())
    if update_state and rec["vip_time"] > now:
        state["vip_level"] = vip_level(rec["vip_points"])
    return [vip_packet(rec)]


def activate_monthly_card(db, days: int = 30) -> list[tuple[int, bytes]]:
    rec = load_vip(db)
    now = int(time.time())
    today = _vn_today_midnight(now)
    if rec["cashback_times"] <= today:
        rec["cashback_times"] = today + (max(1, int(days)) - 1) * DAY_SECONDS
        rec["cashback_picked"] = today - DAY_SECONDS
    else:
        rec["cashback_times"] += max(1, int(days)) * DAY_SECONDS
    _save_vip(db, rec)
    return [cashback_packet(rec)]


def is_growth_active(db, pid: int | None = None) -> bool:
    row = db.execute("SELECT value FROM settings WHERE name=?", (storage.setting_key(GROWTH_SETTING, pid),)).fetchone()
    if not row or not row[0]:
        return False
    try:
        saved = json.loads(row[0])
        return bool(saved.get("active")) if isinstance(saved, dict) else bool(saved)
    except (TypeError, ValueError):
        return False


def growth_limit_packet(db, pid: int | None = None) -> tuple[int, bytes]:
    return 1045, struct.pack("<HIi", 1, GROWTH_LIMIT_ID, 1 if is_growth_active(db, pid) else 0)


def activate_growth(db, state: dict, pid: int | None = None) -> list[tuple[int, bytes]]:
    if is_growth_active(db, pid):
        raise ValueError("Bạn đã kích hoạt Nhiệm vụ trưởng thành rồi.")
    containers = inventory.load(db)
    previous = {k: [dict(i) for i in v] for k, v in containers.items()}
    changed_c = set()
    for tid, qty in GROWTH_BONUS:
        changed_c.add(crystals.change_items(containers, tid, qty, db=db))
    inventory.save(containers, db)
    db.execute(
        "INSERT INTO settings(name,value) VALUES(?,?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (storage.setting_key(GROWTH_SETTING, pid), storage.compact_json({"active": 1, "at": int(time.time())})),
    )
    out = crystals.bag_updates(previous, containers, changed_c)
    out.append(crystals.award_packet(GROWTH_BONUS, kind=8, show=1))
    out.append(growth_limit_packet(db, pid))
    return out


def sign_in_snapshot(db, pid: int | None = None) -> dict:
    now_vn = _vn_now()
    pid = storage.profile_id() if pid is None else int(pid)
    key = f"sign_in:{pid}"
    row = db.execute("SELECT value FROM settings WHERE name=?", (key,)).fetchone()
    s = json.loads(row[0]) if row else {}
    if s.get("year") != now_vn.year or s.get("month") != now_vn.month:
        s = dict(flag=0, vip_flag=0, year=now_vn.year, month=now_vn.month, count=0, stage=0)
    return s


def sign_in_packet(s: dict, now_vn: datetime | None = None) -> tuple[int, bytes]:
    if now_vn is None:
        now_vn = _vn_now()
    return 1400, struct.pack(
        "<7I",
        int(s.get("flag", 0)),
        int(s.get("vip_flag", 0)),
        now_vn.year,
        now_vn.month,
        now_vn.day,
        int(s.get("count", 0)),
        int(s.get("stage", 0)),
    )


def apply_sign_in(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    now_vn = _vn_now()
    key = f"sign_in:{storage.profile_id()}"
    own_tx = not db.in_transaction
    try:
        if own_tx:
            db.execute("BEGIN IMMEDIATE")
        s = sign_in_snapshot(db)
        day = now_vn.day
        wallet = shop.snapshot(db)
        currency = list(wallet["currency"])
        gift_add, gold_add = 0, 0
        award_items: list[tuple[int, int]] = []
        tip_msg = ""
        if mid == 360:
            if not ((s["flag"] >> day) & 1):
                s["flag"] |= (1 << day)
                s["count"] += 1
                gift_add, gold_add = 10, 200
                tip_msg = "Điểm danh ngày thành công!"
            else:
                tip_msg = "Hôm nay bạn đã điểm danh rồi."
        elif mid == 361 and len(payload) >= 4:
            mark = struct.unpack_from("<I", payload)[0]
            if mark in (5, 12, 21) and mark <= s["count"] and mark > s["stage"]:
                s["stage"] = mark
                gift_add = mark * 5
                gold_add = mark * 100
                tip_msg = f"Đã nhận rương mốc {mark} ngày!"
            else:
                tip_msg = "Chưa đủ điều kiện nhận rương mốc này."
        if mid == 362:
            vip_rec = load_vip(db)
            if vip_rec["vip_time"] <= int(time.time()) or vip_level(vip_rec["vip_points"]) <= 0:
                if own_tx and db.in_transaction:
                    db.rollback()
                return [sign_in_packet(s, now_vn), shop.tip(mid, "Cần thẻ VIP còn hạn để nhận quà VIP.")]
            if not ((s["vip_flag"] >> day) & 1):
                s["vip_flag"] |= (1 << day)
                gift_add, gold_add = 20, 300
                tip_msg = "Đã nhận quà VIP điểm danh!"
            else:
                tip_msg = "Hôm nay bạn đã nhận quà VIP rồi."
        db.execute(
            "INSERT INTO settings(name,value) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (key, json.dumps(s, separators=(",", ":"))),
        )
        out: list[tuple[int, bytes]] = []
        if gift_add or gold_add:
            if currency[2] + gift_add > MAX_INT or currency[1] + gold_add > MAX_INT:
                raise ValueError("Số dư tiền tệ đã đạt giới hạn.")
            currency[2] += gift_add
            currency[1] += gold_add
            wallet["currency"] = currency
            shop._set(db, shop.PROFILE, wallet)
            out.append((1039, struct.pack("<HH6i", 2, 0, *currency)))
            body = struct.pack("<I4iHIH", 8, 0, gold_add, gift_add, 0, 1, 0, len(award_items))
            out.append((1104, body + struct.pack("<HiHBI", 0, 0, 0, 1, 0)))
        if own_tx:
            db.commit()
        out.append(sign_in_packet(s, now_vn))
        if tip_msg:
            out.append(shop.tip(mid, tip_msg))
        return out
    except (ValueError, struct.error, sqlite3.Error):
        if own_tx and db.in_transaction:
            db.rollback()
        return [shop.tip(mid, "Không thể điểm danh lúc này.")]


def apply_cashback(state: dict, db) -> list[tuple[int, bytes]]:
    own_tx = not db.in_transaction
    try:
        if own_tx:
            db.execute("BEGIN IMMEDIATE")
        rec = load_vip(db)
        today = _vn_today_midnight()
        times, picked = int(rec["cashback_times"]), int(rec["cashback_picked"])
        days = max(0, (min(today, times) - picked) // DAY_SECONDS) if times > picked else 0
        if days <= 0:
            if own_tx and db.in_transaction:
                db.rollback()
            return [cashback_packet(rec), shop.tip(80, "Hôm nay đã nhận hoặc thẻ tháng chưa kích hoạt.")]
        rec["cashback_picked"] = picked + days * DAY_SECONDS
        _save_vip(db, rec)
        wallet = shop.snapshot(db)
        currency = list(wallet["currency"])
        gift_add = days * 100
        if currency[2] + gift_add > MAX_INT:
            raise ValueError("Số dư Xu Khóa đã đạt giới hạn.")
        currency[2] += gift_add
        wallet["currency"] = currency
        shop._set(db, shop.PROFILE, wallet)
        containers = inventory.load(db)
        previous = {k: [dict(i) for i in v] for k, v in containers.items()}
        changed_c = {crystals.change_items(containers, MYSTIC_BALL_ID, days, db=db)}
        inventory.save(containers, db)
        out = crystals.bag_updates(previous, containers, changed_c)
        out.append((1039, struct.pack("<HH6i", 2, 0, *currency)))
        out.append(cashback_packet(rec))
        award_body = struct.pack("<I4iHIH", 8, 0, 0, gift_add, 0, 1, 0, 1) + struct.pack("<Ii", MYSTIC_BALL_ID, days)
        out.append((1104, award_body + struct.pack("<HiHBI", 0, 0, 0, 1, 0)))
        out.append(shop.tip(80, f"Đã nhận {gift_add} Xu Khóa và {days} Bóng Thần Bí."))
        if own_tx:
            db.commit()
        return out
    except (ValueError, struct.error, sqlite3.Error) as exc:
        if own_tx and db.in_transaction:
            db.rollback()
        return [shop.tip(80, str(exc) if isinstance(exc, ValueError) else "Chưa nhận được quà thẻ tháng.")]


def try_use_bag_item(state: dict, payload: bytes, db) -> tuple[list[tuple[int, bytes]] | None, str | None]:
    """Handle mid=153 activation for container=2 VIP/monthly-card/VIP-point/growth items."""
    own_tx = not db.in_transaction
    try:
        if len(payload) == 6:
            container, slot = struct.unpack_from("<Ih", payload)
            shop._end(payload, 6)
        else:
            container, slot = shop._use(payload, state)
        if container != 2 or slot < 0:
            return None, None
        if own_tx:
            db.execute("BEGIN IMMEDIATE")
        containers = inventory.load(db)
        items = containers.get("2", [])
        item = next((i for i in items if i["slot_no"] == slot and i["count"] > 0), None)
        if item is None:
            if own_tx and db.in_transaction:
                db.rollback()
            return None, None
        tid = int(item["template_id"])
        if tid not in VIP_CARDS and tid not in VIP_POINT_ITEMS and tid not in (MONTHLY_CARD_ID, GROWTH_ITEM_ID):
            if own_tx and db.in_transaction:
                db.rollback()
            return None, None
        if state.get("battle") or state.get("tank_selection"):
            raise ValueError("Hãy về sảnh để dùng vật phẩm.")
        if (item.get("ext_flag", 0) & 2) or item.get("life_time", 0):
            raise ValueError("Vật phẩm đang khóa hoặc có thời hạn không hợp lệ.")
        if tid == GROWTH_ITEM_ID and is_growth_active(db):
            raise ValueError("Bạn đã kích hoạt Nhiệm vụ trưởng thành rồi.")
        previous = {"2": [dict(i) for i in items]}
        item["count"] -= 1
        if item["count"] <= 0:
            items.remove(item)
        inventory.save(containers, db)
        out = crystals.bag_updates(previous, containers, {2})
        import quests
        if tid == GROWTH_ITEM_ID:
            out.extend(activate_growth(db, state))
            out.extend(quests.login_packets(db, state))
            out.append(shop.tip(153, "Đã kích hoạt Nhiệm vụ trưởng thành và nhận quà!"))
        elif tid == MONTHLY_CARD_ID:
            out.extend(activate_monthly_card(db, 30))
            out.append(shop.tip(153, "Đã kích hoạt Thẻ XK Tháng 30 ngày!"))
            out.extend(quests.stage_packets(db, state))
        elif tid in VIP_CARDS:
            days, pts, is_super = VIP_CARDS[tid]
            out.extend(activate_vip(db, state, days, pts, super_vip=is_super, update_state=False))
            out.append(shop.tip(153, f"Đã kích hoạt VIP {days} ngày!"))
            out.extend(quests.stage_packets(db, state))
        else:
            pts = VIP_POINT_ITEMS[tid]
            out.extend(add_vip_points(db, state, pts, update_state=False))
            out.append(shop.tip(153, f"Đã tăng +{pts} Điểm Tôn Quý!"))
            out.extend(quests.stage_packets(db, state))
        if own_tx:
            db.commit()
        sync_session_vip(state, db)
        return out, None
    except (ValueError, struct.error, sqlite3.Error) as exc:
        if own_tx and db.in_transaction:
            db.rollback()
        return [shop.tip(153, str(exc) if isinstance(exc, ValueError) else "Chưa dùng được vật phẩm.")], str(exc)


_FAIR_CACHE: dict | None = None


def _fair_config() -> dict:
    global _FAIR_CACHE
    if _FAIR_CACHE is None:
        from pathlib import Path
        p = Path(__file__).resolve().parent / "public" / "godot" / "a" / "l" / "fair.json"
        _FAIR_CACHE = json.loads(p.read_text("utf-8")) if p.is_file() else {}
    return _FAIR_CACHE


def roulette_list_packet(db, kind: int) -> tuple[int, bytes]:
    row = db.execute("SELECT value FROM settings WHERE name=?", ("roulette_recent",)).fetchone()
    all_rows = json.loads(row[0]) if row and row[0] else {}
    rows = all_rows.get(str(kind), [])
    body = bytearray(struct.pack("<IH", kind, len(rows)))
    for entry in rows:
        raw_name = str(entry.get("name", ""))[:32].encode("utf-8")
        body.extend(struct.pack("<H", len(raw_name)) + raw_name)
        body.extend(struct.pack("<IiI", int(entry.get("slot", 0)), int(entry.get("count", 1)), int(entry.get("time", 0))))
    return 1515, bytes(body)


def apply_roulette(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    if mid == 554:
        kind = struct.unpack_from("<I", payload)[0] if len(payload) >= 4 else 1
        return [roulette_list_packet(db, kind)]
    if mid != 161:
        return []
    if state.get("battle") or state.get("tank_selection"):
        return [shop.tip(161, "Hãy về sảnh để quay Vòng Quay May Mắn.")]
    try:
        kind, ten = struct.unpack("<IB", unpad_request(payload, 5))
    except ValueError as exc:
        return [shop.tip(161, str(exc))]
    if kind not in (1, 3) or ten not in (0, 1):
        return [shop.tip(161, "Vòng quay không hợp lệ.")]
    fair_cfg = _fair_config()
    wheel = (fair_cfg.get("wheel") or {}).get(str(kind), [])
    ball_id = int(fair_cfg.get("ball", MYSTIC_BALL_ID))
    if not wheel:
        return [shop.tip(161, "Vòng quay chưa sẵn sàng.")]
    spins = 10 if ten else 1
    cost = (10 if kind == 3 else 1) * spins
    rng = secrets.SystemRandom()
    own_tx = not db.in_transaction
    try:
        if own_tx:
            db.execute("BEGIN IMMEDIATE")
        if kind == 3:
            vip_rec = load_vip(db)
            if vip_rec["vip_time"] <= int(time.time()) or vip_level(vip_rec["vip_points"]) <= 0:
                if own_tx and db.in_transaction:
                    db.rollback()
                return [shop.tip(161, "Cần thẻ VIP còn hạn để quay Vòng Quay VIP.")]
        containers = inventory.load(db)
        previous = {k: [dict(i) for i in v] for k, v in containers.items()}
        changed_c = {crystals.change_items(containers, ball_id, -cost, db=db)}
        picks = [rng.choice(wheel) for _ in range(spins)]
        awards: list[tuple[int, int]] = []
        now = int(time.time())
        char_name = str(state.get("name") or state.get("char_name") or "Chiến binh")
        recent_row = db.execute("SELECT value FROM settings WHERE name=?", ("roulette_recent",)).fetchone()
        all_recent = json.loads(recent_row[0]) if recent_row and recent_row[0] else {}
        kind_list = list(all_recent.get(str(kind), []))
        for row in picks:
            slot_id, item_id, qty = int(row[0]), int(row[1]), int(row[2])
            changed_c.add(crystals.change_items(containers, item_id, qty, db=db))
            awards.append((item_id, qty))
            kind_list.insert(0, {"name": char_name, "slot": slot_id, "count": qty, "time": now})
        all_recent[str(kind)] = kind_list[:20]
        inventory.save(containers, db)
        db.execute(
            "INSERT INTO settings(name,value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            ("roulette_recent", json.dumps(all_recent, ensure_ascii=False, separators=(",", ":"))),
        )
        out = crystals.bag_updates(previous, containers, changed_c)
        out.append(crystals.award_packet(awards, kind=10, show=1))
        out.append((1107, struct.pack("<I", int(picks[-1][0]))))
        out.append(roulette_list_packet(db, kind))
        import achievements
        out.extend(achievements.refresh_packets(db, mystic_balls_used=cost))
        if own_tx:
            db.commit()
        return out
    except (ValueError, struct.error, sqlite3.Error) as exc:
        if own_tx and db.in_transaction:
            db.rollback()
        return [shop.tip(161, str(exc) if isinstance(exc, ValueError) else "Không thể quay lúc này.")]
