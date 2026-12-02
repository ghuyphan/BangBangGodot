"""Sixcube Full TCP Server for Bang Bang Private.

Handles all 3 roles on port 49119:
  1. AUTH socket (Version check 0x0034 + Login 0x0033 -> returns server list)
  2. GATE socket (Handshake + World Enter 0x0038 -> syncs Lobby, Tanks, Items)
  3. CHAT socket (Token bind 0x0036 -> Chat connect confirm 0x0DAC)
  4. In-band Policy probe (<policy-file-request/> -> sends Policy XML)
"""
from __future__ import annotations
from pve_catalog import MAPS as PVE_MAPS

import os
import select
import socket
import struct
import sys
import threading
import time
import logging
from pathlib import Path
from contextlib import ExitStack

from policy import POLICY
from native_protocol import frame as _frame, frame_packets, pop_frames as _pop_frames, pstr as _pstr
from lobby_protocol import (
    make_enter_room_ok, make_hall_display_list, make_loaded_rate, make_room_char_change,
    make_room_map, make_room_op, make_start_game, serialize_char_brief, serialize_other_brief,
    serialize_player_brief, serialize_room_char_brief, serialize_room_config, serialize_room_info,
)
from battle_entry import ensure_test_ally
from bot_setup import room_bots, configure_room, BOT_MAPS
from battle_runtime import SUPPORTED_TANKS
from combat_data import preload as preload_combat_data
from combat_geometry import map101_tank_bounds
import storage
import inventory
import tank_upgrade
import tank_skins
import tank_halos
import character_rename
import ranked_matches
import bag_items
import cosmetic_shop
import crystals
import achievements
import awards
import gate_battle
import gate_progression
import gate_rooms
from gate_rooms import enter_room_packet, get_room_char_briefs
import events_state
import quests
import boosters
import pve_progress
import pve_stamina
import offline_mail
import economy_actions
import normal_shop
import world_boss_store
import uuid
import military_rank
import prebattle_selection
import characters
import guilds
import guild_protocol
import guild_combat
import queue
import skin_effects
import bot_setup
import godot_protocol
import player_chat
from storage_import import garage_payload, tank_instance_payload
from battle_persistence import dump_arena, restore_arena
import world_checkpoint
from server_logging import get_logger

log = get_logger('sixcube')

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "data" / "packet_log"
LISTEN_PORT = 49119
_DUMP_LOCK = threading.Lock()
_TCP_LOG_MAX_BYTES = 5 * 1024 * 1024
_CONN_SEMAPHORE = threading.BoundedSemaphore(256)

# Global template frames from captured session entering lobby
GATE_TEMPLATES: list[bytes] = []


def _hex(data: bytes) -> str:
    return data.hex(" ")


def _dump(addr, direction: str, data: bytes, tag: str = "", redact: bool = False) -> None:
    # Skip parsing, hex conversion and disk access entirely outside debug mode.
    if not log.isEnabledFor(logging.DEBUG):
        return
    stamp = time.strftime("%Y%m%d_%H%M%S")
    prefix = f"[{tag}] " if tag else ""
    private = redact or any(
        len(f) >= 8 and struct.unpack_from('<H', f, 2)[0] in (51, 54, 901, player_chat.MESSAGE)
        for f in _pop_frames(bytearray(data)))
    rendered = '[private data redacted]' if private else _hex(data)
    line = f"{stamp} {prefix}{direction} {addr} len={len(data)} {rendered}\n"
    preview = rendered[:140]
    log.debug('[sixcube] %s%s %s %sb %s', prefix, direction, addr, len(data), preview)
    log_path = LOG_DIR / "tcp.log"
    try:
        with _DUMP_LOCK:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            if log_path.exists() and log_path.stat().st_size >= _TCP_LOG_MAX_BYTES:
                backup = LOG_DIR / "tcp.log.1"
                backup.unlink(missing_ok=True)
                os.replace(log_path, backup)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        log.exception('[sixcube] Packet trace unavailable')


def _record_error(addr, role, exc, stage="error"):
    """Keep disconnect evidence even when a manually opened console scrolls away."""
    log.error('[sixcube] %s [%s] %s: %s: %s', addr, role, stage,
              type(exc).__name__, exc, exc_info=(type(exc), exc, exc.__traceback__))


def _advertise_host() -> str:
    return storage.setting('advertise_host')


def make_tick(client_time: int = 0) -> bytes:
    # NotifyPingGateSvr is server UTC milliseconds (UINT64), then UTC seconds.
    # The old client_time/416 pair made every epoch-based skill cooldown wrong.
    now_ms = time.time_ns() // 1_000_000
    payload = struct.pack("<QI", now_ms, now_ms // 1000)
    return _frame(0x03EB, payload)


def build_server_list(host: str, port: int) -> bytes:
    sid = 299001
    now = int(time.time()) & 0xFFFFFFFF
    payload = (
        struct.pack("<H", 1)
        + struct.pack("<I", sid)
        + _pstr("Private-01")
        + _pstr(host)
        + struct.pack("<H", port)
        + _pstr(host)
        + struct.pack("<H", port)
        + b"\x00\x00"
        + struct.pack("<I", now)
        + b"\x00\x00\x00\x00"
    )
    return _frame(0x038A, payload)


# ==============================================================================
# TANK DATABASE & ROOM SERIALIZERS
# ==============================================================================


def preload_battle_caches() -> None:
    preload_combat_data()
    with storage.connection() as db:
        skin_effects.preload(db)
    map101_tank_bounds()  # Cache SQLite wall data before the first movement/skill.


def load_templates() -> list[bytes]:
    inventory.initialize()
    cosmetic_shop.initialize()
    crystals.initialize()
    frames = storage.lobby_frames()
    garage_body = garage_payload(storage.garage(),bytes.fromhex(storage.setting('garage_trailer')))
    return [_frame(1150,garage_body) if struct.unpack_from('<H',frame,2)[0]==1150 else frame
            for frame in frames]


def _garage_index():
    return {key: record for record in storage.garage()
            for key in (record['uuid'], str(record['tank_id']))}


def garage_for_state(state):
    records = storage.garage()
    selected = state.get('selected_tank_uuid') or next(
        (r['uuid'] for r in records if r['tank_id']==state['tank_id']),None)
    for record in records:
        # Original TANK_EXT_FLAG_BIT.TEF_JOIN_BATTLE = 1 << 1.
        record['ext_flag'] = (record['ext_flag'] & ~2) | (2 if record['uuid']==selected else 0)
    return records


def _template_batch(frames: list[bytes], state=None) -> bytes:
    # Refresh live garage data; omit ping replies from the captured session.
    result = []
    items = None
    from player_settings import snapshot
    preferences = snapshot() if any(struct.unpack_from('<H',f,2)[0] in (1036,1047) for f in frames) else {}
    appearance = cosmetic_shop.snapshot() if any(struct.unpack_from('<H',f,2)[0] in (1016,1023) for f in frames) else None
    rank_stars = None
    thew_profile = None
    if any(struct.unpack_from('<H', f, 2)[0] == 1016 for f in frames):
        with storage.connection() as db:
            rank_stars = military_rank.stars(db)
            thew_profile = pve_stamina.snapshot(db)
        if state is not None:
            state['military_star'] = rank_stars
    if appearance is not None and state is not None:
        state.update(avatar=appearance['avatar'], decorate_id=appearance['decorate'])
    for fr in frames:
        mid = struct.unpack_from('<H',fr,2)[0]
        if mid in (1003, 1303):
            # 1003 belongs to old RTT Pings; 1303 captured progress never belongs to current profile.
            continue
        if state is not None and 'char_id' in state:
            fr = _frame(mid, characters.login_payload(mid, fr[8:], state))
        if mid in (1016, 1023):
            fr = _frame(mid, cosmetic_shop.login_payload(mid, fr[8:], appearance))
            if mid == 1016:
                with storage.connection() as db:
                    fr = _frame(mid, military_rank.login_payload(fr[8:], rank_stars))
                    fr = _frame(mid, pve_stamina.login_payload(fr[8:], thew_profile))
                    fr = _frame(mid, events_state.login_payload(fr[8:], db))
                    fr = _frame(mid, quests.patch_login_1016(fr[8:], db))
                fr = _frame(mid, ranked_matches.patch_login_1016(fr[8:], state))
        elif mid==1150 and state is not None:
            records = garage_for_state(state)
            fr = _frame(1150,garage_payload(records,bytes.fromhex(storage.setting('garage_trailer'))))
        elif mid==1100:
            if items is None:
                items = inventory.load()
            container, = struct.unpack_from('<I',fr,8)
            fr = _frame(1100,inventory.list_payload(container,items.get(str(container),[])))
        elif mid in preferences:
            fr = _frame(mid,preferences[mid])
        result.append(fr)
        if mid == 1100 and container == 4:
            # Captured login predates the background bag. Sync it alongside the closet.
            result.append(_frame(1100, inventory.list_payload(7, items.get('7', []))))
            with storage.connection() as db:
                result.extend(_frame(mid, body) for mid, body in crystals.login_packets(db))
                result.extend(_frame(mid, body) for mid, body in boosters.login_packets(db))
                result.extend(_frame(mid, body) for mid, body in pve_progress.city_packets(db))
                result.extend(_frame(mid, body) for mid, body in achievements.login_packets(db))
    return b''.join(result)


def _tune(conn: socket.socket) -> None:
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)


def _identify_role(message_id, payload):
    if message_id == 0x0036:
        return "CHAT"
    if message_id == 0x0034 and b"curVersion" in payload:
        return "AUTH"
    if message_id in (0x003D, 0x0034):
        return "GATE"
    return "UNKNOWN"


def _handle_auth(conn, addr, message_id, payload):
    if message_id == 0x0034:
        reply = _frame(0x0387, b"\x00\x00")
        conn.sendall(reply)
        _dump(addr, "S->C", reply, tag="AUTH-VER-OK")
    elif message_id == 0x0033:
        try:
            login = characters.login(payload)
        except (ValueError, struct.error, UnicodeError) as exc:
            conn.sendall(_frame(902, struct.pack('<iI', 1, 0) + _pstr(str(exc))))
            return
        reply = _frame(0x0387, b"\x00\x00") + _frame(0x0385, login) + build_server_list(_advertise_host(), LISTEN_PORT)
        conn.sendall(reply)
        _dump(addr, "S->C", reply, tag="AUTH-LOGIN-RESP")
        log.info("[sixcube] %s [AUTH] Login successful, sent server list", addr)


def _handle_chat(conn, addr, message_id, payload):
    if message_id == 0x0036:
        characters.bind(payload)
        reply = _frame(0x0DAC, b"\x01" + bytes(9))
        conn.sendall(reply)
        _dump(addr, "S->C", reply, tag="CHAT-CONFIRM")
        log.info("[sixcube] %s [CHAT] Chat connection confirmed (0x0DAC)", addr)


def _cleanup_step(addr, role, stage, action, *args):
    try:
        action(*args)
    except Exception as exc:
        _record_error(addr, role, exc, stage)


def _client_handler(conn: socket.socket, addr) -> None:
    buf = bytearray()
    role = "UNKNOWN"
    saw_init_net = False
    session_state, saved_arena = {'battle': None}, None
    owns_world = False
    world_lock = None
    tanks_db = {}
    resume_sent = False
    world_connections = ExitStack()
    world_db = None
    guild_inbox = None
    chat_inbox = None
    chat_blocks = set()
    last_chat_ping = -float('inf')
    mail_inbox = None
    mail_extension = False  # Negotiated by a valid C60000 v1, never persisted.
    economy_context = economy_actions.session()  # Ephemeral GATE generation, never checkpointed.
    shop_context = normal_shop.session()  # Separate proof secret; never checkpointed.
    selection_deadline = None
    next_battle_tick = 0.0
    last_battle_checkpoint = 0.0
    finished_battle_saved = False
    multiplayer_gate = None
    pending_pve_sync = []
    lobby_ready = False
    lobby_sync_started = False
    boss_ui_open = False
    boss_metadata = False  # Valid C60002 v1 opt-in only; reset each GATE session.
    boss_notice_at = 0
    boss_notice_state = None

    def send_lobby_sync():
        nonlocal lobby_sync_started, lobby_ready, chat_inbox, chat_blocks
        if lobby_sync_started:
            return
        lobby_sync_started = True
        events_state.sync_session_vip(session_state, world_db)
        data = b''.join(_frame(mid, body) for mid, body in guild_protocol.snapshot(world_db, storage.profile_id()))
        conn.sendall(data)
        _dump(addr, 'S->C', data, tag='GUILD-LOGIN')
        conn.sendall(b''.join(_frame(mid, body) for mid, body in offline_mail.changed_packets(world_db, include_extension=mail_extension)))
        conn.sendall(b''.join(_frame(m, b) for m, b in quests.login_packets(world_db, session_state)))
        owned = achievements.honors(world_db, storage.profile_id())
        slots = achievements.worn_slots(owned, session_state)
        session_state.update(honors_worn=slots, honor_id=slots[0])
        conn.sendall(_frame(1028, struct.pack('<4I', *slots)))
        conn.sendall(_frame(*ranked_matches.season_packet(session_state['season_ends_at'])))
        conn.sendall(_frame(*events_state.sign_in_packet(events_state.sign_in_snapshot(world_db))))
        chat_blocks, block_packets = player_chat.load_blocks(world_db, session_state['char_id'])
        if block_packets:
            conn.sendall(frame_packets(block_packets))
        chat_inbox = player_chat.HUB.register(session_state['char_id'])
        lobby_ready = True

    def checkpoint(*, pve_entry_map=None):
        nonlocal saved_arena, last_battle_checkpoint
        if not owns_world:
            return
        if session_state.get('multiplayer_room_id'):
            return  # The shared worker alone owns this profile's live world checkpoint.
        battle = session_state['battle']
        arena = battle.get('actions') if battle else None
        if arena:
            saved_arena = dump_arena(arena)
        elif battle is None:
            saved_arena = None
        result = world_checkpoint.save(
            session_state, arena, saved_arena, world_db,
            selection_deadline=selection_deadline, pending_pve_sync=pending_pve_sync,
            pve_entry_map=pve_entry_map,
        )
        last_battle_checkpoint = time.monotonic()
        return result

    def send_native(data, tag=None):
        conn.sendall(data)
        if tag:
            _dump(addr, 'S->C', data, tag=tag)

    def start_battle_ticks():
        nonlocal next_battle_tick, last_battle_checkpoint, finished_battle_saved
        next_battle_tick = time.monotonic() + 0.02
        last_battle_checkpoint = time.monotonic()
        finished_battle_saved = False
        conn.settimeout(0.02)

    def report_battle_entry_error(exc):
        _record_error(addr, role, exc, 'battle entry error')

    def send_actions(packets):
        data, just_recorded = gate_battle.action_packets(
            session_state, world_db, packets, pending_pve_sync, owns_world,
        )
        if data:
            send_native(data, 'COMBAT-ACTION')
        return just_recorded

    def send_battle_update(arena, packets, now=None):
        nonlocal finished_battle_saved
        if arena.pk and arena.pk['finished']:
            if not finished_battle_saved:
                checkpoint()
                finished_battle_saved = True
            if send_actions(packets):
                checkpoint()
            return
        send_actions(packets)
        if (time.monotonic() if now is None else now) - last_battle_checkpoint >= 0.5:
            checkpoint()

    def tick_actions():
        nonlocal next_battle_tick
        if multiplayer_gate is not None:
            multiplayer_gate.poll()
        if chat_inbox is not None and chat_inbox:
            packets = player_chat.HUB.drain(session_state, world_db, multiplayer_gate, chat_inbox, chat_blocks)
            if packets:
                conn.sendall(frame_packets(packets))
        sync_world_boss()
        if selection_deadline is not None and time.monotonic() >= selection_deadline:
            finish_selection()
        if mail_inbox is not None:
            try:
                mail_inbox.get_nowait()
            except queue.Empty:
                pass
            else:
                data = b''.join(_frame(mid, body) for mid, body in offline_mail.changed_packets(world_db, include_extension=mail_extension))
                conn.sendall(data)
        if guild_inbox is not None:
            for _ in range(8):
                notifications = guild_protocol.take_notifications(guild_inbox)
                if notifications is None:
                    break
                data = frame_packets(notifications)
                if data:
                    send_native(data, 'GUILD-NOTIFY')
        battle = session_state["battle"]
        if battle and battle.get("entered") and battle.get("actions"):
            now = time.monotonic()
            if now >= next_battle_tick:
                next_battle_tick = max(next_battle_tick + 0.02, now)
                arena = battle["actions"]
                packets = arena.tick()
                send_battle_update(arena, packets, now)
                conn.settimeout(max(0.002, min(0.02, next_battle_tick - time.monotonic())))

    def deliver_boss_rewards():
        # Reuse the GATE owner connection, commit bag + receipt together, and
        # ensure every reply is encodable before commit. Never grant from HTTP.
        try:
            world_db.execute('BEGIN IMMEDIATE')
            # If no client polled during an offline timeout, create the
            # round's pending receipts before this login delivery attempt.
            # Closing the round, granting the bag and its receipt are atomic.
            world_boss_store.advance(world_db)
            packets=world_boss_store.deliver(world_db)
            for mid,body in packets:
                _frame(mid,body)
            world_db.commit()
            return packets
        except BaseException:
            world_db.rollback()
            raise

    def sync_world_boss(force=False):
        nonlocal boss_notice_at, boss_notice_state
        if not lobby_ready or not owns_world:
            return
        now=world_boss_store.now_ms()
        battle=session_state.get('battle') or {}
        arena=battle.get('actions')
        in_boss=bool(arena and arena.geometry.id==world_boss_store.MAP)
        if not force and now<boss_notice_at and not in_boss:
            return
        row=world_boss_store.poll(world_db,now)
        mark=(row['id'],row['closed_ms'] is not None)
        packets=[]
        notify=force or mark!=boss_notice_state or now>=boss_notice_at and (boss_ui_open or in_boss or boss_metadata)
        if notify:
            packets+=world_boss_store.packets(world_db,row,transition=mark!=boss_notice_state)
        if mark!=boss_notice_state and boss_notice_state is not None:
            # A participant can already be back in the hall when another
            # arena finishes the boss. Deliver there too, not only on login.
            packets+=deliver_boss_rewards()
        if notify and boss_metadata:
            packets.append(world_boss_store.metadata(world_db,row,now))
        if now>=boss_notice_at or force:
            boss_notice_at=now+1000
        boss_notice_state=mark
        if in_boss:
            from world_boss_mode import synchronize
            # S1952 marks the activity inactive before GateManager exits the
            # map. Open the native result only afterwards, so changing to MAIN
            # cannot dismiss a result window that was just opened by S1951.
            closing=[p for p in packets if p[0]==1951 and struct.unpack_from('<i',p[1],4)[0]==3]
            packets=[p for p in packets if p not in closing]
            packets+=synchronize(arena,row,now)+closing
        if packets:send_actions(packets)

    def retire_world_boss():
        room=session_state.get('room') or {}
        if room.get('map_id')!=world_boss_store.MAP:return
        battle=session_state.get('battle') or {}
        arena=battle.get('actions')
        meta=battle.get('world_boss') or {}
        row=world_boss_store.poll(world_db)
        closed=row['id']!=meta.get('round_id') or row['closed_ms'] is not None
        if not closed and not (arena and arena.pk['finished']):return
        checkpoint()
        clear_match_selection()
        session_state['battle']=session_state['room']=None
        conn.settimeout(0.5)
        checkpoint()

    def enter_world_boss():
        retire_world_boss()
        retire_finished_solo_pve()
        if (session_state.get('battle') or session_state.get('tank_selection')
                or session_state.get('multiplayer_room_id') or session_state.get('started_room')):
            return
        row=world_boss_store.poll(world_db)
        if row['closed_ms'] is not None:
            send_actions([cosmetic_shop.tip(350,'Boss đang nghỉ. Đợt tiếp theo mở sau tối đa 60 giây.')])
            return
        session_state['room']=dict(room_id=1001,name='Boss Thế Giới — Kẻ Hủy Diệt',
            map_id=world_boss_store.MAP,mode=1,room_type=7,state=0,camp=1,ready=1,max_num=1,min_num=1,ob_num=0)
        send_start_battle()

    def ensure_room():
        if session_state["room"] is None:
            session_state["room"] = {
                "room_id": 1001,
                "name": "Phong 5v5 [Bot Gundam]",
                "map_id": 101,
                "mode": 1,
                "room_type": 1,
                "state": 1,
                "camp": 1,
                "ready": 1,
                "max_num": 10,
                "min_num": 2,
                "ob_num": 2,
            }
            configure_room(session_state,world_db)

    def room_char_change_packet():
        pb = serialize_player_brief(
            acct_id=session_state["char_id"],
            char_uuid=session_state["char_uuid"],
            name=session_state["name"],
            level=session_state["level"],
            vip_level=session_state["vip_level"],
            avatar=session_state.get("avatar", 0),
            decorate_id=session_state.get("decorate_id", 0),
            military_star=session_state.get("military_star", 0),
            elo=session_state.get("elo", 1000),
            elo_section=session_state.get("elo_section", 1),
            pre_elo_section=session_state.get("pre_elo_section", 1),
            booster_attack=session_state.get("booster_attack", 0),
        )
        ob = serialize_other_brief(
            tank_id=session_state["tank_id"],
            tank_level=session_state["tank_level"],
            tank_external=session_state["tank_ext"],
            halo_id=session_state.get("halo_id", 0),
            skin_frame_type=session_state.get("skin_frame_type", 0),
            command_skill=guild_combat.command(session_state.get("guild_build", {})),
            **boosters.other_brief(session_state, world_db),
        )
        return make_room_char_change(pb, ob)

    def send_selection(resuming=False):
        nonlocal selection_deadline
        room=session_state.get('room') or {}
        if room.get('room_type')==4 and room.get('map_id') in PVE_MAPS:
            retire_finished_solo_pve(keep_room=True)
            send_start_battle()
            return
        if session_state.get('battle'):
            return
        ensure_room()
        r = session_state['room']
        if session_state.get('tank_selection') and not resuming:
            return  # Repeated matchmaking/ready must not reset the timer.
        if not resuming:
            prebattle_selection.begin(session_state, storage.garage())
        if r['map_id'] in BOT_MAPS:
            from bot_setup import unique_room_roster
            unique_room_roster(session_state)
            from bot_cosmetics import prepare_selection
            prepare_selection(session_state,resuming=resuming)
            r['room_type'] = 9 if r.get('ranked') else 2
        if not resuming:
            ranked_matches.register_selection(session_state,world_db)
        session_state['guild_build'] = guilds.battle_build(world_db)
        selection_deadline = time.monotonic() + session_state['tank_selection']['remaining']
        cbs, _ = get_room_char_briefs(session_state)
        checkpoint()
        packet = _frame(1721, prebattle_selection.pair_payload(
            session_state, cbs, [b['acct_id'] for b in room_bots(session_state)]))
        conn.sendall(packet)
        _dump(addr, 'S->C', packet, tag='GATE-SELECT-TANK')

    def notify_selection(changed_bots=()):
        if multiplayer_gate is not None and multiplayer_gate.selection_updated():
            return
        # S1711 refreshes level/name; S1727 refreshes the chosen head/skin.
        subjects = [dict(acct_id=session_state['char_id'], char_uuid=session_state['char_uuid'],
                         name=session_state['name'], tank_id=session_state['tank_id'],
                         tank_level=session_state['tank_level'], tank_ext=session_state['tank_ext'],
                         halo_id=session_state.get('halo_id', 0),
                         skin_frame_type=session_state.get('skin_frame_type', 0),
                         command_skill=guild_combat.command(session_state.get('guild_build', {})),
                         level=session_state['level'], vip_level=session_state['vip_level'],
                         avatar=session_state.get('avatar', 0), decorate_id=session_state.get('decorate_id', 0),
                         military_star=session_state.get('military_star', 0),
                         elo=session_state.get('elo', 1000), elo_section=session_state.get('elo_section', 1),
                         pre_elo_section=session_state.get('pre_elo_section', 1),
                         booster_attack=session_state.get('booster_attack',0))] + list(changed_bots)
        packets = []
        if (changed_bots and session_state.get('tank_selection')
                and (session_state.get('room') or {}).get('ranked')
                and session_state.get('rank_bot_roster')):
            # S1711 only updates an already-known account. A permanent reserve
            # has its own identity, so first replace the full selection roster.
            # C215 checkpoint already refreshed remaining from the unchanged
            # deadline; do not begin a new selection or reset its timer here.
            cbs, _ = get_room_char_briefs(session_state)
            packets.append(_frame(1721, prebattle_selection.pair_payload(
                session_state, cbs, [bot['acct_id'] for bot in room_bots(session_state)])))
        for subject in subjects:
            command = subject.get('command_skill', 0)
            skin_frame = subject.get('skin_frame_type', 1)
            pb = serialize_player_brief(**{key: subject[key] for key in
                ('acct_id', 'char_uuid', 'name', 'level', 'vip_level', 'avatar', 'decorate_id', 'military_star',
                 'elo', 'elo_section', 'pre_elo_section', 'booster_attack')
                if key in subject})
            ob = serialize_other_brief(tank_id=subject['tank_id'], tank_level=subject['tank_level'],
                tank_external=subject.get('tank_ext', 0), halo_id=subject.get('halo_id', 0),
                skin_frame_type=skin_frame, command_skill=command,
                **(boosters.other_brief(session_state,world_db)
                   if subject['acct_id']==session_state['char_id'] else {}))
            packets.append(make_room_char_change(pb, ob))
            packets.append(_frame(1727, prebattle_selection.selected_payload(subject['acct_id'],
                subject['tank_id'], struct.unpack_from('<I', ob, 25)[0], skin_frame, command)))
        data = b''.join(packets)
        conn.sendall(data)
        _dump(addr, 'S->C', data, tag='GATE-TANK-SELECTED')

    def finish_selection():
        nonlocal selection_deadline
        if not session_state.get('tank_selection') or session_state.get('battle'):
            return
        selection_deadline = None
        session_state.pop('tank_selection')
        locked = _frame(1728, struct.pack('<III', session_state['char_id'], session_state['tank_id'], 0))
        # Commit the battle before sending lock/start: reconnect cannot replay a
        # confirmed selection. The per-match UUID remains through battle resume.
        send_start_battle(prefix=locked)

    def clear_match_selection():
        nonlocal selection_deadline
        selection_deadline = None
        prebattle_selection.restore_primary(session_state, storage.garage())

    def prepare_battle_start(r, resuming):
        if r['map_id'] in BOT_MAPS:
            from bot_setup import unique_room_roster
            unique_room_roster(session_state)
            r['room_type']=9 if r.get('ranked') else 2  # Native ranked or normal PvP.
        r["state"] = 1  # RST_BATTLE
        if not resuming:
            session_state['guild_build']=guilds.battle_build(world_db)
            session_state['booster_build']=boosters.battle_build(world_db,r)
            session_state["battle"] = {"scene_id": r["room_id"], "loaded": 0, "entered": False}
            from bot_policy import prepare_match
            prepare_match(session_state)
            if r.get('room_type')==4:
                session_state['battle']['pve_run']=uuid.uuid4().hex
                pve_progress.prepare_run(session_state,world_db)
            elif r.get('room_type')==7 and r['map_id']==world_boss_store.MAP:
                row=world_boss_store.poll(world_db)
                if row['closed_ms'] is not None:
                    session_state['battle']=None
                    r['state']=0
                    send_actions([cosmetic_shop.tip(350,'Boss đang nghỉ. Hãy chờ đợt tiếp theo.')])
                    return
                session_state['battle']['world_boss']=dict(round_id=row['id'],run=uuid.uuid4().hex,
                    hp=row['hp'],remaining_ms=max(0,row['end_ms']-world_boss_store.now_ms()))
            session_state["bot"]["hp"] = session_state["bot"]["max_hp"]
        ranked_matches.start_metadata(session_state)
        if not resuming:
            ranked_matches.register_selection(session_state,world_db)
        cbs, _ = get_room_char_briefs(session_state)
        f_start = make_start_game(
            scene_id=r["room_id"],
            map_id=r["map_id"],
            room_type=r["room_type"],
            char_data=cbs,
            back_data=[],
            enter_type=0,
        )
        init_rates = make_loaded_rate(session_state["char_id"], delay=15, loaded=session_state["battle"]["loaded"])
        for bot in room_bots(session_state):
            init_rates += make_loaded_rate(bot["acct_id"], delay=10, loaded=100)
        return f_start + init_rates, len(cbs)

    def send_start_battle(resuming=False, prefix=b''):
        ensure_room()
        r = session_state['room']
        if session_state['battle'] is not None and not resuming:
            return  # Ignore duplicate start requests during load or battle.
        pve_entry_map = None
        if not resuming and r.get('room_type') == 4:
            pve_entry_map = r.get('pve_requested_map_id') or r['map_id']
        try:
            prepared = prepare_battle_start(r, resuming)
            if prepared is None:
                return
            stamina_packet = checkpoint(pve_entry_map=pve_entry_map)
        except BaseException as exc:
            if pve_entry_map is None:
                raise
            # Disconnect cleanup must never save a provisional, unpaid run.
            session_state['battle'] = None
            r['state'] = 0
            if not isinstance(exc, ValueError):
                raise
            send_actions([cosmetic_shop.tip(350, str(exc))])
            return
        data, fighter_count = prepared
        if stamina_packet is not None:
            prefix += _frame(*stamina_packet)
        send_native(prefix + data, 'GATE-START-GAME')
        log.info(
            f"[sixcube] {addr} [GATE] Loading battle scene {r['room_id']}, map {r['map_id']}, {fighter_count} fighters (not entered yet)",
        )

    def retire_finished_solo_pve(*,restore_saved=False,keep_room=False):
        room=session_state.get('room') or {}
        if not boosters.is_pve(room):return
        battle=session_state.get('battle')
        actions=battle.get('actions') if battle else None
        if battle and not actions and restore_saved and saved_arena:
            from battle_persistence import decode
            if not decode(saved_arena).get('pk',{}).get('finished'):return
            actions=battle['actions']=restore_arena(session_state,saved_arena)
        if not actions or actions.geometry.id not in PVE_MAPS or not actions.pk or not actions.pk['finished']:return
        checkpoint()  # Result/reward is durable before its run ID is retired.
        clear_match_selection()
        session_state['battle']=None
        if keep_room:room['state']=0
        else:session_state['room']=None
        session_state['bot']['in_room']=True
        ensure_test_ally(session_state)['in_room']=True
        conn.settimeout(0.5)
        checkpoint()
        send_actions([events_state.sign_in_packet(events_state.sign_in_snapshot(world_db))])

    def enter_solo_pve(map_id,request_id):
        retire_finished_solo_pve()
        if session_state.get('battle') or session_state.get('tank_selection'):return
        try:
            room = pve_progress.prepare_room(world_db, map_id)
        except ValueError as exc:
            send_actions([cosmetic_shop.tip(request_id, str(exc))])
            return
        session_state['room'] = room
        _, rcbs = get_room_char_briefs(session_state)
        enter = enter_room_packet(session_state, rcbs)
        # A waiting-room edit is durable before S1700. An immediate reconnect
        # must not reload the previous difficulty after its ACK was received.
        if request_id!=304:checkpoint()
        conn.sendall(enter)
        _dump(addr,'S->C',enter,tag='PVE-ENTER-ROOM')
        if request_id==304:send_start_battle()

    try:
        _tune(conn)
        conn.settimeout(0.5)
        last_rx = time.monotonic()
        # Step 1: Check if this is an immediate policy-file-request
        # Non-blocking peek for 60ms to see if Flash sent <policy-file-request/>
        r, _, _ = select.select([conn], [], [], 0.06)
        if r:
            chunk = conn.recv(1024)
            if chunk:
                last_rx = time.monotonic()
                buf += chunk
                _dump(addr, "C->S", chunk, tag="PROBE", redact=b"<policy-file-request" not in chunk)
                if b"<policy-file-request" in chunk:
                    conn.sendall(POLICY)
                    _dump(addr, "S->C", POLICY, tag="POLICY")
                    log.info(f"[sixcube] {addr} answered socket policy probe")
                    return

        # Step 2: Send Flash CNetConnection encryption handshake (00 00)
        # This tells ActionScript 3: encryptMode=0, keyLen=0 -> state becomes NS_WORKING
        conn.sendall(b"\x00\x00")
        saw_init_net = True
        _dump(addr, "S->C", b"\x00\x00", tag="HANDSHAKE")
        log.info(f"[sixcube] {addr} sent CNetConnection initNet (00 00)")

        # Step 3: Handle protocol frames
        while True:
            tick_actions()
            frames = _pop_frames(buf)
            if not frames:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    idle = time.monotonic() - last_rx
                    if role == "UNKNOWN" and idle > 30.0:
                        log.info(f"[sixcube] {addr} [UNKNOWN] handshake timeout")
                        break
                    if not session_state.get("battle") and idle > 600.0:
                        log.info(f"[sixcube] {addr} [{role}] idle timeout")
                        break
                    # The next loop starts with tick_actions; don't tick/save
                    # twice back-to-back before reading pending client input.
                    continue
                except (ConnectionResetError, BrokenPipeError):
                    log.info(f"[sixcube] {addr} [{role}] peer reset connection")
                    break

                if not chunk:
                    log.info(f"[sixcube] {addr} [{role}] peer closed connection")
                    break

                last_rx = time.monotonic()
                buf += chunk
                if len(buf) > 262144:
                    raise ValueError('Receive buffer limit exceeded')
                frames = _pop_frames(buf)

            for fr in frames:
                _dump(addr, "C->S", fr, tag=role)
                if fr.startswith(b"<policy-file-request"):
                    conn.sendall(POLICY)
                    _dump(addr, "S->C", POLICY, tag="POLICY")
                    return

                if len(fr) < 8:
                    continue

                mid = struct.unpack_from("<H", fr, 2)[0]
                payload = fr[8:]
                log.debug("[sixcube] %s [%s] frame id=0x%04x len=%s", addr, role, mid, len(fr))

                if role == "UNKNOWN":
                    role = _identify_role(mid, payload)
                    if role != "UNKNOWN":
                        log.info("[sixcube] %s identified as %s socket", addr, role)

                if role == "AUTH":
                    _handle_auth(conn, addr, mid, payload)
                elif role == "GATE":
                    if session_state.get('tank_selection') and (
                            mid in (304, 600, 601) or mid == 602 and payload and payload[0] not in (1, 24)):
                        continue  # The native choice screen has no room/team editing controls.
                    if not owns_world and mid not in (52, 54, 61):
                        raise ValueError('GATE must bind a valid account session first')
                    if multiplayer_gate is not None and multiplayer_gate.handle(mid, payload):
                        continue
                    if gate_progression.handles(mid):
                        gate_progression.send(conn, session_state, mid, payload, world_db)
                        continue  # These features manage their own persistence.

                    if mid == 0x003D:
                        # Only C61 requests S1003. Unsolicited replies make
                        # Flash display time since the last request as RTT.
                        f_tick = make_tick(0)
                        conn.sendall(f_tick)
                        _dump(addr, "S->C", f_tick, tag="GATE-TICK")
                        continue  # Ping changes no world state to checkpoint.

                    elif mid in (economy_actions.REQUEST, normal_shop.REQUEST):
                        if not lobby_ready:
                            continue  # Wait for the authenticated owner's final lobby sync.
                        if mid == normal_shop.REQUEST:
                            packets, error = normal_shop.apply(session_state, payload, world_db, shop_context)
                            if not error and any(message == 1150 for message, _ in packets):
                                tanks_db = _garage_index()
                        else:
                            packets, _ = economy_actions.apply(session_state, payload, world_db, economy_context)
                        conn.sendall(frame_packets(packets))
                        continue  # Each feature commits its own inventory, wallet and receipt.

                    elif mid == offline_mail.REQUEST:
                        try:
                            offline_mail.decode_request(payload)
                        except ValueError:
                            pass  # Invalid input must not opt an old client in.
                        else:
                            mail_extension = True
                        packets, error = offline_mail.apply(session_state, payload, world_db)
                        if not error and any(message == 1150 for message, _ in packets):
                            # A mail claim can add a permanent tank. Reload the
                            # same GATE owner's lookup before its next command.
                            tanks_db = _garage_index()
                        response = frame_packets(packets)
                        conn.sendall(response)
                        continue  # Mail/claim receipt already committed atomically.

                    elif mid == world_boss_store.META_REQUEST:
                        if not lobby_ready:
                            continue
                        try:
                            world_boss_store.validate_meta_request(payload)
                        except ValueError:
                            continue
                        boss_metadata=True
                        sync_world_boss(True)
                        continue  # Negotiation/snapshot changes no player world.

                    elif mid in (350, 556, 557):
                        if not lobby_ready:
                            continue
                        if mid == 350:
                            if len(payload) not in (0, 4):
                                continue
                            enter_world_boss()
                        else:
                            if payload:
                                continue
                            boss_ui_open = mid == 556
                            if boss_ui_open:
                                sync_world_boss(True)
                            continue

                    elif mid == pve_stamina.REQUEST:
                        retire_finished_solo_pve(keep_room=True)
                        packets, error = pve_stamina.apply(session_state, payload, world_db)
                        if not error:
                            packets = list(packets) + quests.record_event(world_db, session_state, 'stamina')
                        response = frame_packets(packets)
                        conn.sendall(response)
                        _dump(addr, 'S->C', response, tag='PVE-STAMINA')
                        if error:
                            log.warning('[sixcube] Stamina purchase rejected: %s', error)
                        continue  # The wallet and personal stamina already committed together.

                    elif mid == 154:
                        packets, error = awards.apply(session_state, payload, world_db, mail_extension=mail_extension)
                        response = frame_packets(packets)
                        conn.sendall(response)
                        _dump(addr, 'S->C', response, tag='AWARD')
                        if error:
                            log.warning('[sixcube] Award claim rejected: %s', error)
                        continue

                    elif mid in (79,88):
                        from player_settings import save
                        try:
                            reply_id,body=save(mid,payload)
                        except (ValueError,UnicodeError) as exc:
                            log.warning(f'[sixcube] Invalid character settings: {exc}')
                            continue
                        reply=_frame(reply_id,body)
                        conn.sendall(reply)
                        _dump(addr,'S->C',reply,tag='GATE-SETTINGS-SAVED')
                        continue

                    elif mid in boosters.REQUESTS:
                        packets,error=boosters.apply(session_state,mid,payload,world_db)
                        response=frame_packets(packets)
                        conn.sendall(response)
                        _dump(addr,'S->C',response,tag='BOOSTER')
                        if error:log.warning('[sixcube] Booster C%s rejected: %s',mid,error)
                        elif session_state.get('room'):notify_selection()
                        continue

                    elif mid in (155,423,424,425,426,427,430,560):
                        packets,error = crystals.apply(session_state,mid,payload,world_db)
                        if not error:
                            if any(message == 1150 for message, _ in packets):
                                tanks_db = _garage_index()
                            packets = list(packets) + achievements.refresh_packets(world_db)
                        response=frame_packets(packets)
                        conn.sendall(response)
                        _dump(addr,'S->C',response,tag='CRYSTAL')
                        if mid==427 and not error:
                            tanks_db = _garage_index()
                        if error:log.warning(f'[sixcube] Crystal request rejected: {error}')
                        continue

                    elif mid in guilds.REQUESTS or mid == 250 and guilds.is_purchase(payload):
                        packets, error = guild_protocol.apply(session_state, mid, payload, world_db)
                        data = frame_packets(packets)
                        if data:
                            conn.sendall(data)
                            _dump(addr, 'S->C', data, tag='GUILD')
                        if not error:
                            session_state['guild_build'] = guilds.battle_build(world_db)
                            if session_state.get('room') or session_state.get('tank_selection'):
                                checkpoint()
                                notify_selection()
                        log.log(logging.WARNING if error else logging.INFO, f'[sixcube] Guild C{mid}: {error or "saved"}')
                        continue

                    elif mid == player_chat.MESSAGE:
                        if chat_inbox is not None:
                            packets = player_chat.HUB.send(session_state, world_db, multiplayer_gate, payload)
                            conn.sendall(frame_packets(packets))
                        continue

                    elif mid == player_chat.PING:
                        now = time.monotonic()
                        if chat_inbox is not None and now - last_chat_ping >= 1.0:
                            ping = player_chat.HUB.ping(session_state, multiplayer_gate, payload)
                            if ping:
                                last_chat_ping = now
                                conn.sendall(_frame(*ping))
                        continue

                    elif mid in (player_chat.BLOCK_ADD, player_chat.BLOCK_DELETE):
                        if chat_inbox is not None:
                            packets = player_chat.change_block(world_db, session_state['char_id'], mid, payload, chat_blocks)
                            if packets:
                                conn.sendall(frame_packets(packets))
                        continue

                    elif mid in godot_protocol.REQUESTS:
                        packets = godot_protocol.apply(session_state, mid, payload, world_db)
                        if (mid == 422 and any(m == 1151 for m, _ in packets)) or any(m == 1150 for m, _ in packets):
                            tanks_db = _garage_index()
                        if mid == 422 and any(m == 1151 for m, _ in packets):
                            packets = list(packets) + achievements.refresh_packets(world_db)
                        if packets:
                            conn.sendall(frame_packets(packets))
                        continue

                    elif mid == 75:
                        changed,packets,error=character_rename.apply(session_state,payload,world_db)
                        reply=frame_packets(packets)
                        if changed:
                            reply+=_template_batch([f for f in GATE_TEMPLATES if struct.unpack_from('<H',f,2)[0]==1016],session_state)
                        conn.sendall(reply)
                        if changed and session_state.get('room'):
                            notify_selection()
                        continue

                    elif mid in (153,250):
                        goods_id = struct.unpack_from('<iI', payload)[1] if mid == 250 and len(payload) >= 8 else 0
                        tagged_purchase = mid == 250 and bool(normal_shop.purchase_token(payload))
                        if tagged_purchase and not lobby_ready:
                            continue
                        normal_purchase = mid == 250 and (tagged_purchase or normal_shop.has_offer(goods_id))
                        if normal_purchase:
                            packets, error = normal_shop.apply_c250(session_state, payload, world_db)
                        elif mid == 153:
                            packets, error = events_state.try_use_bag_item(session_state, payload, world_db)
                            if packets is None:
                                packets, error = bag_items.try_use(session_state, payload, world_db)
                            if packets is None:
                                packets, error = normal_shop.try_use_box(session_state, payload, world_db)
                            if packets is None:
                                packets, error = cosmetic_shop.apply(session_state, mid, payload, world_db)
                        else:
                            packets,error = cosmetic_shop.apply(session_state,mid,payload,world_db)
                        if not error:
                            if any(message == 1150 for message, _ in packets):
                                tanks_db = _garage_index()
                            if not normal_purchase:
                                packets = list(packets) + achievements.refresh_packets(world_db)
                        reply=frame_packets(packets)
                        conn.sendall(reply)
                        _dump(addr,'S->C',reply,tag='GATE-COSMETIC-SHOP')
                        if error:log.warning(f'[sixcube] Shop: {error}')
                        elif mid == 153 and session_state.get('room'):
                            conn.sendall(room_char_change_packet())
                        continue  # Profile/inventory committed atomically; no battle checkpoint.

                    elif mid == 0x0034:
                        # Version 1.0.1.8480 -> Send Version OK
                        f_ver = _frame(0x0387, b"\x00\x00")
                        conn.sendall(f_ver)
                        _dump(addr, "S->C", f_ver, tag="GATE-VER-OK")

                    elif mid == 0x0036:
                        if owns_world:
                            continue
                        ident, game_token = characters.bind(payload)
                        world_lock = characters.acquire(ident, game_token)
                        world_connections.enter_context(storage.for_profile(ident))
                        world_db = world_connections.enter_context(storage.connection())
                        session_state, saved_arena = storage.load_world()
                        with storage.connection(write=True) as rank_db:
                            session_state.update(ranked_matches.brief(rank_db,ident))
                        session_state['game_token'] = game_token
                        pve_stamina.initialize()
                        try:
                            boosters.initialize()
                            pve_progress.initialize()
                        except ValueError as exc:
                            log.warning('[sixcube] Booster starter deferred: %s',exc)
                        session_state['booster_attack']=boosters.score(world_db)
                        owns_world = True
                        guild_inbox = guild_protocol.register(ident)
                        mail_inbox = offline_mail.subscribe(ident)
                        tanks_db = _garage_index()
                        if session_state['battle']:
                            session_state['battle']['entered'] = False
                            session_state['battle']['loaded'] = 0
                        from multiplayer_gate import MultiplayerGate
                        multiplayer_gate = MultiplayerGate(conn, session_state, world_db, sys.modules[__name__], checkpoint)
                        f_pick = _frame(1008, _pstr(session_state['char_uuid']))
                        conn.sendall(f_pick)
                        _dump(addr, "S->C", f_pick, tag="GATE-PICK-APPROVED")
                        log.info(f"[sixcube] {addr} [GATE] Sent Char Pick Approved")

                    elif mid == 0x0038:
                        characters.validate_enter(payload, session_state)
                        # World Enter -> Send CharData, Garage/Items (1150/1100), and Lobby Complete
                        # immediately so Godot never blocks waiting on Flash-only 0x0048 (72).
                        if len(GATE_TEMPLATES) >= 24:
                            batch = _template_batch(GATE_TEMPLATES[3:24], session_state)
                            conn.sendall(batch)
                            _dump(addr, "S->C", batch, tag="GATE-WORLD-SYNC-ALL")
                            log.info(f"[sixcube] {addr} [GATE] Sent full WorldEnter sync (frames 3..23, {len(batch)}b)")
                        elif len(GATE_TEMPLATES) >= 12:
                            batch = _template_batch(GATE_TEMPLATES[3:12], session_state)
                            conn.sendall(batch)
                            _dump(addr, "S->C", batch, tag="GATE-CHARDATA-BATCH")
                        else:
                            f_enter = _frame(0x03ED, b"\x97\xc6\xc9\x01\x0e\x15\x3b\x2c\x00\x00")
                            conn.sendall(f_enter)
                            _dump(addr, "S->C", f_enter, tag="GATE-ENTER-FALLBACK")
                        if not lobby_sync_started:
                            send_lobby_sync()
                            if multiplayer_gate is not None and multiplayer_gate.mark_ready():
                                resume_sent = True
                            send_actions(deliver_boss_rewards())
                            sync_world_boss(True)
                            retire_world_boss()

                            if not resume_sent:
                                retire_finished_solo_pve(restore_saved=True)
                            if not resume_sent and session_state['room']:
                                resume_sent = True
                                r = session_state['room']
                                if r.get('room_type') == 7:
                                    send_start_battle(resuming=True)
                                    continue
                                _, rcbs = get_room_char_briefs(session_state)
                                packet = enter_room_packet(session_state, rcbs)
                                conn.sendall(packet)
                                _dump(addr, 'S->C', packet, tag='RESTORE-ROOM')
                                if session_state['battle']:
                                    send_start_battle(resuming=True)
                                elif session_state.get('tank_selection'):
                                    send_selection(resuming=True)

                    elif mid in (0x0048, 0x00A5):
                        if not session_state.get('battle') and time.time() >= session_state['season_ends_at']:
                            with storage.connection(write=True) as rank_db:
                                session_state.update(ranked_matches.brief(rank_db, storage.profile_id()))
                            conn.sendall(_frame(*ranked_matches.season_packet(session_state['season_ends_at'])))
                        # Client data stat (72) / RequestContainerItemMessage (165):
                        # Refresh inventory & garage snapshots when requested explicitly.
                        refresh_frames = [
                            f for f in GATE_TEMPLATES[12:24]
                            if struct.unpack_from('<H', f, 2)[0] in (1100, 1150, 1023)
                        ]
                        if refresh_frames:
                            batch = _template_batch(refresh_frames, session_state)
                            conn.sendall(batch)
                            _dump(addr, "S->C", batch, tag="GATE-BAG-REFRESH")
                        send_lobby_sync()

                    elif mid == 0x025F:
                        gate_rooms.send_hall(
                            session_state, world_db, send=send_native, addr=addr,
                            retire_finished_solo_pve=retire_finished_solo_pve, retire_world_boss=retire_world_boss,
                            shared_rooms=multiplayer_gate.hall_rooms() if multiplayer_gate and multiplayer_gate.enabled
                            and payload[:1] in (b'\x01', b'\x02') else (),
                        )

                    elif mid==558 and len(payload)>=4:
                        map_id,=struct.unpack_from('<I',payload)
                        from pve_catalog import REQUEST_MAPS
                        if map_id not in REQUEST_MAPS:
                            send_actions([cosmetic_shop.tip(mid,'Màn PvE không hợp lệ.')])
                        else:
                            # Native best-record response. No fabricated speed records.
                            send_actions([(1516,struct.pack('<IIIHB',map_id,0,0,0,1))])

                    elif mid==304:
                        if len(payload)<4:
                            send_actions([cosmetic_shop.tip(mid,'Yêu cầu vào màn PvE không hợp lệ.')])
                        else:
                            req_map = struct.unpack_from('<I', payload)[0]
                            tutor_remap = {82: 1, 101: 101, 102: 14, 103: 7, 150: 101, 151: 7, 152: 4, 153: 1, 166: 12, 167: 14, 168: 12, 175: 7}
                            if req_map in tutor_remap:
                                retire_finished_solo_pve()
                                if session_state.get('battle') or session_state.get('tank_selection'):
                                    continue
                                real_map = tutor_remap[req_map]
                                session_state['room'] = dict(
                                    room_id=1001, name=f'Huấn luyện {req_map}', map_id=real_map,
                                    mode=1, room_type=2, ranked=False, state=0, camp=1, ready=1,
                                    max_num=2, min_num=2, ob_num=0,
                                )
                                configure_room(session_state, world_db)
                                _, rcbs = get_room_char_briefs(session_state)
                                enter = make_enter_room_ok(
                                    room_id=1001, create_id=session_state['char_id'], max_num=2,
                                    min_num=2, ob_num=0, name=session_state['room']['name'], room_type=2,
                                    mode=1, char_vec=rcbs, room_config=serialize_room_config(real_map),
                                )
                                conn.sendall(enter)
                                send_actions(quests.record_event(world_db, session_state, 'tutor', req_map))
                                send_start_battle()
                            else:
                                enter_solo_pve(req_map, mid)

                    elif mid in (0x0258, 0x0259):
                        if not gate_rooms.enter(
                            session_state, world_db, mid, payload, send=send_native, addr=addr,
                            send_actions=send_actions, enter_solo_pve=enter_solo_pve,
                        ):
                            continue

                    elif mid == 0x00C8:
                        retire_finished_solo_pve(keep_room=True)
                        if session_state["battle"] or session_state.get('tank_selection'):
                            continue
                        # ChangeBattleTank (200) -> original garage flag update + room slot.
                        slen = struct.unpack_from("<H", payload, 0)[0] if len(payload) >= 2 else 0
                        tank_uuid = payload[2 : 2 + slen].decode("utf-8", "ignore") if len(payload) >= 2 + slen else ""
                        log.info(f"[sixcube] {addr} [GATE] ChangeBattleTank request: uuid={tank_uuid}")
                        tank_info = tanks_db.get(tank_uuid)
                        if tank_info is None:
                            continue  # A missing instance cannot be updated by the client.
                        old_flags = {r['uuid']:r['ext_flag'] for r in garage_for_state(session_state)}
                        session_state['selected_tank_uuid'] = tank_info['uuid']
                        session_state["tank_id"] = tank_info["tank_id"]
                        session_state["tank_level"] = tank_info["level"]
                        session_state['tank_strength'] = tank_info.get('stth_level',0)
                        session_state["tank_ext"] = tank_info["external_id"]
                        session_state["halo_id"] = tank_info.get("halo_id", 0)
                        session_state["skin_frame_type"] = tank_info.get("skin_frame_type", 0)
                        from bot_setup import unique_room_roster
                        rerolled_bots=unique_room_roster(session_state)
                        checkpoint()
                        changed = [r for r in garage_for_state(session_state)
                                   if r['ext_flag']!=old_flags[r['uuid']]]
                        # Clear the previous flag before setting the new one.
                        changed.sort(key=lambda r: bool(r['ext_flag'] & 2))
                        for record in changed:
                            update = _frame(1151,tank_instance_payload(record)+b'\x08')  # TIOT_EXT_FLAG
                            conn.sendall(update)
                            _dump(addr,'S->C',update,tag='GATE-TANK-UPDATE')

                        log.info(
                            f"[sixcube] {addr} [GATE] Switched active tank to ID {session_state['tank_id']} (ext={session_state['tank_ext']}, lvl={session_state['tank_level']})",
                        )

                        pb = serialize_player_brief(
                            acct_id=session_state["char_id"],
                            char_uuid=session_state["char_uuid"],
                            name=session_state["name"],
                            level=session_state["level"],
                            vip_level=session_state["vip_level"],
                            avatar=session_state.get('avatar', 0),
                            decorate_id=session_state.get('decorate_id', 0),
                            military_star=session_state.get('military_star', 0),
                            booster_attack=session_state.get('booster_attack', 0),
                        )
                        ob = serialize_other_brief(
                            tank_id=session_state["tank_id"],
                            tank_level=session_state["tank_level"],
                            tank_external=session_state["tank_ext"],
                            halo_id=session_state["halo_id"],
                            skin_frame_type=session_state["skin_frame_type"],
                            **boosters.other_brief(session_state,world_db),
                        )
                        if session_state["room"] is not None:
                            f_change = room_char_change_packet()
                            conn.sendall(f_change)
                            _dump(addr, "S->C", f_change, tag="GATE-ROOM-CHAR-CHANGE")
                            for bot in rerolled_bots:
                                changed_bot=make_room_char_change(
                                    serialize_player_brief(acct_id=bot['acct_id'],char_uuid=bot['char_uuid'],name=bot['name'],
                                        level=max(1, min(40, int(bot.get('level') or 36))),
                                        vip_level=int(bot.get('vip_level', 6)),
                                        avatar=bot.get('avatar', 0), decorate_id=bot.get('decorate_id', 0),
                                        military_star=bot.get('military_star', 0)),
                                    serialize_other_brief(tank_id=bot['tank_id'],tank_level=bot['tank_level'],tank_external=bot['tank_ext'],halo_id=bot.get('halo_id',0)))
                                conn.sendall(changed_bot)
                                _dump(addr,'S->C',changed_bot,tag='GATE-BOT-TANK-CHANGE')
                            log.info(
                                f"[sixcube] {addr} [GATE] Broadcasted NotifyRoomCharChange (1711) for tank {session_state['tank_id']}",
                            )

                    elif mid in (203,204,207,210):
                        if mid == 210:
                            record, packets, error = tank_halos.apply(session_state,payload,world_db)
                        elif mid == 207:
                            record, packets, error = tank_skins.apply(session_state,payload,world_db)
                        else:
                            record, packets, error = tank_upgrade.apply(session_state,mid,payload,world_db)
                        if record is not None:
                            tanks_db[record['uuid']] = tanks_db[str(record['tank_id'])] = record
                            if session_state.get('tank_selection'):
                                chosen = next(
                                    (r for r in garage_for_state(session_state)
                                     if r['uuid'] == session_state.get('match_tank_uuid')),
                                    None,
                                )
                                if chosen is not None:
                                    prebattle_selection.use_tank(session_state, chosen)
                                    notify_selection()
                        for packet_id, body in packets:
                            response = _frame(packet_id,body)
                            conn.sendall(response)
                            _dump(addr,'S->C',response,tag='GATE-TANK-SKIN' if mid==207 else 'GATE-TANK-UPGRADE')
                        if not error:
                            extra = achievements.refresh_packets(world_db) + quests.login_packets(world_db, session_state)
                            if extra:
                                conn.sendall(b''.join(_frame(m, b) for m, b in extra))
                        if record is not None and session_state.get('room') and (mid==203 or session_state.get('selected_tank_uuid')==record['uuid']):
                            conn.sendall(room_char_change_packet())
                        log.log(logging.WARNING if error else logging.INFO, f'[sixcube] tank {"skin" if mid==207 else "upgrade"} C{mid}: {error or "saved"}')
                        continue

                    elif mid == 0x025A:
                        if not gate_rooms.apply_operation(
                            session_state, mid, payload, send=send_native, send_actions=send_actions,
                            addr=addr, set_timeout=conn.settimeout, checkpoint=checkpoint,
                            clear_match_selection=clear_match_selection,
                            retire_finished_solo_pve=retire_finished_solo_pve, send_selection=send_selection,
                        ):
                            continue

                    elif mid == 0x0262:
                        # ROOM_LADDER_PVP=9 goes directly to native selection.
                        if not payload or any(payload[1:]) or payload[0] not in (1,2,9):
                            continue
                        if payload[0]==9:
                            if session_state.get('battle') or session_state.get('tank_selection'):
                                continue
                            try:
                                ranked_matches.validate_entry(world_db, session_state)
                            except ValueError as exc:
                                send_native(_frame(*cosmetic_shop.tip(mid, str(exc))))
                                continue
                            if not ranked_matches.prepare_room(session_state,world_db):
                                continue
                        send_selection()

                    elif mid == 215:
                        try:
                            record = prebattle_selection.select(session_state, payload, storage.garage(), SUPPORTED_TANKS)
                        except ValueError as exc:
                            log.warning('[sixcube] select tank: %s', exc)
                            continue
                        if record is not None:
                            from bot_setup import unique_room_roster
                            changed_bots = unique_room_roster(session_state)
                            checkpoint()
                            notify_selection(changed_bots)

                    elif mid == 614:
                        if (session_state.get('tank_selection') and len(payload) >= 4
                                and not any(payload[4:])
                                and struct.unpack_from('<I', payload)[0] == session_state['room']['room_id']):
                            finish_selection()

                    elif mid == 611 and session_state.get('tank_selection'):
                        clear_match_selection()
                        session_state['room'] = None
                        checkpoint()
                        conn.sendall(_frame(1017, b''))

                    elif mid == 0x025D:
                        if not gate_battle.update_loading(session_state, payload, send=send_native, addr=addr):
                            continue

                    elif mid == 0x0228:
                        if not gate_battle.enter(
                            session_state, world_db, payload, saved_arena, send=send_native,
                            send_actions=send_actions, addr=addr, retire_world_boss=retire_world_boss,
                            start_ticks=start_battle_ticks, report_entry_error=report_battle_entry_error,
                        ):
                            continue

                    elif mid in (501, 503, 510, 514):
                        update = gate_battle.apply_input(session_state, mid, payload)
                        if update is not None:
                            send_battle_update(*update)
                            continue

                    elif mid in (509, 512, 513, 613):
                        gate_battle.exit_battle(
                            session_state, world_db, mid, payload, send=send_native,
                            send_actions=send_actions, set_timeout=conn.settimeout,
                            checkpoint=checkpoint, clear_match_selection=clear_match_selection,
                        )
                        continue

                    elif mid == 0x025B:
                        if not gate_rooms.set_map(
                            session_state, world_db, mid, payload, send=send_native, send_actions=send_actions,
                            checkpoint=checkpoint,
                        ):
                            continue

                    elif mid == 0x0260:
                        # RequestOutHall (608) is not a ping request.
                        pass

                elif role == "CHAT":
                    _handle_chat(conn, addr, mid, payload)

                if role == "GATE" and mid not in (0x025F, 0x0260, 0x0048, 0x00A5, 0x0034):
                    checkpoint()

    except Exception as exc:
        _record_error(addr,role,exc)
    finally:
        if chat_inbox is not None:
            player_chat.HUB.unregister(session_state['char_id'], chat_inbox)
        if multiplayer_gate is not None:
            _cleanup_step(addr, role, 'Shared room disconnect error', multiplayer_gate.disconnect)
        _cleanup_step(addr, role, 'checkpoint error', checkpoint)
        if guild_inbox is not None:
            _cleanup_step(addr, role, 'Guild disconnect error', guild_protocol.unregister,
                          session_state['char_id'], guild_inbox)
        if mail_inbox is not None:
            _cleanup_step(addr, role, 'Mail disconnect error', offline_mail.unsubscribe,
                          session_state['char_id'], mail_inbox)
        _cleanup_step(addr, role, 'World connection close error', world_connections.close)
        if world_lock is not None:
            _cleanup_step(addr, role, 'World lock release error', world_lock.release)
        _cleanup_step(addr, role, 'Client socket close error', conn.close)
        log.info(f"[sixcube] {addr} [{role}] closed (init={saw_init_net})")


def _run_client(conn, addr):
    try:
        _client_handler(conn, addr)
    finally:
        _CONN_SEMAPHORE.release()


def _serve(bind="0.0.0.0", ready=None, errors=None) -> None:
    global GATE_TEMPLATES
    from cpp_backend import initialize as initialize_acceleration
    initialize_acceleration()
    characters.initialize()
    guilds.initialize()
    player_chat.initialize()
    offline_mail.initialize()
    world_boss_store.initialize()
    ranked_matches.initialize()
    with storage.connection(write=True) as db:
        achievements.recover_level_six_firsts(db)
    GATE_TEMPLATES = load_templates()
    preload_battle_caches()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sys.platform == "win32":
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind, LISTEN_PORT))
        except OSError as exc:
            log.exception("[sixcube] bind :%s failed", LISTEN_PORT)
            if errors is not None:
                errors.append(exc)
            if ready is not None:
                ready.set()
            return
        sock.listen(128)
        if ready is not None:
            ready.set()
        log.info(f"[sixcube] listening :{LISTEN_PORT} (AUTH/GATE/CHAT ready)")
        while True:
            try:
                conn, addr = sock.accept()
                if not _CONN_SEMAPHORE.acquire(blocking=False):
                    log.warning("[sixcube] Connection limit reached; rejecting %s", addr)
                    try:
                        conn.close()
                    except OSError:
                        pass
                    continue
                try:
                    threading.Thread(target=_run_client, args=(conn, addr), daemon=True).start()
                except RuntimeError as exc:
                    _CONN_SEMAPHORE.release()
                    _cleanup_step(addr, 'UNKNOWN', 'Client socket close error', conn.close)
                    _record_error(addr, 'UNKNOWN', exc, 'Client thread start error')
            except OSError as exc:
                import errno as _errno
                if exc.errno in (_errno.EBADF, _errno.EINVAL):
                    break
                log.exception("[sixcube] accept error")
                time.sleep(0.05)


def _serve_checked(bind, ready, errors):
    try:
        _serve(bind, ready, errors)
    except Exception as exc:
        log.exception("[sixcube] Server failed")
        if not ready.is_set():
            errors.append(exc)
            ready.set()


def start_sixcube(bind="0.0.0.0") -> None:
    # Fail required-cpp mode synchronously, before launching a daemon thread.
    from cpp_backend import initialize as initialize_acceleration
    initialize_acceleration()
    ready = threading.Event()
    errors: list[Exception] = []
    threading.Thread(target=_serve_checked, args=(bind, ready, errors), daemon=True).start()
    if bind == "127.0.0.1" and not ready.wait(60):
        raise RuntimeError("Native local server did not become ready; see the error above")
    if errors:
        raise RuntimeError(f"Native server failed to start on :{LISTEN_PORT}: {errors[0]}") from errors[0]


if __name__ == "__main__":
    from server_logging import configure
    from storage_import import initialize
    configure()
    initialize()
    _serve()
