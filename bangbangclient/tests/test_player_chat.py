"""Chat checks use a separate SQLite database and an isolated room hub."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))

import godot_api
import inventory
from multiplayer_rooms import RoomHub
from native_protocol import pstr
import player_chat as chat
import storage


def request(channel, text='Xin chào!', *, oid=0, name='', metadata='{}'):
    body = (chat.HEADER.pack(channel, 99, 99, 99, 900)
            + pstr('claimed-uuid') + pstr('Claimed Name') + struct.pack('<II', 900, oid)
            + pstr('') + pstr(name) + pstr(text) + pstr(metadata) + bytes(16))
    return body + bytes(-(len(body) + 6) % 8)


class PlayerChatTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE worlds(profile_id INTEGER PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE characters(profile_id INTEGER PRIMARY KEY, username TEXT NOT NULL);
            CREATE TABLE guild_members(profile INTEGER PRIMARY KEY, guild INTEGER, team INTEGER);
            CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.players = {}
        for profile, name in enumerate(('Alice', 'Bảo', 'Charlie', 'Dũng'), 1):
            state = dict(char_id=profile, name=name, char_uuid=f'player-{profile}', vip_level=0)
            self.players[profile] = state
            self.db.execute('INSERT INTO worlds VALUES(?,?)', (profile, json.dumps(state)))
            self.db.execute('INSERT INTO characters VALUES(?,?)', (profile, name))
        with patch.object(storage, 'connection', self.connection):
            chat.initialize()
            chat.initialize()
        self.now = 100
        self.hub = chat.ChatHub(clock=lambda: self.now, wall=lambda: 1730000000)
        self.mail = {ident: self.hub.register(ident) for ident in self.players}
        self.gates = {}

    @contextmanager
    def connection(self, *, write=False):
        if write:
            self.db.execute('BEGIN IMMEDIATE')
        try:
            yield self.db
            if write:
                self.db.commit()
        except BaseException:
            if write:
                self.db.rollback()
            raise

    def send(self, sender, channel, **fields):
        with storage.for_profile(sender):
            return self.hub.send(self.players[sender], self.db, self.gates.get(sender), request(channel, **fields))

    def receive(self, receiver, blocked=()):
        return self.hub.drain(self.players[receiver], self.db, self.gates.get(receiver),
                              self.mail[receiver], blocked)

    def test_public_chat_uses_authenticated_identity_and_survives_reconnect_cooldown(self):
        packet, = self.send(1, chat.LOBBY, metadata='{"post":42,"sex":99}')
        self.assertEqual(packet[0], chat.MESSAGE)
        self.assertEqual(chat.HEADER.unpack_from(packet[1]), (chat.LOBBY, 0, 0, 0, 1))
        self.assertIn(pstr('Alice'), packet[1])
        self.assertIn(pstr('{"sex":0}'), packet[1])
        self.assertNotIn(b'Claimed', packet[1])
        for player in (2, 3, 4):
            self.assertEqual(self.receive(player), [packet])
        self.assertEqual(self.receive(1), [])
        old = self.mail[1]
        self.mail[1] = self.hub.register(1)
        self.hub.unregister(1, old)
        self.now += 2
        self.assertEqual(self.send(1, chat.LOBBY)[0][0], 1501)
        self.now += 28
        self.assertEqual(self.send(1, chat.LOBBY)[0][0], chat.MESSAGE)

    def test_whisper_routes_only_to_target_and_persists_for_offline_recipients(self):
        own, = self.send(1, chat.PRIVATE, name='Bảo')
        incoming, = self.receive(2)
        self.assertNotEqual(own, incoming)
        self.assertEqual(self.receive(3), [])
        self.assertEqual(chat.history(self.db, 3, 1), [])
        row, = chat.history(self.db, 2, 1)
        self.assertEqual((row['from'], row['text'], row['at']), (1, 'Xin chào!', 1730000000))
        self.assertIn(pstr(json.dumps({'sex': 0, 'chatId': row['id']}, separators=(',', ':'))), incoming[1])
        self.assertEqual(chat.conversations(self.db, 2)[0]['unread'], 1)
        chat.mark_read(self.db, 2, 1, row['id'])
        self.assertEqual(chat.conversations(self.db, 2)[0]['unread'], 0)
        self.assertEqual(chat.history(self.db, 2, 1, row['id']), [])
        self.assertEqual(self.send(1, chat.PRIVATE, oid=2)[0][0], 1501)
        self.hub.unregister(2, self.mail[2])
        self.now += 2
        self.assertEqual(self.send(1, chat.PRIVATE, oid=2)[0][0], chat.MESSAGE)
        self.assertEqual(chat.conversations(self.db, 2)[0]['unread'], 1)

    def test_whisper_history_is_bounded_per_owner(self):
        with patch.object(chat, 'HISTORY_LIMIT', 3):
            for target in (2, 2, 3, 2, 3):
                self.send(1, chat.PRIVATE, oid=target)
                self.now += 2
        self.assertEqual(len(chat.history(self.db, 1, 2)) + len(chat.history(self.db, 1, 3)), 3)
        self.assertEqual(len(chat.history(self.db, 2, 1)), 3)

    def test_block_hides_private_history_and_suppresses_queued_delivery(self):
        self.send(1, chat.PRIVATE, oid=2)
        blocked = set()
        added, = chat.change_block(self.db, 2, chat.BLOCK_ADD, pstr('Alice') + struct.pack('<i', 2), blocked)
        self.assertEqual(added[0], 1903)
        self.assertEqual(chat.load_blocks(self.db, 2), ({1}, [added]))
        self.assertEqual(self.receive(2, blocked), [])
        self.assertEqual(chat.history(self.db, 2, 1), [])
        self.assertEqual(chat.conversations(self.db, 2), [])
        self.now += 2
        self.assertEqual(self.send(1, chat.PRIVATE, oid=2)[0][0], 1501)
        self.assertEqual(self.send(2, chat.PRIVATE, oid=1)[0][0], 1501)
        deleted, = chat.change_block(self.db, 2, chat.BLOCK_DELETE, pstr('player-1') + struct.pack('<i', 2), blocked)
        self.assertEqual(deleted[0], 1902)
        self.assertEqual(blocked, set())
        self.assertEqual(len(chat.history(self.db, 2, 1)), 1)

    def test_room_and_camp_use_current_seats(self):
        rooms = RoomHub(code_factory=lambda: 654321)
        for ident in (1, 2, 3, 4):
            generation = rooms.register(ident, {'tank_id': 10000001})
            self.gates[ident] = SimpleNamespace(hub=rooms, profile=ident, enabled=True, generation=generation)
        rooms.create(1, self.gates[1].generation, {'map_id': 19, 'mode': 3})
        rooms.join(2, self.gates[2].generation, '654321', 1)
        rooms.join(3, self.gates[3].generation, '654321', 2)
        camp, = self.send(1, chat.CAMP)
        self.assertEqual(self.receive(2), [camp])
        self.assertEqual(self.receive(3), [])
        self.assertEqual(self.receive(4), [])
        self.now += 2
        room, = self.send(1, chat.ROOM)
        rooms.detach(2, self.gates[2].generation)
        self.assertEqual(self.receive(2), [])
        self.assertEqual(self.receive(3), [room])
        self.assertEqual(self.send(4, chat.ROOM)[0][0], 1501)

    def test_battle_pings_are_camp_only_and_validate_scene_kind_and_position(self):
        seats = ((1, 1), (2, 1), (3, 2))
        for ident, camp in seats:
            room = (42, 'battle', camp, seats)
            self.gates[ident] = SimpleNamespace(
                hub=Mock(chat_room=Mock(return_value=room)), profile=ident, generation=ident, enabled=True,
                battles=Mock(published_status=Mock(return_value={'finished': False, 'scene_id': 42})),
            )
            self.players[ident].update(room={'map_id': 19}, battle={'entered': True, 'scene_id': 42, 'shared': True})
        with patch.object(chat.battle_map, 'dimensions', return_value=(500, 300)):
            for scene, x, kind in ((99, 260, 1), (42, -1, 1), (42, 500, 1), (42, 260, 5)):
                self.assertIsNone(self.hub.ping(self.players[1], self.gates[1],
                                               struct.pack('<IhhB', scene, x, 216, kind)))
            payload = struct.pack('<IhhBx', 42, 260, 216, 1)
            packet = self.hub.ping(self.players[1], self.gates[1], payload)
        self.assertEqual(packet, (1594, struct.pack('<IhhB', 1, 260, 216, 1)))
        self.assertEqual(self.receive(2), [packet])
        self.assertEqual(self.receive(3), [])


    def test_guild_and_team_revalidate_membership_at_delivery(self):
        self.db.executemany('INSERT INTO guild_members VALUES(?,?,?)', ((1, 1, 1), (2, 1, 1), (3, 1, 2)))
        team, = self.send(1, chat.TEAM)
        self.assertEqual(self.receive(2), [team])
        self.assertEqual(self.receive(3), [])
        self.now += 2
        guild, = self.send(1, chat.GUILD)
        self.db.execute('UPDATE guild_members SET guild=2 WHERE profile=2')
        self.assertEqual(self.receive(2), [])
        self.assertEqual(self.receive(3), [guild])
        self.assertEqual(self.receive(4), [])

    def test_horn_consumes_once_and_does_not_publish_without_inventory(self):
        item = dict.fromkeys(inventory.FIELDS, 0)
        item.update(uuid='horn', template_id=2100001, count=1)
        with storage.for_profile(1):
            inventory.save({'2': [item]}, self.db)
        bag, message = self.send(1, 128)
        self.assertEqual(inventory.parse_list(bag[1])[:2], (2, []))
        self.assertEqual(self.receive(2), [message])
        self.now += 2
        self.assertEqual(self.send(1, 128)[0][0], 1501)
        self.now += 13
        self.assertEqual(self.send(1, 128)[0][0], 1501)
        self.assertEqual(self.receive(2), [])

    def test_protocol_validates_lengths_channels_and_encoded_text(self):
        valid = request(chat.LOBBY, 'ế' * 170)
        self.assertEqual(chat.parse(valid)[4], 'ế' * 170)
        for payload in (valid[:-8], valid + b'\0', request(chat.LOBBY, 'ế' * 171),
                        request(chat.LOBBY, 'A\0B'), request(chat.LOBBY, oid=2),
                        request(4096), request(chat.LOBBY, '[chatframe:ff0000]A')):
            response = self.hub.send(self.players[1], self.db, None, payload)
            self.assertEqual(response[0][0], 1501)
        self.assertEqual(self.receive(2), [])

    def test_http_private_history_uses_the_session_owner(self):
        self.send(1, chat.PRIVATE, oid=2)
        handler = Mock()
        handler.path = '/api/chat-private/history?peer=1'
        store = Mock()
        with patch.object(storage, 'connection', self.connection):
            store.session_from_cookie.return_value = None
            godot_api.handle_get(handler, store)
            self.assertEqual(handler._json.call_args.args[0], 401)
            store.session_from_cookie.return_value = {'username': 'Charlie'}
            godot_api.handle_get(handler, store)
            self.assertEqual(handler._json.call_args.args, (200, {'ok': True, 'items': []}))
            store.session_from_cookie.return_value = {'username': 'Bảo'}
            godot_api.handle_get(handler, store)
            row, = handler._json.call_args.args[1]['items']
            handler.path = f"/api/chat-private/read?peer=1&upto={row['id']}"
            godot_api.handle_post(handler, '/api/chat-private/read', {}, store)
            self.assertEqual(chat.conversations(self.db, 2)[0]['unread'], 0)
            handler.path = '/api/chat-private/history?peer=1&before=99999999999999999999'
            godot_api.handle_get(handler, store)
            self.assertEqual(handler._json.call_args.args[0], 400)
