"""Regression checks for shared wire and persistence boundaries."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import threading
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))

import achievements
import cosmetic_shop
from battle_runtime import TankActions
import economy_actions
import gate_battle
import gate_rooms
import godot_api
import godot_protocol
import guild_protocol
import inventory
from mail_rewards import RewardError
import map_objects
from multiplayer_battle import BattleService
from multiplayer_gate import MultiplayerGate
from multiplayer_rooms import RoomError, RoomHub, encode_reply
import native_protocol
import normal_shop
import pve_progress
import pve_stamina
import ranked_matches
from pve_spawn_queue import spawn_due
import sixcube_server
import storage
import world_checkpoint


def _wire(raw):
    return struct.pack('<H', len(raw)) + raw


def _seed_pve_db(db):
    db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
    db.execute('CREATE TABLE worlds(profile_id INTEGER PRIMARY KEY, state TEXT, arena TEXT, updated_ms INTEGER)')
    db.execute('INSERT INTO worlds(profile_id, state) VALUES (?, ?)', (storage.profile_id(), '{}'))
    storage.save_setting(db, 'pve_stamina', dict(version=1, thew=9, thew_buy=0, thew_vip=0))
    db.commit()


class BackendContractsTest(unittest.TestCase):
    def test_ranked_queue_uses_the_advertised_vietnam_hours(self):
        opens = datetime(2026, 12, 2, 9, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        closes = datetime(2026, 12, 2, 22, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        wall = Mock(return_value=opens - 1)
        hub = RoomHub(wall_clock=wall)
        generation = hub.register(1, {'name': 'One'})
        with self.assertRaises(RoomError) as too_early:
            hub.enqueue_rank(1, generation)
        self.assertEqual(too_early.exception.code, 'rank_closed')
        wall.return_value = opens
        hub.enqueue_rank(1, generation)
        self.assertTrue(hub.snapshot(1, generation)['queue']['active'])
        self.assertTrue(ranked_matches.is_open(closes - 1))
        wall.return_value = closes
        self.assertEqual(hub.claim_rank_groups(1, generation), [])
        self.assertFalse(hub.snapshot(1, generation)['queue']['active'])
        self.assertIn('rank_closed', {event['kind'] for event in hub.drain(1, generation)})

    def test_season_honor_tiers_are_idempotent_and_exclude_bots(self):
        at = lambda month: int(datetime(2027, month, 1, tzinfo=ranked_matches.SERVER_ZONE).timestamp())
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            for statement in ranked_matches.DDL:
                db.execute(statement)
            db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('INSERT INTO rank_seasons VALUES(?,?,?)', (11, at(1), at(2)))
            db.executemany(
                'INSERT INTO rank_entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ((11, f'player:{pid}', pid, pid, 0, 0, 2000 - pid, 1, 1, 0, 0, 0, '{}')
                 for pid in range(1, 252)),
            )
            db.execute(
                'INSERT INTO rank_entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (11, 'bot:1:1', 300, 1, 1, 1, 2500, 1, 1, 0, 0, 0, '{}'),
            )
            self.assertEqual(ranked_matches.maintain(db, at(2)), 12)
            self.assertEqual(ranked_matches.maintain(db, at(2)), 12)
            for profile, honor in ((10, 11001), (11, 11002), (50, 11002), (51, 11003),
                                   (100, 11003), (101, 11004), (250, 11004)):
                self.assertEqual(achievements.honors(db, profile), {honor: at(2)})
            self.assertEqual(achievements.honors(db, 251), {})
            self.assertEqual(achievements.honors(db, 300), {})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM rank_season_honors').fetchone()[0], 250)

    def test_ranked_pairs_the_closest_eligible_ratings(self):
        wall = datetime(2026, 12, 2, 12, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        clock = Mock(return_value=100.0)
        hub = RoomHub(clock=clock, wall_clock=lambda: wall)
        for profile, rating in ((1, 1000), (2, 1900), (3, 1005), (4, 1905)):
            generation = hub.register(profile, {}, {'state': {'elo': rating}})
            hub.enqueue_rank(profile, generation)
        self.assertEqual([group['account_ids'] for group in hub.claim_rank_groups()],
                         [[1, 3], [2, 4]])

    def test_ranked_window_widens_then_uses_solo_fallback(self):
        wall = datetime(2026, 12, 2, 12, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        clock = Mock(return_value=100.0)
        hub = RoomHub(clock=clock, wall_clock=lambda: wall)
        for profile, rating in ((1, 1000), (2, 1085), (3, 1900), (4, 2101)):
            generation = hub.register(profile, {}, {'state': {'elo': rating}})
            hub.enqueue_rank(profile, generation)
        self.assertEqual(hub.claim_rank_groups(), [])
        clock.return_value = 101.0
        self.assertEqual([group['account_ids'] for group in hub.claim_rank_groups()], [[1, 2]])
        clock.return_value = 114.999
        self.assertEqual(hub.claim_rank_groups(), [])
        clock.return_value = 115.0
        groups = hub.claim_rank_groups()
        self.assertEqual([group['account_ids'] for group in groups], [[3], [4]])
        self.assertTrue(all(group['solo'] for group in groups))

    def test_ranked_prefers_a_late_human_arrival_at_the_gap_cap(self):
        wall = datetime(2026, 12, 2, 12, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        clock = Mock(return_value=100.0)
        hub = RoomHub(clock=clock, wall_clock=lambda: wall)
        home = hub.register(1, {}, {'state': {'elo': 1200}})
        hub.enqueue_rank(1, home)
        clock.return_value = 112.0
        away = hub.register(2, {}, {'state': {'elo': 1400}})
        hub.enqueue_rank(2, away)
        self.assertEqual(hub.claim_rank_groups(1, home), [])
        clock.return_value = 115.0
        group, = hub.claim_rank_groups(1, home)
        self.assertEqual(group['account_ids'], [1, 2])
        self.assertFalse(group['solo'])

    def test_ranked_room_freezes_one_policy_for_both_camps(self):
        wall = datetime(2026, 12, 2, 12, tzinfo=ranked_matches.SERVER_ZONE).timestamp()
        hub = RoomHub(wall_clock=lambda: wall)
        home = hub.register(1, {}, {'state': {'elo': 1599}})
        away = hub.register(2, {}, {'state': {'elo': 1600}})
        hub.enqueue_rank(1, home)
        hub.enqueue_rank(2, away)
        group, = hub.claim_rank_groups()
        room = hub.create_ranked(group['reservation_id'], {'map_id': 19, 'mode': 3})
        self.assertEqual(room['bot_ai_camps'], {'1': 'elite_v1', '2': 'elite_v1'})
        self.assertEqual(ranked_matches.bot_policies_for_ratings([1600, 1599]), room['bot_ai_camps'])
        self.assertEqual(ranked_matches.bot_policies_for_ratings([1599, 1601]),
                         {'1': 'elite_v2', '2': 'elite_v2'})
        self.assertEqual(ranked_matches.bot_policies_for_ratings([1600]),
                         {'1': 'elite_v2', '2': 'elite_v2'})

    def test_room_exit_respects_start_claim(self):
        hub = RoomHub()
        home = hub.register(1, {})
        away = hub.register(2, {})
        room_id = hub.create(1, home, {'map_id': 19, 'mode': 3})['room_id']
        hub.join(2, away, str(room_id), 2)
        hub.command(2, away, dict(v=1, request_id='ready', action='ready', ready=True))
        hub.begin_selection(1, home)
        self.assertEqual(hub.detach_before_battle(2, away), 'detached')
        self.assertIsNone(hub.room_for(2, away))
        self.assertEqual(hub.room_for(1, home)['phase'], 'waiting')

        hub.join(2, away, str(room_id), 2)
        hub.command(2, away, dict(v=1, request_id='ready2', action='ready', ready=True))
        hub.begin_selection(1, home)
        hub.lock(1, home)
        hub.lock(2, away)
        claim, = hub.claim_selection_starts(1, home)
        self.assertEqual(hub.detach_before_battle(2, away), 'starting')
        hub.start_battle(room_id, claim['claim_id'])
        self.assertEqual(hub.detach_before_battle(2, away), 'battle')
        self.assertEqual(hub.room_for(2, away)['phase'], 'battle')

    def test_ranked_season_migrates_in_place_then_rolls_at_vietnam_month_boundaries(self):
        def at(year, month, day):
            return int(datetime(year, month, day, tzinfo=ranked_matches.SERVER_ZONE).timestamp())

        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            for statement in ranked_matches.DDL:
                db.execute(statement)
            db.execute('INSERT INTO rank_seasons VALUES(?,?,?)', (3, at(2026, 11, 25), at(2026, 12, 9)))
            db.execute(
                'INSERT INTO rank_entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (3, 'player:1', 1, 1, 0, 0, 1250, 10, 10, 0, 0, 0, '{}'),
            )
            self.assertEqual(ranked_matches.maintain(db, at(2026, 12, 2)), 3)
            january = at(2027, 1, 1)
            self.assertEqual(ranked_matches.latest_season(db)['ends_at'], january)
            self.assertEqual(ranked_matches.maintain(db, january - 1), 3)
            self.assertEqual(ranked_matches.maintain(db, january), 4)
            self.assertEqual(ranked_matches.latest_season(db)['starts_at'], january)
            self.assertEqual(db.execute('SELECT * FROM rank_season_honors').fetchone()[:], (1, 10021, january))
            self.assertEqual(ranked_matches.latest_season(db)['ends_at'], at(2027, 2, 1))
            self.assertEqual(db.execute('SELECT season_id,rating FROM rank_entries').fetchone()[:], (3, 1250))
            march = at(2027, 3, 1)
            self.assertEqual(ranked_matches.maintain(db, march - 1), 5)
            self.assertEqual(ranked_matches.latest_season(db)['ends_at'], march)
            self.assertEqual(ranked_matches.maintain(db, at(2027, 5, 1)), 8)
            self.assertEqual([row[:] for row in db.execute('SELECT * FROM rank_seasons ORDER BY id')], [
                (7, at(2027, 4, 1), at(2027, 5, 1)), (8, at(2027, 5, 1), at(2027, 6, 1)),
            ])

    def test_public_rank_ignores_bots_and_profiles_without_a_result(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE worlds(profile_id INTEGER, state TEXT)')
            season = ranked_matches.maintain(db)
            for key, ident, bot, points, played in (
                ('player:1', 1, 0, 1250, 3), ('player:2', 2, 0, 1200, 3),
                ('bot:2:3', 3, 1, 1400, 5), ('player:4', 4, 0, 1000, 0),
            ):
                db.execute(
                    'INSERT INTO rank_entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (season, key, ident, 2 if bot else ident, bot, 3 if bot else 0,
                     points, played, played, 0, 0, 0, json.dumps({'char_oid': ident})),
                )
            ranks = ranked_matches.rank_list(db, season)
            self.assertEqual([(row['char_oid'], row['char_rank']) for row in ranks], [(1, 1), (2, 2)])
            self.assertEqual(ranked_matches.status(db, 2)['rank'], 2)
            self.assertEqual(ranked_matches.status(db, 4)['rank'], 0)

    def test_server_first_honor_is_atomic_unique_and_equip_requires_ownership(self):
        tank = {'id': 1052, 'type': 4, 'check_type': 36, 'check_id': 10000003,
                'target': 6, 'honor': 10108}
        retired = dict(tank, id=1505, target=5, honor=10106)
        pid, other = 12, 13
        with closing(sqlite3.connect(':memory:')) as db, patch.object(achievements, 'catalog', return_value=(tank, retired)), patch.object(achievements, '_seed_historical'):
            db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE worlds(profile_id INTEGER PRIMARY KEY, state TEXT)')
            db.execute('INSERT INTO worlds VALUES (?,?)', (pid, '{}'))
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            achievements.claim_tank_firsts(db, other, tank['check_id'], 6)
            db.rollback()
            db.execute('BEGIN IMMEDIATE')
            self.assertEqual(achievements.claim_tank_firsts(db, pid, tank['check_id'], 5), [])
            [(message, payload)] = achievements.claim_tank_firsts(db, pid, tank['check_id'], 6)
            self.assertEqual(message, 1029)
            count, honor, stamp, op = struct.unpack('<HIII', payload)
            self.assertEqual((count, honor, op), (1, 10108, 0))
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            self.assertEqual(achievements.claim_tank_firsts(db, other, tank['check_id'], 6), [])
            db.commit()
            self.assertEqual(achievements.honors(db, other), {})
            self.assertEqual(achievements.honors(db, pid), {10108: stamp})
            with storage.for_profile(pid):
                state = {}
                self.assertEqual(godot_protocol.apply(state, 429, struct.pack('<4I', 10109, 0, 0, 0), db), [])
                equip = struct.pack('<4I', 10108, 0, 0, 0)
                self.assertEqual(godot_protocol.apply(state, 429, equip, db), [(1028, equip)])
                saved = json.loads(db.execute('SELECT state FROM worlds WHERE profile_id=?', (pid,)).fetchone()[0])
                self.assertEqual(achievements.worn_slots(achievements.honors(db, pid), saved), [10108, 0, 0, 0])

    def test_recover_existing_level_six_firsts_ignores_seed_copies_and_preserves_winners(self):
        base = dict(type=4, check_type=36, target=6)
        rows = tuple(dict(base, id=i, honor=100 + i, check_id=i) for i in range(1, 5))
        with closing(sqlite3.connect(':memory:')) as db, patch.object(achievements, 'catalog', return_value=rows), patch.object(achievements, '_seed_historical'):
            db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE garage(profile_id INTEGER, uuid TEXT, tank_id INTEGER, data TEXT)')
            storage.save_setting(db, 'character_seed_v1', {'tanks': [
                {'tank_id': 1, 'level': 6}, {'tank_id': 2, 'level': 5}, {'tank_id': 4, 'level': 6},
            ]})
            db.executemany('INSERT INTO garage VALUES(?,?,?,?)', [
                (10, 'char-10-tank-1', 1, '{"level":6}'),
                (11, 'mail-tank-player', 1, '{"level":6}'),
                (10, 'char-10-tank-2', 2, '{"level":6}'),
                (11, 'mail-tank-rival', 2, '{"level":6}'),
                (11, 'mail-tank-rented', 3, '{"level":6,"cont_type":1}'),
                (10, 'char-10-tank-4', 4, '{"level":6}'),
            ])
            achievements.claim_tank_firsts(db, 12, 4, 6)
            achievements.recover_level_six_firsts(db)
            achievements.recover_level_six_firsts(db)
            self.assertEqual(list(achievements.honors(db, 11)), [101])
            self.assertEqual(achievements.honors(db, 10), {})
            self.assertEqual(list(achievements.honors(db, 12)), [104])
            self.assertEqual(achievements.claim_tank_firsts(db, 13, 2, 6), [])
            self.assertTrue(achievements.claim_tank_firsts(db, 13, 3, 6))

    def test_original_honor_art_takes_precedence_over_the_badge_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            originals = root / 'a/l/hn'
            originals.mkdir(parents=True)
            native = originals / 'TK01.webp'
            native.touch()
            fallback = originals / '_missing.webp'
            fallback.touch()
            for prefix in ('a', 'av/0000000000000000'):
                self.assertEqual(godot_api.resolve_asset(f'/godot/{prefix}/l/hn/TK01.webp', root), (200, native))
                self.assertEqual(godot_api.resolve_asset(f'/godot/{prefix}/l/hn/TANK20.webp', root), (200, fallback))
            self.assertEqual(godot_api.resolve_asset('/godot/a/l/hn/subdir/TANK20.webp', root), (404, None))

    def test_godot_map_drop_preview_preserves_stage_and_slot_order(self):
        handler = Mock(path='/api/pve/map-drops')
        rows = (
            {'nMapId': '201', 'nItemId1': '3800001', 'nItemId2': '0', 'nItemId4': '8000006'},
            {'nMapId': '5301', 'nItemId1': '3300007', 'nItemId6': '3300201'},
        )
        with patch.object(storage, 'template_rows', return_value=rows) as templates:
            self.assertTrue(godot_api.handle_get(handler, None))
        templates.assert_called_once_with('MapDropTemplate_table.xml')
        handler._json.assert_called_once_with(200, {'maps': {
            201: [3800001, 8000006], 5301: [3300007, 3300201],
        }})

    def test_battle_input_only_dispatches_to_an_entered_arena(self):
        packets = [(1708, b'settled')]
        arena = SimpleNamespace(pk={'finished': True}, handle=Mock(return_value=packets))
        state = {'char_id': 2, 'battle': {'entered': False, 'actions': arena}}
        self.assertIsNone(gate_battle.apply_input(state, 501, b''))
        arena.handle.assert_not_called()
        state['battle']['entered'] = True
        self.assertEqual(gate_battle.apply_input(state, 501, b''), (arena, packets))

    def test_shared_worker_shutdown_rejects_inflight_admission(self):
        service = BattleService()
        checked = threading.Event()
        resume = threading.Event()
        results = []

        def ensure():
            checked.set()
            resume.wait(2)

        def call():
            try:
                service._call('status', 1)
            except RuntimeError as exc:
                results.append(exc)

        with patch.object(service, '_ensure', side_effect=ensure):
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            try:
                self.assertTrue(checked.wait(2))
                service.close()
            finally:
                resume.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertTrue(service._commands.empty())

    def test_guild_registration_failure_and_slow_peer(self):
        profile = 2345
        with patch.object(guild_protocol, '_update_last_seen', side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                guild_protocol.register(profile)
        self.assertNotIn(profile, guild_protocol.online())
        with patch.object(guild_protocol, '_update_last_seen'):
            inbox = guild_protocol.register(profile)
            try:
                guild_protocol.deliver(profile, [(1, b'first')])
                self.assertEqual(guild_protocol.take_notifications(inbox), [(1, b'first')])

                def fill():
                    for _ in range(guild_protocol._MAX_NOTIFICATIONS * 2):
                        guild_protocol.deliver(profile, [(1, b'message')])

                producers = [threading.Thread(target=fill, daemon=True) for _ in range(4)]
                for producer in producers:
                    producer.start()
                for producer in producers:
                    producer.join(2)
                    self.assertFalse(producer.is_alive())
                self.assertEqual(len(inbox), 1)
                with self.assertRaises(ConnectionError):
                    guild_protocol.take_notifications(inbox)
            finally:
                guild_protocol.unregister(profile, inbox)

    def test_local_room_ready_and_cancel_match_native_replies(self):
        state = {'char_id': 25, 'room': {'room_type': 1}}
        unused = Mock()
        send = Mock()
        for op, ready, tag in ((2, 1, 'READY'), (3, 0, 'CANCEL')):
            self.assertTrue(gate_rooms.apply_operation(
                state, 602, bytes([op]), send=send, send_actions=unused, addr=None,
                set_timeout=unused, checkpoint=unused, clear_match_selection=unused,
                retire_finished_solo_pve=unused, send_selection=unused,
            ))
            self.assertEqual(state['room']['ready'], ready)
            send.assert_called_with(native_protocol.frame(1701, struct.pack('<BII', op, 25, 25)),
                                    'GATE-ROOM-OP-' + tag)
        unused.assert_not_called()

    def test_shared_rooms_hide_enemy_picks_and_wait_for_both_locks(self):
        clock = Mock(return_value=100.0)
        hub = RoomHub(clock=clock, code_factory=lambda: 654321)
        home, away = 25, 26
        host = hub.register(home, {'tank_id': 10000001})
        guest = hub.register(away, {'tank_id': 10000019})
        hub.create(home, host, {'map_id': 19, 'mode': 3, 'password': 123456})
        with self.assertRaisesRegex(RoomError, 'Mật mã'):
            hub.join(away, guest, '654321', 2)
        hub.join(away, guest, '654321', 2, password=123456)
        self.assertTrue(hub.command(away, guest, {
            'v': 1, 'request_id': 'ready', 'action': 'ready', 'ready': True,
        })['ok'])
        room = hub.begin_selection(home, host)
        hub.select(away, guest, public={'tank_id': 10000020})
        for profile, generation, own_tank in ((home, host, 10000001), (away, guest, 10000020)):
            seats = hub.snapshot(profile, generation)['room']['seats']
            self.assertEqual(next(s['tank_id'] for s in seats if s['account_id'] == profile), own_tank)
            self.assertEqual(next(s['tank_id'] for s in seats if s['account_id'] not in (0, profile)), 0)
        hub.lock(away, guest)
        self.assertFalse(hub.selection_done(room['room_id']))
        hub.lock(home, host)
        self.assertTrue(hub.selection_done(room['room_id']))
        self.assertEqual(hub.start_battle(room['room_id'])['members'][1]['public']['tank_id'], 10000020)

    def test_large_online_list_can_be_paged_on_the_wire(self):
        hub = RoomHub()
        generation = hub.register(1, {'name': 'Host'})
        for profile in range(2, 551):
            hub.register(profile, {'name': '🚜' * 80 if profile < 550 else 'Last player'})
        players = []
        snapshot = hub.snapshot(1, generation)
        for page in range(10):
            reply = json.loads(encode_reply(snapshot)[2:])
            players.extend(row['account_id'] for row in reply['online'])
            cursor = reply.get('online_next')
            if cursor is None:
                break
            self.assertEqual(cursor, players[-1])
            snapshot = hub.command(1, generation, dict(v=1, request_id=f'page-{page}',
                                                        action='online', after=cursor))
        self.assertEqual(players, list(range(1, 551)))
        self.assertEqual(hub.invite_target(1, generation, 'Last player'), 550)

    def test_failed_periodic_checkpoint_batch_retries_each_room(self):
        service = BattleService()
        rooms = [SimpleNamespace(room_id=idx, arena=SimpleNamespace(pk={'finished': False}),
                                 error='', dirty=True) for idx in (1, 2)]
        attempts = []

        def persist(matches):
            room_ids = tuple(match.room_id for match in matches)
            attempts.append(room_ids)
            if 2 in room_ids:
                raise OSError('fixture failure')

        with (patch.object(service, '_persist_many', side_effect=persist),
              patch.object(service, '_publish_checkpoint') as publish,
              patch.object(service, '_publish_status'), patch('multiplayer_battle.log.exception')):
            service._checkpoint_rooms(rooms)
        self.assertEqual(attempts, [(1, 2), (1,), (2,)])
        publish.assert_called_once_with(rooms[0])
        self.assertEqual(rooms[1].error, 'fixture failure')

    def test_native_request_padding_accepts_only_the_wire_shapes(self):
        for size, padding in ((4, 6), (5, 5), (16, 2)):
            body = bytes([1]) * size
            self.assertEqual(native_protocol.unpad_request(body, size), body)
            self.assertEqual(native_protocol.unpad_request(body + bytes(padding), size), body)
            with self.assertRaises(ValueError):
                native_protocol.unpad_request(body + bytes(padding - 1), size)
            with self.assertRaises(ValueError):
                native_protocol.unpad_request(body + bytes(padding - 1) + b'\x01', size)

    def test_native_host_can_change_a_shared_map_with_human_guests(self):
        hub = RoomHub(code_factory=lambda: 654321)
        host, guest = (MultiplayerGate(Mock(), {'char_id': profile}, None, None, Mock(), hub=hub)
                       for profile in (25, 26))
        for gate in (host, guest):
            gate.generation = hub.register(gate.profile, {})
            gate.poll = Mock()
        hub.create(host.profile, host.generation, {'map_id': 19, 'mode': 3})
        hub.join(guest.profile, guest.generation, '654321', 2)
        hub.command(guest.profile, guest.generation, {
            'v': 1, 'request_id': 'ready', 'action': 'ready', 'ready': True,
        })
        payload = struct.pack('<I', 4) + bytes(6)
        guest.handle(603, payload)
        self.assertEqual(host._room()['map_id'], 19)
        host.handle(603, payload)
        room = guest._room()
        self.assertEqual((room['map_id'], room['room_type'], room['human_count']), (4, 2, 2))
        self.assertFalse(next(s['ready'] for s in room['seats'] if s['account_id'] == guest.profile))

    def test_tcp_setup_failure_closes_the_client_socket(self):
        conn = Mock()
        conn.setsockopt.side_effect = OSError('socket setup failed')
        with patch.object(sixcube_server, '_record_error') as report:
            sixcube_server._client_handler(conn, None)
        conn.close.assert_called_once_with()
        self.assertIsInstance(report.call_args.args[2], OSError)

    def test_native_startup_failure_signals_waiting_launcher(self):
        ready = threading.Event()
        errors = []
        failure = OSError('startup failed')
        with (patch.object(sixcube_server, '_serve', side_effect=failure),
              patch.object(sixcube_server.log, 'exception')):
            sixcube_server._serve_checked('127.0.0.1', ready, errors)
        self.assertTrue(ready.is_set())
        self.assertEqual(errors, [failure])

    def test_common_cast_gate_keeps_slot_and_cooldown_boundaries(self):
        tank = SimpleNamespace(
            blocked=Mock(return_value=False),
            skill_sealed=Mock(return_value=False),
            cooldowns={1: 101},
        )
        self.assertTrue(TankActions.cast_blocked(tank, 10, 100, (1,)))
        tank.blocked.assert_not_called()
        self.assertTrue(TankActions.cast_blocked(tank, 1, 100, (1,)))
        self.assertFalse(TankActions.cast_blocked(tank, 1, 101, (1,)))
        tank.skill_sealed.return_value = True
        self.assertTrue(TankActions.cast_blocked(tank, 1, 102, (1,)))

    def test_hikari_blocks_amplified_healing_until_mark_expires(self):
        end = 1500
        expiry = {382213: end}
        tank = SimpleNamespace(
            alive=True,
            in_stasis=lambda: False,
            has_buff=lambda template, now: now < expiry.get(template, 0),
            attr_bonus=lambda _, now: Decimal('.5') - int(now < end),
            hp=Decimal(200),
            max_hp=Decimal(500),
            commit_hp=Mock(return_value=[]),
        )

        self.assertEqual(TankActions.restore_hp(tank, 100, end - 1), [])
        tank.commit_hp.assert_not_called()
        TankActions.restore_hp(tank, 100, end)
        tank.commit_hp.assert_called_once_with(Decimal(350), end)

    def test_repair_box_switches_to_waiting_tank_after_external_heal(self):
        target = SimpleNamespace(id=1, generation=0, alive=True, info={}, camp=1,
                                 hp=100, max_hp=100, in_stasis=lambda: False,
                                 position_at=lambda now: (0, 0))
        waiting = SimpleNamespace(id=2, alive=True, info={}, camp=1,
                                  hp=50, max_hp=100, in_stasis=lambda: False,
                                  position_at=lambda now: (0, 0))
        box = SimpleNamespace(info={'map_object': True, 'npc_template': 1},
                              alive=True, camp=1, repair_box=True,
                              repair={'target': target.id, 'generation': target.generation},
                              cancel_repair=Mock(return_value=[]),
                              start_repair=Mock(return_value=[]))
        arena = SimpleNamespace(actors={1: target, 2: waiting, 3: box}, pk={})

        with patch.object(map_objects, 'repair_contact', return_value=True):
            map_objects.tick(arena, 150)

        box.cancel_repair.assert_called_once_with(150)
        box.start_repair.assert_called_once_with(waiting, 150)

    def test_pve_spawn_queue_keeps_future_and_new_events_in_order(self):
        future = {'spawn_due_at': 2}
        followup = {'spawn_due_at': 0}
        due = {'spawn_due_at': 1}
        arena = SimpleNamespace(pk={'pve': {'spawns': [due, future]}})

        def spawn(owner, event, now):
            self.assertIs(event, due)
            self.assertEqual(now, 1)
            owner.pk['pve']['spawns'].append(followup)
            return [(1, b'first'), (2, b'second')]

        self.assertEqual(spawn_due(arena, 1, spawn), [(1, b'first'), (2, b'second')])
        self.assertEqual(arena.pk['pve']['spawns'], [followup, future])

    def test_pve_entry_rolls_back_stamina_if_battle_save_fails(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        _seed_pve_db(db)
        db.execute("CREATE TRIGGER reject_save BEFORE UPDATE ON worlds BEGIN SELECT RAISE(ABORT, 'failed'); END")
        state = {'battle': {'pve_run': 'new'}}
        with self.assertRaises(sqlite3.IntegrityError):
            world_checkpoint.save(state, None, None, db, selection_deadline=None,
                                  pending_pve_sync=[], pve_entry_map=204)
        self.assertEqual(pve_stamina.snapshot(db)['thew'], 9)
        self.assertEqual(db.execute('SELECT state FROM worlds').fetchone()[0], '{}')
        self.assertFalse(db.in_transaction)

    def test_competing_pve_entries_commit_one_debit_and_one_battle(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / 'pve.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            _seed_pve_db(db)

        gate = threading.Barrier(2, timeout=2)
        results = {}

        def enter(run):
            with closing(sqlite3.connect(path, timeout=2)) as db:
                pve_stamina.check_map(db, 204)
                gate.wait()
                try:
                    results[run] = world_checkpoint.save(
                        {'battle': {'pve_run': run}}, None, None, db,
                        selection_deadline=None, pending_pve_sync=[], pve_entry_map=204,
                    )
                except ValueError:
                    results[run] = None

        callers = [threading.Thread(target=enter, args=(run,), daemon=True) for run in ('first', 'second')]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(3)
            self.assertFalse(caller.is_alive())
        self.assertEqual(len(results), 2)
        [(winner, (mid, payload))] = [(run, result) for run, result in results.items() if result]
        self.assertEqual((mid, struct.unpack('<iii', payload)), (pve_stamina.NOTIFY, (4, 0, 0)))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(pve_stamina.snapshot(db)['thew'], 4)
            self.assertEqual(json.loads(db.execute('SELECT state FROM worlds').fetchone()[0])['battle'],
                             {'pve_run': winner})

    def test_pve_settlement_replay_preserves_hard_clear_and_reward(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
        arena = SimpleNamespace(geometry=SimpleNamespace(id=211), pk={'finished': True, 'winner': 1})
        state = {'battle': {'pve_run': 'hard-211', 'pve_reward': {'version': 3}}}
        with (patch('pve_balance.frozen_profile', return_value={'difficulty': 1}),
              patch('pve_rules.evaluation', return_value=(3,)),
              patch.object(pve_progress, 'deliver', return_value=[]) as deliver):
            db.execute('BEGIN IMMEDIATE')
            [(opcode, body)] = pve_progress.complete(db, state, arena)
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            self.assertEqual(pve_progress.complete(db, state, arena), [])
            db.commit()
        progress = pve_progress.profile(db)
        self.assertEqual(opcode, 1304)
        self.assertEqual(body, pve_progress.city_body(progress))
        self.assertEqual(progress['hard_maps']['211'], {'clears': 1, 'best_grade': 3})
        self.assertEqual(progress['maps'], {})
        self.assertEqual(progress['pending_v3'], 1)
        deliver.assert_called_once()

    def test_confirmation_decoders_keep_strict_wire_validation(self):
        status = b'{"v":1,"request_id":"r","action":"status","operation_id":"o"}'
        for feature in (economy_actions, normal_shop):
            with self.subTest(feature=feature.__name__):
                self.assertEqual(feature.decode_request(_wire(status)), json.loads(status))
                for malformed in (
                    b'',
                    _wire(status) + b'x',
                    _wire(status.replace(b'"v":1', b'"v":1,"v":1')),
                    _wire(status.replace(b'"v":1', b'"v":NaN')),
                    _wire(status.replace(b'"v":1', b'"v":true')),
                    _wire(b'\xff'),
                ):
                    with self.assertRaises(RewardError):
                        feature.decode_request(malformed)

    def test_normal_shop_purchase_retry_debits_and_grants_once(self):
        with tempfile.TemporaryDirectory(prefix='bb-shop-') as temp:
            path = Path(temp) / 'shop.sqlite3'
            source_uri = f'{storage.DEFAULT_DATABASE.as_uri()}?mode=ro'
            with closing(sqlite3.connect(source_uri, uri=True)) as source, closing(sqlite3.connect(path)) as target:
                source.backup(target)
            with (patch.dict(os.environ, {'BB_DATABASE': str(path)}),
                  storage.for_profile(storage.PROFILE_ID), storage.connection() as db, closing(db)):
                offer = next(row for row in normal_shop.catalog()['offers'] if row['goodsId'] == 950000256)
                payment = offer['payments'][0]
                coin, price = payment['coinType'], payment['price']
                wallet_slot = normal_shop.COINS[coin][1]
                token = b'normal-shop-test'
                state = dict(char_id=storage.profile_id(), tank_id=10000019)

                def request(unit, count):
                    return struct.pack('<iIIiiHIi', 1, offer['goodsId'], coin, unit, count, 1,
                                       coin, unit * count) + token

                def quantity():
                    return sum(item['count'] for item in inventory.load(db).get(str(offer['containerType']), [])
                               if item['template_id'] == offer['itemId'])

                before = cosmetic_shop.snapshot(db)['currency'][wallet_slot]
                items_before = quantity()
                operation_id = 'c250-' + token.hex()

                for body in (request(price + 1, 1), request(price, offer['maxCount'] + 1)):
                    packets, error = normal_shop.apply_c250(state, body, db)
                    self.assertIsNotNone(error)
                    self.assertEqual(packets[0][0], 1042)
                    self.assertEqual(packets[0][1][:17], token + b'\x00')
                    self.assertIsNone(normal_shop._receipt(db, operation_id))

                body = request(price, 1)
                packets, error = normal_shop.apply_c250(state, body + b'\x01', db)
                self.assertIsNotNone(error)
                self.assertEqual(packets[0][0], 1042)
                self.assertIsNone(normal_shop._receipt(db, operation_id))
                with patch.object(normal_shop, '_validate_packets', side_effect=struct.error('frame too large')):
                    packets, error = normal_shop.apply_c250(state, body, db)
                self.assertIsNotNone(error)
                self.assertIsNone(normal_shop._receipt(db, operation_id))
                self.assertEqual(cosmetic_shop.snapshot(db)['currency'][wallet_slot], before)
                self.assertEqual(quantity(), items_before)

                for purchase in (body, body + b'\x01', body):
                    packets, error = normal_shop.apply_c250(state, purchase, db)
                    self.assertIsNone(error)
                    self.assertEqual(packets[-1], (1041, struct.pack('<iI', 1, offer['goodsId']) + token))
                    self.assertEqual(cosmetic_shop.snapshot(db)['currency'][wallet_slot], before - price)
                    self.assertEqual(quantity(), items_before + payment['quantity'])
                self.assertEqual(normal_shop._receipt(db, operation_id)['quote']['total_price'], price)

                packets, error = normal_shop.apply_c250(state, request(price, 2), db)
                self.assertIsNotNone(error)
                self.assertEqual(packets[0][0], 1042)
                self.assertEqual(cosmetic_shop.snapshot(db)['currency'][wallet_slot], before - price)

    def test_frame_serialization_and_preflight_share_limits(self):
        body = native_protocol.pstr('Tiếng Việt')
        self.assertEqual(body, _wire('Tiếng Việt'.encode('utf-8')))
        packet = (153, body)
        wire = struct.pack('<HHI', 8 + len(body), 153, 0) + body
        native_protocol.validate_packets([packet])
        self.assertEqual(native_protocol.frame_packets([packet]), wire)
        buffer = bytearray(wire + wire[:4])
        self.assertEqual(native_protocol.pop_frames(buffer), [wire])
        self.assertEqual(buffer, wire[:4])
        for invalid in ((65536, b''), (153, bytes(65528))):
            with self.assertRaises(struct.error):
                native_protocol.validate_packets([invalid])
            with self.assertRaises(struct.error):
                native_protocol.frame(*invalid)

    def test_profile_settings_preserve_legacy_keys_and_caller_rollback(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute("INSERT INTO settings VALUES ('quests', '{}')")
        db.commit()
        with storage.for_profile(storage.PROFILE_ID):
            self.assertEqual(storage.read_setting(db, 'quests'), '{}')
        with storage.for_profile(storage.PROFILE_ID + 1):
            self.assertIsNone(storage.read_setting(db, 'quests'))
            storage.save_setting(db, 'quests', {'reward': 'xu vàng'})
            self.assertEqual(storage.read_setting(db, 'quests'), '{"reward":"xu vàng"}')
            db.rollback()
            self.assertIsNone(storage.read_setting(db, 'quests'))
        with storage.for_profile(storage.PROFILE_ID):
            self.assertEqual(storage.read_setting(db, 'quests'), '{}')

    def test_inventory_sqlite_failure_does_not_claim_receipt_is_absent(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE settings(name TEXT PRIMARY KEY, value TEXT NOT NULL)')
        intent = {'kind': 'sell', 'items': [
            {'container': 2, 'uuid': 'item', 'template_id': 1, 'count': 1, 'slot_no': 0, 'quantity': 1},
        ]}
        body = _wire(json.dumps(dict(v=1, request_id='r', operation_id='o', action='preview', intent=intent)).encode())
        with patch.object(economy_actions, 'plan', side_effect=sqlite3.OperationalError('write failed')):
            packets, error = economy_actions.apply(
                {'char_id': storage.profile_id()}, body, db, economy_actions.session(),
            )
        self.assertIsNotNone(error)
        self.assertFalse(db.in_transaction)
        [(reply_id, payload)] = packets
        self.assertEqual(reply_id, economy_actions.REPLY)
        self.assertIs(json.loads(payload[2:])['error']['not_committed'], False)
