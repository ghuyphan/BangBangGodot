"""Regression coverage for solo PvE switches, crossings, traps and bombs."""

import json
import math
import os
import random
import sqlite3
import struct
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))

from battle_persistence import dump_arena, restore_arena
from battle_runtime import BattleArena
from combat_protocol import stop_move
from pve_balance import profile_for_room
from pve_catalog import NORMAL_TO_HARD, solo_room
from pve_rules import chapter
from pve_spawn_queue import records
from pve_transport_traps import DIRECTIONS, LANDINGS, RANGE, SOURCES


class PveMapInteractionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workdir = cls.enterClassContext(tempfile.TemporaryDirectory(prefix='bb-pve-maps-'))
        database = Path(workdir) / 'maps.sqlite3'
        source_uri = f'{(ROOT / "data/bangbang.sqlite3").as_uri()}?mode=ro'
        with closing(sqlite3.connect(source_uri, uri=True)) as source:
            with closing(sqlite3.connect(database)) as copy:
                source.backup(copy)
        cls.enterClassContext(patch.dict(os.environ, {'BB_DATABASE': str(database)}))

    def make_arena(self, requested_map):
        room = solo_room(requested_map)
        state = dict(char_id=1001, name='Test', tank_id=10000019, tank_level=1, room=room, bots=[],
                     battle=dict(scene_id=77, pve_run='test', pve_balance=profile_for_room(room)))
        self.now = 10000
        return BattleArena(state, clock=lambda: self.now, rng=random.Random(1))

    def test_switches_activate_on_bullet_impact(self):
        switches = (
            (402, 67, 3, (228, 1788)),
            (403, 61, 4, (1044, 1548)),
            (403, 62, 3, (900, 1548)),
            (403, 63, 2, (756, 1548)),
            (403, 68, 65, (252, 1476)),
            (406, 51, 48, (300, 1068)),
            (703, 146, None, (444, 2700)),
        )
        for map_id, point, door, source in switches:
            for requested in (map_id, NORMAL_TO_HARD[map_id]):
                with self.subTest(map_id=requested, point=point):
                    arena = self.make_arena(requested)
                    self.now = 13000
                    arena.tick()
                    switch = next(a for a in arena.actors.values()
                                  if a.info.get('pve_switch') and a.info['point'] == point)
                    # Isolate the projectile against the installed map geometry.
                    arena.pending.clear()
                    self.now = 15500
                    arena.player.position = source
                    self.assertTrue(arena.geometry.can_walk_to(source))
                    self.assertGreater(math.dist(source, switch.position), 96)
                    arena.handle(510, struct.pack('<Ihhhh', arena.scene_id, *source, *switch.position))
                    self.assertTrue(switch.alive)
                    self.now = 17000
                    arena.tick()
                    self.assertFalse(switch.alive)
                    if door is None:
                        self.assertTrue(arena.pk['pve']['laser_disabled'])
                    else:
                        self.assertIn(door, arena.pk['pve']['open_doors'])

    def test_switches_stay_shot_only_across_checkpoint_resume(self):
        arena = self.make_arena(506)
        self.now = 13000
        arena.tick()
        arena.player.position = (540, 972)
        self.now = 13500
        arena.tick()
        self.assertEqual(arena.pk['pve']['switches'], [])

        saved = dump_arena(arena)
        self.now = 18000
        arena = restore_arena(arena.state, saved, clock=lambda: self.now)
        for instance, source in ((20068, (612, 876)), (20069, (1764, 972)), (20070, (1116, 372))):
            arena.pending.clear()
            switch = arena.actors[(3 << 26) | instance]
            self.assertTrue(switch.alive)
            arena.player.position, arena.player.motion = source, None
            self.now += 1600
            arena.handle(510, struct.pack('<Ihhhh', arena.scene_id, *source, *switch.position))
            self.now += 500
            arena.tick()
            self.assertFalse(switch.alive)
        self.assertEqual(arena.pk['pve']['switches'], [1, 2, 3])
        chapter(arena).tick(arena, self.now)
        self.assertEqual(arena.pk['pve']['stage'], 2)

    def test_corrected_client_layouts_match_server_terrain(self):
        assets = ROOT / 'server/public/godot/a/m'
        for map_id in (31403, 31501, 31502):
            for requested in (map_id, NORMAL_TO_HARD[map_id]):
                with self.subTest(map_id=requested):
                    arena = self.make_arena(requested)
                    geometry = arena.geometry
                    doc = json.loads((assets / str(geometry.id) / 'map.json').read_text())
                    playfield = doc['visual']['playfield']
                    self.assertEqual(playfield['extent'], [geometry.width, geometry.height])
                    terrain = Counter(geometry.movement_walls) - geometry._walk_objects
                    self.assertEqual(Counter(map(tuple, playfield['walls'])), terrain)

    def test_crossing_works_with_original_scenery(self):
        for requested in (501, NORMAL_TO_HARD[501]):
            with self.subTest(map_id=requested):
                arena = self.make_arena(requested)
                self.now = 19000
                ends = chapter(arena).CROSSINGS[501]
                doc = json.loads((ROOT / 'server/public/godot/a/m/501/map.json').read_text())
                self.assertEqual(ends, tuple(map(tuple, doc['visual']['crossings'])))
                for source, dest in (ends, ends[::-1]):
                    self.assertTrue(arena.geometry.can_walk_to(source))
                    arena.player.position = source
                    arena.pk['pve']['crossing_latched'] = False
                    self.assertIn(stop_move(arena.scene_id, arena.player.id, dest),
                                  chapter(arena).crossing(arena, self.now))
                    self.assertEqual(arena.player.position, dest)

    def test_all_audited_trap_lanes_pull_with_original_scenery(self):
        distances = {
            (501, 6): 144, (501, 8): 216, (501, 16): 288,
            (503, 8): 216, (503, 20): 144, (503, 38): 576, (503, 40): 528,
        }
        for (map_id, point), distance in distances.items():
            for requested in (map_id, NORMAL_TO_HARD[map_id]):
                with self.subTest(map_id=requested, point=point):
                    arena = self.make_arena(requested)
                    self.now = 19000
                    arena.pending.clear()
                    key = (map_id, point)
                    template, origin = SOURCES[key]
                    rec = next(r for r in records(arena)
                               if r['point'] == point and template in r['templates'])
                    chapter(arena).spawn(arena, dict(rule=rec['index'], template=template,
                                                     loop=False, remaining=0), self.now)
                    emitter = next(a for a in arena.actors.values() if a.info.get('pve_rule') == rec['index'])
                    direction = DIRECTIONS[template]
                    source = tuple(x + d * distance for x, d in zip(origin, direction))
                    self.assertTrue(arena.geometry.can_walk_to(source))
                    arena.player.position = source
                    aim = tuple(x + d * RANGE for x, d in zip(origin, direction))
                    self.assertTrue(emitter._shot(aim, self.now))
                    self.now = 21000
                    dest = LANDINGS.get(key, origin)
                    self.assertIn(stop_move(arena.scene_id, arena.player.id, dest), arena.tick())
                    self.assertEqual(arena.player.position, dest)

    def test_bomb_arms_from_clear_side_with_scenery_intact(self):
        for requested in (303, NORMAL_TO_HARD[303]):
            with self.subTest(map_id=requested):
                arena = self.make_arena(requested)
                self.now = 13000
                arena.tick()
                bomb = next(h for h in arena.pk['pve']['hazards']
                            if h['template'] == 800 and h['source'] == 5)
                scenery = arena.actors[(3 << 26) | 91]
                self.assertTrue(scenery.alive)
                arena.player.position = (540, 1764)
                self.assertTrue(arena.geometry.can_walk_to(arena.player.position))
                self.now = 13100
                arena.tick()
                self.assertTrue(bomb['active'])
                self.assertFalse(bomb['done'])
                arena.player.position = arena.player.spawn
                self.now = 18200
                arena.tick()
                self.assertTrue(bomb['done'])
                self.assertTrue(all(not arena.actors[(3 << 26) | instance].alive
                                    for instance in (87, 88, 89, 90)))
