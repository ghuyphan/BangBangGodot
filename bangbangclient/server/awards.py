"""Active award catalog, /awardquery.php / /getuseraward.php endpoints, and C154 claim."""
from __future__ import annotations

import json
import sqlite3
import struct
import xml.etree.ElementTree as ET

import account_lifecycle
import achievements
import cosmetic_shop
import offline_mail
import storage

PROFILE = "awards"

# Curated catalog backed by real mail_rewards catalog items & currencies.
CATALOG: tuple[dict, ...] = (
    {
        "id": 1,
        "title": "Quà Tân Thủ",
        "desc": "Quà chào mừng chiến binh mới: 500 Xu Khóa, 10.000 Bạc và 10 Saphire.",
        "type": 1,
        "end": 0,
        "rule": "always",
        "rewards": [
            {"kind": "currency", "id": "gift", "quantity": 500},
            {"kind": "currency", "id": "golden", "quantity": 10000},
            {"kind": "item", "id": 3000055, "quantity": 10},
        ],
    },
    {
        "id": 2,
        "title": "Quà Chiến Binh",
        "desc": "Hoàn thành ít nhất 1 trận đấu để nhận 300 Xu Khóa và 200 Mảnh Tinh Thể.",
        "type": 1,
        "end": 0,
        "rule": "battle1",
        "rewards": [
            {"kind": "currency", "id": "gift", "quantity": 300},
            {"kind": "item", "id": 8000024, "quantity": 200},
        ],
    },
    {
        "id": 3,
        "title": "Quà Sưu Tập Tank",
        "desc": "Sở hữu từ 5 xe tank vĩnh viễn trở lên để nhận 500 Xu Khóa và 20.000 Bạc.",
        "type": 1,
        "end": 0,
        "rule": "tank5",
        "rewards": [
            {"kind": "currency", "id": "gift", "quantity": 500},
            {"kind": "currency", "id": "golden", "quantity": 20000},
        ],
    },
)
BY_ID = {entry["id"]: entry for entry in CATALOG}


def _resolve_profile_id(db, account_id: str | int | None) -> int:
    if account_id not in (None, ""):
        try:
            pid = int(account_id)
        except (TypeError, ValueError):
            return 0
        if pid <= 0 or account_lifecycle.blocked(db, pid):
            return 0
        row = db.execute("SELECT profile_id FROM characters WHERE profile_id=?", (pid,)).fetchone()
        return int(row[0]) if row is not None else 0
    try:
        return storage.profile_id()
    except RuntimeError:
        row = db.execute("SELECT profile_id FROM characters ORDER BY profile_id LIMIT 1").fetchone()
        return int(row[0]) if row is not None else 0


def _claimed(db, pid: int) -> list[int]:
    if pid <= 0:
        return []
    row = db.execute("SELECT value FROM settings WHERE name=?", (storage.setting_key(PROFILE, pid),)).fetchone()
    if not row or not row[0]:
        return []
    try:
        data = json.loads(row[0])
        return [int(x) for x in data if int(x) in BY_ID]
    except (TypeError, ValueError):
        return []


def _save_claimed(db, pid: int, claimed: list[int]) -> None:
    db.execute(
        "INSERT INTO settings(name,value) VALUES(?,?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (storage.setting_key(PROFILE, pid), json.dumps(sorted(set(claimed)))),
    )


def _garage_count(db, pid: int) -> int:
    rows = db.execute("SELECT data FROM garage WHERE profile_id=?", (pid,)).fetchall()
    return sum(1 for r in rows if json.loads(r[0]).get("cont_type", 0) == 0)


def _eligible(db, pid: int, entry: dict) -> bool:
    rule = entry.get("rule", "always")
    if rule == "always":
        return pid > 0
    if rule == "battle1":
        return achievements.match_count(db, pid) >= 1
    if rule == "tank5":
        return _garage_count(db, pid) >= 5
    return False


def awardquery_xml() -> bytes:
    root = ET.Element("query")
    for entry in CATALOG:
        ET.SubElement(
            root,
            "row",
            {
                "op_act_id": str(entry["id"]),
                "op_act_name": entry["title"],
                "op_act_desc": entry["desc"],
                "op_act_type": str(entry["type"]),
                "op_act_time_end": str(entry["end"]),
                "op_act_plat": "",
            },
        )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def user_award_json(account_id: str | int | None) -> dict:
    with storage.connection() as db:
        pid = _resolve_profile_id(db, account_id)
        done = set(_claimed(db, pid))
        ok_ids = [str(e["id"]) for e in CATALOG if e["id"] not in done and _eligible(db, pid, e)]
        complete_ids = [str(e["id"]) for e in CATALOG if e["id"] in done]
    return {
        "state": 1,
        "success": 1,
        "code": 0,
        "ok": ",".join(ok_ids),
        "ok_code": "",
        "complete": ",".join(complete_ids),
        "hide": "",
        "data": [],
    }


def apply(state: dict, payload: bytes, db, *, mail_extension: bool = False):
    """Claim one eligible award and deliver its rewards via offline mail."""
    award_id = 0
    try:
        if state.get("battle"):
            raise ValueError("Hãy về sảnh để nhận thưởng.")
        if len(payload) < 6:
            raise ValueError("Yêu cầu nhận thưởng không hợp lệ.")
        award_id, size = struct.unpack_from("<IH", payload, 0)
        if size > 64 or 6 + size > len(payload):
            raise ValueError("Mã nhận thưởng không hợp lệ.")
        _ = payload[6:6 + size].decode("utf-8")
        cosmetic_shop._end(payload, 6 + size)
        entry = BY_ID.get(award_id)
        if entry is None:
            raise ValueError("Phần thưởng không tồn tại.")
        pid = storage.profile_id()
        db.execute("BEGIN IMMEDIATE")
        claimed = _claimed(db, pid)
        if award_id in claimed:
            raise ValueError("Bạn đã nhận phần thưởng này rồi.")
        if not _eligible(db, pid, entry):
            raise ValueError("Chưa đủ điều kiện nhận phần thưởng này.")
        name = str(state.get("name") or "")
        if not name:
            row = db.execute("SELECT state FROM worlds WHERE profile_id=?", (pid,)).fetchone()
            name = json.loads(row[0]).get("name", "") if row else ""
        offline_mail.send(
            db,
            {
                "recipient": {"id": pid, "name": name},
                "subject": f"Phần thưởng: {entry['title']}",
                "body": entry["desc"],
                "rewards": entry["rewards"],
            },
            f"award-{pid}-{award_id}",
            proof_checked=True,
        )
        claimed.append(award_id)
        _save_claimed(db, pid, claimed)
        db.commit()
        packets = [(1018, struct.pack("<IBI", award_id, 0, 0))]
        packets.extend(offline_mail.changed_packets(db, include_extension=mail_extension))
        return packets, None
    except (ValueError, UnicodeError, struct.error, sqlite3.Error, offline_mail.RewardError) as exc:
        if db.in_transaction:
            db.rollback()
        message = str(exc) if isinstance(exc, (ValueError, offline_mail.RewardError)) else "Yêu cầu nhận thưởng không hợp lệ."
        return [(1018, struct.pack("<IBI", award_id, 1, 0)), cosmetic_shop.tip(154, message)], message
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
