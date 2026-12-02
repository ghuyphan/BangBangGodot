"""Verify unified match-start intro delay and visible ENTRY_RING (612111) protection."""
import math
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
_tmp = tempfile.mkdtemp(prefix='bb_start_prot_')
shutil.copy(ROOT / 'data' / 'bangbang.sqlite3', Path(_tmp) / 'db.sqlite3')
os.environ['BB_DATABASE'] = str(Path(_tmp) / 'db.sqlite3')

import battle_entry  # noqa: E402
import battle_levels  # noqa: E402
import battle_persistence  # noqa: E402
import battle_runtime  # noqa: E402
from battle_map import BattleMap  # noqa: E402
from battle_participants import for_viewer  # noqa: E402
from combat_data import tank_stats  # noqa: E402
import bot_ai  # noqa: E402
import bot_setup  # noqa: E402
from combat_protocol import scene, skill_event  # noqa: E402
import death_mode  # noqa: E402
import pve_catalog  # noqa: E402


def _decode_1558(packets):
    return [
        struct.unpack('<IIIBII', body)
        for mid, body in packets
        if mid == 1558
    ]


def _decode_1559(packets):
    return [
        struct.unpack('<II', body)
        for mid, body in packets
        if mid == 1559
    ]


def _make_pk_state(map_id, *, tank_test=False, with_bot=True):
    bots = []
    if with_bot:
        bot = {
            'object_id': 2,
            'acct_id': 20001,
            'name': 'BotTest',
            'side': 'enemies',
            'camp': 2,
            'tank_id': 10000019,
            'tank_level': 1,
            'in_room': True,
        }
        if tank_test:
            bot['test_spawn'] = bot_setup.TEST_DESERT_POSITIONS[0]
        bots.append(bot)
    return {
        'char_id': 1001,
        'name': 'PlayerTest',
        'tank_id': 10000019,
        'tank_level': 1,
        'tank_strength': 0,
        'tank_ext': 0,
        'room': {
            'room_id': 1,
            'map_id': map_id,
            'camp': 1,
            'mode': 1,
            'room_type': 2,
            'tank_test': tank_test,
        },
        'battle': {'scene_id': 77},
        'bots': bots,
    }


def _make_pve_state(map_id=201):
    return {
        'char_id': 1001,
        'name': 'PlayerTest',
        'tank_id': 10000019,
        'tank_level': 1,
        'tank_strength': 0,
        'tank_ext': 0,
        'room': dict(pve_catalog.solo_room(map_id)),
        'battle': {'scene_id': 78, 'pve_run': 'run-1'},
        'bots': [],
    }


def _make_world_boss_state():
    return {
        'char_id': 1001,
        'name': 'PlayerTest',
        'tank_id': 10000019,
        'tank_level': 1,
        'tank_strength': 0,
        'tank_ext': 0,
        'room': {'room_id': 1, 'map_id': 40002, 'camp': 1, 'mode': 1, 'room_type': 7},
        'battle': {'scene_id': 79, 'world_boss': {'hp': 1000000, 'remaining_ms': 1800000}},
        'bots': [],
    }


class MatchStartProtectionTest(unittest.TestCase):
    def test_world_boss_summon_sends_cast_when_minions_spawn(self):
        arena = battle_runtime.BattleArena(_make_world_boss_state(), clock=lambda: 10000, bot_attacks=True)
        now = 14000
        arena.tick(now)
        boss = arena.actors[arena.pk['world_boss']['boss']]
        pos = boss.position_at(now)
        packets = boss._event(now, 'world_boss_summon', (boss.generation,))
        self.assertEqual(packets[0], scene(skills=(skill_event(1020094, pos, pos, owner=boss.id),)))
        self.assertEqual(len(packets), 3)
        self.assertEqual({actor.info['point'] for actor in arena.actors.values()
                          if actor.info.get('summoned')}, {33, 37})

    def test_world_boss_quake_landing_vfx_and_hitbox(self):
        from combat_geometry import actor_contact
        arena = battle_runtime.BattleArena(_make_world_boss_state(), clock=lambda: 10000, bot_attacks=True)
        now = 24000
        arena.tick(now)
        boss = arena.actors[arena.pk['world_boss']['boss']]
        self.assertEqual(boss.contact_radius, 84)

        bpos = boss.position_at(now)
        # Shot passing 70px away from boss center hits the 168x192 boss (radius 84 > 70),
        # while a 72x72 bear minion (radius 36) is missed at 70px.
        self.assertIsNotNone(actor_contact((bpos[0] - 200, bpos[1] + 70), (bpos[0] + 200, bpos[1] + 70), boss, now, now))
        bear = next(a for a in arena.actors.values() if a.info.get('world_boss_npc') and not a.info.get('world_boss_main'))
        mpos = bear.position_at(now)
        self.assertIsNone(actor_contact((mpos[0] - 200, mpos[1] + 70), (mpos[0] + 200, mpos[1] + 70), bear, now, now))

        # Quake landing object 10200932 stays alive for the full 1250ms (30 frames @ 24 FPS).
        ident, _ = boss.add_object(10200931, bpos)
        boss._event(now, 'world_boss_quake', (bpos, ident, boss.generation))
        expire_due = [due for due, _, cb, args in arena.pending
                      if getattr(cb, '__self__', None) is boss and args and args[0] == 'object_expire']
        self.assertIn(now + 1250, expire_due)

    def test_all_pk_bot_maps_except_tank_test_get_intro_and_entry_ring(self):
        # Maps 7, 18, 19, 20 were previously omitted from the 3s intro gate.
        for map_id in (7, 18, 19, 20, 1, 30):
            with self.subTest(map_id=map_id):
                now_ms = [10000]
                state = _make_pk_state(map_id)
                arena = battle_runtime.BattleArena(state, clock=lambda: now_ms[0], bot_attacks=True)

                self.assertEqual(arena.pk['intro_until'], 13000)
                self.assertFalse(arena.input_open(10000))
                self.assertFalse(arena.input_open(12999))
                self.assertTrue(arena.input_open(13000))

                for actor in arena.actors.values():
                    if not actor.info.get('npc_template'):
                        self.assertEqual(actor.pk_safe_until, 15000)
                        self.assertTrue(actor.has_buff(612111, 10000))
                        self.assertTrue(actor.damage_immune('physical', 14999))
                    else:
                        self.assertFalse(actor.has_buff(612111, 10000))

                pkts = battle_entry.entry_packets(state, arena)
                buffs = _decode_1558(pkts)
                lock_tpls = {(obj, tpl, dur) for obj, tpl, _, _, _, dur in buffs if tpl != 612111}
                ring_tpls = {(obj, tpl, dur) for obj, tpl, _, _, _, dur in buffs if tpl == 612111}
                self.assertIn((1, 50353, 3000), lock_tpls)
                self.assertIn((1, 336302, 3000), lock_tpls)
                self.assertIn((1, 4083, 3000), lock_tpls)
                self.assertIn((1, 612111, 5000), ring_tpls)
                self.assertIn((2, 612111, 5000), ring_tpls)

                # Paired resume_packets (multiplayer / reconnect) must not duplicate 612111.
                resumed = _decode_1558(battle_persistence.resume_packets(arena, arena.player))
                self.assertEqual([b for b in resumed if b[1] == 612111], [])

    def test_tank_test_skips_intro_delay_and_protection(self):
        state = _make_pk_state(7, tank_test=True, with_bot=True)
        arena = battle_runtime.BattleArena(state, clock=lambda: 10000, bot_attacks=True)
        self.assertNotIn('intro_until', arena.pk)
        self.assertTrue(arena.input_open(10000))
        self.assertFalse(arena.player.has_buff(612111, 10000))
        self.assertFalse(arena.player.damage_immune('physical', 10000))

    def test_pve_and_world_boss_get_intro_delay_and_non_negative_elapsed(self):
        for name, state in (('pve', _make_pve_state(201)), ('world_boss', _make_world_boss_state())):
            with self.subTest(mode=name):
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, bot_attacks=True)
                self.assertEqual(arena.pk['intro_until'], 13000)
                self.assertFalse(arena.input_open(12999))
                self.assertTrue(arena.input_open(13000))
                self.assertEqual(arena.player.pk_safe_until, 15000)
                self.assertTrue(arena.player.has_buff(612111, 10000))

                pkts = battle_entry.entry_packets(state, arena)
                ring = [b for b in _decode_1558(pkts) if b[1] == 612111]
                self.assertEqual(len(ring), 1)
                self.assertEqual(ring[0][5], 5000)

                # Intro locks drop cleanly at t=13000 via _map_tick, while ring stays until t=15000.
                unlock_pkts = arena.tick(13000)
                removed_ids = {ident for obj, ident in _decode_1559(unlock_pkts) if obj == 1}
                self.assertEqual(len(removed_ids), 3)
                self.assertTrue(arena.player.has_buff(612111, 13000))

                expire_pkts = arena.tick(15000)
                self.assertFalse(arena.player.has_buff(612111, 15000))
                self.assertFalse(arena.player.damage_immune('physical', 15000))
                self.assertTrue(_decode_1559(expire_pkts))

    def test_cast_clears_ring_and_respawn_restores_ring(self):
        now_ms = [10000]
        state = _make_pk_state(19)
        arena = battle_runtime.BattleArena(state, clock=lambda: now_ms[0], bot_attacks=True)

        # Advance to active combat at 13000ms.
        now_ms[0] = 13000
        arena.tick(13000)
        ring_ident = arena.active_buffs[(1, 612111)][0]

        # Player casts slot 0 -> clears pk_safe_until AND emits S1559 removing 612111.
        cast_payload = struct.pack('<IIBhh', arena.scene_id, 0, 0, 600, 600)
        cast_pkts = arena.handle(503, cast_payload)
        self.assertEqual(arena.player.pk_safe_until, 0)
        self.assertFalse(arena.player.has_buff(612111, 13000))
        self.assertIn((1, ring_ident), _decode_1559(cast_pkts))

        # Bot cast via _native_perform also removes bot's 612111 ring.
        bot_ring_ident = arena.active_buffs[(2, 612111)][0]
        bot_pkts = bot_ai._native_perform(arena, arena.bot, 0, arena.player.position, arena.player.id, 13000)
        self.assertEqual(arena.bot.pk_safe_until, 0)
        self.assertFalse(arena.bot.has_buff(612111, 13000))
        self.assertIn((2, bot_ring_ident), _decode_1559(bot_pkts))

        # Respawn grants fresh 2s protection + emits S1558 (612111).
        now_ms[0] = 16000
        arena.player.hp = arena.player.hp * 0
        respawn_pkts = arena.player._respawn(16000, arena.player.generation)
        self.assertEqual(arena.player.pk_safe_until, 18000)
        self.assertTrue(arena.player.has_buff(612111, 16000))
        respawn_rings = [b for b in _decode_1558(respawn_pkts) if b[0] == 1 and b[1] == 612111]
        self.assertEqual(len(respawn_rings), 1)
        self.assertEqual(respawn_rings[0][5], 2000)

    def test_death_mode_reset_round_emits_entry_ring(self):
        now_ms = [10000]
        state = _make_pk_state(30)
        arena = battle_runtime.BattleArena(state, clock=lambda: now_ms[0], bot_attacks=True)
        now_ms[0] = 20000
        pkts = death_mode.reset_round(arena, 20000)
        buffs = _decode_1558(pkts)
        self.assertTrue(any(obj == 1 and tpl == 612111 and dur == 5000 for obj, tpl, _, _, _, dur in buffs))
        self.assertTrue(any(obj == 2 and tpl == 612111 and dur == 5000 for obj, tpl, _, _, _, dur in buffs))



class TankBalanceTest(unittest.TestCase):
    def test_shared_bot_tick_skips_missed_decisions_on_the_same_cadence(self):
        state = _make_pk_state(4)
        arena = battle_runtime.BattleArena(state, clock=lambda: 10000)
        arena.pending.clear()
        arena._shared_tick_until = 13389
        with patch('bot_ai.tick', return_value=[]) as tick:
            arena._pk_tick(13000)
        tick.assert_called_once_with(arena, 13000)
        self.assertEqual([event[0] for event in arena.pending], [13400])

    def test_pvp_tuning_survives_checkpoint_and_round_reset(self):
        clock = lambda: 10000
        state = _make_pk_state(30)
        state['tank_id'] = 10000058  # Medusa
        state['bots'][0]['tank_id'] = 10000038  # Ghost Rider
        arena = battle_runtime.BattleArena(state, clock=clock)
        self.assertEqual(arena.tank_balance_version, 3)
        base_player = tank_stats(state['tank_id'], 1)
        base_bot = tank_stats(state['bots'][0]['tank_id'], 1)
        self.assertGreater(arena.player.hp, int(base_player['iHp']))
        self.assertLess(arena.bot.hp, int(base_bot['iHp']))
        tuned_player = arena.player.stats.copy()

        snapshot = battle_persistence.dump_arena(arena)
        restored = battle_persistence.restore_arena(state, snapshot, clock=clock)
        self.assertEqual(restored.player.stats, tuned_player)
        self.assertEqual(restored.player.hp, arena.player.hp)
        death_mode.reset_round(restored, clock())
        self.assertEqual(restored.player.stats, tuned_player)

        previous = battle_runtime.BattleArena(state, clock=clock, tank_balance_version=1)
        restored = battle_persistence.restore_arena(state, battle_persistence.dump_arena(previous), clock=clock)
        self.assertEqual(restored.tank_balance_version, 1)
        death_mode.reset_round(restored, clock())
        self.assertEqual(int(restored.player.stats['iFireInterv']), 880)
        self.assertEqual(int(arena.player.stats['iFireInterv']), 780)
        self.assertEqual(restored.player.stats, previous.player.stats)
        self.assertEqual(restored.bot.stats, previous.bot.stats)

        legacy = battle_runtime.BattleArena(state, clock=clock, tank_balance_version=0)
        checkpoint = battle_persistence.decode(battle_persistence.dump_arena(legacy))
        checkpoint.pop('tank_balance_version')
        restored = battle_persistence.restore_arena(state, battle_persistence.encode(checkpoint), clock=clock)
        self.assertEqual(restored.player.stats, base_player)
        death_mode.reset_round(restored, clock())
        self.assertEqual(restored.player.stats, base_player)

    def test_base_mode_level_up_rebuilds_tuned_stats(self):
        state = _make_pk_state(12)
        state['tank_id'] = 10000031
        clock = lambda: 10000
        arena = battle_runtime.BattleArena(state, clock=clock)
        cost = int(battle_levels.row(1)['nExp'])
        battle_levels.grant(arena.player, cost, clock())
        self.assertEqual(arena.player.info['battle_level'], 2)
        self.assertEqual(arena.player.max_hp, battle_runtime.D(arena.player.stats['iHp']))
        restored = battle_persistence.restore_arena(state, battle_persistence.dump_arena(arena), clock=clock)
        self.assertEqual(restored.player.stats, arena.player.stats)
        self.assertEqual(restored.player.max_hp, arena.player.max_hp)

    def test_version_two_checkpoint_keeps_captain_stats_after_v3_release(self):
        state = _make_pk_state(30)
        state['tank_id'] = 10000031
        clock = lambda: 10000
        previous = battle_runtime.BattleArena(state, clock=clock, tank_balance_version=2)
        current = battle_runtime.BattleArena(state, clock=clock)
        self.assertGreater(int(current.player.stats['iAttack']), int(previous.player.stats['iAttack']))
        restored = battle_persistence.restore_arena(state, battle_persistence.dump_arena(previous), clock=clock)
        self.assertEqual(restored.tank_balance_version, 2)
        death_mode.reset_round(restored, clock())
        self.assertEqual(restored.player.stats, previous.player.stats)

    def test_ghost_soul_keeps_its_hp_multiplier_with_slower_pvp_hits(self):
        for version, interval in ((0, 300), (1, 500), (2, 500), (3, 500)):
            with self.subTest(version=version):
                state = _make_pk_state(4)
                state['tank_id'] = 10000038
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, tank_balance_version=version)
                actor = arena.player
                actor.commit_hp(0, 13000)
                self.assertEqual(actor.max_hp, battle_runtime.D(actor.stats['iHp']) * battle_runtime.D('1.5'))
                self.assertIn(13000 + interval, [due for due, _, _, args in arena.pending
                                                 if args and args[0] == 'hellfire'])

    def test_dracula_spell_vamp_uses_the_match_rules_version(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000057
        for version, expected in ((0, '.75'), (1, '.75'), (2, '.4875'), (3, '.4875')):
            with self.subTest(version=version):
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, tank_balance_version=version)
                actor = arena.player
                actor.hp = actor.max_hp / 2
                self.assertEqual(actor._spell_vamp(), battle_runtime.D(expected))

    def test_hulk_passive_regeneration_uses_the_match_rules_version(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000034
        for version, expected in ((0, '.06'), (1, '.06'), (2, '.035'), (3, '.035')):
            with self.subTest(version=version):
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, tank_balance_version=version)
                actor = arena.player
                wounded_hp = actor.max_hp / 2
                actor.hp = wounded_hp
                actor._event(14000, 'hulk_regen', (actor.generation,))
                self.assertEqual(actor.hp, wounded_hp + actor.max_hp * battle_runtime.D(expected))

    def test_medusa_curse_window_preserves_the_penetration_penalty_duration(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000058
        for version, window, recharge in ((0, 2000, 8000), (1, 2000, 8000), (2, 3200, 6500), (3, 3200, 6500)):
            with self.subTest(version=version):
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, tank_balance_version=version)
                actor, target = arena.player, arena.bot
                now = 16000
                actor._curse(target, now)
                self.assertEqual(target.active_buffs[(target.id, 333121)][1], now + window)
                self.assertEqual(target.active_buffs[(target.id, 333112)][1], now + 2000)
                self.assertEqual(actor._snake_recharge(), actor.skill_cooldown(recharge))

    def test_medusa_snake_launch_uses_versioned_first_hit_power(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000058
        for version, multiplier in ((0, '1.51'), (2, '1.51'), (3, '1.85')):
            with self.subTest(version=version):
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000, tank_balance_version=version)
                actor, target = arena.player, arena.bot
                actor.position, target.position = (600, 600), (720, 600)
                now = 16000
                with (patch('bot_ai.team_visible', return_value=True),
                      patch.object(actor, 'shoot', return_value=[]) as shoot):
                    actor.cast(1, actor.position, target.position, target.id, now)
                self.assertEqual(shoot.call_args.args[:4], (333201, actor.position, target.position, now))
                self.assertEqual(shoot.call_args.args[4], actor.combat_stat('iEgAtk', now) * battle_runtime.D(multiplier))

    def test_story_and_world_boss_keep_base_stats(self):
        for state in (_make_pve_state(), _make_world_boss_state()):
            with self.subTest(map_id=state['room']['map_id']):
                state['tank_id'] = 10000058
                arena = battle_runtime.BattleArena(state, clock=lambda: 10000)
                self.assertEqual(arena.player.stats, tank_stats(state['tank_id'], 1))


class CombatFormTest(unittest.TestCase):
    def test_ghost_soul_blocks_hp_gain_even_without_healing_buff(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000038
        arena = battle_runtime.BattleArena(state, clock=lambda: 10000)
        actor = arena.player
        now = 13000
        actor.commit_hp(0, now)
        wounded_hp = actor.max_hp / 2
        actor.commit_hp(wounded_hp, now + 201)
        actor.remove_buff(312118, now + 201)

        self.assertEqual(actor.restore_hp(100, now + 202), [])
        self.assertEqual(actor.commit_hp(wounded_hp + 100, now + 202), [])
        self.assertEqual(actor.hp, wounded_hp)
        for stack in range(10):
            actor._ember(now + 300 + stack * 300)
        self.assertIsNone(actor.soul)
        self.assertEqual(actor.hp, actor.max_hp)
        actor.commit_hp(actor.max_hp - 100, now + 3400)
        actor.restore_hp(50, now + 3401)
        self.assertEqual(actor.hp, actor.max_hp - 50)

    def test_son_tinh_space_stone_shot_releases_windup_lock(self):
        state = _make_pk_state(4)
        state['tank_id'] = 10000051
        now = 10000
        arena = battle_runtime.BattleArena(state, clock=lambda: now)
        actor = arena.player
        now += 4000
        x, y = actor.position_at(now)
        arena.handle(503, struct.pack('<IIBhh', actor.scene_id, 0, 2, x + 120, y))
        now += 2700
        arena.tick()
        self.assertEqual(actor.form['phase'], 'active')

        x, y = actor.position_at(now)
        arena.handle(503, struct.pack('<IIBhh', actor.scene_id, 0, 0, x + 200, y))
        self.assertEqual(actor.last_speed, 0)
        now += 100
        packets = arena.tick()
        fires = [struct.unpack_from('<IIhhhhhI', body, 4) for mid, body in packets
                 if mid == 1564 and struct.unpack_from('<HH', body) == (0, 1)]
        self.assertEqual([(shooter, skill) for _, shooter, *_, skill in fires],
                         [(actor.id, 326331)])
        self.assertGreater(actor.last_speed, 0)
        self.assertFalse(actor.has_buff(50353, now))

class NavigationCacheTest(unittest.TestCase):
    def test_bundled_walking_geometry_matches_server(self):
        exporter = ROOT.parent / 'tool' / 'export_map_collision.py'
        result = subprocess.run(
            [sys.executable, str(exporter), '--database', str(Path(_tmp) / 'db.sqlite3'), '--check'],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_server_slide_corrects_only_the_predicting_client(self):
        now = 10000
        arena = battle_runtime.BattleArena(_make_pk_state(4), clock=lambda: now)
        now += 3100
        arena.tick()
        player = arena.player
        start = (564, 1188)
        player.position, player.motion = start, None

        request = struct.pack('<HHBI', *start, 2, player.scene_id)
        packets = arena.handle(501, request)

        self.assertEqual(player.position, (588, 1188))
        [(message, payload)] = for_viewer(packets, player)
        self.assertEqual(message, 1564)
        self.assertEqual(struct.unpack_from('<HIhhhBB', payload),
                         (1, player.id, 588, 1188, player._speed(now), 3, 1))
        self.assertEqual(for_viewer(packets, arena.bot), [])

        now += 500
        request = struct.pack('<HHBI', *player.position, 3, player.scene_id)
        self.assertEqual(arena.handle(501, request), [])
        self.assertEqual(player.position, (612, 1188))

    def test_cached_native_edges_match_walk_end_and_see_destroyed_obstacle(self):
        geometry = BattleMap(4)
        nav = bot_ai.Navigation(geometry)
        rect = next(iter(geometry._walk_objects))
        left, top, right, bottom = rect
        center = (round((left + right) / 2), round((top + bottom) / 2))
        points = [geometry.spawn(1), center, (center[0] - 24, center[1])]
        for start in points:
            for dx, dy in battle_runtime.DIRECTIONS[:8]:
                dest = (start[0] + 24 * dx, start[1] + 24 * dy)
                self.assertEqual(geometry.static_walk_step(start, dest),
                                 geometry.walk_end(start, dest) == dest)

        # Removing object geometry must invalidate a cached rejection.
        start, dest = points[2], center
        self.assertFalse(geometry.static_walk_step(start, dest))
        self.assertGreater(geometry.static_walk_step.cache_info().currsize, 0)
        geometry.remove_objects([rect])
        nav.remove_obstacles([rect])
        self.assertEqual(geometry.static_walk_step.cache_info().currsize, 0)
        self.assertEqual(geometry.static_walk_step(start, dest),
                         geometry.walk_end(start, dest) == dest)

    def test_cover_rebuild_retains_distant_routes_and_recomputes_local_edges(self):
        from map_objects import rebuild_geometry

        arena = battle_runtime.BattleArena(_make_pk_state(4), clock=lambda: 10000)
        arena.navigation = nav = bot_ai.Navigation(arena.geometry)
        cover = next(actor for actor in arena.actors.values() if actor.info.get('map_object'))
        near = tuple(round(value) for value in cover.position)
        far = max((arena.geometry.spawn(camp) for camp in (1, 2)), key=lambda point: math.dist(point, near))
        distant_edges = nav.neighbors(far)
        nav.neighbors(near)
        for hp in (0, cover.max_hp):
            cover.hp = hp
            rebuild_geometry(arena)
            self.assertIs(nav.neighbor_edges[far], distant_edges)
            self.assertNotIn(near, nav.neighbor_edges)
            self.assertEqual(nav.neighbors(near), bot_ai.Navigation(arena.geometry).neighbors(near))


class MapTurretTest(unittest.TestCase):
    def test_turrets_acquire_and_hit_through_map_objects(self):
        for turret_id, position in ((202113129, (1356, 756)), (202113136, (1428, 444))):
            with self.subTest(turret=turret_id):
                arena = battle_runtime.BattleArena(_make_pk_state(12), clock=lambda: 10000)
                turret = arena.actors[turret_id]
                player = arena.player
                player.position, player.motion = position, None
                self.assertIsNotNone(arena.geometry.wall_contact(
                    turret.position, position, exclude=(turret.map_rect,)))

                self.assertTrue(turret.fire_turret(16000))
                packets = arena.tick(16480)
                changes = [struct.unpack('<HIiBI', body) for opcode, body in packets if opcode == 1605]
                self.assertTrue(any(target == player.id and delta < 0 and caster == turret.id
                                    for _, target, delta, _, caster in changes))

    def test_player_shot_reports_actual_turret_hp_loss(self):
        now = 10000
        arena = battle_runtime.BattleArena(_make_pk_state(12), clock=lambda: now)
        turret = arena.actors[202113129]
        player = arena.player
        player.position, player.motion = (1260, 1020), None
        before = math.ceil(turret.hp)

        now = 16000
        arena.handle(510, struct.pack('<Ihhhh', arena.scene_id, *player.position, *turret.position))
        packets = arena.tick(16500)

        delta = math.ceil(turret.hp) - before
        self.assertLess(delta, 0)
        self.assertIn((1605, struct.pack('<HIiBI', 1, turret.id, delta, 0, player.id)), packets)


if __name__ == '__main__':
    unittest.main()
