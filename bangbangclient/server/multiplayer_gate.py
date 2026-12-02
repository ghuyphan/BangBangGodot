"""Authenticated GATE adapter for shared rooms and one shared native arena.

The caller owns this object's socket and SQLite connection. RoomHub only
coordinates trusted snapshots; BattleService alone advances and saves live
shared combat. Native packets continue to own client phase transitions.
"""
from copy import deepcopy
import json
import logging
import struct
import time
import uuid

import storage
import bot_setup
import boosters
import crystals
import cosmetic_shop
import guilds
import guild_combat
import lobby_protocol
from native_protocol import frame_packets, unpad_request
import military_rank
import prebattle_selection
import ranked_matches
from battle_runtime import SUPPORTED_TANKS
from multiplayer_rooms import HUB, REQUEST, REPLY, RoomError, decode_request, encode_reply
from multiplayer_battle import service

log = logging.getLogger(__name__)
RANK_CANCELLED = frozenset(('rank_waiting_cancelled', 'rank_selecting_cancelled'))
INPUT_MESSAGES = frozenset((501, 503, 510, 514))
ROOM_MESSAGES = frozenset((200, 203, 204, 207, 210, 215, 304, 350, 509, 512, 513, 552,
                           600, 601, 602, 603, 605, 609, 610, 611, 613, 614, 717))


def clean_state(state):
    """Never hand authentication tokens, live arenas or connections to peers."""
    result = {key: deepcopy(value) for key, value in state.items()
              if key not in ('game_token', 'battle', 'multiplayer_players')}
    battle = state.get('battle')
    result['battle'] = ({key: deepcopy(value) for key, value in battle.items()
                         if key != 'actions'} if battle else None)
    return result


class MultiplayerGate:
    def __init__(self, conn, state, db, wire, checkpoint, *, hub=HUB, battles=service):
        self.conn, self.state, self.db, self.wire = conn, state, db, wire
        self.checkpoint, self.hub, self.battles = checkpoint, hub, battles
        self.profile = int(state['char_id'])
        self.generation = None
        self.ready = False
        self.room_id = None
        self.room_revision = None
        self.selection_room = None
        self.selection_key = None
        self.started_room = None
        self.last_control = self.last_profile = self.last_status = 0.0
        self.last_public = self.last_presence = None
        self.skip_legacy_resume = bool(state.get('multiplayer_room_id'))
        if self.skip_legacy_resume:
            live = self.battles.bind(self.profile, state)
            if not live:
                self._restore_primary()
                # The process-local room cannot survive a server restart.
                state['room'] = state['battle'] = None
                state.pop('multiplayer_room_id', None)
                state.pop('multiplayer_object_id', None)
                self.checkpoint()

    def mark_ready(self):
        self.ready = True
        self._register()
        return self.skip_legacy_resume

    @property
    def enabled(self):
        return self.generation is not None

    @property
    def managed(self):
        return bool(self.state.get('multiplayer_room_id'))

    def _send(self, packets):
        data = frame_packets(packets)
        if data:
            self.conn.sendall(data)

    def _tip(self, mid, error):
        self._send([cosmetic_shop.tip(mid, str(error))])

    def _public(self, state=None):
        s = self.state if state is None else state
        return dict(name=s['name'], level=s['level'], avatar_id=s.get('avatar', 0),
                    tank_id=s['tank_id'], tank_level=s['tank_level'], external_id=s.get('tank_ext', 0))

    def _private(self, state=None):
        s, w = self.state if state is None else state, self.wire
        pb = w.serialize_player_brief(acct_id=self.profile, char_uuid=s['char_uuid'],
            name=s['name'], level=s['level'], sex=s.get('sex', 1), vip_level=s['vip_level'],
            avatar=s.get('avatar', 0), decorate_id=s.get('decorate_id', 0),
            military_star=s.get('military_star', 0), elo=s.get('elo', 1000),
            elo_section=s.get('elo_section', 1), pre_elo_section=s.get('pre_elo_section', 1),
            booster_attack=s.get('booster_attack', 0))
        ob = w.serialize_other_brief(tank_id=s['tank_id'], tank_level=s['tank_level'],
            tank_external=s.get('tank_ext', 0), halo_id=s.get('halo_id', 0),
            skin_frame_type=s.get('skin_frame_type', 0),
            command_skill=guild_combat.command(s.get('guild_build', {})),
            **boosters.other_brief(s, self.db))
        return dict(state=clean_state(s), player_brief=pb, other_brief=ob)

    def _presence(self):
        return 'busy' if self.state.get('room') and not self.managed else 'lobby'

    def _register(self):
        if self.enabled:
            return
        self._freeze_build()
        self.generation = self.hub.register(self.profile, self._public(), self._private(), self._presence())
        self.conn.settimeout(.1)
        self.last_profile = 0

    def _refresh_profile(self, *, freeze=False):
        if freeze:
            self._freeze_build()
        self.hub.update_peer(self.profile, self.generation, public=self._public(),
                             private=self._private(), status=self._presence())
        self.last_profile = time.monotonic()

    def _freeze_build(self, state=None):
        """Read only this authenticated profile on its GATE-owned connection."""
        s = self.state if state is None else state
        s['guild_build'] = guilds.battle_build(self.db)
        s['booster_build'] = boosters.battle_build(self.db, s.get('room') or {})
        tank_uuid = s.get('match_tank_uuid') or s.get('selected_tank_uuid')
        if not tank_uuid:
            tank_uuid = next((r['uuid'] for r in storage.garage() if r['tank_id'] == s['tank_id']), None)
        s['crystal_build'] = crystals.battle_build(self.db, tank_uuid) if tank_uuid else {}
        s['military_star'] = military_rank.stars(self.db)
        s['military_build'] = military_rank.build(s['military_star'])

    def _restore_primary(self):
        prebattle_selection.restore_primary(self.state, storage.garage())

    def _room(self):
        return self.hub.room_for(self.profile, self.generation)

    def _apply_room(self, room):
        member = next(m for m in room['members'] if m['profile_id'] == self.profile)
        seat = next(s for s in room['seats'] if s['account_id'] == self.profile)
        config = deepcopy(room['config'])
        config.update(room_id=room['room_id'], camp=member['camp'], ready=int(seat['ready']),
                      owner_id=room['owner_id'], multiplayer=True, state=int(room['phase'] != 'waiting'),
                      max_num=10, min_num=2, ob_num=0)
        self.state.update(room=config, bots=deepcopy(room['bots']),
                          multiplayer_room_id=room['room_id'], multiplayer_object_id=member['object_id'])
        self.room_id = room['room_id']

    def _briefs(self, room, *, picking=False):
        w = self.wire
        camp = next(m['camp'] for m in room['members'] if m['profile_id'] == self.profile)
        hidden = w.serialize_other_brief(tank_id=0, tank_level=0, tank_external=0) if picking else None
        rows = []
        for member in room['members']:
            private = member['private']
            frozen = private['state']
            concealed = picking and member['camp'] != camp
            cb = w.serialize_char_brief(private['player_brief'], hidden if concealed else private['other_brief'],
                camp=member['camp'],
                buff_vec=[] if concealed else [v['skill'] for k, v in frozen.get('guild_build', {}).items() if k != '1'])
            seat = next(s for s in room['seats'] if s['account_id'] == member['account_id'])
            rows.append((member['object_id'], cb, w.serialize_room_char_brief(cb, ready=int(seat['ready']))))
        for bot in room['bots']:
            pb = w.serialize_player_brief(acct_id=bot['acct_id'], char_uuid=bot['char_uuid'],
                name=bot['name'], level=bot.get('level', 36), vip_level=bot.get('vip_level', 6),
                avatar=bot.get('avatar', 0), decorate_id=bot.get('decorate_id', 0),
                military_star=bot.get('military_star', 0),
                elo=bot.get('elo', 1000), elo_section=bot.get('elo_section', 1),
                pre_elo_section=bot.get('pre_elo_section', 1))
            ob = w.serialize_other_brief(tank_id=bot['tank_id'], tank_level=bot['tank_level'],
                tank_external=bot.get('tank_ext', 0), halo_id=bot.get('halo_id', 0),
                skin_frame_type=1, command_skill=guild_combat.command(bot.get('guild', {})))
            concealed = picking and bot['camp'] != camp
            cb = w.serialize_char_brief(pb, hidden if concealed else ob, camp=bot['camp'],
                buff_vec=[] if concealed else [v['skill'] for k, v in bot.get('guild', {}).items() if k != '1'])
            rows.append((bot['object_id'], cb, w.serialize_room_char_brief(cb, ready=1)))
        rows.sort(key=lambda row: row[0])
        return [r[1] for r in rows], [r[2] for r in rows]

    def _send_room(self, room):
        self._apply_room(room)
        _, rcbs = self._briefs(room)
        r = self.state['room']
        self.conn.sendall(lobby_protocol.make_enter_room_ok(room_id=room['room_id'], create_id=room['owner_id'],
            max_num=10, min_num=2, ob_num=0, password=r.get('password', 0) if self.profile == room['owner_id'] else 0,
            name=r['name'], room_type=r['room_type'], mode=r['mode'],
            char_vec=rcbs, room_config=lobby_protocol.serialize_room_config(r['map_id'])))
        self.room_revision = room['revision']

    def _send_selection(self, room):
        self._apply_room(room)
        member = next(m for m in room['members'] if m['profile_id'] == self.profile)
        if self.selection_room != room['room_id'] or self.selection_key != room['selection_id']:
            # A reconnect keeps the already selected/locked tank and deadline.
            saved = member['private']['state']
            if (saved.get('tank_selection') and saved.get('multiplayer_room_id') == room['room_id']
                    and saved['tank_selection'].get('shared_selection_id') == room['selection_id']):
                for key in ('tank_id', 'tank_level', 'tank_strength', 'tank_ext', 'halo_id', 'skin_frame_type',
                            'match_tank_uuid', 'tank_selection', 'guild_build', 'booster_build',
                            'crystal_build', 'military_build', 'military_star'):
                    if key in saved:
                        self.state[key] = deepcopy(saved[key])
            else:
                staged = clean_state(self.state)
                prebattle_selection.begin(staged, storage.garage())
                staged['tank_selection']['shared_selection_id'] = room['selection_id']
                self._freeze_build(staged)
                if room['selection_remaining_ms'] > 0 and self.profile not in room['locked_ids']:
                    try:
                        self.hub.select(self.profile, self.generation, public=self._public(staged), private=self._private(staged))
                    except RoomError as exc:
                        if exc.code not in ('selection_locked', 'not_in_room'):
                            raise
                    else:
                        self.state.update(staged)
                    room = self._room()
                    if room is None or room['phase'] != 'selecting':
                        return
            self.selection_room = room['room_id']
            self.selection_key = room['selection_id']
        self.state['tank_selection'] = {'remaining': room['selection_remaining_ms'] / 1000,
                                        'shared_selection_id': room['selection_id']}
        cbs, _ = self._briefs(room, picking=True)
        locks = list(room['locked_ids']) + [b['acct_id'] for b in room['bots']]
        self._send([(1721, prebattle_selection.pair_payload(self.state, cbs, locks))])
        self.room_revision = room['revision']

    def _selection_update(self, room, account, locked=False):
        member = next((m for m in room['members'] if m['profile_id'] == account), None)
        if not member:
            return
        camp = next(m['camp'] for m in room['members'] if m['profile_id'] == self.profile)
        if member['camp'] != camp:
            if locked:
                self._send([(1728, struct.pack('<III', account, 0, 0))])
            return
        private = member['private']
        s, ob = private['state'], private['other_brief']
        self.conn.sendall(lobby_protocol.make_room_char_change(private['player_brief'], ob))
        packets = [(1727, prebattle_selection.selected_payload(account, s['tank_id'],
            struct.unpack_from('<I', ob, 25)[0], s.get('skin_frame_type', 0),
            guild_combat.command(s.get('guild_build', {}))))]
        if locked:
            packets.append((1728, struct.pack('<III', account, s['tank_id'], 0)))
        self._send(packets)

    def selection_updated(self):
        if not self.enabled or not self.managed:
            return False
        room = self._room()
        if room and room['phase'] == 'selecting' and self.profile not in room['locked_ids']:
            staged = clean_state(self.state)
            self._freeze_build(staged)
            try:
                self.hub.select(self.profile, self.generation, public=self._public(staged), private=self._private(staged))
            except RoomError as exc:
                if exc.code not in ('selection_locked', 'not_in_room'):
                    raise
                member = next((m for m in room['members'] if m['profile_id'] == self.profile), None)
                if member:
                    saved = member['private']['state']
                    for key in ('tank_id', 'tank_level', 'tank_strength', 'tank_ext', 'halo_id', 'skin_frame_type', 'match_tank_uuid'):
                        if key in saved:
                            self.state[key] = deepcopy(saved[key])
            else:
                self.state.update(staged)
        elif room and room['phase'] == 'waiting':
            self._refresh_profile()
        return True

    def _send_start(self, room):
        self._apply_room(room)
        if not self.battles.bind(self.profile, self.state):
            self.hub.detach(self.profile, self.generation, reason='expired')
            self._clear_local(battle_exit=True)
            self._tip(552, 'Trận trước đã đóng. Bạn có thể tạo hoặc vào phòng mới.')
            return
        self.state.pop('tank_selection', None)
        cbs, _ = self._briefs(dict(room, bots=self.state['bots']))
        self.conn.sendall(lobby_protocol.make_start_game(scene_id=self.state['battle']['scene_id'],
            map_id=room['map_id'], room_type=room['room_type'], char_data=cbs, back_data=[], enter_type=0))
        rates = self.battles.loading_rates(self.profile)
        if rates:
            self._send(rates)
        self.started_room = room['room_id']
        self.conn.settimeout(.005)

    def _create(self, payload=None):
        self._refresh_profile()
        setup = bot_setup.load_setup(self.db)
        password = 0
        name = ''
        if payload is not None:
            map_id, password, name_size = struct.unpack_from('<IIH', payload, 2)
            size = 16 + name_size
            body = unpad_request(payload, size)
            if password > 999999 or name_size > 320 or any(body[size - 4:]):
                raise ValueError('Yêu cầu tạo phòng không hợp lệ.')
            name = body[12:size - 4].decode('utf-8').strip()
            if map_id:
                mode = bot_setup.mode_for_map(map_id)
                if map_id not in bot_setup.BOT_MAPS or mode is None:
                    raise ValueError('Bản đồ này chưa hỗ trợ chơi cùng.')
                setup['mode'] = mode
        if setup['mode'].startswith('test'):
            return False
        s = clean_state(self.state)
        s['battle'] = None
        s['room'] = dict(room_id=0, camp=1, ready=1, room_type=2, map_id=19, mode=3, state=0)
        bot_setup.configure_room(s, self.db, setup=setup)
        s['room']['password'] = password
        if name:
            s['room']['name'] = name[:80]
        self.hub.create(self.profile, self.generation, s['room'], s['bots'])
        return True

    def _solo_pve_room_change(self, payload):
        """Route native C600 edits back to the solo waiting-room owner.

        The legacy handler validates unlocks and the frozen balance source
        before replacing the room and replying S1700. Shared rooms must never
        take this route, including a stale shared-room marker after disconnect.
        """
        current = self.state.get('room') or {}
        if current.get('room_type') != 4 or not payload or payload[0] != 4:
            return False
        from pve_catalog import MAPS, resolve_request
        battle = self.state.get('battle')
        actions = battle.get('actions') if battle else None
        finished_solo_pve = bool(actions and actions.pk and actions.pk.get('finished'))
        if (self.managed or current.get('map_id') not in MAPS
                or current.get('state', 0) != 0 or (battle and not finished_solo_pve)
                or self.state.get('tank_selection') or self.started_room):
            raise ValueError('Chỉ đổi màn / độ khó khi đang ở phòng chờ PvE.')
        if len(payload) < 16 or payload[1] != 1:
            raise ValueError('Yêu cầu đổi màn PvE không hợp lệ.')
        _, end = self.wire.characters.read_string(payload, 10)
        if len(payload) != end + 4:
            raise ValueError('Yêu cầu đổi màn PvE không hợp lệ.')
        resolve_request(struct.unpack_from('<I', payload, 2)[0])
        return True

    def _add_bot(self, request):
        room = self._room()
        if room is None:
            return None
        setup = bot_setup.default_setup()
        setup.update(allies=[], enemies=[request['level']],
                     bot_guild=room['config'].get('bot_guild', False),
                     bot_crystals=room['config'].get('bot_crystals', False),
                     bot_military=room['config'].get('bot_military', False))
        bot = bot_setup.make_roster(setup)[0]
        bot['camp'] = request['camp']
        return bot

    def _primary_tank(self, payload):
        """Change an owned lobby tank without editing the authoritative bots."""
        tank_uuid, end = self.wire.characters.read_string(payload, 0)
        if any(payload[end:]):
            raise ValueError('Yêu cầu chọn xe không hợp lệ.')
        record = next((r for r in storage.garage() if r['uuid'] == tank_uuid and r.get('cont_type', 0) == 0), None)
        if record is None or record['tank_id'] not in SUPPORTED_TANKS:
            raise ValueError('Hãy chọn xe đang sở hữu trong kho.')
        old_flags = {r['uuid']: r['ext_flag'] for r in self.wire.garage_for_state(self.state)}
        staged = clean_state(self.state)
        staged.pop('tank_selection', None)
        staged.pop('match_tank_uuid', None)
        staged['selected_tank_uuid'] = record['uuid']
        prebattle_selection.use_tank(staged, record)
        self._freeze_build(staged)
        self.hub.update_waiting_player(self.profile, self.generation,
            public=self._public(staged), private=self._private(staged))
        # Persist only the primary choice, never the local copy of a shared
        # room/battle. A concurrent start has already frozen this same trusted
        # choice under the RoomHub lock before its worker checkpoint.
        fields = ('tank_id', 'tank_level', 'tank_strength', 'tank_ext', 'halo_id', 'skin_frame_type')
        try:
            self.db.execute('BEGIN IMMEDIATE')
            stored = self.db.execute('SELECT state FROM worlds WHERE profile_id=?', (self.profile,)).fetchone()
            if stored is None:
                raise ValueError('Không tìm thấy dữ liệu nhân vật.')
            durable = json.loads(stored[0])
            durable['selected_tank_uuid'] = record['uuid']
            if not durable.get('multiplayer_room_id'):
                durable.update({k: staged[k] for k in fields if k in staged})
            self.db.execute('UPDATE worlds SET state=?,updated_ms=? WHERE profile_id=?',
                (json.dumps(durable, ensure_ascii=False, separators=(',', ':')), time.time_ns()//1000000, self.profile))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        self.state.update(staged)
        changed = [r for r in self.wire.garage_for_state(self.state) if r['ext_flag'] != old_flags[r['uuid']]]
        changed.sort(key=lambda r: bool(r['ext_flag'] & 2))
        self._send([(1151, self.wire.tank_instance_payload(r)+b'\x08') for r in changed])

    def _rank_group(self, group):
        try:
            prepared = clean_state(self.state)
            prepared['battle'] = prepared['room'] = None
            prepared.pop('tank_selection', None)
            if not ranked_matches.prepare_room(prepared, self.db):
                raise ValueError('Không chuẩn bị được phòng rank.')
            bots = prepared['bots']
            if len(group['account_ids']) == 2:
                removed = next(b for b in bots if b['side'] == 'enemies')
                bots = [b for b in bots if b is not removed]
            for bot in bots:
                bot['rank_owner_id'] = self.profile
            for key in ('rank_bot_roster', 'elo', 'elo_section', 'pre_elo_section', 'season_id'):
                if key in prepared:
                    self.state[key] = deepcopy(prepared[key])
            self._refresh_profile()
            room = self.hub.create_ranked(group['reservation_id'], prepared['room'], bots)
            try:
                self.hub.begin_selection(self.profile, self.generation)
            except RoomError as exc:
                if exc.code != 'not_in_room':
                    raise
            return room
        except Exception:
            self.hub.release_rank_group(group['reservation_id'])
            raise

    def _start_claim(self, claim):
        room = self.hub.room_data(claim['room_id'])
        if room is None:
            return
        started = None
        created_match = False
        try:
            humans = {}
            for member in room['members']:
                state = deepcopy(member['private']['state'])
                config = deepcopy(room['config'])
                config.update(camp=member['camp'], owner_id=room['owner_id'])
                state.update(room=config, multiplayer_room_id=room['room_id'],
                             multiplayer_object_id=member['object_id'])
                state.pop('tank_selection', None)
                humans[member['profile_id']] = state
            config = dict(room['config'], owner_id=room['owner_id'])
            started = self.battles.start(room['room_id'], config, humans, room['bots'])
            created_match = bool(started)
            live_room = self.hub.start_battle(room['room_id'], claim['claim_id'])
            for member in live_room['members']:
                if not member['connected']:
                    self.battles.disconnect(member['profile_id'])
        except Exception:
            if created_match:
                try:
                    self.battles.abort_start(room['room_id'], started['match_uuid'])
                except Exception:
                    pass
            still_owner = self.hub.release_selection_claim(room['room_id'], claim['claim_id'])
            if still_owner:
                self.hub.close_room(room['room_id'], reason='start_failed')
            raise

    def _clear_local(self, *, battle_exit=False, reason='left', actor=None):
        old_scene = (self.state.get('battle') or {}).get('scene_id', self.room_id or 0)
        was_selecting = self.selection_room is not None
        self._restore_primary()
        self.state['room'] = self.state['battle'] = None
        self.state.pop('multiplayer_room_id', None)
        self.state.pop('multiplayer_object_id', None)
        self.room_id = self.room_revision = self.selection_room = self.started_room = None
        self.selection_key = None
        self.conn.settimeout(.1)
        self.checkpoint()
        if battle_exit:
            self.conn.sendall(lobby_protocol.make_room_op(1, self.profile, self.profile))
            self._send([(1707, struct.pack('<IIIII', 0, old_scene, self.profile, 2, 0)), (1017, b'')])
            self.conn.sendall(self.wire._template_batch(
                [frame for frame in self.wire.GATE_TEMPLATES if struct.unpack_from('<H', frame, 2)[0] == 1016],
                self.state))
            import inventory
            bag = inventory.load(self.db)
            self._send([(1100, inventory.list_payload(container, bag.get(str(container), [])))
                        for container in (2, 3)])
        else:
            if was_selecting or reason in RANK_CANCELLED:
                self._send([(1720, bytes(4))])
            self.conn.sendall(lobby_protocol.make_room_op(20 if reason == 'kicked' else 1,
                                actor or self.profile, self.profile))
            self._send([(1017, b'')])
        self._refresh_profile()

    def hall_rooms(self):
        return [lobby_protocol.serialize_room_info(room_id=r['room_id'], num=r['human_count'],
                max_num=10, map_id=r['map_id'], mode=r['mode'], state=0,
                is_validate=int(r['password_required']), room_type=r['room_type'], name=r['name'])
                for r in self.hub.list_rooms()[:100]]

    def _room_command(self, action, **values):
        request = dict(v=1, request_id=uuid.uuid4().hex, action=action, **values)
        reply = self.hub.command(self.profile, self.generation, request)
        if not reply['ok']:
            raise ValueError(reply['error']['message'])

    def _join_open_room(self):
        for room in self.hub.list_rooms():
            if room['human_count'] >= 10 or room['password_required']:
                continue
            try:
                self.hub.join(self.profile, self.generation, room['code'])
            except RoomError as exc:
                if exc.code not in ('room_full', 'room_missing', 'room_started', 'wrong_password'):
                    raise
            else:
                return True
        return False

    def _send_invites(self, snapshot, changed_invites):
        for invite in snapshot['invites']:
            if invite['invite_id'] not in changed_invites:
                continue
            room = self.hub.room_data(invite['room_id'])
            if room is not None:
                self._send([(1715, lobby_protocol.room_invite_payload(
                    invite['from_name'], room['room_id'], room['room_type'], invite['from_id'],
                    room['map_id'], room['mode']))])

    def _leave(self, *, selection_only=False):
        phase = self.hub.detach_before_battle(self.profile, self.generation)
        if phase != 'battle' or selection_only:
            return  # Poll delivers the cancellation or the committed start.
        projected = self.battles.leave(self.profile, forfeit=True)
        if projected:
            self.state.update(projected)
        self.hub.detach(self.profile, self.generation)
        self._clear_local(battle_exit=True)

    def poll(self, *, force=False):
        if not self.enabled:
            return
        now = time.monotonic()
        if self.started_room:
            packets = self.battles.drain_presented(self.profile)
            if packets:
                self._send(packets)
            if now - self.last_status >= 1:
                self.last_status = now
                status = self.battles.published_status(self.profile)
                if status is None:
                    self.hub.detach(self.profile, self.generation, reason='expired')
                    self._clear_local(battle_exit=True)
                if status and status['finished']:
                    projected = self.battles.snapshot_state(self.profile)
                    if projected:
                        self.state.update(projected)
                if status and status['error']:
                    self._tip(552, 'Lỗi xử lý phòng: ' + status['error'])
        if not force and now - self.last_control < .1:
            return
        self.last_control = now
        if now - self.last_profile >= .5 and not self.started_room:
            self._refresh_profile()
        groups = self.hub.claim_rank_groups(self.profile, self.generation) if not self.managed else ()
        for group in groups:
            try:
                self._rank_group(group)
            except Exception as exc:
                log.exception('Cannot match ranked profiles for %s', self.profile)
                self._tip(REQUEST, exc)
        events = self.hub.drain(self.profile, self.generation)
        if self.started_room and not events and not force:
            return  # Combat packets do not require a room/private-state copy.
        room = self._room()
        if room is None:
            left = next((e for e in events if e['kind'] == 'room_left'), {})
            reason = left.get('reason', 'left')
            if self.managed:
                self._clear_local(battle_exit=bool(self.started_room), reason=reason, actor=left.get('actor_id'))
            elif reason in RANK_CANCELLED:
                self._send([(1720, bytes(4))])
        elif room['phase'] == 'waiting' and not self.started_room:
            if self.selection_room:
                self._restore_primary()
                self.state['battle'] = None
                self.selection_room = None
                self.selection_key = None
                self._send([(1720, bytes(4)), (1017, b'')])
            if force or self.room_revision != room['revision']:
                self._send_room(room)
        elif room['phase'] == 'selecting':
            if (self.selection_room != room['room_id'] or self.selection_key != room['selection_id']
                    or any(e['kind'] == 'resync_required' for e in events)):
                self._send_selection(room)
                room = self._room()
            for event in events:
                if room and room['phase'] == 'selecting' and event['kind'] == 'selection_changed':
                    self._selection_update(room, event['account_id'], event['locked'])
            for claim in self.hub.claim_selection_starts(self.profile, self.generation):
                try:
                    self._start_claim(claim)
                except Exception as exc:
                    log.exception('Cannot start shared room %s', claim['room_id'])
                    self._tip(552, exc)
            room = self._room()
        if room and room['phase'] == 'battle' and self.started_room != room['room_id']:
            self._send_start(room)
        for event in events:
            if event['kind'] == 'rank_closed':
                self._send([(1720, bytes(4))])
                self._tip(610, ranked_matches.CLOSED)
            if event['kind'] == 'peer_grace_expired' and self.started_room:
                # The hub emits once. Runtime settlement and detach are idempotent.
                self.battles.leave(event['account_id'], forfeit=True)
                self.hub.detach(event['account_id'], reason='disconnected')
        if events or force:
            snapshot = self.hub.snapshot(self.profile, self.generation, action='changed')
            changed_invites = {event['invite_id'] for event in events if event['kind'] == 'invitation_changed'
                               and 'invite_id' in event}
            if changed_invites:
                self._send_invites(snapshot, changed_invites)
            self._send([(REPLY, encode_reply(snapshot))])

    def handle(self, mid, payload):
        if mid == REQUEST:
            if not self.ready:
                return True
            try:
                request = decode_request(payload)
                if self.state.get('classic') and not self.state['tank_id'] and request['action'] in ('rank_queue', 'accept'):
                    raise ValueError('Mua tank đầu tiên trong Cửa hàng trước khi vào trận.')
                self._register()
                if request['action'] == 'set_level':
                    if self.state.get('classic'):
                        raise ValueError('Chế độ Classic không hỗ trợ chỉnh cấp độ phòng chờ.')
                    cur_room = self._room()
                    if cur_room is not None and cur_room['phase'] != 'waiting':
                        raise ValueError('Chỉ chỉnh cấp độ khi đang ở phòng chờ.')
                    level = max(1, min(40, int(request['level'])))
                    self.state['level'] = level
                    self.state['classic_exp'] = 0
                    self.checkpoint()
                    self._refresh_profile()
                    self.conn.sendall(self.wire._template_batch(
                        [frame for frame in self.wire.GATE_TEMPLATES if struct.unpack_from('<H', frame, 2)[0] == 1016],
                        self.state))
                    reply = self.hub.snapshot(self.profile, self.generation, request['request_id'], 'set_level')
                    self._send([(REPLY, encode_reply(reply))])
                    self.poll(force=True)
                    return True
                if request['action'] == 'rank_queue':
                    ranked_matches.validate_entry(self.db, self.state)
                if request['action'] == 'rank_queue' and self.state.get('room') is None:
                    with storage.connection(write=True) as opened:
                        self.state.update(ranked_matches.brief(opened, self.profile))
                self._refresh_profile(freeze=request['action'] == 'rank_queue')
                bot = self._add_bot(request) if request['action'] == 'add_bot' else None
                room_cfg = bot_setup.room_config_for_mode(request['mode']) if request['action'] == 'set_map' else None
                if request['action'] == 'set_map':
                    if room_cfg.get('tank_test') or room_cfg['map_id'] not in bot_setup.BOT_MAPS:
                        raise ValueError('Bản đồ này không hỗ trợ đổi trực tiếp trong phòng.')
                reply = self.hub.command(self.profile, self.generation, request, bot=bot, room_config=room_cfg)
                if request['action'] == 'set_map' and reply.get('ok'):
                    saved = bot_setup.load_setup(self.db)
                    saved['mode'] = request['mode']
                    bot_setup.save_setup(saved)
                self._send([(REPLY, encode_reply(reply))])
                self.poll(force=True)
            except (ValueError, KeyError) as exc:
                self._tip(REQUEST, exc)
            return True
        if mid == 607:
            return False  # The hall combines local and shared waiting rooms.
        if not self.enabled:
            return False
        if mid in INPUT_MESSAGES:
            if self.started_room:
                self.battles.submit_input(self.profile, mid, payload)
                return True
            return self.managed
        if mid not in ROOM_MESSAGES:
            return False  # Heartbeats/economy/login never clone the room roster.
        room = self._room()
        try:
            if room is None and (mid == 600 and payload[:1] == b'\x09'
                                 or mid == 601 and payload[4:5] == b'\x09'):
                raise ValueError('Hãy dùng Tìm trận để ghép đấu xếp hạng.')
            if room is None and mid == 600 and (payload[:1] not in (b'\x01', b'\x02') or payload[1:2] != b'\x00'):
                return False
            if room is None and mid == 601 and len(payload) >= 6:
                code, kind = struct.unpack_from('<IB', payload)
                if kind not in (1, 2) or 0 < code < 100000:
                    return False
            if mid == 610 and payload not in (b'\x01', b'\x02', b'\x09'):
                return False
            if mid == 611 and room is None:
                if self.hub.cancel_rank(self.profile, self.generation):
                    self._send([(1720, bytes(4))])
                    return True
                room = self._room()  # The reservation may already have become a room.
            if mid in (304, 350, 600, 601, 610) and room is None:
                if self.state.get('classic') and not self.state['tank_id']:
                    raise ValueError('Mua tank đầu tiên trong Cửa hàng trước khi vào trận.')
                self._refresh_profile()
                queue = self.hub.snapshot(self.profile, self.generation)['queue']
                if queue['active'] and not (mid == 610 and payload == b'\x09'):
                    raise ValueError('Hủy tìm rank trước khi vào phòng khác.')
            if mid in (304, 350) and room:
                raise ValueError('Hãy rời phòng hiện tại trước khi chọn chế độ khác.')
            if mid == 600:
                if room:
                    raise ValueError('Hãy rời phòng hiện tại trước khi tạo phòng mới.')
                if self.state.get('room'):
                    if self._solo_pve_room_change(payload):
                        return False
                    raise ValueError('Hãy rời phòng hiện tại trước khi tạo phòng mới.')
                if len(payload) < 6:
                    raise ValueError('Yêu cầu tạo phòng không hợp lệ.')
                if payload[0] == 4 or struct.unpack_from('<I', payload, 2)[0] >= 200:
                    return False
                if not self._create(payload):
                    return False
            elif mid == 601:
                if len(payload) != 18:
                    raise ValueError('Yêu cầu vào phòng không hợp lệ.')
                code = struct.unpack_from('<I', payload)[0]
                if code:
                    password = struct.unpack_from('<I', payload, 10)[0]
                    invites = self.hub.snapshot(self.profile, self.generation)['invites'] if not password else ()
                    invite = next((row for row in invites if row['room_id'] == code), None)
                    if invite:
                        self._room_command('accept', invite_id=invite['invite_id'])
                    else:
                        self.hub.join(self.profile, self.generation, str(code), password=password)
                elif not self._join_open_room() and not self._create():
                    return False
            elif mid == 610:
                if payload == b'\x09':
                    ranked_matches.validate_entry(self.db, self.state)
                    if self.state.get('room') is None:
                        with storage.connection(write=True) as opened:
                            self.state.update(ranked_matches.brief(opened, self.profile))
                    self._refresh_profile(freeze=True)
                    self.hub.enqueue_rank(self.profile, self.generation)
                    self._send([(1719, struct.pack('<IBII', 0, 9, int(self.hub.rank_wait), 1))])
                elif room:
                    self.hub.begin_selection(self.profile, self.generation)
                elif self.state.get('room'):
                    return False
                elif not self._join_open_room():
                    if not self._create():
                        return False
                    self.hub.begin_selection(self.profile, self.generation)
            elif mid == 609:
                sender, = struct.unpack('<I', unpad_request(payload, 4))
                invites = self.hub.snapshot(self.profile, self.generation)['invites']
                invite = next((row for row in invites if row['from_id'] == sender), None)
                if invite:
                    self._room_command('decline', invite_id=invite['invite_id'])
            elif room is None:
                return False
            elif mid == 717:
                size, = struct.unpack_from('<H', payload)
                if not 0 < size <= 320 or len(payload) != size + 2:
                    raise ValueError('Tên người được mời không hợp lệ.')
                name = payload[2:].decode('utf-8')
                target = self.hub.invite_target(self.profile, self.generation, name)
                if target is None:
                    raise ValueError('Người chơi đang bận hoặc không thể nhận lời mời.')
                self._room_command('invite', account_id=target, revision=room['revision'])
            elif mid == 200:
                if room['phase'] != 'waiting':
                    raise ValueError('Hãy chọn xe trong màn chọn trước trận.')
                self._primary_tank(payload)
            elif mid == 602:
                op, target = struct.unpack('<BI', unpad_request(payload, 5))
                if op not in (20, 23, 26) and target not in (0, self.profile):
                    raise ValueError('Thao tác không thuộc nhân vật hiện tại.')
                if op == 1:
                    self._leave(selection_only=room['phase'] != 'battle')
                elif op == 24:
                    self.hub.begin_selection(self.profile, self.generation)
                else:
                    values = {}
                    if op in (2, 3):
                        values.update(action='ready', ready=op == 2)
                    elif op == 4:
                        camp = next(m['camp'] for m in room['members'] if m['profile_id'] == self.profile)
                        values.update(action='team', camp=3-camp, revision=room['revision'])
                    elif op == 20:
                        seat = next((s for s in room['seats'] if s['account_id'] == target and target), None)
                        if seat is None:
                            raise ValueError('Người chơi không còn trong phòng.')
                        values.update(action='remove_bot' if seat['kind'] == 'bot' else 'kick',
                                      slot=seat['slot'], expected_account_id=target, revision=room['revision'])
                    elif op == 23:
                        values.update(action='set_password', password=target, revision=room['revision'])
                    elif op == 26:
                        values.update(action='transfer_host', account_id=target, revision=room['revision'])
                    else:
                        raise ValueError('Thao tác phòng chưa được hỗ trợ.')
                    self._room_command(**values)
            elif mid == 215:
                if (room['phase'] != 'selecting' or self.profile in room['locked_ids']
                        or room['start_claimed'] or room['selection_remaining_ms'] <= 0):
                    raise ValueError('Lượt chọn xe đã được khóa.')
                staged = clean_state(self.state)
                record = prebattle_selection.select(staged, payload, storage.garage(), SUPPORTED_TANKS)
                if record:
                    self._freeze_build(staged)
                    self.hub.select(self.profile, self.generation, public=self._public(staged), private=self._private(staged))
                    self.state.update(staged)
            elif mid == 614:
                if len(payload) != 4 or struct.unpack('<I', payload)[0] != room['room_id']:
                    raise ValueError('Mã phòng chọn xe không khớp.')
                self.hub.lock(self.profile, self.generation)
                self._send([(1728, struct.pack('<III', self.profile, self.state['tank_id'], 0))])
            elif mid == 611:
                if room['phase'] == 'selecting' or (room['ranked'] and room['phase'] == 'waiting'):
                    self._leave(selection_only=True)
            elif mid == 605:
                scene, account, delay, progress = struct.unpack('<IIII', unpad_request(payload, 16))
                if account != self.profile or scene != (self.state.get('battle') or {}).get('scene_id'):
                    raise ValueError('Tiến trình tải không thuộc trận hiện tại.')
                self.battles.loaded(self.profile, progress, delay)
            elif mid == 552:
                if len(payload) != 4 or struct.unpack('<I', payload)[0] != (self.state.get('battle') or {}).get('scene_id'):
                    raise ValueError('Trận không còn hợp lệ.')
                packets = self.battles.entry(self.profile)
                self._send(self.battles.present(self.profile, packets))
                self.state['battle'].update(loaded=100, entered=True)
            elif mid in (509, 512, 513, 613):
                if mid == 513:
                    if len(payload) < 5 or payload[0] != 2:
                        return True
                    payload = payload[1:5]
                if self.started_room or room['phase'] == 'battle':
                    status = self.battles.status(self.profile)
                    if mid == 613 and (not status or not status['finished']):
                        return True
                    if mid != 613 and (not status or len(payload) < 4 or struct.unpack_from('<I', payload)[0] != status['scene_id']):
                        raise ValueError('Mã trận cần rời không khớp.')
                    self._leave()
                elif room['phase'] == 'selecting':
                    self._leave(selection_only=True)
            elif mid == 603:
                map_id = lobby_protocol.parse_room_map(payload)
                mode = bot_setup.mode_for_map(map_id)
                if map_id not in bot_setup.BOT_MAPS or mode is None:
                    raise ValueError('Bản đồ này không hỗ trợ đổi trực tiếp trong phòng.')
                config = bot_setup.room_config_for_mode(mode)
                config.pop('name', None)
                config['room_type'] = room['room_type']
                request = dict(v=1, request_id=uuid.uuid4().hex, action='set_map',
                               mode=mode, revision=room['revision'])
                reply = self.hub.command(self.profile, self.generation, request, room_config=config)
                if not reply['ok']:
                    raise ValueError(reply['error']['message'])
                self.conn.sendall(lobby_protocol.make_room_map(map_id))
            elif (mid in (203, 204, 207, 210) and room['phase'] == 'selecting'
                    and (self.profile in room['locked_ids'] or room['start_claimed'] or room['selection_remaining_ms'] <= 0)):
                raise ValueError('Đã chốt xe; hãy đợi trận tiếp theo để thay trang bị.')
            else:
                return False
            self.poll(force=True)
        except (ValueError, KeyError, StopIteration, struct.error) as exc:
            self._tip(mid, str(exc) or 'Thao tác phòng không hợp lệ.')
        return True

    def disconnect(self):
        try:
            if self.managed or self.started_room or (self.state.get('battle') or {}).get('shared'):
                self.battles.disconnect(self.profile)
        finally:
            if self.enabled:
                self.hub.unregister(self.profile, self.generation)
