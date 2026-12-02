#!/usr/bin/env python3
"""Measure multiplayer combat and server services on an isolated save copy."""
import argparse
from contextlib import closing
import gc
import json
import os
from pathlib import Path
import platform
import random
import sqlite3
import tempfile
import time

from benchmark_tanks import CLOCK_START, FRAME_MS, GAME, arena_for, timing


def maps(seconds, seed):
    from bot_policy import POLICIES
    from bot_setup import AI_TANKS, BOT_MAPS, mode_for_map

    rng = random.Random(seed)
    for map_id in BOT_MAPS:
        roster = rng.sample(list(AI_TANKS), 10)
        room_seed = rng.randrange(2**32)
        for policy in POLICIES:
            gc.collect()
            started = time.perf_counter_ns()
            arena, clock = arena_for(roster, 6, map_id, room_seed, policy)
            startup_ms = (time.perf_counter_ns() - started) / 1e6
            ticks, packets, packet_bytes = [], 0, 0
            for clock.now in range(CLOCK_START, CLOCK_START + seconds * 1000 + 1, FRAME_MS):
                started = time.perf_counter_ns()
                outgoing = arena.tick()
                ticks.append((time.perf_counter_ns() - started) / 1e6)
                packets += len(outgoing)
                packet_bytes += sum(8 + len(packet[1]) for packet in outgoing)
                if any(not 0 <= arena.actors[i].hp <= arena.actors[i].max_hp for i in range(1, 11)):
                    raise AssertionError(f'Invalid tank HP on map {map_id} with {policy}')
                if arena.pk['finished']:
                    break
            yield dict(map_id=map_id, mode=mode_for_map(map_id), policy=policy, roster=roster,
                       setup_ms=startup_ms, room_seed=room_seed, tick_ms=timing(ticks), frames=len(ticks),
                       over_budget=sum(t > FRAME_MS for t in ticks), packet_bytes=packet_bytes,
                       packets=packets, simulated_ms=clock.now - CLOCK_START,
                       peak_tick_at_ms=ticks.index(max(ticks)) * FRAME_MS)


def timed_summary(values):
    return dict(samples=len(values), **(timing(values) if values else {}))


def service_room(service, room_id, map_id, human_count, roster, ranked, seed):
    import storage
    from bot_setup import AI_TANKS

    from auth_store import Store
    from characters import for_username

    player_slots = (1, 6) if human_count == 2 else tuple(range(1, 11))
    states, bots = {}, []
    for slot, tank in enumerate(roster, 1):
        camp = 1 if slot <= 5 else 2
        stats = dict(name=f'Load {slot}', tank_id=tank, tank_level=6, tank_strength=0, tank_ext=0)
        if slot in player_slots:
            profile = 700_000_000 + room_id * 10 + slot
            state = {}
            if ranked:
                username = f'benchmark-{room_id}-{slot}'
                if not Store().register(username, 'isolated-benchmark')['success']:
                    raise RuntimeError('Could not create ranked fixture')
                profile = for_username(username)
                with storage.for_profile(profile):
                    state, _ = storage.load_world()
                state['selected_tank_uuid'] = f'char-{profile}-tank-{tank}'
            state.update(stats, char_id=profile, level=30, multiplayer_object_id=slot, room={'camp': camp})
            states[profile] = state
        else:
            bots.append(dict(stats, name=AI_TANKS[tank], object_id=slot, acct_id=1000 + slot,
                             char_uuid=f'benchmark-bot-{room_id}-{slot}', human=False, camp=camp))
    with storage.connection(write=True) as db:
        for profile, state in states.items():
            if ranked:
                db.execute('UPDATE worlds SET state=? WHERE profile_id=?',
                           (storage.compact_json(state), profile))
            else:
                db.execute('INSERT INTO worlds(profile_id,state) VALUES (?,?)',
                           (profile, storage.compact_json(state)))
    service.start(room_id, dict(map_id=map_id, bot_ai='elite_v2', ranked=ranked), states, bots)
    service._call('seed', next(iter(states)), seed)
    for profile in states:
        service.loaded(profile, 100)
        service.entry(profile)
        service.drain_presented(profile)
    return states.keys()


def service_cases(seconds, seed, scenarios):
    from collections import defaultdict, deque
    import math
    import struct

    from battle_runtime import DIRECTIONS
    from bot_setup import AI_TANKS
    from multiplayer_battle import BattleService
    from native_protocol import frame_packets
    import pk_rules
    import storage

    class MeasuredService(BattleService):
        def __init__(self):
            super().__init__()
            self.intervals = []
            self.tick_cost = []
            self.commits = []
            self.fanout = []
            self.last_tick = {}
            self.submitted = defaultdict(deque)
            self.queue_delay = []

        def _tick(self, match, now):
            start = time.perf_counter()
            active = match.phase == 'battle' and match.active() and not match.arena.pk['finished']
            if active:
                previous = self.last_tick.get(match.room_id)
                if previous is not None:
                    self.intervals.append((start, (start - previous) * 1000))
                self.last_tick[match.room_id] = start
            try:
                return super()._tick(match, now)
            finally:
                if active:
                    self.tick_cost.append((start, (time.perf_counter() - start) * 1000))

        def _persist_many(self, matches):
            started = time.perf_counter()
            try:
                return super()._persist_many(matches)
            finally:
                self.commits.append((started, (time.perf_counter() - started) * 1000))

        def _fanout(self, match, packets, *, loading=False):
            started = time.perf_counter()
            try:
                return super()._fanout(match, packets, loading=loading)
            finally:
                if packets and not loading:
                    self.fanout.append((started, (time.perf_counter() - started) * 1000))

        def send(self, profile, opcode, payload):
            key = (profile, opcode, payload)
            timestamps = self.submitted[key]
            timestamps.append(time.perf_counter())
            if self.submit_input(*key):
                return True
            timestamps.pop()
            return False

        def _handle(self, profile, mid, payload):
            key = (profile, mid, payload)
            pending = self.submitted.get(key)
            if pending:
                now = time.perf_counter()
                self.queue_delay.append((now, (now - pending.popleft()) * 1000))
                if not pending:
                    self.submitted.pop(key, None)
            return super()._handle(profile, mid, payload)

        def _seed(self, profile, seed):
            self._match(profile).arena.rng.seed(seed)

        def _aim(self, profiles):
            aims = {}
            for profile in profiles:
                match = self._match(profile)
                actor = match.arena.actors[match.objects[profile]]
                x, y = actor.position_at(match.clock_ms)
                enemies = (a for a in match.arena.actors.values() if a.alive and a.camp != actor.camp
                           and not a.info.get('npc_template'))
                target = min(enemies, key=lambda a: math.dist((x, y), a.position_at(match.clock_ms)), default=None)
                if target:
                    tx, ty = target.position_at(match.clock_ms)
                    dx, dy = tx - x, ty - y
                    direction = max(enumerate(DIRECTIONS),
                                    key=lambda item: (dx * item[1][0] + dy * item[1][1])
                                    / max(1, math.hypot(*item[1])))[0] if math.hypot(dx, dy) > 180 else 8
                    aims[profile] = (match.arena.scene_id, target.id, round(x), round(y), round(tx), round(ty), direction)
            return aims

        def _finish(self, profile):
            match = self._match(profile)
            position = len(self.commits)
            match.arena.pk['scores'][1] += 1
            self._commit_and_publish(match, pk_rules.finish(match.arena, match.clock_ms))
            queries = self._db.execute('SELECT COUNT(*) FROM match_history WHERE match_uuid=?',
                                       (match.state['battle']['match_uuid'],)).fetchone()[0]
            return dict(commit_ms=self.commits[position][1], history_rows=queries)

    map_ids = (4, 7, 12, 30, 70, 169, 18, 19)
    load_cases = {
        'two': (1, 2, False), 'four': (4, 2, False), 'eight': (8, 2, False),
        'ten': (1, 10, False), 'ranked': (1, 2, True),
    }
    for case_num, label in enumerate(scenarios):
        room_count, human_count, ranked = load_cases[label]
        rng = random.Random(seed)
        service = MeasuredService()
        try:
            profiles, starts = [], []
            for index in range(room_count):
                begin = time.perf_counter()
                profiles.extend(service_room(service, 30_000 + case_num * 10 + index, map_ids[index],
                                             human_count, rng.sample(list(AI_TANKS), 10), ranked,
                                             rng.randrange(2**32)))
                starts.append((time.perf_counter() - begin) * 1000)
            # Intros close movement briefly, so warm each room before measuring.
            time.sleep(3)
            started = time.perf_counter()
            until = started + seconds
            next_aim = next_input = next_poll = started
            attempts = rejected = byte_sum = frames = input_round = 0
            pack_cost = []
            while (now := time.perf_counter()) < until:
                if now >= next_aim:
                    aims = service._call('aim', profiles)
                    next_aim = now + .2
                if now >= next_input:
                    for profile, (scene, target, x, y, tx, ty, direction) in aims.items():
                        inputs = ((501, struct.pack('<HHBI', x, y, direction, scene)),
                                  (503, struct.pack('<IIBhh', scene, target, (0, 1, 2, 10)[input_round % 4], tx, ty)))
                        for opcode, payload in inputs:
                            attempts += 1
                            rejected += not service.send(profile, opcode, payload)
                    input_round += 1
                    next_input = now + .10
                if now >= next_poll:
                    for profile in profiles:
                        outgoing = service.drain_presented(profile)
                        if outgoing:
                            pack_start = time.perf_counter()
                            byte_sum += len(frame_packets(outgoing))
                            pack_cost.append((time.perf_counter() - pack_start) * 1000)
                            frames += len(outgoing)
                    next_poll = now + .02
                time.sleep(.002)
            stopped = time.perf_counter()
            statuses = [service.status(profile) for profile in profiles]
            if any(s['error'] or s['phase'] != 'battle' for s in statuses):
                raise RuntimeError(f'Battle worker error in {label}')
            def window(data):
                return [value for stamp, value in data if started <= stamp <= stopped]
            intervals = window(service.intervals)
            result = dict(label=label, rooms=room_count, clients=len(profiles), ranked=ranked,
                          map_ids=list(map_ids[:room_count]), seconds=stopped - started,
                          room_start_ms=timed_summary(starts),
                          room_tick_cost_ms=timed_summary(window(service.tick_cost)),
                          tick_interval_ms=timed_summary(intervals),
                          tick_intervals_over_25ms=sum(x > 25 for x in intervals),
                          tick_intervals_over_40ms=sum(x > 40 for x in intervals),
                          checkpoint_ms=timed_summary(window(service.commits)),
                          presentation_ms=timed_summary(window(service.fanout)),
                          framing_ms=timed_summary(pack_cost),
                          enqueue_to_worker_ms=timed_summary(window(service.queue_delay)),
                          attempted_inputs=attempts, rejected_inputs=rejected,
                          presented_frames=frames, presented_bytes=byte_sum)
            if ranked:
                begin = time.perf_counter()
                profile = profiles[0]
                service.disconnect(profile)
                if not service.bind(profile, {}):
                    raise RuntimeError('Ranked profile failed to reconnect')
                restored = service.entry(profile)
                if not restored:
                    raise RuntimeError('Ranked reconnect returned no snapshot')
                result['reconnect'] = dict(ms=(time.perf_counter() - begin) * 1000,
                                           snapshot_bytes=len(frame_packets(restored)))
                result['settlement'] = service._call('finish', profiles[-1])
                if result['settlement']['history_rows'] != human_count:
                    raise RuntimeError('Ranked match did not persist one history row per human')
            yield result
        finally:
            service.close()


def lobby_cases():
    from datetime import datetime
    from multiplayer_rooms import MAX_REPLY_BYTES, RoomHub, encode_reply
    from ranked_matches import SERVER_ZONE

    midday = datetime(2026, 12, 2, 12, tzinfo=SERVER_ZONE).timestamp()
    for population in (10, 100, 500, 550):
        hub = RoomHub(wall_clock=lambda: midday)
        profiles = {i: hub.register(i, dict(name=f'Player {i}', tank_id=10000019, level=30))
                    for i in range(1, population + 1)}
        room_ops = []
        for guest in range(2, 12):
            away = 2 + (guest - 2) % (population - 1)
            started = time.perf_counter()
            room = hub.create(1, profiles[1], dict(map_id=4, mode=3))
            hub.join(away, profiles[away], room['code'], 2)
            for profile in (1, away):
                response = hub.command(profile, profiles[profile],
                                       dict(v=1, request_id=f'ready-{guest}', action='ready', ready=True))
                if not response['ok']:
                    raise RuntimeError('Lobby ready rejected')
            lobby = hub.begin_selection(1, profiles[1])
            hub.lock(away, profiles[away])
            hub.lock(1, profiles[1])
            hub.start_battle(lobby['room_id'])
            hub.close_room(lobby['room_id'])
            room_ops.append((time.perf_counter() - started) * 1000)
        snapshots = []
        for _ in range(60):
            started = time.perf_counter()
            raw = json.dumps(hub.snapshot(1, profiles[1]), separators=(',', ':')).encode()
            snapshots.append((time.perf_counter() - started) * 1000)
        try:
            page = json.loads(encode_reply(hub.snapshot(1, profiles[1]))[2:])
            wire_ok = True
        except ValueError:
            if len(raw) <= MAX_REPLY_BYTES:
                raise
            wire_ok = False
        online = []
        pages = 0
        if wire_ok:
            while True:
                pages += 1
                online.extend(row['account_id'] for row in page['online'])
                cursor = page.get('online_next')
                if cursor is None:
                    break
                if pages >= population or cursor != online[-1]:
                    raise RuntimeError('Online cursor did not advance')
                reply = hub.command(1, profiles[1], dict(v=1, request_id=f'page-{pages}',
                                                         action='online', after=cursor))
                page = json.loads(encode_reply(reply)[2:])
            if online != list(profiles):
                raise RuntimeError('Lobby pages omit or repeat online profiles')
        enqueue = []
        for ident, generation in profiles.items():
            started = time.perf_counter()
            hub.enqueue_rank(ident, generation)
            enqueue.append((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        groups = hub.claim_rank_groups()
        claim_ms = (time.perf_counter() - started) * 1000
        if len(groups) != population // 2:
            raise RuntimeError('Unexpected ranked group count')
        yield dict(population=population, room_flow_ms=timed_summary(room_ops),
                   snapshot_and_json_ms=timed_summary(snapshots), snapshot_bytes=len(raw),
                   wire_ok=wire_ok, wire_max_bytes=MAX_REPLY_BYTES, online_pages=pages,
                   ranked_enqueue_ms=timed_summary(enqueue), ranked_claim_ms=claim_ms,
                   claimed_pairs=len(groups))


def network_cases(work, database):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    import socket
    import struct
    import subprocess
    import sys
    from urllib.request import urlopen

    from native_protocol import frame

    def read_exact(conn, size):
        body = bytearray()
        while len(body) < size:
            part = conn.recv(size - len(body))
            if not part:
                raise ConnectionError('Native socket closed before returning a frame')
            body.extend(part)
        return body

    def native_ping(conn):
        conn.sendall(frame(61))
        length, message, _ = struct.unpack('<HHI', read_exact(conn, 8))
        if (length, message) != (20, 1003):
            raise RuntimeError(f'Unexpected native reply {message}/{length}')
        read_exact(conn, length - 8)

    def next_frame(conn):
        length, message, _ = struct.unpack('<HHI', read_exact(conn, 8))
        if length < 8:
            raise RuntimeError('Invalid native frame length')
        return message, read_exact(conn, length - 8)

    def wait_for(conn, message, predicate=lambda _: True):
        for _ in range(1500):
            opcode, payload = next_frame(conn)
            if opcode == message and predicate(payload):
                return payload
        raise RuntimeError(f'Native packet S{message} was not received')

    def shared_room(ready):
        from auth_store import Store
        from native_protocol import pstr
        from multiplayer_rooms import REQUEST, REPLY

        def connect(stack):
            sock = stack.enter_context(socket.create_connection(
                ('127.0.0.1', ready['native_port']), timeout=5))
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if read_exact(sock, 2) != b'\x00\x00':
                raise RuntimeError('Missing native handshake')
            return sock

        def command(sock, request_id, action, **fields):
            raw = json.dumps(dict(v=1, request_id=request_id, action=action, **fields)).encode()
            sock.sendall(frame(REQUEST, struct.pack('<H', len(raw)) + raw))
            payload = wait_for(sock, REPLY, lambda p: json.loads(p[2:])['request_id'] == request_id)
            reply = json.loads(payload[2:])
            if not reply['ok']:
                raise RuntimeError(f'Native room action failed: {reply.get("error")}')
            return reply

        def login(stack, username):
            auth = Store().register(username, 'isolated-benchmark')
            if not auth['success']:
                raise RuntimeError('Could not create wire benchmark fixture')
            with ExitStack() as auth_stack:
                conn = connect(auth_stack)
                conn.sendall(frame(52, b'curVersion'))
                wait_for(conn, 903)
                values = [username, auth['loginToken'], '', '', '', '', '', '']
                conn.sendall(frame(51, b'\x00' + b''.join(map(pstr, values))))
                key, _, _, profile = struct.unpack('<4I', wait_for(conn, 901))
            sock = connect(stack)
            sock.sendall(frame(52, b'1.0.1.8480'))
            wait_for(sock, 903)
            sock.sendall(frame(54, struct.pack('<II', key, profile)))
            char = wait_for(sock, 1008)
            sock.sendall(frame(56, char + pstr('') + struct.pack('<I', profile) + pstr('') + b'\0\0'))
            command(sock, 'login', 'status')
            return sock

        with ExitStack() as stack:
            host = login(stack, 'wire-benchmark-host')
            guest = login(stack, 'wire-benchmark-guest')
            started = time.perf_counter()
            host.sendall(frame(600, struct.pack('<BBIIH', 2, 0, 4, 0, 0) + bytes(4)))
            room = command(host, 'created', 'status')['room']
            if room is None or room['map_id'] != 4:
                raise RuntimeError('Native room creation failed')
            command(guest, 'join', 'join', code=room['code'], camp=2)
            command(host, 'ready', 'ready', ready=True)
            command(guest, 'ready', 'ready', ready=True)
            select_start = time.perf_counter()
            host.sendall(frame(602, struct.pack('<BI', 24, 0)))
            selected = command(host, 'select', 'status')['room']
            if selected['phase'] != 'selecting':
                raise RuntimeError('Native selection failed')
            for sock in (host, guest):
                sock.sendall(frame(614, struct.pack('<I', room['room_id'])))
            start_packets = [wait_for(sock, 1705) for sock in (host, guest)]
            scenes = [struct.unpack_from('<I', payload)[0] for payload in start_packets]
            if len(set(scenes)) != 1:
                raise RuntimeError('Players received different scenes')
            entered = time.perf_counter()
            for sock in (host, guest):
                sock.sendall(frame(552, struct.pack('<I', scenes[0])))
            for sock in (host, guest):
                wait_for(sock, 1550)
            ready_time = time.perf_counter()
            live_samples = []
            for _ in range(20):
                start = time.perf_counter()
                for sock in (host, guest):
                    sock.sendall(frame(61))
                for sock in (host, guest):
                    wait_for(sock, 1003)
                live_samples.append((time.perf_counter() - start) * 1000)
                time.sleep(.2)
            return dict(kind='native-shared-room', clients=2,
                        room_create_join_ready_ms=(select_start-started)*1000,
                        select_to_start_ms=(entered-select_start)*1000,
                        both_battle_snapshots_ms=(ready_time-entered)*1000,
                        both_ping_replies_ms=timed_summary(live_samples))

    state_path = work / 'native-state'
    with (work / 'server.log').open('w+') as log:
        launch_start = time.perf_counter()
        with subprocess.Popen([sys.executable, str(GAME / 'server' / 'portable_launcher.py'),
                               '--no-browser', '--database', str(database),
                               '--state-dir', str(state_path), '--admin-key', str(work / 'admin.key')],
                              stdout=log, stderr=subprocess.STDOUT) as server:
            try:
                ready_path = state_path / 'ready.json'
                deadline = time.monotonic() + 30
                while not ready_path.exists():
                    if time.monotonic() >= deadline or server.poll() is not None:
                        raise RuntimeError('Isolated server did not start')
                    time.sleep(.05)
                ready = json.loads(ready_path.read_text())
                startup_ms = (time.perf_counter() - launch_start) * 1000

                def http(path):
                    started = time.perf_counter()
                    with urlopen(ready['url'] + path, timeout=5) as response:
                        body = response.read()
                    return (time.perf_counter() - started) * 1000, json.loads(body)

                health = [http('/health') for _ in range(40)]
                if not all(result['ok'] for _, result in health):
                    raise RuntimeError('HTTP health response failed')
                yield dict(kind='http-health', startup_ms=startup_ms,
                           latency_ms=timed_summary([ms for ms, _ in health]))
                for clients in (1, 16, 64):
                    with ExitStack() as stack:
                        sockets, connect_ms = [], []
                        for _ in range(clients):
                            started = time.perf_counter()
                            conn = stack.enter_context(socket.create_connection(
                                ('127.0.0.1', ready['native_port']), timeout=5))
                            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            if read_exact(conn, 2) != b'\x00\x00':
                                raise RuntimeError('Missing native handshake')
                            connect_ms.append((time.perf_counter() - started) * 1000)
                            sockets.append(conn)

                        def pings(conn):
                            durations = []
                            for _ in range(30):
                                started = time.perf_counter()
                                native_ping(conn)
                                durations.append((time.perf_counter() - started) * 1000)
                            return durations

                        started = time.perf_counter()
                        with ThreadPoolExecutor(max_workers=clients) as pool:
                            results = [ms for client in pool.map(pings, sockets) for ms in client]
                        yield dict(kind='native-ping', clients=clients,
                                   handshake_ms=timed_summary(connect_ms), latency_ms=timed_summary(results),
                                   request_rate=len(results) / (time.perf_counter() - started))
                yield shared_room(ready)
            finally:
                server.terminate()
                try:
                    server.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    server.kill()
            if server.returncode not in (0, -15):
                log.seek(0)
                raise RuntimeError('Isolated server exited unexpectedly\n' + log.read()[-2000:])


def elite_balance_case(job):
    from benchmark_tanks import stress
    task, version = job
    result, _ = stress(task, balance_version=version)
    if 'error' in result:
        raise RuntimeError(result['error'])
    return dict(result, version=version)


def elite_balance_cases(seconds, seed, workers, versions, focus, map_ids):
    from concurrent.futures import ProcessPoolExecutor
    from bot_setup import AI_TANKS

    rng = random.Random(seed)
    focus = list(focus)
    rng.shuffle(focus)
    focus_count = min(6, len(focus))
    controls = [tank for tank in AI_TANKS if tank not in focus]
    offset = 0
    jobs = []
    for map_id in map_ids:
        for _ in range(2):
            roster = rng.sample(controls, 10 - focus_count)
            if focus:
                roster.extend(focus[(offset + index) % len(focus)] for index in range(focus_count))
                offset += focus_count
                rng.shuffle(roster)
            pair_seed = rng.randrange(2**32)
            for teams in (roster, roster[5:] + roster[:5]):
                jobs.extend(((teams, 6, map_id, pair_seed, 'elite_v2', seconds), v) for v in versions)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        yield from pool.map(elite_balance_case, jobs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('maps', 'service', 'lobby', 'network', 'elite-balance'))
    parser.add_argument('--database', type=Path, default=GAME / 'data' / 'bangbang.sqlite3')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=25)
    parser.add_argument('--scenarios', nargs='+', choices=('two', 'four', 'eight', 'ten', 'ranked'),
                        default=('two', 'four', 'eight', 'ten', 'ranked'))
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--balance-versions', type=int, nargs=2, default=(1, 2),
                        metavar=('BEFORE', 'AFTER'), help='Rules to compare in Elite balance replays')
    parser.add_argument('--focus', type=int, nargs='+', default=(), metavar='TANK_ID',
                        help='Rotate the given tanks through Elite balance rosters')
    parser.add_argument('--map-ids', type=int, nargs='+', default=(4, 7, 12, 20, 30, 70),
                        help='Maps to use in Elite balance replays')
    parser.add_argument('--seed', type=int, default=8421)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error('--workers must be positive')
    if args.seconds < 5:
        parser.error('--seconds must be at least 5')
    with tempfile.TemporaryDirectory(prefix='bb_multiplayer_bench_') as work:
        copy_path = Path(work) / 'benchmark.sqlite3'
        with closing(sqlite3.connect(args.database.resolve().as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(copy_path)) as copy:
                source.backup(copy)
        os.environ['BB_DATABASE'] = str(copy_path)
        from combat_data import preload
        from cpp_backend import initialize
        from bot_setup import AI_TANKS, BOT_MAPS
        from tank_pvp_balance import validate

        if args.mode == 'elite-balance':
            try:
                for version in args.balance_versions:
                    validate(version)
            except ValueError as exc:
                parser.error(str(exc))
            if args.balance_versions[0] == args.balance_versions[1]:
                parser.error('Provide two different balance versions')
            if len(set(args.map_ids)) != len(args.map_ids) or set(args.map_ids) - set(BOT_MAPS):
                parser.error('Map IDs must be distinct supported PvP maps')
            focused = set(args.focus)
            if (len(focused) != len(args.focus) or focused - AI_TANKS.keys()
                    or len(AI_TANKS.keys() - focused) < 10 - min(6, len(focused))):
                parser.error('Focus tanks must be distinct playable tanks and leave room for controls')

        backend = initialize()
        preload()
        cases = []
        runs = {
            'maps': lambda: maps(args.seconds, args.seed),
            'service': lambda: service_cases(args.seconds, args.seed, args.scenarios),
            'lobby': lobby_cases,
            'network': lambda: network_cases(Path(work), copy_path),
            'elite-balance': lambda: elite_balance_cases(args.seconds, args.seed, args.workers,
                                                         args.balance_versions, args.focus, args.map_ids),
        }
        for case in runs[args.mode]():
            cases.append(case)
            if args.mode == 'service':
                print(f'{case["label"]}: {case["clients"]} clients across {case["rooms"]} rooms complete', flush=True)
            elif args.mode == 'maps' and len(cases) % 3 == 0:
                print(f'{case["mode"]}: all 3 policies complete', flush=True)
            elif args.mode == 'elite-balance' and len(cases) % 8 == 0:
                print(f'{len(cases)} Elite v2 balance cases complete', flush=True)
        result = dict(mode=args.mode, platform=platform.platform(), python=platform.python_version(),
                      backend=backend, seed=args.seed, seconds=args.seconds, cases=cases)
        args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(f'{args.mode}: {len(cases)} cases complete')


if __name__ == '__main__':
    main()
