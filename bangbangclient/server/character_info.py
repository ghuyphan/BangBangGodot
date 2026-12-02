"""Read-only native character inspection and the implemented rank lists.

Public character fields, battle statistics, and supported rank lists are
serialized from the consistent read transaction.
"""
import json
import struct
import time

import achievements
import battle_stats
import guilds
import military_rank
import ranked_matches
import storage

HTTP_ROUTES = frozenset(('observechar.php', 'crankquery.php', 'ccharrankquery.php',
                         'ctoppowertanklist.php', 'cchallengerankquery.php', 'crankstatus.php'))


def _native_vip(db):
    # Match the native login entitlement; a room's vip_level is not a paid
    # subscription or an expiry date. Never invent an active subscription.
    # Reuse this public snapshot's read transaction. Opening a second reader
    # here can deadlock with a rank writer waiting to commit behind the first.
    for row in db.execute('SELECT frame FROM lobby_frames ORDER BY ordinal'):
        frame = bytes(row[0])
        if struct.unpack_from('<H', frame, 2)[0] == 1016:
            body = frame[8:]
            return dict(char_vip_time=struct.unpack_from('<I', body, 6)[0],
                        char_vippoint=struct.unpack_from('<I', body, 46)[0],
                        char_super_vip_time=struct.unpack_from('<I', body, 68)[0])
    return dict(char_vip_time=0, char_vippoint=0, char_super_vip_time=0)


def _characters(db):
    return [(int(r[0]), json.loads(r[1])) for r in db.execute(
        'SELECT w.profile_id,w.state FROM characters c JOIN worlds w '
        'ON c.profile_id=w.profile_id ORDER BY w.profile_id')]


def _find_one(db, identity):
    if not identity or len(identity) > 200:
        return None
    if identity.isascii() and identity.isdigit() and len(identity) <= 10:
        row = db.execute(
            'SELECT w.profile_id,w.state FROM characters c JOIN worlds w '
            'ON c.profile_id=w.profile_id WHERE w.profile_id=?', (int(identity),)).fetchone()
        if row:
            return int(row[0]), json.loads(row[1])
    row = db.execute(
        "SELECT w.profile_id,w.state FROM characters c JOIN worlds w "
        "ON c.profile_id=w.profile_id WHERE json_extract(w.state, '$.char_uuid')=?", (identity,)).fetchone()
    if row:
        return int(row[0]), json.loads(row[1])
    return None


def _find(records, identity):
    if not identity or len(identity) > 200:
        return None
    return next(((ident, state) for ident, state in records
                 if identity in (str(ident), state['char_uuid'])), None)


def _garage(db, ident, state):
    records = [json.loads(r[0]) for r in db.execute(
        'SELECT data FROM garage WHERE profile_id=? ORDER BY ordinal', (ident,))]
    records = [r for r in records if int(r['tank_id']) not in storage.DEFERRED_TANKS]
    selected = state.get('selected_tank_uuid')
    if not selected:
        selected = next((r['uuid'] for r in records if r['tank_id'] == state['tank_id']), '')
    records.sort(key=lambda r: r['uuid'] != selected)
    return records


def _public(db, ident, state):
    result = dict(char_oid=ident, account_oid=ident, char_uuid=state['char_uuid'],
                  char_name=state['name'], char_level=min(40, int(state.get('level') or 1)),
                  char_avatar=state.get('avatar', 0), char_decorate=state.get('decorate_id', 0),
                  char_elo=0, elo_section_id=0, char_charm=0, char_romantic=0,
                  char_honors=[], char_honor=0, char_yl=0, char_iyy=0, char_ihy=0,
                  char_bl=0, char_iyb=0, char_ihb=0,
                  guild_id=0, guild_level=0, guild_name='',
                  team_id=0, team_level=0, team_name='')
    owned_honors = achievements.honors(db, ident)
    slots = achievements.worn_slots(owned_honors, state)
    result.update(char_honors=list(owned_honors), char_honor=slots[0],
                  equipped_honor_ids=[slot for slot in slots if slot])
    vip = _native_vip(db) if ident == storage.PROFILE_ID else dict(char_vip_time=0, char_vippoint=0, char_super_vip_time=0)
    result.update({key: int(state.get(key, value)) for key, value in vip.items()})
    import events_state
    vrec = events_state.load_vip(db, ident)
    if vrec["vip_time"] > 0 or vrec["vip_points"] > 0:
        result.update(
            char_vip_time=int(vrec["vip_time"]),
            char_vippoint=int(vrec["vip_points"]),
            char_super_vip_time=int(vrec["super_vip_time"]),
        )
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rank_entries'").fetchone():
        rank_row = db.execute(
            'SELECT rating, played FROM rank_entries WHERE entry_key=? AND season_id='
            '(SELECT id FROM rank_seasons WHERE ends_at>? ORDER BY id DESC LIMIT 1)',
            (f'player:{ident}', int(time.time())),
        ).fetchone()
        if rank_row and int(rank_row['played']) > 0:
            rating = int(rank_row['rating'])
            result.update(char_elo=rating, elo_section_id=ranked_matches.section(rating)['id'])
    # The shop owns these values; its atomic commit can precede a world checkpoint.
    saved = db.execute('SELECT value FROM settings WHERE name=?',
                       (storage.setting_key('cosmetic_shop_profile', ident),)).fetchone()
    if saved:
        appearance = json.loads(saved[0])
        result.update(char_avatar=appearance['avatar'], char_decorate=appearance['decorate'])
    member = guilds.member(db, ident)
    if member:
        guild = guilds.guild(db, member['guild'])
        team = guilds.team(db, member['team'])
        result.update(guild_id=guild['id'], guild_name=guild['name'], guild_level=guild['level'],
                      team_id=team['id'], team_name=team['name'], team_level=team['level'])
    return result


def _public_companion(db, ident):
    """WatchHelperInfo's six public fields, from this same read transaction.

    Do not load another profile context, open another reader, initialize a pet,
    or serialize an inventory item. The equipped UUID is only an internal join.
    """
    rows = {}
    for name in ('booster_profile', 'inventory'):
        saved = db.execute('SELECT value FROM settings WHERE name=?',
                           (storage.setting_key(name, ident),)).fetchone()
        if not saved:
            return None
        try:
            rows[name] = json.loads(saved[0])
        except (ValueError, TypeError):
            return None
        if not isinstance(rows[name], dict):
            return None
    active = rows['booster_profile'].get('active')
    bag = rows['inventory'].get('5', [])
    if not isinstance(active, str) or not active or not isinstance(bag, list):
        return None
    matches = [item for item in bag if isinstance(item, dict) and item.get('uuid') == active]
    if len(matches) != 1 or type(matches[0].get('count')) is not int or matches[0]['count'] != 1:
        return None
    item = matches[0]
    fields = {'booster_tid': 'template_id', 'booster_r': 'rank',
              'booster_rcost': 'rank_cost', 'booster_l': 'level',
              'booster_ul': 'up_level', 'booster_ulcost': 'up_cost'}
    # Malformed legacy metadata hides this badge, not the whole public profile.
    if any(type(item.get(key)) is not int or not 0 <= item[key] <= 0x7fffffff
           for key in fields.values()) or not item['template_id']:
        return None
    return {public: item[internal] for public, internal in fields.items()}


def inspect(db, records, identity):
    found = _find_one(db, identity) if records is None else _find(records, identity)
    if found is None:
        # CharTool checks char_tank before constructing PlayerInfoView.
        return dict(state=0, char_tank=[], msg='Không tìm thấy nhân vật.')
    ident, state = found
    result = _public(db, ident, state)
    tanks = _garage(db, ident, state)
    char_tech, tank_stats = battle_stats.read_profile_stats(db, ident)
    result.update(state=1, char_tank=[dict(
        tank_tplt_id=r['tank_id'], level=r['level'], external_id=r.get('external_id', 0),
        halo_id=r.get('halo_id', 0), skin_frame_type=r.get('skin_frame_type', 0),
        proficiency_val=r.get('prof_val', 0),
        winmatchs=tank_stats.get(int(r['tank_id']), {}).get('wins', 0),
        totalkill=tank_stats.get(int(r['tank_id']), {}).get('kills', 0),
        totalassist=tank_stats.get(int(r['tank_id']), {}).get('assists', 0),
        fightScore=tank_stats.get(int(r['tank_id']), {}).get('fight_score', 0),
    ) for r in tanks], booster=_public_companion(db, ident))
    result['military_star'] = military_rank.count_stars(tanks)
    result['char_tech'] = char_tech
    return result


def _ranked(db, records):
    result = []
    for ident, state in records:
        tanks = _garage(db, ident, state)
        if not tanks:
            continue
        stars = military_rank.count_stars(tanks)
        stamp = military_rank.rank_stamp(db, ident)
        # Initialization and upgrades save the timestamp atomically. Missing or
        # externally stale metadata must not give a character an earlier rank.
        when = stamp['at_ns'] if stamp and stamp['stars'] == stars else 2**63 - 1
        result.append((stars, when, ident, state, tanks[0]))
    result.sort(key=lambda row: (-row[0], row[1], row[2]))
    return result


def _rank_maintenance_due(db, now):
    for table in ('rank_seasons', 'rank_entries', 'match_history', 'battle_char_stats', 'battle_tank_stats'):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return True
    return ranked_matches.season_needs_maintenance(ranked_matches.latest_season(db), now)


def _extra_leaderboard(db, name, qs):
    rt = int(qs.get('rt', ['0'])[0] or 0)
    page = max(0, int(qs.get('p', ['0'])[0] or 0))
    size = max(1, min(100, int(qs.get('limit', ['10'])[0] or 10)))
    records = _characters(db)
    if name == 'ctoppowertanklist.php':
        best_by_tank = {}
        for ident, state in records:
            pub = _public(db, ident, state)
            for t in _garage(db, ident, state):
                if t.get('cont_type', 0) != 0:
                    continue
                tid = int(t['tank_id'])
                score = int(t.get('level', 1)) * 1000 + int(t.get('stth_level', 0)) * 100
                cur = best_by_tank.get(tid)
                if cur is None or score > cur[0]:
                    best_by_tank[tid] = (score, dict(
                        char_maintank=tid,
                        char_maintank_l=int(t.get('level', 1)),
                        external_id=int(t.get('external_id', 0)),
                        halo_id=int(t.get('halo_id', 0)),
                        char_name=pub['char_name'],
                        char_uuid=pub['char_uuid'],
                        char_oid=ident,
                        char_vippoints=pub['char_vippoint'],
                        char_viptime=pub['char_vip_time'],
                        char_superviptime=pub['char_super_vip_time'],
                    ))
        out = [v[1] for _, v in sorted(best_by_tank.items())]
        return out
    ranked_rows = []
    if rt == 10:
        want_tid = int(qs.get('tid', qs.get('ti', ['0']))[0] or 0)
        for ident, state in records:
            tanks = [t for t in _garage(db, ident, state) if t.get('cont_type', 0) == 0]
            match = next((t for t in tanks if int(t['tank_id']) == want_tid), None) if want_tid > 0 else (tanks[0] if tanks else None)
            if not match:
                continue
            tl = int(match.get('level', 1))
            st = int(match.get('stth_level', 0))
            pts = tl * 1000 + st * 150 + int(state.get('level', 1)) * 30
            ranked_rows.append((pts, ident, state, match, tl, st))
        ranked_rows.sort(key=lambda r: (-r[0], r[1]))
    elif rt in (7, 8):
        for ident, state in records:
            inv_row = db.execute('SELECT value FROM settings WHERE name=?', (storage.setting_key('inventory', ident),)).fetchone()
            conts = json.loads(inv_row[0]) if inv_row and inv_row[0] else {}
            cos_cnt = len(conts.get('4', [])) + len(conts.get('7', [])) + len(conts.get('6', []))
            lvl = int(state.get('level', 1) or 1)
            if rt == 7:
                pts = cos_cnt * 120 + lvl * 40 + (100 if state.get('avatar') else 0)
            else:
                fr_row = db.execute('SELECT value FROM settings WHERE name=?', (storage.setting_key('friends', ident),)).fetchone()
                fr_cnt = len(json.loads(fr_row[0])) if fr_row and fr_row[0] else 0
                pts = fr_cnt * 150 + cos_cnt * 60 + lvl * 25
            tanks = _garage(db, ident, state)
            main_t = tanks[0] if tanks else {'tank_id': 10000001, 'level': 1, 'external_id': 0, 'halo_id': 0}
            ranked_rows.append((pts, ident, state, main_t, 0, 0))
        ranked_rows.sort(key=lambda r: (-r[0], r[1]))
    elif rt == 6:
        for ident, state in records:
            inv_row = db.execute('SELECT value FROM settings WHERE name=?', (storage.setting_key('inventory', ident),)).fetchone()
            conts = json.loads(inv_row[0]) if inv_row and inv_row[0] else {}
            helpers = [h for h in conts.get('5', []) if isinstance(h, dict) and int(h.get('template_id', 0)) > 0]
            if not helpers:
                continue
            best_h = max(helpers, key=lambda h: int(h.get('level', 1)) * 100 + int(h.get('rank', 0)) * 80 + int(h.get('up_level', 0)) * 50)
            pts = 500 + int(best_h.get('level', 1)) * 120 + int(best_h.get('rank', 0)) * 90 + int(best_h.get('up_level', 0)) * 60
            tanks = _garage(db, ident, state)
            main_t = tanks[0] if tanks else {'tank_id': 10000001, 'level': 1, 'external_id': 0, 'halo_id': 0}
            ranked_rows.append((pts, ident, state, main_t, best_h, 0))
        ranked_rows.sort(key=lambda r: (-r[0], r[1]))
    if name == 'ccharrankquery.php':
        found = _find(records, qs.get('char', [''])[0])
        rank = next((i for i, row in enumerate(ranked_rows, 1) if found and row[1] == found[0]), 0)
        return dict(today_rank=rank, yestoday_rank=0, total_rank=rank)
    rows = []
    for i, (pts, ident, state, tank, extra_a, extra_b) in enumerate(ranked_rows, 1):
        if not page * size <= i - 1 < (page + 1) * size:
            continue
        row = _public(db, ident, state)
        row.update(
            char_rank=i, char_point=pts, all_point=pts,
            char_maintank=int(tank.get('tank_id', 10000001)),
            char_maintank_l=int(tank.get('level', 1)),
            char_maintank_e=int(tank.get('external_id', 0)),
            halo_id=int(tank.get('halo_id', 0)),
        )
        if rt == 10:
            row.update(tank_lv=extra_a, tank_hplv=extra_b)
        elif rt == 6 and isinstance(extra_a, dict):
            row.update(
                char_booster_id=int(extra_a.get('template_id', 0)),
                char_booster_l=int(extra_a.get('level', 1)),
                char_booster_r=int(extra_a.get('rank', 0)),
                char_booster_ul=int(extra_a.get('up_level', 0)),
            )
        rows.append(row)
    return dict(amount=len(ranked_rows), rank=rows)


def http(name, qs):
    if name not in HTTP_ROUTES:
        return None
    if name == 'cchallengerankquery.php':
        import challenge
        try:
            page = max(0, int(qs.get('p', ['0'])[0] or 0))
            size = max(1, min(100, int(qs.get('li', ['10'])[0] or 10)))
            with storage.connection() as db:
                db.execute('BEGIN')
                try:
                    data = challenge.leaderboard_rows(db, page, size)
                finally:
                    if db.in_transaction:
                        db.rollback()
            return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf8'), 'application/json; charset=utf-8'
        except (ValueError, TypeError):
            return b'{"amount":0,"datas":[]}', 'application/json; charset=utf-8'
    if name == 'crankstatus.php' or (
            name in ('crankquery.php', 'ccharrankquery.php') and qs.get('rt', [''])[0] == '4'):
        return _rank_http(name, qs)
    if name == 'ctoppowertanklist.php' or (
            name in ('crankquery.php', 'ccharrankquery.php') and qs.get('rt', ['0'])[0] in ('6', '7', '8', '10')):
        try:
            with storage.connection() as db:
                db.execute('BEGIN')
                try:
                    data = _extra_leaderboard(db, name, qs)
                finally:
                    if db.in_transaction:
                        db.rollback()
            return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf8'), 'application/json; charset=utf-8'
        except (ValueError, TypeError):
            fallback = [] if name == 'ctoppowertanklist.php' else dict(amount=0, rank=[])
            return json.dumps(fallback).encode('utf8'), 'application/json; charset=utf-8'
    empty = (dict(state=0, char_tank=[], msg='Không tìm thấy nhân vật.') if name == 'observechar.php'
             else dict(today_rank=0, yestoday_rank=0, total_rank=0) if name == 'ccharrankquery.php'
             else dict(amount=0, datas=[]) if name == 'cchallengerankquery.php'
             else dict(amount=0, rank=[]))
    result = empty
    try:
        # This native template cache opens its own readers on a cold process.
        # Populate it before holding the public character snapshot transaction.
        if name == 'crankquery.php' and qs.get('rt', ['0'])[0] == '11':
            military_rank.build(0)
        with storage.connection() as db:
            db.execute('BEGIN')  # One consistent read of identity, appearance and garage.
            try:
                if name == 'observechar.php':
                    result = inspect(db, None, qs.get('charoid', [''])[0])
                elif name in ('crankquery.php', 'ccharrankquery.php') and int(qs.get('rt', ['0'])[0]) == 11:
                    records = _characters(db)
                    ranked = _ranked(db, records)
                    if name == 'ccharrankquery.php':
                        found = _find(records, qs.get('char', [''])[0])
                        rank = next((i for i, row in enumerate(ranked, 1)
                                     if found and row[2] == found[0]), 0)
                        result = dict(today_rank=rank, yestoday_rank=0, total_rank=rank)
                    elif qs.get('rd', ['0'])[0] == '0':
                        page = max(0, int(qs.get('p', ['0'])[0]))
                        size = max(1, min(100, int(qs.get('limit', ['10'])[0])))
                        rows = []
                        for i, (stars, _, ident, state, tank) in enumerate(ranked, 1):
                            if not page * size <= i - 1 < (page + 1) * size:
                                continue
                            row = _public(db, ident, state)
                            row.update(char_rank=i, char_point=stars, all_point=stars,
                                military_name=military_rank.build(stars)['name'],
                                char_teamname=row['team_name'], char_maintank=tank['tank_id'],
                                char_maintank_l=tank['level'], char_maintank_e=tank.get('external_id', 0),
                                halo_id=tank.get('halo_id', 0))
                            rows.append(row)
                        result = dict(amount=len(ranked), rank=rows)
            finally:
                if db.in_transaction:
                    db.rollback()
    except (ValueError, TypeError, IndexError):
        result = empty
    return json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf8'), 'application/json; charset=utf-8'


def _rank_http(name, qs):
    """Public results only. Maintenance owns a short transaction only when needed."""
    result = dict(amount=0, rank=[])
    try:
        with storage.connection() as db:
            now = time.time()
            need_write = _rank_maintenance_due(db, now)
        if need_write:
            with storage.connection(write=True) as wdb:
                ranked_matches.maintain(wdb, now)
        with storage.connection() as db:
            db.execute('BEGIN')
            try:
                current = ranked_matches.latest_season(db)['id']
                target_char = qs.get('char', [''])[0]
                found = _find_one(db, target_char) if target_char and name != 'crankquery.php' else None
                owner = found[0] if found else None
                requested = qs.get('season', ['current'])[0]
                season = current - 1 if requested == 'previous' else current
                if name == 'crankstatus.php':
                    result = ranked_matches.status(db, owner, now) if owner else dict(error='Không tìm thấy nhân vật.')
                elif name == 'ccharrankquery.php':
                    rows = ranked_matches.rank_list(db, season)
                    own = next((r for r in rows if r['char_oid'] == owner), None)
                    result = dict(total_rank=own['char_rank'] if own else 0, today_rank=0, yestoday_rank=0)
                else:
                    rows = ranked_matches.rank_list(db, season)
                    page = max(0, int(qs.get('p', ['0'])[0]))
                    size = max(1, min(100, int(qs.get('limit', ['10'])[0])))
                    result = dict(amount=len(rows), rank=rows[page*size:(page+1)*size],
                                  season_id=season, current_season=current)
            finally:
                if db.in_transaction:
                    db.rollback()
    except (ValueError, TypeError, IndexError):
        result = dict(amount=0, rank=[])
    return json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf8'), 'application/json; charset=utf-8'
