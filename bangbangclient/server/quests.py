"""Persistent quests, daily activity (Độ Hoạt Động), and milestone stages (1250/1306/280/281/74)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import sqlite3
import struct
import time

import achievements
import cosmetic_shop as shop
import crystals
import events_state
import inventory
import storage

PROFILE = "quests"
VN_TZ = timezone(timedelta(hours=7))
ACTIVITY_STAGES = (
    (700, 25, 200, 10),
    (701, 50, 300, 15),
    (702, 75, 400, 20),
    (703, 100, 600, 30),
    (704, 150, 800, 40),
    (705, 175, 1000, 50),
    (706, 200, 1500, 80),
)
VIP_STAGES = tuple((1599 + lvl, lvl) for lvl in range(1, 13))
SUPPORTED_SECTIONS = frozenset((1, 3, 4, 5, 11, 22, 41))
# Map check_types that require interactive UI or daily actions.
DAILY_COUNTERS = {
    44: "daily_minutes",
    34: "daily_heal",
    75: "daily_stamina",
    49: "daily_buy",
    59: "daily_chat",
    13: "daily_arena_win",
    74: "daily_pve_win",
    93: "daily_challenge",
}


@lru_cache(maxsize=8)
def _catalog(database: str) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for r in storage.template_rows("QuestTemplate_table.xml"):
        qid = int(r.get("nQuestId", 0) or 0)
        if qid <= 0:
            continue
        qtype = int(r.get("nType", 0) or 0)
        if qtype not in SUPPORTED_SECTIONS or int(r.get("nShow", 1) or 1) != 1:
            continue
        items: list[tuple[int, int]] = []
        for idx in range(1, 6):
            iid = int(r.get(f"nItemId{idx}", 0) or 0)
            icnt = int(r.get(f"nItemCount{idx}", 0) or 0)
            if iid > 0 and icnt > 0:
                items.append((iid, icnt))
        pre_raw = str(r.get("szPreQuestId", "") or "").strip()
        pre = int(pre_raw.split("$")[0]) if pre_raw and pre_raw.split("$")[0].isdigit() else 0
        out[qid] = {
            "id": qid,
            "type": qtype,
            "check_type": int(r.get("nCheckType", 0) or 0),
            "check_id": int(r.get("nCheckId", 0) or 0),
            "target": max(1, int(r.get("nCheckCount", 1) or 1)),
            "pre": pre,
            "fizz": int(r.get("iFizz", 0) or 0),
            "exp": int(r.get("nRewardExp", 0) or 0),
            "gold": int(r.get("nRewardGolden", 0) or 0),
            "gift": int(r.get("nRewardGift", 0) or 0),
            "thew": int(r.get("iThew", 0) or 0),
            "items": tuple(items),
        }
    return out


def catalog() -> dict[int, dict]:
    return _catalog(str(storage.database_path()))


def _today() -> str:
    return datetime.now(VN_TZ).strftime("%Y-%m-%d")


def _load(db, pid: int | None = None) -> dict:
    raw = storage.read_setting(db, PROFILE, pid)
    today = _today()
    data = {
        "day": today,
        "week": datetime.now(VN_TZ).strftime("%Y-W%W"),
        "daily": {"daily_minutes": 20, "daily_login": 1},
        "claimed_daily": [],
        "claimed_activity": [],
        "completed": [],
        "claimed_stages": [],
        "fizz": 0,
        "week_fizz": 0,
        "counters": {"arena_battles": 0, "arena_wins": 0, "buys": 0, "stamina": 0, "challenges": 0, "tutors": []},
    }
    if raw:
        try:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                activity_ids = {s[0] for s in ACTIVITY_STAGES}
                raw_stages = list(saved.get("claimed_stages") or [])
                data.update({k: saved[k] for k in ("completed", "fizz", "week_fizz", "counters") if k in saved})
                data["claimed_stages"] = [int(s) for s in raw_stages if int(s) not in activity_ids]
                if saved.get("day") == today:
                    data["daily"] = dict(saved.get("daily") or {})
                    data["daily"].setdefault("daily_minutes", 20)
                    data["claimed_daily"] = list(saved.get("claimed_daily") or [])
                    if "claimed_activity" in saved:
                        data["claimed_activity"] = [int(s) for s in (saved.get("claimed_activity") or []) if int(s) in activity_ids]
                    else:
                        data["claimed_activity"] = [int(s) for s in raw_stages if int(s) in activity_ids]
                else:
                    data["fizz"] = 0
                if saved.get("week") != data["week"]:
                    data["week_fizz"] = 0
        except (TypeError, ValueError):
            pass
    return data


def _save(db, data: dict, pid: int | None = None) -> None:
    storage.save_setting(db, PROFILE, data, pid)


def _live_env(db, state: dict, pid: int) -> dict:
    rows = db.execute("SELECT data FROM garage WHERE profile_id=?", (pid,)).fetchall()
    tanks = [json.loads(r[0]) for r in rows if json.loads(r[0]).get("cont_type", 0) == 0]
    owned_ids = {int(t.get("tank_id", 0)) for t in tanks}
    max_tank_lv = max((int(t.get("level", 1)) for t in tanks), default=1)
    row = db.execute("SELECT state FROM worlds WHERE profile_id=?", (pid,)).fetchone()
    wstate = json.loads(row[0]) if row and row[0] else {}
    elo = int(state.get("elo", wstate.get("elo", 1000)))
    level = int(state.get("level", wstate.get("level", 1)))
    ach = achievements._load(db, pid)["counters"]
    pve_row = db.execute("SELECT value FROM settings WHERE name=?", (storage.setting_key("pve_progress", pid),)).fetchone()
    pve_maps = json.loads(pve_row[0]).get("maps", {}) if pve_row and pve_row[0] else {}
    vip_rec = events_state.load_vip(db, pid)
    vip_lv = events_state.vip_level(vip_rec["vip_points"]) if vip_rec["vip_time"] > int(time.time()) else 0
    return {
        "level": level,
        "elo": elo,
        "tanks": len(tanks),
        "owned_ids": owned_ids,
        "max_tank_lv": max_tank_lv,
        "pve_maps": pve_maps,
        "vip_lv": vip_lv,
        "ach": ach,
    }


def _progress_for(q: dict, env: dict, data: dict) -> int:
    ct = q["check_type"]
    cid = q["check_id"]
    daily = data["daily"]
    counters = data["counters"]
    if q["type"] == 1:
        if ct == 0:
            return int(daily.get("daily_donate", 0))
        if ct in DAILY_COUNTERS:
            return int(daily.get(DAILY_COUNTERS[ct], 0))
        if ct == 5:
            return int(daily.get("daily_battles", 0))
        if ct == 1:
            return int(daily.get("daily_wins", 0))
        return 0
    if ct == 5 and cid == 0 or ct == 24:
        return int(env["level"])
    if ct == 36:
        return int(env["max_tank_lv"])
    if ct == 37:
        return 1 if cid in env["owned_ids"] else 0
    if ct == 19:
        return int(env["tanks"])
    if ct == 83:
        return int(env["elo"])
    if ct == 5:
        return int(env["ach"].get("battles", 0))
    if ct == 1:
        return int(env["ach"].get("wins", 0))
    if ct == 63:
        return int((env["pve_maps"].get(str(cid)) or {}).get("clears", 0))
    if ct == 55:
        return 1 if cid in (counters.get("tutors") or []) else 0
    if ct == 91:
        return int(env["vip_lv"])
    if ct == 27:
        return int(daily.get(f"ui_{cid}", 0))
    if ct == 54:
        return int(env["ach"].get("battles", 0))
    return 0


def _active_quests(db, state: dict, pid: int | None = None) -> tuple[dict, list[tuple[int, int, int]]]:
    pid = storage.profile_id() if pid is None else int(pid)
    data = _load(db, pid)
    env = _live_env(db, state, pid)
    cat = catalog()
    done_set = set(data["completed"])
    daily_done = set(data["claimed_daily"])
    entries: list[tuple[int, int, int]] = []
    # Emit all visible daily activity quests (type=1), active main/side chains (type 3,4,41), and key activity quests (5,11,22).
    for qid, q in sorted(cat.items()):
        qt = q["type"]
        if qt == 1:
            if qid in daily_done:
                continue
            prog = _progress_for(q, env, data)
            st = 3 if prog >= q["target"] else 2
            entries.append((qid, st, min(prog, q["target"])))
            continue
        if qid in done_set:
            continue
        if q["pre"] and q["pre"] not in done_set:
            continue
        # Only expose quests whose mechanics exist cleanly in this client/server build.
        if q["check_type"] not in (1, 5, 19, 24, 27, 36, 37, 54, 55, 63, 83, 91):
            continue
        prog = _progress_for(q, env, data)
        st = 3 if prog >= q["target"] else 2
        entries.append((qid, st, min(prog, q["target"])))
    # Cap main/side list to a clean active window so quest UI loads fast,
    # while always preserving Growth Quests so they are never truncated.
    growth = [e for e in entries if e[0] in events_state.GROWTH_QUESTS]
    other = [e for e in entries if e[0] not in events_state.GROWTH_QUESTS]
    return data, other[:60] + growth


def _pack_quest_info(qid: int, qstate: int, count: int) -> bytes:
    return struct.pack("<7I", qid, qstate, count, 0, 0, 0, 0)


def stage_packets(db, state: dict, pid: int | None = None) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    data = _load(db, pid)
    claimed_act = set(data.get("claimed_activity") or [])
    claimed = set(data["claimed_stages"])
    fizz = int(data["fizz"])
    packets: list[tuple[int, bytes]] = []
    # Activity stage chests 700..706: client watches the first unclaimed stage.
    for sid, req, _, _ in ACTIVITY_STAGES:
        if sid in claimed_act:
            continue
        reward = 1 if fizz >= req else 0
        packets.append((1306, struct.pack("<7I", sid, reward, 0, req, 1, fizz, fizz)))
        break
    else:
        packets.append((1308, struct.pack("<2I", ACTIVITY_STAGES[-1][0], 0)))
    # VIP level gift stages 1600..1611.
    vip_rec = events_state.load_vip(db, pid)
    vip_lv = events_state.vip_level(vip_rec["vip_points"]) if vip_rec["vip_time"] > int(time.time()) else 0
    for sid, req_lv in VIP_STAGES:
        if sid in claimed:
            continue
        reward = 1 if vip_lv >= req_lv else 0
        packets.append((1306, struct.pack("<7I", sid, reward, 0, req_lv, vip_lv, 1 if reward else 0, vip_lv)))
        break
    return packets


def login_packets(db, state: dict, pid: int | None = None) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    _, entries = _active_quests(db, state, pid)
    body = struct.pack("<H", len(entries)) + b"".join(_pack_quest_info(*e) for e in entries) + struct.pack("<i", 1)
    return [(1250, body), events_state.growth_limit_packet(db, pid)] + stage_packets(db, state, pid)


def patch_login_1016(body: bytes, db, pid: int | None = None) -> bytes:
    data = _load(db, pid)
    out = bytearray(body)
    struct.pack_into("<2h", out, 60, min(32767, int(data["fizz"])), min(32767, int(data["week_fizz"])))
    return bytes(out)


def record_event(db, state: dict, event: str, value: int = 1, pid: int | None = None) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    own_tx = not db.in_transaction
    if own_tx:
        db.execute("BEGIN IMMEDIATE")
    try:
        data = _load(db, pid)
        d = data["daily"]
        c = data["counters"]
        if event == "buy":
            d["daily_buy"] = d.get("daily_buy", 0) + value
            c["buys"] = c.get("buys", 0) + value
        elif event == "stamina":
            d["daily_stamina"] = d.get("daily_stamina", 0) + value
            c["stamina"] = c.get("stamina", 0) + value
        elif event == "battle":
            d["daily_battles"] = d.get("daily_battles", 0) + 1
            d["daily_wins"] = d.get("daily_wins", 0) + (1 if value else 0)
            d["daily_arena_win"] = d.get("daily_arena_win", 0) + (1 if value else 0)
        elif event == "pve":
            d["daily_pve_win"] = d.get("daily_pve_win", 0) + value
        elif event == "challenge":
            d["daily_challenge"] = d.get("daily_challenge", 0) + value
        elif event == "tutor":
            tutors = list(c.get("tutors") or [])
            if value not in tutors:
                tutors.append(value)
            c["tutors"] = tutors
        elif event == "ui":
            d[f"ui_{value}"] = 1
        _save(db, data, pid)
        if own_tx:
            db.commit()
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
    return login_packets(db, state, pid)


def _grant_rewards(db, state: dict, *, gold: int = 0, gift: int = 0, thew: int = 0, items: tuple[tuple[int, int], ...] = ()) -> list[tuple[int, bytes]]:
    out: list[tuple[int, bytes]] = []
    wallet = shop.snapshot(db)
    currency = list(wallet["currency"])
    if gold or gift:
        if currency[1] + int(gold) > 0x7FFFFFFF or currency[2] + int(gift) > 0x7FFFFFFF:
            raise ValueError("Số dư tiền tệ đã đạt giới hạn.")
        currency[1] += int(gold)
        currency[2] += int(gift)
        wallet["currency"] = currency
        shop._set(db, shop.PROFILE, wallet)
        out.append((1039, struct.pack("<HH6i", 2, 0, *currency)))
    if thew > 0:
        import pve_stamina
        trec = pve_stamina.snapshot(db)
        trec["thew"] = min(pve_stamina.MAX_THEW, int(trec["thew"]) + int(thew))
        pve_stamina._save(db, trec)
        out.append(pve_stamina.notify(trec))
    if items:
        containers = inventory.load(db)
        previous = {k: [dict(i) for i in v] for k, v in containers.items()}
        changed_c = set()
        valid_items: list[tuple[int, int]] = []
        for tid, cnt in items:
            changed_c.add(crystals.change_items(containers, tid, cnt, db=db))
            valid_items.append((tid, cnt))
        if valid_items:
            inventory.save(containers, db)
            out.extend(crystals.bag_updates(previous, containers, changed_c))
        award_items = valid_items
    else:
        award_items = []
    if gold or gift or thew or award_items:
        body = struct.pack("<I4iHIH", 8, 0, int(gold), int(gift), 0, 1, 0, len(award_items))
        body += b"".join(struct.pack("<Ii", tid, cnt) for tid, cnt in award_items)
        out.append((1104, body + struct.pack("<HiHBI", 0, 0, 0, 1, 0)))
    return out


def apply(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    try:
        db.execute("BEGIN IMMEDIATE")
        pid = storage.profile_id()
        if mid == 281 and len(payload) >= 1:
            ui_id = payload[0]
            pkts = record_event(db, state, "ui", ui_id, pid)
            db.commit()
            return pkts
        if mid == 280 and len(payload) >= 8:
            qid, _choice = struct.unpack_from("<2I", payload)
            data, entries = _active_quests(db, state, pid)
            match = next((e for e in entries if e[0] == qid), None)
            q = catalog().get(qid)
            if not q or not match or match[1] != 3:
                db.rollback()
                return [(1254, struct.pack("<I", qid)), shop.tip(mid, "Nhiệm vụ chưa hoàn thành.")]
            if qid in events_state.GROWTH_QUESTS and not events_state.is_growth_active(db, pid):
                db.rollback()
                return [(1254, struct.pack("<I", qid)), shop.tip(mid, "Hãy mua Thông tin tăng trưởng để mở khóa nhiệm vụ này.")]
            if q["type"] == 1:
                if qid not in data["claimed_daily"]:
                    data["claimed_daily"].append(qid)
            else:
                if qid not in data["completed"]:
                    data["completed"].append(qid)
            if q["fizz"] > 0:
                data["fizz"] = min(200, int(data["fizz"]) + q["fizz"])
                data["week_fizz"] = int(data["week_fizz"]) + q["fizz"]
            _save(db, data, pid)
            out = _grant_rewards(db, state, gold=q["gold"], gift=q["gift"], thew=q["thew"], items=q["items"])
            out.append((1252, struct.pack("<HI", 1, qid)))
            out.extend(login_packets(db, state, pid))
            out.append(shop.tip(mid, "Hoàn thành nhiệm vụ!"))
            db.commit()
            return out
        if mid == 74 and len(payload) >= 4:
            sid = struct.unpack_from("<I", payload)[0]
            data = _load(db, pid)
            act = next((row for row in ACTIVITY_STAGES if row[0] == sid), None)
            if act is not None:
                claimed_act = data.setdefault("claimed_activity", [])
                if sid in claimed_act:
                    db.rollback()
                    return [(1307, struct.pack("<2I", 1, sid))]
                _, req, gold, gift = act
                if data["fizz"] < req:
                    db.rollback()
                    return [(1307, struct.pack("<2I", 2, sid)), shop.tip(mid, f"Cần {req} Điểm Hoạt Động.")]
                claimed_act.append(sid)
                _save(db, data, pid)
                out = _grant_rewards(db, state, gold=gold, gift=gift)
                out.append((1307, struct.pack("<2I", 0, sid)))
                out.extend(stage_packets(db, state, pid))
                db.commit()
                return out
            if sid in data["claimed_stages"]:
                db.rollback()
                return [(1307, struct.pack("<2I", 1, sid))]
            vip_lv_match = next((lv for v_sid, lv in VIP_STAGES if v_sid == sid), None)
            if vip_lv_match is not None:
                vip_rec = events_state.load_vip(db, pid)
                cur_vip = events_state.vip_level(vip_rec["vip_points"]) if vip_rec["vip_time"] > int(time.time()) else 0
                if cur_vip < vip_lv_match:
                    db.rollback()
                    return [(1307, struct.pack("<2I", 2, sid)), shop.tip(mid, f"Cần đạt VIP {vip_lv_match}.")]
                data["claimed_stages"].append(sid)
                _save(db, data, pid)
                out = _grant_rewards(db, state, gold=vip_lv_match * 500, gift=vip_lv_match * 20)
                out.append((1307, struct.pack("<2I", 0, sid)))
                out.extend(stage_packets(db, state, pid))
                db.commit()
                return out
            db.rollback()
            return [(1307, struct.pack("<2I", 2, sid))]
        db.rollback()
        return []
    except (ValueError, struct.error, sqlite3.Error):
        if db.in_transaction:
            db.rollback()
        return []
