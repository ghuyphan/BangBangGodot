"""Battle packet layouts verified against the original AS3 client."""
import struct

CHANNEL_AIM = struct.Struct('<Ihh')


def props(skill, slot, count=-1, end=0, next_charge=0):
    return struct.pack('<IBbQQ', skill, slot, count, end, next_charge)


def scene(*, moves=(), fires=(), skills=(), hp=(), mp=(), blown_bullets=(), expired_bullets=(), shields=(), removed=()):
    vectors = (moves, fires, skills, hp, (), mp, blown_bullets, removed, expired_bullets, shields)
    return 1564, b''.join(struct.pack('<H', len(v)) + b''.join(v) for v in vectors)


def hp_change(obj_id, delta, critical, caster_id):
    return 1605, struct.pack('<HIiBI', 1, obj_id, delta, int(bool(critical) and delta < 0), caster_id)


def skill_event(skill, start, dest, target=0, *, owner=1, ready=0):
    return struct.pack('<IIIhhhhBB', owner, target, skill,
                       *(round(x) for x in (*start, *dest)), ready, 1)


def move_event(position, speed, kind, owner=1):
    return struct.pack('<IhhhBB', owner, *(round(x) for x in position), speed, 8, kind)


def stop_move(scene_id, owner, position):
    """NotifyStopMove: cancel the current client tween and set its position."""
    return 1554, struct.pack('<IIhh', scene_id, owner, *(round(x) for x in position))


def team_space_cooldowns(packets, arena, viewer=None):
    """Feed native teammate portraits only Space, never another slot's timer.

    BattleSkillModel.updateSelfCampSkill filters non-Space for self only.
    Other owners share one PropsInfo per portrait, so E/R/basic would overwrite
    Space. Keep self's full skill packets untouched for its own hotbar.
    """
    player = viewer or arena.player

    def teammate(actor):
        return (actor is not None and actor is not player
                and not actor.info.get('npc_template')
                and actor.info.get('in_room', True) and actor.camp == player.camp)

    def portrait(body):
        # The portrait reads only nEndTime. Match SkillTool.getEndTimeStmp:
        # no charges means wait for the later of the gap and next recharge.
        count, end, charge = struct.unpack_from('<bQQ', body, 5)
        if count == 0 and charge > end:
            return body[:6] + struct.pack('<Q', charge) + body[14:]
        return body

    result = []
    for mid, body in packets:
        if mid == 1572:
            owner, = struct.unpack_from('<I', body, 22)
            if owner != player.id:
                if body[4] != 2 or not teammate(arena.actors.get(owner)):
                    continue
                body = portrait(body)
        result.append((mid, body))
        if mid == 1550:
            # Self's portrait also needs a fresh value after initSkill().
            result.append(player._cooldown(2))
        elif mid == 1551:
            # Initial entry/new round: views now exist. Explicit zeros clear
            # the client's per-owner cache left over from the previous match.
            for actor in arena.actors.values():
                if teammate(actor):
                    _, cooldown = actor._cooldown(2)
                    result.append((1572, portrait(cooldown)))
        elif mid == 1552:
            actor = arena.actors.get(struct.unpack_from('<I', body)[0])
            if teammate(actor):
                _, cooldown = actor._cooldown(2)
                result.append((1572, portrait(cooldown)))
    return result


def immediate_positions(packets, scene_id):
    """Send authoritative snaps immediately, not into CTank's walking queue.

    MOVE_SERVER (5, direction NONE) is currently used for teleports/stops.
    Native NotifyStopMove expresses exactly that intent and clears old tweens.
    Leave timed pushes, dashes and every non-movement vector unchanged.
    """
    result=[]
    for mid,body in packets:
        if mid!=1564:
            result.append((mid,body));continue
        count,=struct.unpack_from('<H',body)
        if not count:
            result.append((mid,body));continue
        moves=[]
        for offset in range(2,2+12*count,12):
            owner,x,y,speed,direction,kind=struct.unpack_from('<IhhhBB',body,offset)
            if kind==5 and direction==8 and speed==0:
                if moves:
                    result.append(scene(moves=tuple(moves)));moves=[]
                packet=stop_move(scene_id,owner,(x,y))
                if not result or result[-1]!=packet:result.append(packet)
            else:moves.append(body[offset:offset+12])
        tail=body[2+12*count:]
        if moves or any(tail):
            result.append((mid,struct.pack('<H',len(moves))+b''.join(moves)+tail))
    return result


_REMAP_OFFSETS = {
    1554: (4,),
    1558: (0, 13),
    1559: (0,),
    1572: (22,),
    1574: (0,),
    1578: (0,),
    1583: (0,),
    1594: (0,),
    1595: (0,),
    1597: (9,),
    1603: (0,),
    1604: (4,),
    1606: (4,),
}
_SCENE_VECTOR_LAYOUT = (
    (12, (0,)),
    (22, (4,)),
    (22, (0, 4)),
    (8, (0,)),
    (8, (0,)),
    (8, (0,)),
    (4, ()),
    (4, (0,)),
    (4, (0,)),
    (8, (0,)),
)


def _rw_u32(buf: bytearray, offset: int, id_map: dict[int, int]) -> None:
    if offset + 4 <= len(buf):
        val, = struct.unpack_from('<I', buf, offset)
        mapped = id_map.get(val)
        if mapped is not None:
            struct.pack_into('<I', buf, offset, mapped)


def _remap_buffs(buf: bytearray, pos: int, id_map: dict[int, int]) -> int:
    if pos + 2 > len(buf):
        return len(buf)
    count, = struct.unpack_from('<H', buf, pos)
    pos += 2
    for _ in range(count):
        if pos + 13 > len(buf):
            return len(buf)
        _rw_u32(buf, pos + 9, id_map)
        pos += 13
    return pos


def _remap_tank(buf: bytearray, pos: int, id_map: dict[int, int]) -> int:
    if pos + 24 > len(buf):
        return len(buf)
    _rw_u32(buf, pos, id_map)
    name_len, = struct.unpack_from('<H', buf, pos + 22)
    return _remap_buffs(buf, pos + 24 + name_len, id_map) + 20


def _remap_obj(buf: bytearray, pos: int, id_map: dict[int, int]) -> int:
    if pos + 31 > len(buf):
        return len(buf)
    _rw_u32(buf, pos, id_map)
    _rw_u32(buf, pos + 21, id_map)
    return _remap_buffs(buf, pos + 29, id_map)


def remap_battle_packets(packets, id_map: dict[int, int]):
    """Translate internal actor object IDs (e.g. 1) to account IDs expected by Godot."""
    if not id_map:
        return packets
    out = []
    for mid, body in packets:
        offsets = _REMAP_OFFSETS.get(mid)
        if offsets is not None:
            buf = bytearray(body)
            for off in offsets:
                _rw_u32(buf, off, id_map)
            out.append((mid, bytes(buf)))
            continue
        if mid in (1550, 1552):
            buf = bytearray(body)
            _remap_tank(buf, 0, id_map)
            out.append((mid, bytes(buf)))
        elif mid == 1551 and len(body) >= 2:
            buf = bytearray(body)
            pos = 2
            cnt, = struct.unpack_from('<H', buf, 0)
            for _ in range(cnt):
                pos = _remap_tank(buf, pos, id_map)
            out.append((mid, bytes(buf)))
        elif mid in (1555, 1602) and len(body) >= 2:
            buf = bytearray(body)
            pos = 2
            cnt, = struct.unpack_from('<H', buf, 0)
            for _ in range(cnt):
                pos = _remap_obj(buf, pos, id_map)
            out.append((mid, bytes(buf)))
        elif mid == 1556:
            buf = bytearray(body)
            _remap_obj(buf, 4, id_map)
            out.append((mid, bytes(buf)))
        elif mid == 1564:
            buf = bytearray(body)
            pos = 0
            for size, fields in _SCENE_VECTOR_LAYOUT:
                if pos + 2 > len(buf):
                    break
                cnt, = struct.unpack_from('<H', buf, pos)
                pos += 2
                for _ in range(cnt):
                    for off in fields:
                        _rw_u32(buf, pos + off, id_map)
                    pos += size
            out.append((mid, bytes(buf)))
        elif mid == 1566 and len(body) >= 26:
            buf = bytearray(body)
            _rw_u32(buf, 0, id_map)
            _rw_u32(buf, 4, id_map)
            cnt, = struct.unpack_from('<H', buf, 24)
            for idx in range(cnt):
                _rw_u32(buf, 26 + 4 * idx, id_map)
            out.append((mid, bytes(buf)))
        elif mid == 1573 and len(body) >= 2:
            buf = bytearray(body)
            cnt, = struct.unpack_from('<H', buf, 0)
            for idx in range(cnt):
                _rw_u32(buf, 2 + 8 * idx, id_map)
            out.append((mid, bytes(buf)))
        elif mid == 1605 and len(body) >= 2:
            buf = bytearray(body)
            cnt, = struct.unpack_from('<H', buf, 0)
            for idx in range(cnt):
                base = 2 + 13 * idx
                _rw_u32(buf, base, id_map)
                _rw_u32(buf, base + 9, id_map)
            out.append((mid, bytes(buf)))
        else:
            out.append((mid, body))
    return out


def remap_battle_request(message: int, payload: bytes, reverse_map: dict[int, int]) -> bytes:
    """Translate Godot client's acct-keyed target IDs back to internal actor IDs."""
    if message == 503 and reverse_map and len(payload) >= 8:
        target, = struct.unpack_from('<I', payload, 4)
        mapped = reverse_map.get(target)
        if mapped is not None:
            buf = bytearray(payload)
            struct.pack_into('<I', buf, 4, mapped)
            return bytes(buf)
    return payload

