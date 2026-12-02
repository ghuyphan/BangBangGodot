"""Shared spawn queue and map records used by the PvE chapter controllers."""
import struct

from combat_math import D
from combat_protocol import scene


def records(arena):
    return arena.geometry.data['pve_spawns']


def object_destroyed_scripts(arena, obj, scripts, now):
    record = next((row for row in arena.geometry.data['npcs']
                   if ((3 << 26) | row['instance']) == obj.id), None)
    return scripts(arena, record.get('pve_scripts', ()), now) if record else []


def spawn_due(arena, now, spawn):
    pve = arena.pk['pve']
    waiting = pve['spawns']
    pve['spawns'] = []
    packets = []
    for event in waiting:
        if now >= event['spawn_due_at']:
            packets.extend(spawn(arena, event, now))
        else:
            pve['spawns'].append(event)
    return packets


def remove_objects(arena, instances):
    packets = []
    for instance in instances:
        obj = arena.actors.get((3 << 26) | instance)
        if obj and obj.alive:
            obj.hp = D(0)
            obj.info['hp'] = 0
            packets.append(obj._hp_packet(obj.id, 0))
            packets.append(scene(removed=(struct.pack('<I', obj.id),)))
    if packets:
        from map_objects import rebuild_geometry
        rebuild_geometry(arena)
    return packets


def stop_points(arena, points):
    pve = arena.pk['pve']
    ids = {record['index'] for record in records(arena) if record['point'] in points}
    pve['active_rules'] = [rule for rule in pve['active_rules'] if rule not in ids]
    pve['spawns'] = [event for event in pve['spawns'] if event['rule'] not in ids]


def stop(arena, points):
    ids = {record['index'] for record in records(arena) if record['point'] in points}
    pve = arena.pk['pve']
    pve['stopped_rules'] = sorted(set(pve['stopped_rules']) | ids)
    stop_points(arena, points)


def completed(arena, record, objective):
    pve = arena.pk['pve']
    rule = record['index']
    if rule in pve['stopped_rules']:
        return True
    expected = sum(objective(record, template) for template in record['templates']) * (record['repeat'] + 1)
    return pve['rule_kills'].get(rule, 0) >= expected


def ambush_scripts(arena, scripts, now, schedule):
    packets = []
    for kind, point, _, _ in scripts:
        if kind == 4:
            packets.extend(remove_objects(arena, (point,)))
        elif kind == 5:
            stop(arena, (point,))
        elif kind == 7:
            for record in records(arena):
                if record['point'] == point and record['delay'] < 0:
                    schedule(arena, record, now)
    return packets
