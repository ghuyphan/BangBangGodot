"""Native GATE solo battle commands and client packets."""
import struct

import achievements
import boosters
import crystals
import events_state
import military_rank
import quests
import ranked_matches
import skin_effects
import storage
import world_boss_store
from battle_entry import entry_packets, ensure_test_ally
from battle_persistence import restore_arena, resume_packets
from battle_runtime import BattleArena
from bot_setup import room_bots
from lobby_protocol import make_loaded_rate
from native_protocol import frame as _frame, frame_packets
from pve_catalog import MAPS as PVE_MAPS
from server_logging import get_logger

log = get_logger('sixcube')


def action_packets(state, db, packets, pending_pve_sync, owns_world):
    if pending_pve_sync:
        packets=list(pending_pve_sync)+list(packets)
        pending_pve_sync.clear()
    arena = (state.get('battle') or {}).get('actions')
    if arena and arena.geometry.id == world_boss_store.MAP and arena.pk['world_boss']['energy']>=8:
        # Native E timers keep progressing; the temporary E owns its HUD.
        packets=[(mid,body) for mid,body in packets if not
                 (mid==1572 and len(body)>=26 and body[4]==1
                  and struct.unpack_from('<I',body,22)[0]==arena.player.id)]
    if arena and arena.geometry.id not in PVE_MAPS and any(mid==1708 for mid,_ in packets):
        from pk_rules import settlement
        from classic_progress import pvp_award_packets
        packets=[settlement(arena) if mid==1708 else (mid,body) for mid,body in packets]
        packets+=pvp_award_packets(state)
        packets+=ranked_matches.update_packets(state)
    just_recorded = False
    battle_rec = state.get('battle')
    if (owns_world and arena and arena.pk and arena.pk.get('finished')
            and battle_rec is not None and not battle_rec.get('acem_recorded')):
        battle_rec['acem_recorded'] = True
        just_recorded = True
        player = getattr(arena, 'player', None)
        p_stats = (arena.pk.get('stats') or {}).get(player.id, [0] * 3) if player else [0] * 3
        won = bool(player and arena.pk.get('winner') == player.camp)
        kills = int(p_stats[1] if len(p_stats) > 1 else 0)
        streak = int((arena.pk.get('streaks') or {}).get(player.id, 0)) if player else 0
        multi = int(((arena.pk.get('multi') or {}).get(player.id) or {}).get('count', 0)) if player else 0
        packets = list(packets) + achievements.record_battle(
            db, won=won, kills=kills, kill_streak=streak, multi_kill=multi,
        ) + quests.record_event(
            db, state, 'pve' if arena.geometry.id in PVE_MAPS else 'battle', 1 if won else 0,
        )
    return frame_packets(skin_effects.present_packets(packets, state, arena)), just_recorded


def update_loading(state, payload, *, send, addr):
    """Return whether the connection should run its usual checkpoint."""
    # SyncLoadAndDelay (605), four u32 fields; Flash may add padding.
    if len(payload) < 16:
        return False
    scene_id, char_id, delay, loaded = struct.unpack_from("<IIII", payload)
    battle = state["battle"]
    if char_id != state["char_id"] or loaded > 100:
        return False
    if (scene_id or battle is not None) and (battle is None or scene_id != battle["scene_id"]):
        return False
    if battle and scene_id == battle["scene_id"]:
        battle["loaded"] = loaded
        log.info(f"[sixcube] {addr} [BATTLE-LOAD] scene={scene_id} player={loaded}% bot=100%")
    f_rate = make_loaded_rate(char_id, delay=delay, loaded=loaded)
    to_send = f_rate
    for bot in room_bots(state):
        to_send+=make_loaded_rate(bot['acct_id'],delay=10,loaded=100)
    send(to_send, "GATE-LOADED-RATE")
    return True


def enter(state, db, payload, saved_arena, *, send, send_actions, addr,
          retire_world_boss, start_ticks, report_entry_error):
    """Enter the battle and return whether the connection should checkpoint."""
    # RequestBattleEnter (552), sent once the client finishes loading.
    if len(payload) < 4:
        return False
    scene_id = struct.unpack_from("<I", payload)[0]
    battle = state["battle"]
    if battle is None or battle["scene_id"] != scene_id or battle["entered"]:
        return False
    if state['room']['map_id']==world_boss_store.MAP:
        retire_world_boss()
        if state.get('battle') is None:
            send_actions([(1017,b'')])
            return False
        row=world_boss_store.poll(db)
        battle['world_boss'].update(hp=row['hp'],remaining_ms=max(0,row['end_ms']-world_boss_store.now_ms()))
    # 552 itself confirms load completion; don't depend on a timer
    # delivering a separate 100% progress packet first.
    try:
        if not saved_arena:
            tank_uuid=state.get('match_tank_uuid') or state.get('selected_tank_uuid') or next(
                (r['uuid'] for r in storage.garage() if r['tank_id']==state['tank_id']), '')
            state['crystal_build']=crystals.battle_build(db,tank_uuid)
            state['military_star']=military_rank.stars(db)
            state['military_build']=military_rank.build(state['military_star'])
            # Guild/booster builds were frozen before S1705.
        if saved_arena:
            actions = restore_arena(state,saved_arena)
        else:
            from multiplayer_battle import prepare_navigation, install_navigation
            nav_seed = prepare_navigation(state.get('room') or {},
                {state['char_id']: state}, state.get('bots') or ())
            actions = BattleArena(state,bot_attacks=True)
            install_navigation(actions, nav_seed)
        if actions.geometry.id==world_boss_store.MAP:
            from world_boss_mode import synchronize
            synchronize(actions,world_boss_store.current(db),world_boss_store.now_ms())
        packets = entry_packets(state,actions)
        if saved_arena:
            packets.extend(resume_packets(actions))
        elif actions.pk:
            packets.extend(a.snapshot(actions.clock()) for a in actions.actors.values() if a.info.get('robo'))
    except (ValueError, KeyError, OSError) as exc:
        report_entry_error(exc)
        return False
    rates = make_loaded_rate(state["char_id"], loaded=100)
    for bot in room_bots(state):
        rates+=make_loaded_rate(bot['acct_id'],delay=10,loaded=100)
    send(rates, "GATE-LOADED-RATE")
    packet = frame_packets(skin_effects.present_packets(packets, state, actions))
    send(packet, "BATTLE-ENTRY")
    battle["loaded"] = 100
    battle["entered"] = True
    battle["actions"] = actions
    if actions:
        start_ticks()
    log.info(f"[sixcube] {addr} [BATTLE-ENTRY] scene={scene_id} snapshot sent; awaiting client verification")
    return True


def apply_input(state, mid, payload):
    """Apply input to an entered arena, leaving transport and saves to GATE."""
    battle = state["battle"]
    if not battle or not battle.get('entered') or not battle.get('actions'):
        return None
    from combat_protocol import remap_battle_request
    arena = battle['actions']
    request = remap_battle_request(mid, payload, {state['char_id']: 1})
    return arena, arena.handle(mid, request)


def exit_battle(state, db, mid, payload, *, send, send_actions, set_timeout,
                checkpoint, clear_match_selection):
    # Original RequestExitBattle / RequestSurrenderVotation / Vote.
    # Recorded settings button: C512, scene u32 + padding.
    # The local sandbox has one human; surrender exits it
    # immediately, without adding PvP votes/rewards/penalties.
    if mid == 513:
        if len(payload) < 5 or payload[0] != 2:
            return
        payload = payload[1:5]
    battle = state['battle']
    if mid==613:
        actions=battle.get('actions') if battle else None
        if not actions or not actions.pk or not actions.pk['finished']:return
        payload=struct.pack('<I',battle['scene_id'])
    if len(payload)<4:
        return
    if battle is None:
        if (state.get('tank_selection')
                and struct.unpack_from('<I',payload)[0] == state['room']['room_id']):
            clear_match_selection()
            state['room'] = None
            checkpoint()
            send(_frame(1017,b''))
            return
        if state['room'] is None:
            # Retry after a completed exit: recover a stale
            # battle view without touching a new waiting room.
            reply = _frame(1017,b'')
            send(reply, 'BATTLE-EXIT-RETRY')
        return
    scene_id, = struct.unpack_from('<I',payload)
    if scene_id!=battle['scene_id']:
        return
    actions=battle.get('actions')
    solo_pve=boosters.is_pve(state.get('room') or {})
    if actions and actions.pk and not actions.pk['finished']:
        from pk_rules import finish
        finish(actions,actions.clock())
        actions.pk['winner']=3-actions.player.camp
        battle['forfeit']=True
    if actions and actions.pk:
        ranked_matches.checkpoint(state, actions, None, db)
    clear_match_selection()
    state['battle'] = state['room'] = None
    state['bot']['in_room'] = True
    ensure_test_ally(state)['in_room'] = True
    set_timeout(0.5)
    # Commit before confirming; reconnect must not resurrect
    # the surrendered match or its pending combat events.
    checkpoint()
    # Flush the committed city/reward sync with this exit,
    # not an unrelated later request after returning to hall.
    if solo_pve:
        send_actions([])
    # S1707 clears battle state; the original S1017 handler
    # clears room/pairing state and explicitly opens MAIN.
    # S1701 only removed the player, leaving Flash on the map.
    reply = _frame(1707,struct.pack('<IIIII',0,scene_id,
                    state['char_id'],2,0))  # EXIT_PLAYER
    if not solo_pve:
        reply += frame_packets(ranked_matches.update_packets(state))
    reply += _frame(*events_state.sign_in_packet(events_state.sign_in_snapshot(db)))
    reply += _frame(1017,b'')  # NotifyBackToMain has no fields.
    send(reply, 'BATTLE-EXIT')
