"""Godot-compatible Sixcube protocol handlers backed by the existing server DB."""
from __future__ import annotations

from functools import lru_cache
import json
import sqlite3
import struct
import time
import uuid

import cosmetic_shop
import inventory
import mail_rewards
import offline_mail
import pve_progress
import storage
import achievements
import storage_import
from native_protocol import pstr as _pstr, unpad_request

REQUESTS = frozenset((150, 151, 152, 163, 271, 272, 308, 420, 421, 422, 429, 507, 604, 606))

_MAX_TALENT_PAGES = 10
_MAX_TALENT_NODES = 64
_TALENT_POINTS = 99
_EXPAND_COST = 10
_MAX_SIGNED = 0x7FFFFFFF
SPRAY_CD_SECONDS = 10.0
_SPRAY_CD_TOLERANCE = 0.25


@lru_cache(maxsize=4)
def _talent_catalog(db_path: str) -> tuple[dict[int, tuple[int, int, int]], dict[tuple[int, int], int]]:
    talents = {
        int(r["nId"]): (int(r["nSeriesId"]), int(r["nGrpId"]), int(r["nMaxLv"]))
        for r in storage.template_rows("TalentTemplate_table.xml")
        if r.get("nId")
    }
    groups = {
        (int(r["nSeriesId"]), int(r["nGrpId"])): int(r["nMaxLv"])
        for r in storage.template_rows("TalentGroupTemplate_table.xml")
        if r.get("nSeriesId") and r.get("nGrpId")
    }
    return talents, groups


def _read_pstr(buf: bytes, pos: int) -> tuple[str, int]:
    if pos + 2 > len(buf):
        raise ValueError("Truncated string length")
    size, = struct.unpack_from("<H", buf, pos)
    pos += 2
    if pos + size > len(buf):
        raise ValueError("Truncated string payload")
    return buf[pos:pos + size].decode("utf-8", errors="replace"), pos + size


def _empty_tank_payload() -> bytes:
    return storage_import.tank_instance_payload({
        name: "" if fmt == "s" else 0
        for name, fmt in storage_import.GARAGE_FIELDS
    })


def _pack_talent_page(page: dict) -> bytes:
    tree = page.get("tree") or []
    out = bytearray(_pstr(str(page.get("uuid", ""))) + _pstr(str(page.get("name", ""))))
    out.extend(struct.pack("<H", len(tree)))
    for tid, lvl in tree:
        out.extend(struct.pack("<IH", int(tid) & 0xFFFFFFFF, max(0, min(65535, int(lvl)))))
    out.extend(struct.pack("<I", int(page.get("ct", 0)) & 0xFFFFFFFF))
    return bytes(out)


def _load_talents(db) -> list[dict]:
    key = storage.setting_key("godot_talents", storage.profile_id())
    row = db.execute("SELECT value FROM settings WHERE name=?", (key,)).fetchone()
    if row and row[0]:
        try:
            pages = json.loads(row[0])
            if isinstance(pages, list) and pages:
                return pages
        except ValueError:
            pass
    default_page = {
        "uuid": f"tal-{storage.profile_id()}-1",
        "name": "Kỹ Thuật 1",
        "tree": [],
        "ct": int(time.time()),
    }
    _save_talents(db, [default_page])
    return [default_page]


def _save_talents(db, pages: list[dict]) -> None:
    key = storage.setting_key("godot_talents", storage.profile_id())
    db.execute(
        "INSERT INTO settings(name,value) VALUES(?,?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (key, storage.compact_json(pages)),
    )


def _mail_item_instance(template_id: int, count: int, slot: int, ident: str) -> bytes:
    return inventory.item_payload({
        "uuid": ident, "template_id": template_id, "life_time": 0, "ext_flag": 0,
        "count": count, "level": 1, "up_level": 0, "exp": 0, "rank": 0,
        "up_cost": 0, "rank_cost": 0, "create_time": 0, "slot_no": slot,
    })


def _claim_single_mail(db, state: dict, row, now: int) -> list[tuple[int, bytes]]:
    if row["claimed_at"] is not None:
        return []
    value = mail_rewards.plan(db, storage.profile_id(), json.loads(row["rewards"]))
    native = mail_rewards.commit_plan(db, state, value)
    receipt = dict(
        version=1,
        profile_id=storage.profile_id(),
        rewards=mail_rewards.bare(value["rewards"]),
        tank_uuids=[t["uuid"] for _, t in value["new_tanks"]],
    )
    db.execute(
        "UPDATE offline_mail_v1 SET claimed_at=?, claim_receipt=?, read_at=COALESCE(read_at,?) "
        "WHERE id=? AND profile_id=? AND claimed_at IS NULL",
        (now, offline_mail.json_text(receipt), now, row["id"], storage.profile_id()),
    )
    db.execute(
        "UPDATE offline_mail_send_v1 SET claimed_at=? WHERE mail_id=? AND profile_id=?",
        (now, row["id"], storage.profile_id()),
    )
    return native


def _handle_mail(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    pid = storage.profile_id()
    now = int(time.time())
    mail_uuid = ""
    op = 8 if mid == 272 else 0
    try:
        if mid == 272:
            mail_uuid, _ = _read_pstr(payload, 0)
            op = 8
        else:
            mail_uuid, pos = _read_pstr(payload, 0)
            if pos + 4 > len(payload):
                return []
            op, = struct.unpack_from("<i", payload, pos)
        db.execute("BEGIN IMMEDIATE")
        offline_mail.cleanup(db, profile_id=pid, now=now)
        packets: list[tuple[int, bytes]] = []

        if op == 1:
            rows = db.execute(
                "SELECT * FROM offline_mail_v1 WHERE profile_id=? ORDER BY created_at DESC, id DESC LIMIT 30",
                (pid,),
            ).fetchall()
            out = bytearray(struct.pack("<H", len(rows)))
            for row in rows:
                rewards = json.loads(row["rewards"])
                has_gift = 1 if rewards else 0
                unclaimed = 1 if (rewards and row["claimed_at"] is None) else 0
                mail_state = 0 if row["read_at"] is None else 1
                created = int(row["created_at"])
                out.extend(
                    _pstr(row["id"])
                    + _pstr("")
                    + _pstr(offline_mail.SENDER)
                    + _pstr(row["subject"])
                    + struct.pack("<IIIIII", created + 86400 * 30, 1, mail_state, has_gift, unclaimed, created)
                )
            packets.append((1231, bytes(out)))

        elif op == 4 and mail_uuid:
            row = db.execute(
                "SELECT * FROM offline_mail_v1 WHERE id=? AND profile_id=?",
                (mail_uuid, pid),
            ).fetchone()
            if row is not None:
                db.execute(
                    "UPDATE offline_mail_v1 SET read_at=COALESCE(read_at,?) WHERE id=? AND profile_id=?",
                    (now, mail_uuid, pid),
                )
                rewards = json.loads(row["rewards"]) if row["claimed_at"] is None else []
                cash = sum(int(r["quantity"]) for r in rewards if r["kind"] == "currency" and r["id"] in ("cash", "gift"))
                items = [r for r in rewards if r["kind"] == "item"]
                # If mail only has non-xu currencies or tanks, expose cash=1 so Godot's claim button activates.
                if rewards and cash <= 0 and not items:
                    cash = 1
                cash = min(_MAX_SIGNED, cash)
                out = bytearray(_pstr(row["id"]) + _pstr(row["body"]) + struct.pack("<iH", cash, len(items)))
                for idx, item in enumerate(items):
                    out.extend(_mail_item_instance(int(item["id"]), int(item["quantity"]), idx, f"gift-{idx}"))
                out.extend(_empty_tank_payload())
                packets.append((1232, bytes(out)))

        elif op == 5:
            if mail_uuid:
                row = db.execute(
                    "SELECT * FROM offline_mail_v1 WHERE id=? AND profile_id=?",
                    (mail_uuid, pid),
                ).fetchone()
                ok = 0
                if row is not None and (row["claimed_at"] is not None or not json.loads(row["rewards"])):
                    offline_mail._delete_rows(db, [row], now)
                    ok = 1
                packets.append((1233, struct.pack("<ii", ok, 5) + _pstr(mail_uuid)))
            else:
                rows = db.execute(
                    "SELECT id, profile_id, claimed_at FROM offline_mail_v1 "
                    "WHERE profile_id=? AND read_at IS NOT NULL AND claimed_at IS NOT NULL",
                    (pid,),
                ).fetchall()
                offline_mail._delete_rows(db, rows, now)
                packets.append((1233, struct.pack("<ii", 1, 5) + _pstr("")))

        elif op == 8:
            if (state.get("battle") or state.get("tank_selection") or
                    (state.get("room") and state["room"].get("state", 0) != 0)):
                packets.append((1233, struct.pack("<ii", 0, 8) + _pstr(mail_uuid)))
            else:
                if mail_uuid:
                    rows = db.execute(
                        "SELECT * FROM offline_mail_v1 WHERE id=? AND profile_id=? AND claimed_at IS NULL",
                        (mail_uuid, pid),
                    ).fetchall()
                else:
                    rows = db.execute(
                        "SELECT * FROM offline_mail_v1 WHERE profile_id=? AND claimed_at IS NULL "
                        "ORDER BY created_at DESC, id DESC",
                        (pid,),
                    ).fetchall()
                ok = 1 if rows else 0
                for row in rows:
                    packets.extend(_claim_single_mail(db, state, row, now))
                packets.append((1233, struct.pack("<ii", ok, 8) + _pstr(mail_uuid)))

        unread = offline_mail.counts(db)["unread"]
        packets.append((1230, struct.pack("<i", unread)))
        db.commit()
        return packets
    except (mail_rewards.RewardError, ValueError, UnicodeError, struct.error, sqlite3.Error):
        if db.in_transaction:
            db.rollback()
        return [(1233, struct.pack("<ii", 0, op) + _pstr(mail_uuid))]
    except BaseException:
        db.rollback()
        raise


def _apply_inventory_op(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]] | None:
    if state.get("battle") or state.get("tank_selection"):
        return None
    if mid == 163:
        if len(payload) < 4:
            return None
        cont, = struct.unpack_from("<I", payload, 0)
        if cont != 2:
            return None
        cur = inventory.grocery_capacity(db)
        if cur >= 120:
            return None
        wallet = cosmetic_shop.snapshot(db)
        currency = list(wallet["currency"])
        if currency[2] < _EXPAND_COST:
            return [cosmetic_shop.tip(163, f"Cần {_EXPAND_COST} Xu Khóa để mở rộng túi.")]
        currency[2] -= _EXPAND_COST
        wallet["currency"] = currency
        cosmetic_shop._set(db, cosmetic_shop.PROFILE, wallet)
        key = f"inventory_slots:{storage.profile_id()}"
        nxt = min(120, cur + 10)
        db.execute(
            "INSERT INTO settings(name,value) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (key, str(nxt)),
        )
        containers = inventory.load(db)
        return [
            (1039, struct.pack("<HH6i", 2, 0, *currency)),
            (1100, inventory.list_payload(2, containers.get("2", []), 1)),
        ]

    if mid == 152:
        if len(payload) < 4:
            return None
        cont, = struct.unpack_from("<I", payload, 0)
        if cont not in (2, 3):
            return None
        containers = inventory.load(db)
        items = sorted(
            containers.get(str(cont), []),
            key=lambda it: (int(it.get("template_id", 0)), str(it.get("uuid", ""))),
        )
        for idx, item in enumerate(items):
            item["slot_no"] = idx
        containers[str(cont)] = items
        inventory.save(containers, db)
        return [(1100, inventory.list_payload(cont, items, 1))]

    if mid == 150:
        if len(payload) < 12:
            return None
        cont, origin, dest, _count = struct.unpack_from("<IhhI", payload, 0)
        if cont not in (2, 3):
            return None
        cap = inventory.grocery_capacity(db) if cont == 2 else inventory.CAPACITY["3"]
        if not (0 <= origin < cap and 0 <= dest < cap) or origin == dest:
            return None
        containers = inventory.load(db)
        items = containers.get(str(cont), [])
        src_item = next((it for it in items if int(it.get("slot_no", -1)) == origin), None)
        if src_item is None:
            return None
        dst_item = next((it for it in items if int(it.get("slot_no", -1)) == dest), None)
        src_item["slot_no"] = dest
        if dst_item is not None:
            dst_item["slot_no"] = origin
        inventory.save(containers, db)
        return [(1100, inventory.list_payload(cont, items, 1))]

    if mid == 151:
        if len(payload) < 6:
            return None
        cont, slot = struct.unpack_from("<Ih", payload, 0)
        if cont not in (2, 3) or slot < 0:
            return None
        containers = inventory.load(db)
        items = containers.get(str(cont), [])
        target = next((it for it in items if int(it.get("slot_no", -1)) == slot), None)
        if target is None or (int(target.get("ext_flag", 0)) & 2) or int(target.get("life_time", 0) or 0) > 0:
            return None
        kept = [it for it in items if it is not target]
        containers[str(cont)] = kept
        inventory.save(containers, db)
        return [(1100, inventory.list_payload(cont, kept, 1))]

    return None


def _handle_inventory_ops(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    try:
        db.execute("BEGIN IMMEDIATE")
        pkts = _apply_inventory_op(state, mid, payload, db)
        if not pkts:
            db.rollback()
            return []
        if len(pkts) == 1 and pkts[0][0] == 1501:
            db.rollback()
            return pkts
        db.commit()
        return pkts
    except sqlite3.Error:
        db.rollback()
        return []
    except BaseException:
        db.rollback()
        raise


def _handle_talent(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    try:
        if state.get("battle") and mid != 422:
            return []
        db.execute("BEGIN IMMEDIATE")
        pages = _load_talents(db)
        if mid == 420:
            name, _ = _read_pstr(payload, 0)
            if len(pages) >= _MAX_TALENT_PAGES:
                db.rollback()
                return []
            page = {
                "uuid": f"tal-{storage.profile_id()}-{uuid.uuid4().hex[:8]}",
                "name": (name.strip() or f"Kỹ Thuật {len(pages) + 1}")[:32],
                "tree": [],
                "ct": int(time.time()),
            }
            pages.append(page)
            _save_talents(db, pages)
            db.commit()
            return [(1450, struct.pack("<I", 1) + _pack_talent_page(page))]

        if mid == 421:
            page_uuid, pos = _read_pstr(payload, 0)
            page_name, pos = _read_pstr(payload, pos)
            if pos + 2 > len(payload):
                db.rollback()
                return []
            count, = struct.unpack_from("<H", payload, pos)
            pos += 2
            if count > _MAX_TALENT_NODES or pos + count * 6 + 4 > len(payload):
                db.rollback()
                return []
            talents, groups = _talent_catalog(str(storage.database_path()))
            tree = []
            seen_ids: set[int] = set()
            grp_totals: dict[tuple[int, int], int] = {}
            total_pts = 0
            for _ in range(count):
                tid, lvl = struct.unpack_from("<IH", payload, pos)
                pos += 6
                if tid in seen_ids or tid not in talents:
                    db.rollback()
                    return []
                series, grp, max_lv = talents[tid]
                if not 1 <= lvl <= max_lv:
                    db.rollback()
                    return []
                seen_ids.add(tid)
                key = (series, grp)
                grp_totals[key] = grp_totals.get(key, 0) + lvl
                if key in groups and grp_totals[key] > groups[key]:
                    db.rollback()
                    return []
                total_pts += lvl
                tree.append([tid, lvl])
            if total_pts > _TALENT_POINTS:
                db.rollback()
                return []
            target = next((p for p in pages if p["uuid"] == page_uuid), None)
            if target is None:
                db.rollback()
                return []
            target["name"] = (page_name.strip() or target["name"])[:32]
            target["tree"] = tree
            _save_talents(db, pages)
            db.commit()
            return [(1450, struct.pack("<I", 2) + _pack_talent_page(target))]

        if mid == 422:
            if len(payload) < 8:
                db.rollback()
                return []
            op, = struct.unpack_from("<I", payload, 0)
            page_uuid, pos = _read_pstr(payload, 4)
            tank_uuid, _ = _read_pstr(payload, pos)
            if op == 6:
                out = bytearray(struct.pack("<H", len(pages)))
                for page in pages:
                    out.extend(_pack_talent_page(page))
                out.extend(struct.pack("<IB", _TALENT_POINTS, len(pages)))
                db.commit()
                return [(1452, bytes(out))]
            if state.get("battle"):
                db.rollback()
                return []
            if op == 3:
                target = next((p for p in pages if p["uuid"] == page_uuid), None)
                if target is not None:
                    target["tree"] = []
                    _save_talents(db, pages)
                    db.commit()
                    return [(1451, struct.pack("<I", 3) + _pstr(page_uuid))]
            elif op == 4:
                if len(pages) > 1:
                    kept = [p for p in pages if p["uuid"] != page_uuid]
                    if len(kept) != len(pages):
                        _save_talents(db, kept)
                        db.commit()
                        return [(1451, struct.pack("<I", 4) + _pstr(page_uuid))]
            elif op == 5 and tank_uuid:
                row = db.execute(
                    "SELECT data FROM garage WHERE profile_id=? AND uuid=?",
                    (storage.profile_id(), tank_uuid),
                ).fetchone()
                if row is not None and any(p["uuid"] == page_uuid for p in pages):
                    record = json.loads(row[0])
                    record["tal_page_uuid"] = page_uuid
                    db.execute(
                        "UPDATE garage SET data=? WHERE profile_id=? AND uuid=?",
                        (storage.compact_json(record), storage.profile_id(), tank_uuid),
                    )
                    db.commit()
                    return [(1151, storage_import.tank_instance_payload(record) + struct.pack("<B", 20))]
            elif op == 7:
                src = next((p for p in pages if p["uuid"] == page_uuid), None)
                if src is not None and len(pages) < _MAX_TALENT_PAGES:
                    clone = {
                        "uuid": f"tal-{storage.profile_id()}-{uuid.uuid4().hex[:8]}",
                        "name": (src["name"] + " Copy")[:32],
                        "tree": [list(cell) for cell in src.get("tree", [])],
                        "ct": int(time.time()),
                    }
                    pages.append(clone)
                    _save_talents(db, pages)
                    db.commit()
                    return [(1450, struct.pack("<I", 1) + _pack_talent_page(clone))]
        db.rollback()
        return []
    except (ValueError, UnicodeError, struct.error, sqlite3.Error):
        if db.in_transaction:
            db.rollback()
        return []
    except BaseException:
        db.rollback()
        raise


def _handle_honor(state: dict, payload: bytes, db) -> list[tuple[int, bytes]]:
    if state.get("battle"):
        return []
    try:
        payload = unpad_request(payload, 16)
    except ValueError:
        return []
    slots = list(struct.unpack("<4I", payload))
    nonzero = [slot for slot in slots if slot]
    pid = storage.profile_id()
    db.execute("BEGIN IMMEDIATE")
    try:
        owned = achievements.honors(db, pid)
        if len(nonzero) != len(set(nonzero)) or any(slot not in owned for slot in nonzero):
            db.rollback()
            return []
        db.execute(
            "UPDATE worlds SET state=json_set(state,'$.honors_worn',json(?),'$.honor_id',?) "
            "WHERE profile_id=?", (storage.compact_json(slots), slots[0], pid),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    state.update(honors_worn=slots, honor_id=slots[0])
    return [(1028, payload)]


def _handle_battle_fx(state: dict, mid: int, payload: bytes, _db) -> list[tuple[int, bytes]]:
    battle = state.get("battle")
    if not battle or not battle.get("entered"):
        return []
    if mid == 507 and len(payload) >= 8:
        scene_id, x, y = struct.unpack_from("<Ihh", payload, 0)
        if scene_id == battle.get("scene_id"):
            now = time.time()
            last = float(battle.get("spray_at") or 0.0)
            if 0.0 <= now - last < (SPRAY_CD_SECONDS - _SPRAY_CD_TOLERANCE):
                return []
            battle["spray_at"] = now
            spray_id = int(state.get("spray_id", 0)) or 1
            return [(1569, struct.pack("<Ihh", spray_id, x, y))]
    return []


def _handle_social(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    if mid == 604:
        list_type = payload[0] if payload else 0
        return [(1703, struct.pack("<BBH", list_type, 0, 0))]
    if mid == 606:
        try:
            target_uuid, _ = _read_pstr(payload, 0)
        except (ValueError, UnicodeError, struct.error):
            return []
        in_battle = 2 if (state.get("battle") and target_uuid == state.get("char_uuid")) else 0
        scene_id = int((state.get("battle") or {}).get("scene_id", 0)) if in_battle else 0
        room = state.get("room") or {}
        reply = (
            _pstr(target_uuid)
            + struct.pack(
                "<BIBII",
                in_battle,
                int(room.get("room_id", 0)) if target_uuid == state.get("char_uuid") else 0,
                int(room.get("room_type", 0)) if target_uuid == state.get("char_uuid") else 0,
                scene_id,
                0,
            )
            + struct.pack("<B", 0)
            + _pstr("")
            + struct.pack("<IB", 0, 0)
            + _pstr("")
        )
        return [(1716, reply)]
    return []


def apply(state: dict, mid: int, payload: bytes, db) -> list[tuple[int, bytes]]:
    """Dispatch a Godot-specific Sixcube packet on an authenticated GATE connection."""
    if mid in (271, 272):
        return _handle_mail(state, mid, payload, db)
    if mid in (150, 151, 152, 163):
        return _handle_inventory_ops(state, mid, payload, db)
    if mid == 308:
        return pve_progress.city_packets(db)
    if mid in (420, 421, 422):
        return _handle_talent(state, mid, payload, db)
    if mid == 429:
        return _handle_honor(state, payload, db)
    if mid == 507:
        return _handle_battle_fx(state, mid, payload, db)
    if mid in (604, 606):
        return _handle_social(state, mid, payload, db)
    return []
