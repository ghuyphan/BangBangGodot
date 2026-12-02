"""Shootable PvE door and laser controllers."""

from pve_chapter2 import SWITCHES, _remove_actor
from pve_spawn_queue import records

TEMPLATES = {402: 416, 403: 416, 406: 1416, 703: 2613}
MAP506_SWITCHES = (20068, 20069, 20070)


def _closed(arena, point):
    mid = arena.geometry.id
    pve = arena.pk['pve']
    if mid == 703:
        return not pve['laser_disabled']
    door = 48 if mid == 406 else SWITCHES[mid][point]
    return door not in pve['open_doors']


def sync(arena, now):
    mid = arena.geometry.id
    pve = arena.pk['pve']
    if pve.get('switches_installed'):
        return []
    if mid == 506:
        from pve_chapter5 import activate_switch
        packets = []
        for instance in MAP506_SWITCHES:
            actor = arena.actors.get((3 << 26) | instance)
            if actor and not actor.alive:
                packets += activate_switch(arena, instance, now)
        pve['switches_installed'] = True
        return packets
    template = TEMPLATES.get(mid)
    if template is None:
        return []
    from pve_npc import PveNpc
    packets = []
    seen = set()
    for rec in records(arena):
        point = rec['point']
        if template not in rec['templates'] or point in seen or not _closed(arena, point):
            continue
        seen.add(point)
        info = dict(point=point, npc_template=template, pve_rule=rec['index'],
                    pve_unscored=True, pve_switch=True)
        # The laser's authored controller sits behind its own solid wall.
        position = (444, 2820) if mid == 703 else tuple(rec['position'])
        actor = PveNpc(arena, arena.new_id(5), info, 0, position)
        arena.actors[actor.id] = actor
        packets.append(actor.snapshot(now))
    pve['switches_installed'] = True
    return packets


def hit(actor, now):
    arena = actor.arena
    if not actor.alive or arena.actors.get(actor.id) is not actor or not arena.input_open(now):
        return []
    from pve_rules import chapter
    controller = chapter(arena)
    if arena.geometry.id == 506:
        return controller.activate_switch(arena, actor.id & ((1 << 26) - 1), now)
    point = actor.info['point']
    if not _closed(arena, point):
        return []
    packets = _remove_actor(actor)
    if arena.geometry.id in SWITCHES:
        return packets + controller.activate_switch(arena, point)
    return packets + controller.activate_switch(arena)
