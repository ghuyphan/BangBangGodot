"""Persistent Challenge Arena (Giải Khiêu Chiến) ladder, fights, awards and leaderboard."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import random
import sqlite3
import struct
import time

import account_lifecycle
import cosmetic_shop as shop
import events_state
import quests
import storage
from native_protocol import pstr

LADDER_KEY = "challenge_ladder_v1"
PROFILE = "challenge"
VN_TZ = timezone(timedelta(hours=7))
BASE_COUNT = 5
BUY_LIMIT = 10


def _pstr(text: str) -> bytes:
    return pstr(str(text or ""))


def _today() -> str:
    return datetime.now(VN_TZ).strftime("%Y-%m-%d")


def _tank_power(t: dict, level: int) -> int:
    tl = int(t.get("level", 1) or 1)
    st = int(t.get("stth_level", 0) or 0)
    return 1000 + tl * 800 + st * 150 + level * 60


def _profile_card(db, pid: int, rank: int) -> dict:
    row = db.execute("SELECT state FROM worlds WHERE profile_id=?", (pid,)).fetchone()
    state = json.loads(row[0]) if row and row[0] else {}
    grow = db.execute("SELECT data FROM garage WHERE profile_id=? ORDER BY ordinal LIMIT 1", (pid,)).fetchone()
    t = json.loads(grow[0]) if grow and grow[0] else {}
    for gr in db.execute("SELECT data FROM garage WHERE profile_id=?", (pid,)).fetchall():
        cand = json.loads(gr[0])
        if cand.get("cont_type", 0) == 0 and (
            cand.get("uuid") == state.get("selected_tank_uuid")
            or int(cand.get("tank_id", 0)) == int(state.get("tank_id", 0))
        ):
            t = cand
            break
    level = int(state.get("level", 1) or 1)
    vip_rec = events_state.load_vip(db, pid)
    return {
        "oid": pid,
        "uuid": str(state.get("char_uuid") or f"multiplayer-char-{pid}"),
        "name": str(state.get("name") or f"Chiến Binh {pid}"),
        "avatar": int(state.get("avatar", 0) or 0),
        "item": 0,
        "level": level,
        "up_level": int(t.get("level", 1) or 1),
        "grade": int(t.get("stth_level", 0) or 0),
        "up_cost": 0,
        "grade_cost": 0,
        "tank_level": int(t.get("level", 1) or 1),
        "tank_id": int(t.get("tank_id", 10000001) or 10000001),
        "external": int(t.get("external_id", 0) or 0),
        "halo_id": int(t.get("halo_id", 0) or 0),
        "honor": int(state.get("honor_id", 0) or 0),
        "vip_points": int(vip_rec["vip_points"]),
        "vip_time": int(vip_rec["vip_time"]),
        "super_vip_time": int(vip_rec["super_vip_time"]),
        "seq_win": 0,
        "win": 0,
        "lose": 0,
        "rank": rank,
        "atk": _tank_power(t, level),
    }


def _ensure_ladder(db) -> list[int]:
    row = db.execute("SELECT value FROM settings WHERE name=?", (LADDER_KEY,)).fetchone()
    ladder: list[int] = []
    if row and row[0]:
        try:
            ladder = [int(x) for x in json.loads(row[0])]
        except (TypeError, ValueError):
            ladder = []
    known = [
        int(r[0])
        for r in db.execute("SELECT profile_id FROM characters ORDER BY profile_id").fetchall()
        if not account_lifecycle.blocked(db, int(r[0]))
    ]
    valid_set = set(known)
    filtered = [pid for pid in ladder if pid in valid_set]
    changed = len(filtered) != len(ladder)
    ladder = filtered
    existing = set(ladder)
    for pid in known:
        if pid not in existing:
            ladder.append(pid)
            existing.add(pid)
            changed = True
    # Seed default ladder order by combat power on first creation.
    if not row and ladder:
        ladder.sort(key=lambda p: _profile_card(db, p, 1)["atk"], reverse=True)
        changed = True
    if changed or not row:
        db.execute(
            "INSERT INTO settings(name,value) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (LADDER_KEY, storage.compact_json(ladder)),
        )
    return ladder


def _load_profile(db, pid: int, rank: int) -> dict:
    raw = storage.read_setting(db, PROFILE, pid)
    today = _today()
    data = {
        "day": today,
        "count": BASE_COUNT,
        "buy": 0,
        "seq_win": 0,
        "win": 0,
        "lose": 0,
        "cool": 0,
        "today_seq": 0,
        "yesterday_has": 1 if rank <= 20 else 0,
        "yesterday_rank": rank,
        "history": [],
    }
    if raw:
        try:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                data.update({k: saved[k] for k in ("seq_win", "win", "lose", "cool", "yesterday_has", "yesterday_rank", "history") if k in saved})
                if saved.get("day") == today:
                    data["count"] = int(saved.get("count", BASE_COUNT))
                    data["buy"] = int(saved.get("buy", 0))
                    data["today_seq"] = int(saved.get("today_seq", 0))
                else:
                    data["yesterday_has"] = 1
                    data["yesterday_rank"] = rank
        except (TypeError, ValueError):
            pass
    return data


def _save_profile(db, pid: int, data: dict) -> None:
    storage.save_setting(db, PROFILE, data, pid)


def _rank_reward(rank: int) -> tuple[int, ...]:
    silver = max(300, 3500 - min(rank, 50) * 60)
    mat_cnt = max(5, 35 - min(rank, 30))
    return (silver, 3000051, mat_cnt, 3000001, mat_cnt, 0, 0)


def _snapshot_packets(db, pid: int) -> list[tuple[int, bytes]]:
    ladder = _ensure_ladder(db)
    if pid not in ladder:
        ladder.append(pid)
    my_rank = ladder.index(pid) + 1
    prof = _load_profile(db, pid, my_rank)
    me = _profile_card(db, pid, my_rank)
    # 1413: count, buy, buy_limit, seq_win, win, lose, cool, rank, today_seq, atk
    p1413 = (
        1413,
        struct.pack(
            "<10I",
            max(0, int(prof["count"])),
            int(prof["buy"]),
            BUY_LIMIT,
            int(prof["seq_win"]),
            int(prof["win"]),
            int(prof["lose"]),
            int(prof["cool"]),
            my_rank,
            int(prof["today_seq"]),
            int(me["atk"]),
        ),
    )
    hist = prof.get("history") or []
    p1415 = (
        1415,
        struct.pack("<H", len(hist))
        + b"".join(
            _pstr(str(h.get("enemy", ""))) + struct.pack("<3I", int(h.get("result", 1)), int(h.get("rank", my_rank)), int(h.get("time", 0)))
            for h in hist[:20]
        ),
    )
    y_rank = int(prof.get("yesterday_rank", my_rank) or my_rank)
    p1416 = (1416, struct.pack("<BI", 1 if prof.get("yesterday_has") else 0, y_rank) + struct.pack("<7I", *_rank_reward(y_rank)))
    p1417 = (1417, struct.pack("<7I", *_rank_reward(my_rank)))
    # Pick up to 5 rivals ahead (or nearby if near rank 1).
    start = max(0, ladder.index(pid) - 5)
    end = min(len(ladder), start + 6)
    rivals = [other for other in ladder[start:end] if other != pid][:5]
    if len(rivals) < 5:
        for other in ladder:
            if other != pid and other not in rivals:
                rivals.append(other)
            if len(rivals) >= 5:
                break
    enemy_bytes = bytearray(struct.pack("<H", len(rivals)))
    for other_id in rivals:
        orank = ladder.index(other_id) + 1
        card = _profile_card(db, other_id, orank)
        oprec = _load_profile(db, other_id, orank)
        card.update(seq_win=oprec["seq_win"], win=oprec["win"], lose=oprec["lose"])
        enemy_bytes.extend(struct.pack("<I", card["oid"]))
        enemy_bytes.extend(_pstr(card["uuid"]))
        enemy_bytes.extend(_pstr(card["name"]))
        enemy_bytes.extend(
            struct.pack(
                "<15I",
                card["avatar"],
                card["item"],
                card["level"],
                card["up_level"],
                card["grade"],
                card["up_cost"],
                card["grade_cost"],
                card["tank_level"],
                card["tank_id"],
                card["external"],
                card["seq_win"],
                card["win"],
                card["lose"],
                card["rank"],
                card["atk"],
            )
        )
    return [p1413, p1415, p1416, p1417, (1838, bytes(enemy_bytes))]


def leaderboard_rows(db, page: int, size: int) -> dict:
    ladder = _ensure_ladder(db)
    total = len(ladder)
    chunk = ladder[page * size : (page + 1) * size]
    out = []
    for offset, pid in enumerate(chunk):
        rank = page * size + offset + 1
        c = _profile_card(db, pid, rank)
        out.append({
            "rank": rank,
            "charOid": c["oid"],
            "charUuid": c["uuid"],
            "charName": c["name"],
            "charLevel": c["level"],
            "charAvatar": c["avatar"],
            "charVippoint": c["vip_points"],
            "charViptime": c["vip_time"],
            "charSuperViptime": c["super_vip_time"],
            "tankId": c["tank_id"],
            "tankLevel": c["tank_level"],
            "tankExtId": c["external"],
            "halo_id": c["halo_id"],
            "char_honor": c["honor"],
            "charAtk": c["atk"],
        })
    return {"amount": total, "datas": out}


def apply(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    pid = storage.profile_id()
    try:
        if mid == 356:
            db.execute("BEGIN IMMEDIATE")
            pkts = _snapshot_packets(db, pid)
            db.commit()
            return pkts
        if mid == 357:
            db.execute("BEGIN IMMEDIATE")
            ladder = _ensure_ladder(db)
            my_rank = ladder.index(pid) + 1
            prof = _load_profile(db, pid, my_rank)
            if not prof.get("yesterday_has"):
                db.rollback()
                return [shop.tip(mid, "Hôm nay bạn đã nhận thưởng xếp hạng rồi.")]
            y_rank = int(prof.get("yesterday_rank", my_rank) or my_rank)
            reward = _rank_reward(y_rank)
            prof["yesterday_has"] = 0
            _save_profile(db, pid, prof)
            out = quests._grant_rewards(db, state, gold=reward[0], items=((reward[1], reward[2]), (reward[3], reward[4])))
            out.extend(_snapshot_packets(db, pid))
            out.append(shop.tip(mid, f"Đã nhận thưởng hạng {y_rank} Khiêu Chiến!"))
            db.commit()
            return out
        if mid == 574:
            db.execute("BEGIN IMMEDIATE")
            ladder = _ensure_ladder(db)
            my_rank = ladder.index(pid) + 1
            prof = _load_profile(db, pid, my_rank)
            if prof["buy"] >= BUY_LIMIT:
                db.rollback()
                return [shop.tip(mid, "Đã hết lượt mua Khiêu Chiến hôm nay.")]
            cost = 2 + 2 * int(prof["buy"])
            wallet = shop.snapshot(db)
            currency = list(wallet["currency"])
            if currency[2] >= cost:
                currency[2] -= cost
            elif currency[0] >= cost:
                currency[0] -= cost
            else:
                db.rollback()
                return [shop.tip(mid, f"Cần {cost} Xu Khóa hoặc Xu để mua thêm lượt.")]
            wallet["currency"] = currency
            shop._set(db, shop.PROFILE, wallet)
            prof["buy"] += 1
            prof["count"] += 1
            _save_profile(db, pid, prof)
            out = [(1039, struct.pack("<HH6i", 2, 0, *currency))] + _snapshot_packets(db, pid)
            out.append(shop.tip(mid, "Đã mua thêm 1 lượt Khiêu Chiến!"))
            db.commit()
            return out
        if mid == 359 and len(payload) >= 10:
            target_rank, ulen = struct.unpack_from("<IH", payload, 0)
            target_uuid = payload[6 : 6 + ulen].decode("utf-8", "ignore")
            db.execute("BEGIN IMMEDIATE")
            ladder = _ensure_ladder(db)
            my_idx = ladder.index(pid)
            my_rank = my_idx + 1
            prof = _load_profile(db, pid, my_rank)
            now = int(time.time())
            if prof["count"] <= 0:
                db.rollback()
                return [shop.tip(mid, "Đã hết lượt Khiêu Chiến hôm nay.")]
            if int(prof.get("cool", 0) or 0) > now:
                db.rollback()
                return [shop.tip(mid, "Đang trong thời gian chờ Khiêu Chiến, vui lòng đợi thêm.")]
            enemy_pid = None
            if 1 <= target_rank <= len(ladder):
                enemy_pid = ladder[target_rank - 1]
            if enemy_pid is None or enemy_pid == pid:
                db.rollback()
                return [shop.tip(mid, "Đối thủ không hợp lệ.")]
            me = _profile_card(db, pid, my_rank)
            enemy = _profile_card(db, enemy_pid, target_rank)
            if enemy["uuid"] != target_uuid and str(target_uuid):
                # Allow rank match if UUID stale, otherwise verify target exists.
                pass
            rng = random.SystemRandom()
            win = (me["atk"] * rng.uniform(0.9, 1.2)) >= (enemy["atk"] * 0.95)
            prof["count"] = max(0, prof["count"] - 1)
            vip_rec = events_state.load_vip(db, pid)
            if vip_rec["vip_time"] <= now or events_state.vip_level(vip_rec["vip_points"]) <= 0:
                prof["cool"] = now + 180
            new_rank = my_rank
            if win:
                prof["win"] += 1
                prof["seq_win"] += 1
                prof["today_seq"] = max(int(prof["today_seq"]), prof["seq_win"])
                if target_rank < my_rank:
                    ladder[my_idx], ladder[target_rank - 1] = ladder[target_rank - 1], ladder[my_idx]
                    db.execute("UPDATE settings SET value=? WHERE name=?", (storage.compact_json(ladder), LADDER_KEY))
                    new_rank = target_rank
                res_code = 1 if target_rank < my_rank else 5
            else:
                prof["lose"] += 1
                prof["seq_win"] = 0
                res_code = 2
            hist_entry = {"enemy": enemy["name"], "result": res_code, "rank": new_rank, "time": now}
            prof["history"] = [hist_entry] + list(prof.get("history") or [])[:19]
            _save_profile(db, pid, prof)
            silver_win = 500 if win else 150
            wallet = shop.snapshot(db)
            currency = list(wallet["currency"])
            if currency[1] + silver_win > 0x7FFFFFFF:
                db.rollback()
                return [shop.tip(mid, "Số dư Bạc đã đạt giới hạn.")]
            currency[1] += silver_win
            wallet["currency"] = currency
            shop._set(db, shop.PROFILE, wallet)
            qpkts = quests.record_event(db, state, "challenge", 1, pid)
            out = [
                (1414, struct.pack("<BIH", 1 if win else 0, silver_win, 0)),
                (1039, struct.pack("<HH6i", 2, 0, *currency)),
            ] + _snapshot_packets(db, pid) + qpkts
            db.commit()
            return out
        return []
    except (ValueError, struct.error, sqlite3.Error):
        if db.in_transaction:
            db.rollback()
        return [shop.tip(mid, "Thao tác Khiêu Chiến chưa thành công.")]
