"""Per-profile achievement tracking and NotifyAcemList (1256) / NotifyAcemInfo (1255) sync."""
from __future__ import annotations

from functools import lru_cache
import json
import struct
import time

import storage

PROFILE = "achievements"

_DEFAULT_COUNTERS = {
    "battles": 0,
    "wins": 0,
    "losses": 0,
    "win_streak": 0,
    "best_streak": 0,
    "max_kills": 0,
    "max_kill_streak": 0,
    "max_multi": 0,
    "first_bloods": 0,
    "balls": 0,
    "titles": 0,
}


@lru_cache(maxsize=8)
def _catalog(database: str) -> tuple[dict, ...]:
    out = []
    for row in storage.template_rows("AchievementTemplate_table.xml"):
        aid = int(row.get("nAchievementId", 0) or 0)
        if aid <= 0:
            continue
        out.append({
            "id": aid,
            "type": int(row.get("nType", 0) or 0),
            "check_type": int(row.get("nCheckType", 0) or 0),
            "check_id": int(row.get("nCheckId", 0) or 0),
            "target": max(1, int(row.get("nCheckCount", 1) or 1)),
            "score": int(row.get("nScore", 0) or 0),
            "honor": int(row.get("nHonorId", 0) or 0),
        })
    return tuple(out)


def catalog() -> tuple[dict, ...]:
    return _catalog(str(storage.database_path()))


def _seed_historical(db, pid: int, data: dict) -> None:
    """Populate initial battle counters once from historical DB tables."""
    c = data["counters"]
    rows = db.execute(
        "SELECT matches, wins, losses FROM character_battle_stats WHERE profile_id=?",
        (pid,),
    ).fetchall()
    for m, w, l in rows:
        c["battles"] += int(m or 0)
        c["wins"] += int(w or 0)
        c["losses"] += int(l or 0)
    if c["battles"] == 0:
        hist = db.execute("SELECT COUNT(*) FROM match_history WHERE profile_id=?", (pid,)).fetchone()
        if hist and int(hist[0] or 0) > 0:
            c["battles"] = int(hist[0])
    c["titles"] = max(c["titles"], c["wins"])


def _load(db, pid: int, *, seed_history: bool = True) -> dict:
    raw = storage.read_setting(db, PROFILE, pid)
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                counters = dict(_DEFAULT_COUNTERS)
                counters.update({k: int(v) for k, v in (data.get("counters") or {}).items() if k in _DEFAULT_COUNTERS})
                unlocked = {str(int(k)): int(v) for k, v in (data.get("unlocked") or {}).items()}
                return {"counters": counters, "unlocked": unlocked}
        except (TypeError, ValueError):
            pass
    fresh = {"counters": dict(_DEFAULT_COUNTERS), "unlocked": {}}
    if seed_history:
        _seed_historical(db, pid, fresh)
    return fresh


def _save(db, pid: int, data: dict) -> None:
    storage.save_setting(db, PROFILE, data, pid)


def _honors(unlocked: dict) -> dict[int, int]:
    return {entry["honor"]: unlocked[str(entry["id"])] for entry in catalog()
            if entry["honor"] and str(entry["id"]) in unlocked}


def _owned_honors(db, pid: int, unlocked: dict) -> dict[int, int]:
    owned = _honors(unlocked)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rank_season_honors'").fetchone():
        owned.update(db.execute(
            "SELECT honor_id,earned_at FROM rank_season_honors WHERE profile_id=? ORDER BY earned_at,honor_id",
            (pid,),
        ).fetchall())
    return owned


def honors(db, pid: int) -> dict[int, int]:
    return _owned_honors(db, pid, _load(db, pid, seed_history=False)["unlocked"])


def worn_slots(owned: dict[int, int], state: dict) -> list[int]:
    slots = list(state.get("honors_worn", []))[:4]
    return [slot if slot in owned else 0 for slot in (slots + [0] * 4)[:4]]


def _honor_packet(owned: dict[int, int], op: int) -> tuple[int, bytes]:
    rows = b"".join(struct.pack("<II", honor, when) for honor, when in owned.items())
    return 1029, struct.pack("<H", len(owned)) + rows + struct.pack("<I", op)


def _new_honor_packets(before: dict, unlocked: dict) -> list[tuple[int, bytes]]:
    previous = _honors(before)
    added = {honor: when for honor, when in _honors(unlocked).items() if honor not in previous}
    return [_honor_packet(added, 0)] if added else []


def _level_six_firsts():
    return (entry for entry in catalog()
            if entry["type"] == 4 and entry["check_type"] == 36 and entry["target"] == 6)


def _first_key(achievement_id: int) -> str:
    return f"server_first_achievement:{achievement_id}"


def claim_tank_firsts(db, pid: int, tank_id: int, level: int) -> list[tuple[int, bytes]]:
    """Record a first as part of the upgrade or the legacy recovery transaction."""
    if level != 6:
        return []
    candidates = [entry for entry in _level_six_firsts() if entry["check_id"] == tank_id]
    if not candidates:
        return []
    if not db.in_transaction:
        raise RuntimeError("Server-first achievement requires the tank upgrade transaction")
    data = _load(db, pid)
    before = dict(data["unlocked"])
    now = int(time.time())
    for entry in candidates:
        aid = entry["id"]
        winner = dict(profile_id=pid, unlocked_at=now)
        if db.execute("INSERT OR IGNORE INTO settings(name,value) VALUES(?,?)",
                      (_first_key(aid), storage.compact_json(winner))).rowcount:
            data["unlocked"][str(aid)] = now
    if data["unlocked"] != before:
        _save(db, pid, data)
    return _new_honor_packets(before, data["unlocked"])


def recover_level_six_firsts(db) -> None:
    """Restore a legacy first only when the saved garage proves a unique upgrade."""
    marker = "level_six_first_recovery_v1"
    if not db.in_transaction:
        raise RuntimeError("Level-6 achievement recovery requires a write transaction")
    if storage.read_setting(db, marker):
        return
    seed = storage.read_setting(db, "character_seed_v1")
    seed_levels = {int(tank["tank_id"]): int(tank["level"])
                   for tank in json.loads(seed)["tanks"] if tank.get("cont_type", 0) == 0} if seed else {}
    owners: dict[int, set[int]] = {}
    unknown: set[int] = set()
    for pid, uid, tank_id in db.execute(
        "SELECT profile_id,uuid,tank_id FROM garage "
        "WHERE COALESCE(json_extract(data,'$.cont_type'),0)=0 AND json_extract(data,'$.level')=6"
    ):
        # Purchases and mail grants create these instances at level 1.
        if uid.startswith("mail-tank-"):
            owners.setdefault(tank_id, set()).add(pid)
        elif uid in (f"char-{pid}-tank-{tank_id}", f"html5-seed-tank-{tank_id}") and tank_id in seed_levels:
            if seed_levels[tank_id] < 6:
                owners.setdefault(tank_id, set()).add(pid)
        else:
            unknown.add(tank_id)
    awards = {entry["check_id"] for entry in _level_six_firsts()}
    for tank_id in sorted(awards):
        eligible = owners.get(tank_id, set())
        if len(eligible) == 1 and tank_id not in unknown:
            claim_tank_firsts(db, next(iter(eligible)), tank_id, 6)
        elif len(eligible) > 1 or tank_id in unknown:
            # Upgrade order is unavailable. Keep any recorded winner and bar a later claimant.
            for entry in _level_six_firsts():
                if entry["check_id"] == tank_id:
                    db.execute("INSERT OR IGNORE INTO settings(name,value) VALUES(?,?)",
                               (_first_key(entry["id"]), '{"unresolved":true}'))
    storage.save_setting(db, marker, True)


def match_count(db, pid: int) -> int:
    return int(_load(db, pid)["counters"].get("battles", 0))


def _garage_stats(db, pid: int) -> tuple[int, dict[int, int]]:
    rows = db.execute("SELECT data FROM garage WHERE profile_id=?", (pid,)).fetchall()
    levels: dict[int, int] = {}
    for row in rows:
        rec = json.loads(row[0])
        if rec.get("cont_type", 0) != 0:
            continue
        tid = int(rec.get("tank_id", 0) or 0)
        lvl = int(rec.get("level", 1) or 1)
        if tid > 0:
            levels[tid] = max(levels.get(tid, 0), lvl)
    return len(levels), levels


def _hard_pve_clears(db, pid: int) -> dict[int, int]:
    from pve_catalog import NORMAL_TO_HARD

    raw = storage.read_setting(db, "pve_progress", pid)
    if not raw:
        return {}
    try:
        progress = json.loads(raw)
        clears = {NORMAL_TO_HARD.get(int(k), int(k)): int(row.get("clears", 0))
                  for k, row in progress.get("hard_maps", {}).items()}
        # Imported saves can store these hard-mode IDs directly in the old maps field.
        maps = progress.get("maps", {})
        for map_id in (24101, 34101):
            legacy = int(maps.get(str(map_id), {}).get("clears", 0))
            clears[map_id] = max(clears.get(map_id, 0), legacy)
        return clears
    except (AttributeError, TypeError, ValueError):
        return {}


def _friend_count(db, pid: int) -> int:
    row = db.execute("SELECT value FROM settings WHERE name=?", (storage.setting_key("friends", pid),)).fetchone()
    if not row or not row[0]:
        return 0
    try:
        data = json.loads(row[0])
        if isinstance(data, dict):
            return len(data.get("friends") or data.get("list") or [])
        if isinstance(data, list):
            return len(data)
    except (TypeError, ValueError):
        pass
    return 0


def _crystal_levels(db, pid: int) -> dict[int, int]:
    """Map legacy achievement crystal IDs (30101..30106) to highest owned/slotted crystal level."""
    levels: dict[int, int] = {}
    with storage.for_profile(pid):
        import crystals
        import inventory
        crys = crystals.catalog()[1]
        conts = inventory.load(db)
        sub_map = {3: (30101,), 2: (30102,), 4: (30105, 30106)}
        for item in conts.get("10", []):
            row = crys.get(int(item.get("template_id", 0)))
            if not row:
                continue
            lvl = int(row.get("iReuseD", 0) or 0)
            sub = int(row.get("iReuseA", 0) or 0)
            for check_id in sub_map.get(sub, ()):
                levels[check_id] = max(levels.get(check_id, 0), lvl)
    return levels


def _silver_balance(db, pid: int) -> int:
    with storage.for_profile(pid):
        import cosmetic_shop
        return int(cosmetic_shop.snapshot(db)["currency"][1])


def _evaluate(db, pid: int, data: dict) -> list[tuple[int, int, int, int]]:
    counters = data["counters"]
    unlocked = data["unlocked"]
    owned_tanks, tank_levels = _garage_stats(db, pid)
    pve_hard = _hard_pve_clears(db, pid)
    friends = _friend_count(db, pid)
    crystal_lvls = _crystal_levels(db, pid)
    silver = _silver_balance(db, pid)
    now_ts = int(time.time())
    entries: list[tuple[int, int, int, int]] = []
    for entry in catalog():
        aid = entry["id"]
        # Skip server-first (type 4) unless already unlocked; personal achievements are types 1, 2, 3.
        if entry["type"] == 4 and str(aid) not in unlocked:
            continue
        ct = entry["check_type"]
        target = entry["target"]
        progress = 0
        if ct == 5:
            progress = counters["battles"]
        elif ct == 1:
            progress = counters["wins"]
        elif ct == 6:
            progress = counters["losses"]
        elif ct == 92:
            progress = counters["best_streak"]
        elif ct == 19:
            progress = owned_tanks
        elif ct == 36:
            progress = tank_levels.get(entry["check_id"], 0)
        elif ct == 46:
            progress = pve_hard.get(entry["check_id"], 0)
        elif ct == 18:
            progress = friends
        elif ct == 17:
            progress = silver
        elif ct == 14:
            progress = crystal_lvls.get(entry["check_id"], 0)
        elif ct == 105:
            progress = counters["balls"]
        elif ct == 72:
            progress = max(counters["titles"], counters["wins"])
        elif ct == 2:
            need_multi = 3 if aid == 2003 else 2
            progress = 1 if counters["max_multi"] >= need_multi else 0
        elif ct == 3:
            progress = counters["max_kills"]
        elif ct == 7:
            progress = counters["max_kill_streak"]
        elif ct == 10:
            progress = counters["first_bloods"]

        key = str(aid)
        if progress >= target and key not in unlocked:
            unlocked[key] = now_ts
        if key in unlocked:
            entries.append((aid, unlocked[key], 2, target))
        elif progress > 0:
            entries.append((aid, 0, 1, min(progress, target)))
    return entries


def _pack_info(item: tuple[int, int, int, int]) -> bytes:
    return struct.pack("<IIII", *item)


def login_packets(db, pid: int | None = None) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    own_tx = not db.in_transaction
    if own_tx:
        db.execute("BEGIN IMMEDIATE")
    try:
        data = _load(db, pid)
        before = dict(data["unlocked"])
        entries = _evaluate(db, pid, data)
        if data["unlocked"] != before:
            _save(db, pid, data)
        if own_tx:
            db.commit()
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
    body = struct.pack("<H", len(entries)) + b"".join(_pack_info(e) for e in entries)
    return [(1256, body), _honor_packet(_owned_honors(db, pid, data["unlocked"]), 1)]


def refresh_packets(db, pid: int | None = None, *, mystic_balls_used: int = 0) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    own_tx = not db.in_transaction
    if own_tx:
        db.execute("BEGIN IMMEDIATE")
    try:
        data = _load(db, pid)
        before = dict(data["unlocked"])
        data["counters"]["balls"] += mystic_balls_used
        entries = _evaluate(db, pid, data)
        if mystic_balls_used or data["unlocked"] != before:
            _save(db, pid, data)
        if own_tx:
            db.commit()
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
    snapshot = [(1256, struct.pack("<H", len(entries)) + b"".join(_pack_info(e) for e in entries))] if entries else []
    return snapshot + _new_honor_packets(before, data["unlocked"])


def record_battle(
    db,
    *,
    won: bool,
    kills: int = 0,
    kill_streak: int = 0,
    multi_kill: int = 0,
    first_blood: bool = False,
    pid: int | None = None,
) -> list[tuple[int, bytes]]:
    pid = storage.profile_id() if pid is None else int(pid)
    own_tx = not db.in_transaction
    if own_tx:
        db.execute("BEGIN IMMEDIATE")
    try:
        data = _load(db, pid)
        before_unlocked = dict(data["unlocked"])
        before_entries = {e[0]: e for e in _evaluate(db, pid, data)}
        c = data["counters"]
        c["battles"] += 1
        if won:
            c["wins"] += 1
            c["win_streak"] += 1
            c["best_streak"] = max(c["best_streak"], c["win_streak"])
        else:
            c["losses"] += 1
            c["win_streak"] = 0
        c["max_kills"] = max(c["max_kills"], int(kills))
        c["max_kill_streak"] = max(c["max_kill_streak"], int(kill_streak))
        c["max_multi"] = max(c["max_multi"], int(multi_kill))
        if first_blood:
            c["first_bloods"] += 1
        if won:
            c["titles"] += 1
        after_entries = _evaluate(db, pid, data)
        _save(db, pid, data)
        if own_tx:
            db.commit()
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
    changed = [
        (1255, _pack_info(e))
        for e in after_entries
        if before_entries.get(e[0]) != e or str(e[0]) not in before_unlocked
    ]
    return changed + _new_honor_packets(before_unlocked, data["unlocked"])
