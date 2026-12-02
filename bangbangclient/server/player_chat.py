"""Authenticated chat on the GATE socket and bounded private correspondence."""
from collections import OrderedDict, deque
from contextlib import contextmanager
import json
import struct
import threading
import time
import unicodedata

import account_lifecycle
import battle_map
import cosmetic_shop
import inventory
import storage
from native_protocol import pstr, unpad_request

MESSAGE = 450
PING = 511
PING_NOTICE = 1594
BLOCK_ADD, BLOCK_DELETE = 701, 702
BLOCK_FLAG = 2
BLOCK_LIMIT = 100
PRIVATE, LOBBY, TEAM, ROOM, CAMP, SCENE, BATTLE_CAMP = 1, 2, 4, 8, 16, 32, 64
GUILD = 1024
HORNS = {128: 2100001, 256: 2100002, 2048: 2100007}
CHANNELS = {PRIVATE, LOBBY, TEAM, ROOM, CAMP, SCENE, BATTLE_CAMP, GUILD, *HORNS}
MAX_TEXT = 512
PAGE = 50
HISTORY_LIMIT = 500
INBOX_LIMIT = 64
HEADER = struct.Struct('<iBBBI')
INVALID = 'Tin nhắn không hợp lệ.'
UNAVAILABLE = 'Kênh chat này hiện chưa hỗ trợ.'
WRONG_ROOM = 'Kênh chat không khả dụng trong phòng hiện tại.'


def initialize():
    with storage.connection(write=True) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS private_chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner INTEGER NOT NULL REFERENCES characters(profile_id) ON DELETE CASCADE,
                peer INTEGER NOT NULL REFERENCES characters(profile_id) ON DELETE CASCADE,
                sender INTEGER NOT NULL,
                text TEXT NOT NULL,
                sent_ms INTEGER NOT NULL,
                unread INTEGER NOT NULL
            )
        """)
        db.execute('''CREATE TABLE IF NOT EXISTS chat_blocks (
                       owner INTEGER NOT NULL REFERENCES characters(profile_id) ON DELETE CASCADE,
                       peer INTEGER NOT NULL REFERENCES characters(profile_id) ON DELETE CASCADE,
                       PRIMARY KEY(owner, peer))''')
        db.execute('CREATE INDEX IF NOT EXISTS chat_blocks_peer ON chat_blocks(peer)')
        db.execute('CREATE INDEX IF NOT EXISTS private_chat_owner ON private_chat(owner, id)')
        db.execute('CREATE INDEX IF NOT EXISTS private_chat_thread ON private_chat(owner, peer, id)')
        db.execute('CREATE INDEX IF NOT EXISTS private_chat_peer ON private_chat(peer)')
        db.execute("""CREATE INDEX IF NOT EXISTS private_chat_character_name
                      ON worlds(json_extract(state, '$.name') COLLATE NOCASE)""")
        db.execute("""CREATE INDEX IF NOT EXISTS private_chat_character_uuid
                      ON worlds(json_extract(state, '$.char_uuid'))""")


@contextmanager
def _write(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _string(payload, pos, limit):
    size, = struct.unpack_from('<H', payload, pos)
    start = pos + 2
    end = start + size
    if size > limit or end > len(payload):
        raise ValueError(INVALID)
    return payload[start:end].decode('utf-8'), end


def parse(payload):
    channel, _, _, _, _ = HEADER.unpack_from(payload)
    _, pos = _string(payload, HEADER.size, 320)
    _, pos = _string(payload, pos, 320)
    _, oid = struct.unpack_from('<II', payload, pos)
    target_uuid, pos = _string(payload, pos + 8, 320)
    name, pos = _string(payload, pos, 320)
    content, pos = _string(payload, pos, MAX_TEXT)
    metadata, pos = _string(payload, pos, MAX_TEXT)
    unpad_request(payload, pos + 16)
    content = content.strip()
    if (not content or any(unicodedata.category(c) in ('Cc', 'Cs') or c in
                           '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069' for c in content)):
        raise ValueError(INVALID)
    # Frame directives are interpreted by legacy battle clients.
    if content.startswith('[equip-frame:'):
        raise ValueError('Khung chat hiện chưa hỗ trợ.')
    if '[chatframe:' in content:
        raise ValueError(INVALID)
    if channel not in CHANNELS:
        raise ValueError(UNAVAILABLE)
    if channel != PRIVATE and (oid or target_uuid or name):
        raise ValueError(INVALID)
    try:
        metadata = json.loads(metadata) if metadata else {}
    except ValueError:
        metadata = {}
    qc = metadata.get('qc') if isinstance(metadata, dict) else None
    qc = qc if channel == BATTLE_CAMP and type(qc) is int and 0 <= qc < 8 else None
    content = content.replace('<', '&lt;')
    if len(content.encode('utf-8')) > MAX_TEXT:
        raise ValueError(INVALID)
    return channel, oid, target_uuid, name.strip(), content, qc


def _recipient(db, sender, oid, target_uuid, name):
    if oid:
        where, value = 'c.profile_id=?', oid
    elif target_uuid:
        where, value = "json_extract(w.state, '$.char_uuid')=?", target_uuid
    elif name:
        where, value = "json_extract(w.state, '$.name')=? COLLATE NOCASE", name
    else:
        raise ValueError('Hãy chọn người nhận tin nhắn.')
    rows = db.execute(f"""SELECT c.profile_id, c.username, w.state FROM characters c
                          JOIN worlds w USING (profile_id) WHERE {where} LIMIT 2""", (value,)).fetchall()
    if len(rows) != 1 or rows[0]['profile_id'] == sender or account_lifecycle.blocked(db, rows[0]['username']):
        raise ValueError('Không tìm thấy người nhận tin nhắn.')
    target = json.loads(rows[0]['state'])
    if target_uuid and target_uuid != target['char_uuid']:
        raise ValueError('Thông tin người nhận đã thay đổi.')
    return target


def _block_packet(target):
    # S1903 carries the native BUDDY_BRIEF followed by no extension fields.
    return 1903, (struct.pack('<iI', BLOCK_FLAG, target['char_id'])
                  + pstr(target['char_uuid']) + pstr(target['name']) + pstr('')
                  + struct.pack('<8Bh6I', target.get('level', 1), target.get('sex', 0), 0, 0, 0,
                                target.get('vip_level', 0), 0, 0, 0, 0, 0,
                                target.get('avatar', 0), 0, 0, 0))


def load_blocks(db, owner):
    rows = db.execute('SELECT w.state FROM chat_blocks b JOIN worlds w ON w.profile_id=b.peer '
                      'WHERE b.owner=? ORDER BY b.peer', (owner,)).fetchall()
    targets = [json.loads(row[0]) for row in rows]
    return {target['char_id'] for target in targets}, [_block_packet(target) for target in targets]


def change_block(db, owner, mid, payload, blocked):
    try:
        name, pos = _string(payload, 0, 320)
        unpad_request(payload, pos + 4)
        if struct.unpack_from('<i', payload, pos)[0] != BLOCK_FLAG:
            return []
    except (UnicodeError, ValueError, struct.error):
        return [cosmetic_shop.tip(mid, INVALID)]
    try:
        with _write(db):
            target = _recipient(db, owner, 0, name if mid == BLOCK_DELETE else '',
                                name if mid == BLOCK_ADD else '')
            peer = target['char_id']
            if mid == BLOCK_ADD:
                if peer not in blocked and len(blocked) >= BLOCK_LIMIT:
                    raise ValueError('Sổ đen đã đầy.')
                packet = _block_packet(target)
                db.execute('INSERT OR IGNORE INTO chat_blocks VALUES(?,?)', (owner, peer))
            else:
                packet = 1902, pstr(target['char_uuid']) + struct.pack('<i', BLOCK_FLAG)
                db.execute('DELETE FROM chat_blocks WHERE owner=? AND peer=?', (owner, peer))
    except ValueError as exc:
        return [cosmetic_shop.tip(mid, str(exc))]
    if mid == BLOCK_ADD:
        blocked.add(peer)
    else:
        blocked.discard(peer)
    return [packet]


def _trim_history(db, owner):
    db.execute("""DELETE FROM private_chat WHERE owner=? AND id <= (
                    SELECT id FROM private_chat WHERE owner=? ORDER BY id DESC LIMIT 1 OFFSET ?
                  )""", (owner, owner, HISTORY_LIMIT))


def _save_whisper(db, sender, target, text, now_ms):
    outgoing = db.execute(
        'INSERT INTO private_chat(owner,peer,sender,text,sent_ms,unread) VALUES(?,?,?,?,?,0)',
        (sender, target, sender, text, now_ms),
    ).lastrowid
    incoming = db.execute(
        'INSERT INTO private_chat(owner,peer,sender,text,sent_ms,unread) VALUES(?,?,?,?,?,1)',
        (target, sender, sender, text, now_ms),
    ).lastrowid
    _trim_history(db, sender)
    _trim_history(db, target)
    return outgoing, incoming


def _history_row(row):
    return {'id': row['id'], 'from': row['sender'], 'text': row['text'], 'at': row['sent_ms'] // 1000}


def history(db, owner, peer, before=None):
    rows = db.execute(
        'SELECT id,sender,text,sent_ms FROM private_chat '
        'WHERE owner=? AND peer=? AND id<? '
        'AND NOT EXISTS (SELECT 1 FROM chat_blocks b WHERE b.owner=private_chat.owner AND b.peer=private_chat.peer) '
        'ORDER BY id DESC LIMIT ?',
        (owner, peer, before if before is not None else 2**63 - 1, PAGE),
    ).fetchall()
    return [_history_row(row) for row in reversed(rows)]


def conversations(db, owner):
    rows = db.execute("""
        WITH recent AS (
            SELECT peer, MAX(id) AS id, SUM(unread) AS unread
            FROM private_chat WHERE owner=?
              AND NOT EXISTS (SELECT 1 FROM chat_blocks b WHERE b.owner=private_chat.owner AND b.peer=private_chat.peer)
            GROUP BY peer ORDER BY id DESC LIMIT ?
        )
        SELECT recent.peer, recent.unread, m.id, m.sender, m.text, m.sent_ms,
               json_extract(w.state, '$.name') AS name,
               json_extract(w.state, '$.avatar') AS avatar,
               json_extract(w.state, '$.level') AS level
        FROM recent JOIN private_chat m USING (id) JOIN worlds w ON w.profile_id=recent.peer
        ORDER BY m.id DESC
    """, (owner, PAGE))
    return [dict(peer=r['peer'], unread=r['unread'], name=r['name'], avatar=r['avatar'] or 0,
                 level=r['level'] or 1, last=_history_row(r)) for r in rows]


def mark_read(db, owner, peer, upto):
    db.execute('UPDATE private_chat SET unread=0 WHERE owner=? AND peer=? AND id<=? AND unread=1',
               (owner, peer, upto))


def _consume_horn(db, template):
    bags = inventory.load(db)
    items = bags.get('2', [])
    item = next((i for i in items if i['template_id'] == template and i['count'] > 0
                 and not i['ext_flag'] & 2 and not i['life_time']), None)
    if item is None:
        raise ValueError('Không đủ loa khả dụng.')
    item['count'] -= 1
    if item['count'] == 0:
        items.remove(item)
    packet = (1100, inventory.list_payload(2, items))
    inventory.save(bags, db)
    return packet


def _packet(state, channel, content, qc, now_ms, target=None, chat_id=None):
    target = target or {}
    oid = state['char_id']
    params = {'sex': int(state.get('sex', 0))}
    if qc is not None:
        params['qc'] = qc
    if chat_id is not None:
        params['chatId'] = chat_id
    stamp = struct.pack('<II', now_ms & 0xffffffff, now_ms >> 32)
    return MESSAGE, (
        HEADER.pack(channel, int(state.get('vip_level', 0)) & 255, 0,
                    int(target.get('vip_level', 0)) & 255, oid)
        + pstr(state['char_uuid']) + pstr(state['name'])
        + struct.pack('<II', oid, target.get('char_id', 0))
        + pstr(target.get('char_uuid', '')) + pstr(target.get('name', ''))
        + pstr(content) + pstr(json.dumps(params, separators=(',', ':'))) + stamp + stamp
    )


def _guild_scope(db, profile, channel):
    row = db.execute('SELECT guild, team FROM guild_members WHERE profile=?', (profile,)).fetchone()
    if row is None or channel == TEAM and not row['team']:
        return None
    return ('team', row['guild'], row['team']) if channel == TEAM else ('guild', row['guild'])


class ChatHub:
    def __init__(self, *, clock=time.monotonic, wall=time.time):
        self._guard = threading.Lock()
        self._inboxes = {}
        self._limits = OrderedDict()
        self._clock = clock
        self._wall = wall

    def register(self, profile):
        inbox = deque(maxlen=INBOX_LIMIT)
        with self._guard:
            self._inboxes[profile] = inbox
        return inbox

    def unregister(self, profile, inbox):
        with self._guard:
            if self._inboxes.get(profile) is inbox:
                del self._inboxes[profile]

    def _publish(self, sender, recipients, channel, packet, scope=None):
        with self._guard:
            for profile in self._inboxes if recipients is None else recipients:
                if profile != sender and profile in self._inboxes:
                    self._inboxes[profile].append((sender, channel, packet, scope))

    def _check_rate(self, profile, channel):
        now = self._clock()
        with self._guard:
            last, lobby, horn = self._limits.get(profile, (-float('inf'),) * 3)
        # The client starts its timer before producing bytes. Allow modest arrival jitter.
        if channel == LOBBY and now - lobby < 29.75:
            raise ValueError('Giãn cách phát ngôn 30s')
        if channel in HORNS and now - horn < 14.75:
            raise ValueError('Loa đang hồi. Hãy chờ trước khi dùng lại.')
        if now - last < 1.75:
            raise ValueError('Nói quá nhanh')
        return now, now if channel == LOBBY else lobby, now if channel in HORNS else horn

    def _remember_rate(self, profile, rate):
        with self._guard:
            self._limits[profile] = rate
            self._limits.move_to_end(profile)
            if len(self._limits) > 4096:
                self._limits.popitem(last=False)

    def send(self, state, db, gate, payload):
        profile = state['char_id']
        try:
            channel, oid, target_uuid, name, content, qc = parse(payload)
            rate = self._check_rate(profile, channel)
            scope = recipients = None
            packets = []
            now_ms = int(self._wall() * 1000)
            if channel in (ROOM, CAMP, SCENE, BATTLE_CAMP):
                scope, recipients = room_scope(state, gate, channel)
                if scope is None:
                    raise ValueError(WRONG_ROOM)
            elif channel in (TEAM, GUILD):
                scope = _guild_scope(db, profile, channel)
                if scope is None:
                    raise ValueError('Bạn chưa tham gia Bang hoặc Team này.')
                sql = 'SELECT profile FROM guild_members WHERE guild=?'
                if channel == TEAM:
                    sql += ' AND team=?'
                recipients = {row[0] for row in db.execute(sql, scope[1:])}
            if channel == PRIVATE:
                with _write(db):
                    target = _recipient(db, profile, oid, target_uuid, name)
                    target_id = target['char_id']
                    if db.execute('SELECT 1 FROM chat_blocks WHERE (owner,peer) IN ((?,?),(?,?))',
                                  (profile, target_id, target_id, profile)).fetchone():
                        raise ValueError('Không thể gửi tin nhắn cho người nhận này.')
                    own_id, peer_id = _save_whisper(db, profile, target_id, content, now_ms)
                    own = _packet(state, channel, content, qc, now_ms, target, own_id)
                    peer = _packet(state, channel, content, qc, now_ms, target, peer_id)
                self._publish(profile, (target_id,), channel, peer)
            else:
                own = _packet(state, channel, content, qc, now_ms)
                if channel in HORNS:
                    if state.get('battle') or state.get('tank_selection'):
                        raise ValueError(WRONG_ROOM)
                    with _write(db):
                        packets.append(_consume_horn(db, HORNS[channel]))
                self._publish(profile, recipients, channel, own, scope)
            self._remember_rate(profile, rate)
            return [*packets, own]
        except (struct.error, UnicodeError):
            return [cosmetic_shop.tip(MESSAGE, INVALID)]
        except ValueError as exc:
            # Only return application errors. Parser and database diagnostics are internal.
            message = exc.args[0] if type(exc) is ValueError and exc.args else INVALID
            return [cosmetic_shop.tip(MESSAGE, message if isinstance(message, str) else INVALID)]

    def ping(self, state, gate, payload):
        battle = state.get('battle') or {}
        if not battle.get('entered'):
            return None
        if len(payload) not in (9, 10) or any(payload[9:]):
            return None
        scene, x, y, kind = struct.unpack_from('<IhhB', payload)
        if scene != battle.get('scene_id') or not 1 <= kind <= 4:
            return None
        scope, recipients = room_scope(state, gate, BATTLE_CAMP)
        if scope is None:
            return None
        if battle.get('shared'):
            status = gate.battles.published_status(state['char_id'])
            if not status or status['finished'] or status['scene_id'] != scene:
                return None
        else:
            arena = battle.get('actions')
            if arena is None or (arena.pk or {}).get('finished'):
                return None
        width, height = battle_map.dimensions(state['room']['map_id'])
        if not (0 <= x < width and 0 <= y < height):
            return None
        packet = PING_NOTICE, struct.pack('<IhhB', state['char_id'], x, y, kind)
        self._publish(state['char_id'], recipients, BATTLE_CAMP, packet, scope)
        return packet

    def drain(self, state, db, gate, inbox, blocked=()):
        packets = []
        for _ in range(16):
            with self._guard:
                if not inbox:
                    break
                sender, channel, packet, scope = inbox.popleft()
            if sender in blocked:
                continue
            if channel in (ROOM, CAMP, SCENE, BATTLE_CAMP):
                current, _ = room_scope(state, gate, channel)
                if scope != current:
                    continue
            if channel in (TEAM, GUILD) and scope != _guild_scope(db, state['char_id'], channel):
                continue
            packets.append(packet)
        return packets


def room_scope(state, gate, channel):
    battle = state.get('battle') or {}
    selection = state.get('tank_selection')
    if gate is not None and gate.enabled:
        shared = gate.hub.chat_room(gate.profile, gate.generation)
        if shared is not None:
            room_id, phase, camp, members = shared
            allowed = {ROOM: ('waiting',), CAMP: ('waiting',), SCENE: ('battle',),
                       BATTLE_CAMP: ('selecting', 'battle')}
            if phase not in allowed[channel] or phase == 'battle' and not battle.get('entered'):
                return None, ()
            team = camp if channel in (CAMP, BATTLE_CAMP) else None
            return ('room', room_id, phase, team), {
                profile for profile, other_camp in members if team is None or team == other_camp
            }
    room = state.get('room')
    if room and not state.get('multiplayer_room_id'):
        allowed = ((channel in (ROOM, CAMP) and not battle and not selection)
                   or (channel == BATTLE_CAMP and selection)
                   or (channel in (SCENE, BATTLE_CAMP) and battle.get('entered')))
        if allowed:
            return ('solo', state['char_id']), (state['char_id'],)
    return None, ()


HUB = ChatHub()
