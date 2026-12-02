"""Native GATE commands for local room state and hall replies."""
import struct

import boosters
import bot_setup
import cosmetic_shop
import guild_combat
from battle_entry import ensure_test_ally
from bot_setup import BOT_MAPS, MODE_MAPS, configure_room, load_setup, room_bots
from lobby_protocol import (
    make_enter_room_ok, make_hall_display_list, make_room_map, make_room_op, parse_room_map,
    serialize_char_brief, serialize_other_brief, serialize_player_brief,
    serialize_room_char_brief, serialize_room_config, serialize_room_info,
)
from server_logging import get_logger

log = get_logger('sixcube')

# A true result from a room mutation asks the socket loop to checkpoint.


def get_room_char_briefs(session_state: dict) -> tuple[list[bytes], list[bytes]]:
    """Generate serialized CHAR_BRIEF and ROOM_CHAR_BRIEF lists for player and bot."""
    r = session_state.get("room")
    player_camp = r.get("camp", 1) if r else 1
    player_ready = r.get("ready", 1) if r else 1

    pb_player = serialize_player_brief(
        acct_id=session_state["char_id"],
        char_uuid=session_state["char_uuid"],
        name=session_state["name"],
        level=session_state["level"],
        vip_level=session_state["vip_level"],
        avatar=session_state.get('avatar', 0),
        decorate_id=session_state.get('decorate_id', 0),
        military_star=session_state.get('military_star', 0),
        elo=session_state.get('elo',1000), elo_section=session_state.get('elo_section',1),
        pre_elo_section=session_state.get('pre_elo_section',1),
        booster_attack=session_state.get('booster_attack',0),
    )
    ob_player = serialize_other_brief(
        tank_id=session_state["tank_id"],
        tank_level=session_state["tank_level"],
        tank_external=session_state["tank_ext"],
        halo_id=session_state["halo_id"],
        skin_frame_type=session_state["skin_frame_type"],
        command_skill=guild_combat.command(session_state.get('guild_build',{})),
        **boosters.other_brief(session_state),
    )
    guild_buffs=[v['skill'] for k,v in session_state.get('guild_build',{}).items() if k!='1']
    cb_player = serialize_char_brief(pb_player, ob_player, camp=player_camp,buff_vec=guild_buffs)
    rcb_player = serialize_room_char_brief(cb_player, ready=player_ready)

    cbs = [cb_player]
    rcbs = [rcb_player]
    if r and r.get('room_type')==4:
        return cbs,rcbs

    if not r or r['map_id'] not in BOT_MAPS:ensure_test_ally(session_state)
    for bot in room_bots(session_state):
        if not bot or not bot.get('in_room',True):
            continue
        bot_camp = player_camp if bot.get('side')=='allies' or bot is session_state.get('ally_bot') else 3-player_camp
        bot["camp"] = bot_camp
        pb_bot = serialize_player_brief(
            acct_id=bot["acct_id"],
            char_uuid=bot["char_uuid"],
            name=bot["name"],
            level=max(1, min(40, int(bot.get("level") or 36))),
            vip_level=int(bot.get("vip_level", 6)),
            avatar=bot.get('avatar',0),
            decorate_id=bot.get('decorate_id',0),
            military_star=bot.get('military_star',0),
            elo=bot.get('elo',1000), elo_section=bot.get('elo_section',1),
            pre_elo_section=bot.get('pre_elo_section',1),
        )
        ob_bot = serialize_other_brief(
            tank_id=bot["tank_id"],
            tank_level=bot["tank_level"],
            tank_external=bot.get("tank_ext", 0),
            halo_id=bot.get("halo_id", 0),
            skin_frame_type=1,
            command_skill=guild_combat.command(bot.get('guild',{})),
        )
        cb_bot = serialize_char_brief(pb_bot, ob_bot, camp=bot_camp,
            buff_vec=[v['skill'] for k,v in bot.get('guild',{}).items() if k!='1'])
        rcb_bot = serialize_room_char_brief(cb_bot, ready=bot.get("ready", 1))
        cbs.append(cb_bot)
        rcbs.append(rcb_bot)

    return cbs, rcbs


def enter_room_packet(state, char_briefs):
    room = state['room']
    return make_enter_room_ok(
        room_id=room['room_id'], create_id=state['char_id'],
        max_num=room['max_num'], min_num=room['min_num'], ob_num=room['ob_num'],
        name=room['name'], room_type=room['room_type'], mode=room['mode'],
        char_vec=char_briefs, room_config=serialize_room_config(room['map_id']),
    )

def send_hall(state, db, *, send, addr, retire_finished_solo_pve, retire_world_boss, shared_rooms=()):
    # RequestInHall (607) -> Send Hall Display List (1724)
    retire_finished_solo_pve()
    retire_world_boss()
    rooms_to_send = []
    if state["room"] is not None:
        r = state["room"]
        r_info = serialize_room_info(
            room_id=r["room_id"],
            num=1+len(room_bots(state)),
            max_num=r.get("max_num", 10),
            map_id=r["map_id"],
            mode=r["mode"],
            state=r["state"],
            room_type=r.get("room_type", 1),
            name=r["name"],
        )
        rooms_to_send.append(r_info)
    else:
        # Always have persistent 5v5 Room 1001 with Bot Gundam waiting!
        setup_mode = load_setup(db)['mode']
        r_info = serialize_room_info(
            room_id=1001,
            num=1,
            max_num=10,
            map_id=MODE_MAPS[setup_mode],
            mode=1 if setup_mode=='test' else 3,
            state=0,
            room_type=1,
            name="Trận bot local - thiết lập trên web",
        )
        rooms_to_send.append(r_info)
    rooms_to_send.extend(shared_rooms)
    f_hall = make_hall_display_list(rooms=rooms_to_send, site=0, room_type=1)
    send(f_hall, "GATE-HALL-LIST")
    log.info(f"[sixcube] {addr} [GATE] Sent Hall display list (1724, {len(rooms_to_send)} rooms)")


def enter(state, db, mid, payload, *, send, send_actions, addr,
          enter_solo_pve):
    if mid == 0x0258:
        # RequestCreateRoom (600) -> Send EnterRoomOk (1700)
        r_type = payload[0] if len(payload) > 0 else 1
        r_mode = payload[1] if len(payload) > 1 else 1
        map_id = struct.unpack_from("<I", payload, 2)[0] if len(payload) >= 6 else 101
        if r_type == 4 or map_id >= 200:
            enter_solo_pve(map_id if r_type == 4 else None, mid)
            return False
        if state["battle"]:
            return False
        off = 10
        sz_name = "Phong 5v5 [Bot Gundam]"
        if len(payload) >= off + 2:
            slen = struct.unpack_from("<H", payload, off)[0]
            off += 2
            if len(payload) >= off + slen:
                parsed = payload[off : off + slen].decode("utf-8", "ignore")
                if parsed:
                    sz_name = parsed
        room_id = 1001
        create_room = True
    else:
        # RequestJoinRoom (601) -> Join room & send EnterRoomOk (1700)
        if state["battle"] or state.get("tank_selection"):
            return False
        r_id = struct.unpack_from("<I", payload, 0)[0] if len(payload) >= 4 else 1001
        r_type = payload[4] if len(payload) >= 5 else 1
        if r_type == 4:
            send_actions([cosmetic_shop.tip(mid, 'PvE tổ đội chưa mở; hãy chọn màn PvE đơn.')])
            return False
        r_mode = payload[5] if len(payload) >= 6 else 1
        map_id = struct.unpack_from("<I", payload, 6)[0] if len(payload) >= 10 else 101
        sz_name = "Phong 5v5 [Bot Gundam]"
        room_id = r_id if r_id != 0 else 1001
        create_room = state["room"] is None
    if create_room:
        state["room"] = {
            "room_id": room_id,
            "name": sz_name,
            "map_id": map_id if map_id != 0 else 101,
            "mode": r_mode if r_mode != 0 else 1,
            "room_type": 1,  # 5v5
            "state": 0,  # RST_WAIT
            "camp": 1,  # CAMP_A
            "ready": 1,
            "max_num": 10,
            "min_num": 2,
            "ob_num": 2,
        }
        configure_room(state, db)
    _, rcbs = get_room_char_briefs(state)
    f_enter_ok = enter_room_packet(state, rcbs)
    send(f_enter_ok, "GATE-ENTER-ROOM-OK" if mid == 0x0258 else "GATE-JOIN-ROOM-OK")
    log.info(f"[sixcube] {addr} [GATE] Entered 5v5 room {state['room']['room_id']} (chars={len(rcbs)})")
    return True


def apply_operation(state, mid, payload, *, send, send_actions, addr, set_timeout,
                    checkpoint, clear_match_selection, retire_finished_solo_pve, send_selection):
    # RequestRoomOp (602) -> Ready, Cancel, Camp switch, Leave, Kick, Start
    room_op = payload[0] if len(payload) >= 1 else 0
    if boosters.is_pve(state.get('room') or {}) and room_op == 1:
        retire_finished_solo_pve(keep_room=True)
    if (boosters.is_pve(state.get('room') or {})
            and room_op==1 and state.get('battle')):
        send_actions([cosmetic_shop.tip(mid,'Hãy dùng rời trận PvE; không thể xóa trận bằng thao tác rời phòng chờ.')])
        return False
    if boosters.is_pve(state.get('room') or {}) and room_op not in (1,24):
        send_actions([cosmetic_shop.tip(mid,'Phòng PvE đơn giữ một người ở phe 1.')])
        return False
    target = struct.unpack_from("<I", payload, 1)[0] if len(payload) >= 5 else state["char_id"]
    log.info(f"[sixcube] {addr} [GATE] RequestRoomOp op={room_op} target={target}")
    if room_op == 1:  # ROPT_LEAVE
        clear_match_selection()
        state["room"] = None
        state["battle"] = None
        set_timeout(0.5)
        state["bot"]["in_room"] = True  # Reset bot for next room entry
        ensure_test_ally(state)['in_room'] = True
        f_op = make_room_op(1, state["char_id"], state["char_id"])
        send(f_op, "GATE-ROOM-OP-LEAVE")
        log.info(f"[sixcube] {addr} [GATE] Player left room")
    elif room_op in (2, 3):  # ROPT_MEMBER_READY / ROPT_MEMBER_CANCEL
        if state["room"]:
            state["room"]["ready"] = int(room_op == 2)
        f_op = make_room_op(room_op, state["char_id"], state["char_id"])
        send(f_op, "GATE-ROOM-OP-READY" if room_op == 2 else "GATE-ROOM-OP-CANCEL")
    elif room_op == 4:  # ROPT_CHANGE_CAMP
        if state.get('room',{}).get('map_id') in BOT_MAPS:
            state['room']['camp']=3-state['room']['camp']
            for acct in [state['char_id']]+[b['acct_id'] for b in room_bots(state)]:
                send(make_room_op(4,acct,acct))
            checkpoint()
            return False
        if state["room"]:
            cur_camp = state["room"].get("camp", 1)
            new_camp = 2 if cur_camp == 1 else 1
            state["room"]["camp"] = new_camp
        f_op = make_room_op(4, state["char_id"], state["char_id"])
        send(f_op, "GATE-ROOM-OP-CAMP")
        # If bot is in room, toggle bot camp too so they stay opposing!
        if state["bot"].get("in_room", True):
            bot_camp = 1 if state["room"]["camp"] == 2 else 2
            state["bot"]["camp"] = bot_camp
            f_bot_op = make_room_op(4, state["bot"]["acct_id"], state["bot"]["acct_id"])
            send(f_bot_op, "GATE-ROOM-BOT-CAMP")
            log.info(f"[sixcube] {addr} [GATE] Camp toggled: Player={state['room']['camp']}, Bot={bot_camp}")
        ally = ensure_test_ally(state)
        ally['camp'] = state['room']['camp']
        if ally.get('in_room',True):
            send(make_room_op(4,ally['acct_id'],ally['acct_id']))
    elif room_op == 20:  # ROPT_KICKOUT
        if state.get('room',{}).get('map_id') in BOT_MAPS:
            # Team composition belongs to next-room web settings.
            # Keep at least one opponent so the approved PK rule can run.
            return False
        if target == state["bot"]["acct_id"]:
            state["bot"]["in_room"] = False
            f_op = make_room_op(20, state["char_id"], target)
            send(f_op, "GATE-ROOM-KICK-BOT")
            log.info(f"[sixcube] {addr} [GATE] Bot Gundam kicked out of room by master!")
        else:
            ally = state.get('ally_bot')
            if ally and target==ally['acct_id']:
                ally['in_room'] = False
            f_op = make_room_op(20, state["char_id"], target)
            send(f_op, "GATE-ROOM-KICK")
    elif room_op == 24:  # ROPT_ENTER_SCENE
        send_selection()
    return True


def set_map(state, db, mid, payload, *, send, send_actions, checkpoint):
    room = state.get('room')
    if room and room.get('room_type') == 4:
        send_actions([cosmetic_shop.tip(mid,'Hãy rời trận rồi chọn màn PvE đã mở.')])
        return False
    if (not room or room.get('ranked') or room.get('room_type') not in (1, 2)
            or state.get('battle') or state.get('tank_selection')):
        send_actions([cosmetic_shop.tip(mid, 'Không thể đổi bản đồ lúc này.')])
        return False
    # SetRoomMap (603) -> NotifyRoomMap (1704).
    try:
        map_id = parse_room_map(payload)
    except ValueError as exc:
        send_actions([cosmetic_shop.tip(mid, str(exc))])
        return False
    mode = bot_setup.mode_for_map(map_id)
    if mode is None:
        send_actions([cosmetic_shop.tip(mid, 'Bản đồ này không hỗ trợ đổi trực tiếp trong phòng.')])
        return False
    if map_id == room['map_id']:
        send(make_room_map(map_id), 'GATE-ROOM-MAP')
    else:
        setup = bot_setup.load_setup(db)
        setup['mode'] = mode
        if room.get('tank_test') and not setup.get('allies'):
            setup['allies'] = list(setup.get('enemies') or [6, 6, 6, 6])[:4]
        bot_setup.configure_room(state, db, setup=setup)
        checkpoint()
        _, rcbs = get_room_char_briefs(state)
        send(make_room_map(room['map_id']) + enter_room_packet(state, rcbs), 'GATE-ROOM-MAP')
    return True
