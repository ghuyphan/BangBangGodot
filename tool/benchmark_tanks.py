#!/usr/bin/env python3
"""Replay seeded tank duels and full-room combat against a temporary save copy."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from functools import partial
import gc
import gzip
import json
import math
import os
from pathlib import Path
import random
import sqlite3
import struct
import sys
import tempfile
import time
import traceback

GAME = Path(__file__).resolve().parents[1] / 'bangbangclient'
sys.path.insert(0, str(GAME / 'server'))

CLOCK_START = 100_000
FRAME_MS = 20
SLOTS = (0, 1, 2, 10)


class Clock:
    now = CLOCK_START

    def __call__(self):
        return self.now


def arena_for(roster, level, map_id, seed, policy, *, scripted=False, balance_version=None):
    from battle_runtime import BattleArena
    from bot_setup import AI_TANKS
    from pk_rules import initialize

    clock = Clock()
    team_size = len(roster) // 2
    bots = [
        dict(object_id=ident, acct_id=1000 + ident, name=AI_TANKS[tank],
             tank_id=tank, tank_level=level, human=False, in_room=True,
             camp=1 if ident <= team_size else 2,
             side='allies' if ident <= team_size else 'enemies')
        for ident, tank in enumerate(roster, 1) if ident != 1
    ]
    battle = {'scene_id': 77, 'bot_ai': policy}
    state = dict(char_id=1001, name=AI_TANKS[roster[0]], tank_id=roster[0], tank_level=level,
                 room=dict(room_id=1, map_id=map_id, camp=1, mode=1, room_type=2),
                 battle=battle, bots=bots)
    if map_id == 101:
        state['bot'] = bots[0]
    arena = BattleArena(state, clock=clock, rng=random.Random(seed), bot_attacks=map_id != 101,
                        tank_balance_version=balance_version)
    arena.player.info['human'] = scripted
    if map_id == 101:
        # The legacy test map normally has a stationary basic-only opponent.
        # Use the live PvP bot loop and scoring there for controlled duels.
        initialize(arena, clock.now)
        if not scripted:
            arena.queue(clock.now, arena._pk_tick)
    else:
        from multiplayer_battle import install_navigation, prepare_navigation

        navigation = prepare_navigation(state['room'], {state['char_id']: state}, bots)
        install_navigation(arena, navigation)
    if scripted:
        arena.bot.info['human'] = True
    return arena, clock


def duel(task, *, balance_version=None):
    left, right, level, seed, reverse, duration = task
    roster = [right, left] if reverse else [left, right]
    try:
        arena, clock = arena_for(roster, level, 101, seed, 'legacy', balance_version=balance_version)
        first, second = arena.player, arena.bot
        for clock.now in range(CLOCK_START, CLOCK_START + duration * 1000 + 1, FRAME_MS):
            arena.tick()
            if not (first.alive and second.alive):
                break
        scores = [arena.pk['stats'][ident][0] for ident in (1, 2)]
        remaining = [float(actor.hp / actor.max_hp) for actor in (first, second)]
        knockout = scores[0] != scores[1]
        if knockout:
            winner = roster[0 if scores[0] < scores[1] else 1]
        elif scores[0] or abs(remaining[0] - remaining[1]) <= 0.01:
            winner = 0
        else:
            winner = roster[0 if remaining[0] > remaining[1] else 1]
        return dict(task=task, winner=winner, knockout=knockout, mutual_ko=bool(scores[0] and scores[1]),
                    hp=remaining,
                    damage=[arena.pk['stats'][i][6] for i in (1, 2)],
                    simulated_ms=clock.now - CLOCK_START)
    except Exception:
        return dict(task=task, error=traceback.format_exc())


def cover_inputs(tank, level, seed, duration, *, balance_version=None):
    arena, clock = arena_for([tank, tank], level, 101, seed, 'legacy', scripted=True,
                            balance_version=balance_version)
    rng = random.Random(seed)
    accepted = {slot: 0 for slot in SLOTS}
    actors = (arena.player, arena.bot)
    for clock.now in range(CLOCK_START, CLOCK_START + duration * 1000, FRAME_MS):
        arena.tick()
        if (clock.now - CLOCK_START) % 200:
            continue
        arena._shared_input_dispatch = True
        try:
            for actor, target in (actors, actors[::-1]):
                slot = rng.choice(SLOTS)
                aim = target if rng.randrange(4) else actor
                x, y = map(round, aim.position_at(clock.now))
                body = struct.pack('<IIBhh', arena.scene_id, aim.id, slot, x, y)
                if arena.handle_for(actor.id, 503, body):
                    accepted[slot] += 1
        finally:
            arena._shared_input_dispatch = False
    return accepted


def stress(task, *, balance_version=None):
    roster, level, map_id, seed, policy, duration = task
    frames = []
    total_packets = peak_packets = peak_queue = peak_actors = late = 0
    worst_tick_ms = worst_tick_at = simulated_ms = 0
    try:
        arena, clock = arena_for(roster, level, map_id, seed, policy, balance_version=balance_version)
        for clock.now in range(CLOCK_START, CLOCK_START + duration * 1000 + 1, FRAME_MS):
            simulated_ms = clock.now - CLOCK_START
            started = time.perf_counter_ns()
            packets = arena.tick()
            elapsed = (time.perf_counter_ns() - started) / 1_000_000
            frames.append(elapsed)
            if elapsed > worst_tick_ms:
                worst_tick_ms = elapsed
                worst_tick_at = simulated_ms
            late += elapsed > FRAME_MS
            total_packets += len(packets)
            peak_packets = max(peak_packets, len(packets))
            peak_queue = max(peak_queue, len(arena.pending))
            peak_actors = max(peak_actors, len(arena.actors))
            for ident in range(1, 11):
                actor = arena.actors[ident]
                if not 0 <= actor.hp <= actor.max_hp:
                    raise AssertionError(f'tank {actor.info["tank_id"]}: {actor.hp=} {actor.max_hp=}')
            if arena.pk['finished']:
                break
        return dict(task=task, frames=len(frames), simulated_ms=simulated_ms,
                    scores=arena.pk['scores'], finished=arena.pk['finished'],
                    winner=arena.pk['winner'],
                    tanks=[dict(tank_id=arena.actors[ident].info['tank_id'],
                                camp=arena.actors[ident].camp, deaths=stats[0],
                                kills=stats[1], damage=stats[6], damage_taken=stats[13])
                           for ident, stats in arena.pk['stats'].items() if 1 <= ident <= 10],
                    deaths=sum(arena.pk['stats'][ident][0] for ident in range(1, 11)),
                    peak_actors=peak_actors, peak_queue=peak_queue, peak_packets=peak_packets,
                    total_packets=total_packets, over_20_ms=late, worst_tick_at_ms=worst_tick_at), frames
    except Exception:
        return dict(task=task, simulated_ms=simulated_ms, error=traceback.format_exc()), frames


def timing(values):
    ordered = sorted(values)
    return {name: round(ordered[math.ceil(len(ordered) * fraction) - 1], 4)
            for name, fraction in [('p50', .5), ('p95', .95), ('p99', .99), ('max', 1)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('duels', 'stress', 'inputs'))
    parser.add_argument('--database', type=Path, default=GAME / 'data' / 'bangbang.sqlite3')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--seed', default=8421, type=int)
    parser.add_argument('--workers', default=4, type=int)
    parser.add_argument('--opponents', type=int, help='Even number of opponents per tank (default: every opponent)')
    parser.add_argument('--seconds', type=int)
    balance = parser.add_mutually_exclusive_group()
    balance.add_argument('--baseline-balance', dest='balance_version', action='store_const', const=0,
                         help='Use original PvP tank stats')
    balance.add_argument('--balance-version', type=int, help='Replay a specific PvP rules version')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--limit', type=int, help='Run the first N cases for a smoke check')
    selection.add_argument('--case', type=int, help='Replay a case by its 1-based position in the results')
    args = parser.parse_args()
    for option in ('workers', 'seconds', 'limit', 'case'):
        value = getattr(args, option)
        if value is not None and value < 1:
            parser.error(f'--{option} must be positive')
    if args.opponents is not None and (args.opponents < 2 or args.opponents % 2):
        parser.error('Opponents must be positive and even')
    with tempfile.TemporaryDirectory(prefix='bb_tank_bench_') as work:
        db_path = Path(work) / 'benchmark.sqlite3'
        with closing(sqlite3.connect(args.database.resolve().as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(db_path)) as copy:
                source.backup(copy)
        os.environ['BB_DATABASE'] = str(db_path)
        from battle_runtime import SUPPORTED_TANKS, tank_action_classes
        from bot_setup import AI_TANKS
        from combat_data import preload, tank_stats
        from cpp_backend import initialize
        from storage import template_rows
        from tank_pvp_balance import CURRENT_VERSION, validate

        base_tanks = {int(row['nTankId']) for row in template_rows('TankBaseTemplate_table.xml')}
        if not base_tanks == SUPPORTED_TANKS == AI_TANKS.keys() == tank_action_classes().keys():
            raise ValueError('Tank template, playable, bot and action-class rosters disagree')
        tanks = sorted(SUPPORTED_TANKS)
        opponents = args.opponents or len(tanks) - 1
        if opponents >= len(tanks):
            parser.error(f'There are only {len(tanks) - 1} possible opponents')
        rng = random.Random(args.seed)
        rng.shuffle(tanks)
        balance_version = CURRENT_VERSION if args.balance_version is None else args.balance_version
        try:
            validate(balance_version)
        except ValueError as exc:
            parser.error(str(exc))
        result = dict(seed=args.seed, tank_balance_version=balance_version, roster={tank: dict(
            name=AI_TANKS[tank], stats={level: {key: tank_stats(tank, level, pvp_balance=balance_version)[key]
                for key in ('iHp', 'iAttack', 'iEgAtk', 'iSpeed', 'nFireRange', 'iFireInterv')}
                for level in (1, 6)}) for tank in tanks})
        backend = initialize()
        started = time.perf_counter()
        all_frames = []
        selected = slice(args.case - 1, args.case) if args.case else slice(args.limit)
        if args.mode == 'duels':
            # Generate the full bracket first so a reduced opponent count
            # replays exactly the corresponding seeds from the full run.
            cases = [(tank, tanks[(index + offset) % len(tanks)], level,
                      rng.randrange(2**32), args.seconds or 35, offset)
                     for index, tank in enumerate(tanks) for offset in range(1, len(tanks) // 2 + 1)
                     for level in (1, 6)]
            rng.shuffle(cases)
            tasks = [(a, b, level, seed, reverse, seconds)
                     for a, b, level, seed, seconds, offset in cases if offset <= opponents // 2
                     for reverse in (False, True)]
            tasks = tasks[selected]
            result['cases'] = []
            replay = partial(duel, balance_version=balance_version)
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for index, case in enumerate(pool.map(replay, tasks, chunksize=8), 1):
                    result['cases'].append(case)
                    if index % 1024 == 0:
                        print(f'duels: {index}/{len(tasks)} complete', flush=True)
        elif args.mode == 'stress':
            preload()
            tasks = []
            for map_id in (4, 7, 30):
                rng.shuffle(tanks)
                roster = tanks + tanks[:(-len(tanks)) % 10]
                tasks += [(roster[start:start + 10], 6, map_id, rng.randrange(2**32),
                           'elite_v2' if start // 10 % 2 else 'legacy', args.seconds or 90)
                          for start in range(0, len(roster), 10)]
            result['cases'] = []
            # Time one room at a time and collect garbage between rooms so a
            # finished batch cannot put pressure on the next room's allocator.
            stress(tasks[0][:-1] + (3,), balance_version=balance_version)
            tasks = tasks[selected]
            for index, task in enumerate(tasks, 1):
                gc.collect()
                case, frames = stress(task, balance_version=balance_version)
                all_frames.extend(frames)
                if frames:
                    case['tick_ms'] = timing(frames)
                result['cases'].append(case)
                if index % 5 == 0:
                    print(f'stress: {index}/{len(tasks)} rooms complete', flush=True)
        else:
            result['cases'] = []
            tasks = [(tank, level, rng.randrange(2**32)) for tank in tanks for level in (1, 6)]
            for task in tasks[selected]:
                case = dict(task=task)
                try:
                    case['accepted'] = cover_inputs(*task, args.seconds or 30, balance_version=balance_version)
                except Exception:
                    case['error'] = traceback.format_exc()
                result['cases'].append(case)
        if not result['cases']:
            parser.error('Case number is outside the generated cases')
        result.update(mode=args.mode, wall_seconds=round(time.perf_counter() - started, 2),
                      backend=backend)
        if all_frames:
            result['tick_ms'] = timing(all_frames)
        if args.output.suffix == '.gz':
            with gzip.open(args.output, 'wt', encoding='utf-8') as output:
                json.dump(result, output, ensure_ascii=False, separators=(',', ':'))
        else:
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                   encoding='utf-8')
    errors = sum('error' in case for case in result['cases'])
    print(f'{args.mode}: {len(result["cases"])} cases, {errors} errors, {result["wall_seconds"]} s')
    return bool(errors)


if __name__ == '__main__':
    raise SystemExit(main())
