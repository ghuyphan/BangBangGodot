"""Elite V2 ("ProV4") micro, skillshot dodging, baiting, and CD awareness.

This policy layers strictly on top of delayed team-visible observations and
never peeks at hidden enemy cooldowns, pending inputs, stats, or future paths.
Enemy ability & guard windows are inferred solely from previously observed
projectiles, cast states, and protective buffs recorded in brain['v2_cd_memory'].
"""
from __future__ import annotations

import math

import bot_elite
from bot_pro_hazards import _segment_distance
from combat_geometry import point_at


REACTION_MS_V2 = 135
DODGE_BULLET_AGE_S = 0.10
GUARD_PUNISH_MS = 4500
SPELL_DOWN_MS = 3800
BAIT_PUNISH_MS = 2800


def _cd_memory(brain):
    memory = brain.get('v2_cd_memory')
    if memory is None:
        memory = {}
        brain['v2_cd_memory'] = memory
    return memory


def _record_enemy_window(memory, enemy_id, generation, now, *, guard_down=False, spell_down=False, baited=False):
    entry = memory.get(enemy_id)
    if entry is None or entry.get('generation') != generation:
        entry = {'generation': generation}
        memory[enemy_id] = entry
    if guard_down:
        entry['guard_down_until'] = max(entry.get('guard_down_until', 0), now + GUARD_PUNISH_MS)
    if spell_down:
        entry['spell_down_until'] = max(entry.get('spell_down_until', 0), now + SPELL_DOWN_MS)
    if baited:
        entry['baited_until'] = max(entry.get('baited_until', 0), now + BAIT_PUNISH_MS)
    return entry


def _enemy_window(brain, enemy_id, generation, now):
    entry = brain.get('v2_cd_memory', {}).get(enemy_id)
    if not entry or entry.get('generation') != generation:
        return None
    return entry


def observe(arena, actor, brain, now):
    """Augment elite observation with public cast windups and inferred CD windows."""
    previous = {sample['id']: sample for sample in brain.get('observations', ())}
    seen = bot_elite.observe(arena, actor, brain, now)
    memory = _cd_memory(brain)
    active_ids = set()

    for sample in seen:
        ident = sample['id']
        generation = sample['generation']
        active_ids.add(ident)
        target = arena.actors.get(ident)
        if target is not None and target.generation == generation:
            sample['v2_casting'] = bool(getattr(target, 'channel', None) or getattr(target, 'ready', None))

        has_guard = bool(
            sample.get('elite_guarded')
            or sample.get('elite_projectile_guard_ms', 0) > 0
            or sample.get('elite_shield', 0) >= 0.15
        )
        old = previous.get(ident)
        had_guard = bool(
            old is not None and old.get('generation') == generation and (
                old.get('elite_guarded')
                or old.get('elite_projectile_guard_ms', 0) > 0
                or old.get('elite_shield', 0) >= 0.15
            )
        )
        entry = _record_enemy_window(memory, ident, generation, now, guard_down=(had_guard and not has_guard))
        entry['last_guard'] = has_guard
        if sample.get('v2_casting'):
            _record_enemy_window(memory, ident, generation, now, spell_down=True)

    # Record non-basic in-flight projectiles already witnessed in bullets.
    for shot in brain.get('bullets', ()):
        if not shot.get('basic', True) and shot.get('source_id') is not None:
            _record_enemy_window(
                memory, shot['source_id'], shot.get('source_gen', 0), now, spell_down=True
            )

    # Bound memory size to alive/recent combatants only.
    for ident in list(memory):
        entry = memory[ident]
        if ident not in active_ids and all(
            now >= entry.get(key, 0) for key in ('guard_down_until', 'spell_down_until', 'baited_until')
        ):
            memory.pop(ident, None)
    return seen


def aim(arena, actor, sample, now):
    """Crisper lead prediction from delayed sightings (lower jitter than V1)."""
    pos = actor.position_at(now)
    distance = math.dist(pos, sample['pos'])
    age = max(0.0, min(0.45, (now - sample['observed_at']) / 1000))
    travel = min(0.38, distance / 1150)
    horizon = min(0.52, age + travel) * arena.rng.uniform(0.84, 0.98)
    vx, vy = sample.get('velocity', (0, 0))
    speed = math.hypot(vx, vy)
    if speed > 400:
        vx, vy = vx * 400 / speed, vy * 400 / speed
    stability = max(0.72, min(1.0, sample.get('elite_track_stability', 0.88)))
    vx, vy = vx * stability, vy * stability
    if sample.get('elite_control_ms', 0) > now - sample['observed_at'] + 100:
        horizon *= 0.12
    error = arena.rng.gauss(0, 2.8 + distance * 0.0075)
    angle = math.atan2(sample['pos'][1] - pos[1], sample['pos'][0] - pos[0])
    dest = (
        sample['pos'][0] + vx * horizon - math.sin(angle) * error,
        sample['pos'][1] + vy * horizon + math.cos(angle) * error,
    )
    return arena.geometry.clamp_tank_position(dest)


def basic_aim(arena, actor, sample, now):
    """Weapon-specific lead with tightened error & velocity stability for V2."""
    profile = bot_elite._basic_profile(actor, now)
    if profile is None:
        own_module = type(actor).__module__.rsplit('.', 1)[-1]
        aim_profile = bot_elite._AIM_ONLY_SHOTS.get(own_module)
        if aim_profile is not None:
            profile = (*aim_profile, 0.0)
    if profile is None:
        return aim(arena, actor, sample, now)
    from combat_data import table_row
    template, multiplier, windup = profile
    start = actor.position_at(now)
    age = max(0.0, min(0.7, (now - sample['observed_at']) / 1000))
    vx, vy = sample.get('velocity', (0, 0))
    speed = math.hypot(vx, vy)
    if speed > 400:
        vx, vy = vx * 400 / speed, vy * 400 / speed
    stability = max(0.72, min(1.0, sample.get('elite_track_stability', 0.88)))
    vx, vy = vx * stability, vy * stability
    observed = sample['pos']
    current = observed[0] + vx * age, observed[1] + vy * age
    if template:
        row = table_row('SkillTemplate_table.xml', nId=template)
        life = int(row['iLifeTime'])
        distance = int(row['iFlyRange'])
        if life <= 0 or distance <= 0:
            return aim(arena, actor, sample, now)
        own_speed = max(1, round(distance * 1000 / life * multiplier
                                 * max(0.01, float(1 + actor.attr_bonus((23,), now)))))
        travel = bot_elite._intercept_time(
            (current[0] - start[0], current[1] - start[1]), (vx, vy), own_speed
        )
    else:
        travel = 0.0
    horizon = min(0.95, age + windup + travel)
    controlled = sample.get('elite_control_ms', 0) / 1000
    if controlled:
        horizon = max(0.0, horizon - controlled) * 0.45
    horizon *= 0.56 * arena.rng.uniform(0.95, 1.02)
    point = observed[0] + vx * horizon, observed[1] + vy * horizon
    distance = math.dist(start, observed)
    error = arena.rng.gauss(0, 2.2 + distance * 0.0045)
    angle = math.atan2(point[1] - start[1], point[0] - start[0])
    point = point[0] - math.sin(angle) * error, point[1] + math.cos(angle) * error
    return arena.geometry.clamp_tank_position(point)


def target_score_adjust(brain, sample, now):
    """Return score delta from observed CD, bait, and windup windows."""
    if sample.get('objective', sample.get('robo', False)):
        return 0.0
    delta = 0.0
    entry = _enemy_window(brain, sample['id'], sample['generation'], now)
    if entry:
        if now < entry.get('guard_down_until', 0):
            delta -= 135.0
        if now < entry.get('baited_until', 0):
            delta -= 95.0
        elif now < entry.get('spell_down_until', 0):
            delta -= 45.0
        elif sample['hp'] > 0.70:
            delta += 40.0
    if sample.get('v2_casting'):
        delta -= 70.0
    return delta


def spacing_adjust(brain, target, desired, now, own_cooling):
    """Bait full-CD threats at max poke edge; press inward when CDs are down."""
    if target.get('objective', target.get('robo', False)):
        return desired
    entry = _enemy_window(brain, target['id'], target['generation'], now)
    baited = bool(entry and now < entry.get('baited_until', 0))
    guard_down = bool(entry and now < entry.get('guard_down_until', 0))
    spell_down = bool(entry and now < entry.get('spell_down_until', 0))
    if baited or guard_down:
        return max(88, desired - 55)
    if spell_down and not own_cooling:
        return max(88, desired - 35)
    if target.get('v2_casting') or (own_cooling and not spell_down and not guard_down):
        return desired + 65
    return desired


def punish_window_open(brain, target, now):
    """True when target recently missed a skillshot or dropped a guard/shield."""
    entry = _enemy_window(brain, target['id'], target['generation'], now)
    if not entry:
        return False
    return now < entry.get('baited_until', 0) or now < entry.get('guard_down_until', 0)


def _skillshot_risk(pos, point, shots, now, move_speed, *, min_age_s=DODGE_BULLET_AGE_S):
    """Threat score weighing non-basic skillshots much higher than auto-attacks."""
    walk_time = max(0.04, math.dist(pos, point) / max(1, move_speed))
    risk = 0.0
    skill_threats = []
    for shot in shots:
        if shot.get('homing'):
            continue
        age = (now - shot['observed_at']) / 1000
        if not min_age_s <= age <= 0.8:
            continue
        vx, vy = shot['velocity']
        speed2 = vx * vx + vy * vy
        if not speed2:
            continue
        bx, by = shot['pos'][0] + vx * age, shot['pos'][1] + vy * age
        arrival = ((pos[0] - bx) * vx + (pos[1] - by) * vy) / speed2
        if not -0.05 <= arrival <= 0.65:
            continue
        is_skill = not shot.get('basic', True)
        weight = 2.4 if is_skill else 1.0
        corridor = 96 if is_skill else 82
        shot_risk = 0.0
        for future in (0.08, 0.18, 0.32, 0.48):
            tank = point_at(pos, point, min(1.0, future / walk_time))
            gap = math.dist(tank, (bx + vx * future, by + vy * future))
            if gap < corridor:
                shot_risk += (corridor - gap) * (1.0 - future * 0.45) * weight
        risk += shot_risk
        if is_skill and shot_risk > 0 and shot.get('source_id') is not None:
            skill_threats.append((shot['source_id'], shot.get('source_gen', 0), vx, vy))
    return risk, skill_threats


def evade(arena, actor, brain, now):
    """Sidestep hazards first, then actively dodge incoming non-homing skillshots."""
    import bot_pro_hazards
    if bot_pro_hazards.evade(arena, actor, brain, now):
        return True
    motion = getattr(actor, 'motion', None)
    if (actor.info.get('npc_template') or not actor.alive
            or brain.get('generation') != actor.generation
            or actor.blocked('move', now)
            or getattr(actor, 'channel', None) or getattr(actor, 'ready', None)
            or (motion and motion[3] > now and getattr(actor, 'motion_kind', 0) != 0)
            or brain.get('elite_native_goal')):
        return False
    shots = brain.get('bullets', ())
    if not shots:
        return False
    pos = actor.position_at(now)
    speed = actor._speed(now)
    if speed <= 0:
        return False
    stay_risk, skill_threats = _skillshot_risk(pos, pos, shots, now, speed)
    if stay_risk < 14:
        return False

    goal = brain.get('goal', pos)
    friends = [a.position_at(now) for a in arena.actors.values()
               if a is not actor and a.camp == actor.camp and a.alive
               and not a.info.get('npc_template')]
    water = arena.water_rects(now)
    hold_center = brain.get('elite_hold_center')
    hold_radius = brain.get('elite_hold_radius', 0)
    hold_flag = (arena.geometry.id in (7, 9, 10, 37, 170)
                 and brain.get('generation') == actor.generation
                 and brain.get('elite_task') == 'flag_hold'
                 and hold_center is not None and 0 < hold_radius <= 60
                 and math.dist(pos, hold_center) <= hold_radius
                 and bot_elite._ratio(actor) >= 0.4
                 and not brain.get('repair_goal') and not brain.get('repair_box')
                 and now >= brain.get('elite_retreat_until', 0))
    safe_center = None
    safe_radius = 0
    safe_distance = 0.0
    if arena.geometry.id in bot_elite.SURVIVAL_MAPS and now >= arena.pk['collapse_at'] - 5000:
        from death_mode import RADIUS, center
        safe_center = center(arena)
        safe_radius = RADIUS
        safe_distance = math.dist(pos, safe_center)

    # Candidate directions: perpendicular to highest-priority incoming shots + 8 compass directions.
    from bot_ai import DIRECTIONS
    vectors = [(dx, dy, 96) for dx, dy in DIRECTIONS[:8]]
    if skill_threats:
        _, _, vx, vy = skill_threats[0]
        mag = max(1.0, math.hypot(vx, vy))
        px, py = -vy / mag, vx / mag
        for step in (96, 136):
            vectors.append((px, py, step))
            vectors.append((-px, -py, step))
    if hold_flag:
        vectors = [(dx, dy, 48) for dx, dy in DIRECTIONS[:8]] + vectors

    candidates = []
    seen_points = set()
    for dx, dy, radius in vectors:
        norm = max(1.0, math.hypot(dx, dy))
        raw_point = (round(pos[0] + dx * radius / norm), round(pos[1] + dy * radius / norm))
        point = tuple(round(v) for v in arena.geometry.walk_end(pos, raw_point, water))
        if math.dist(pos, point) < 36 or point in seen_points:
            continue
        seen_points.add(point)
        if safe_center is not None:
            end_distance = math.dist(point, safe_center)
            if end_distance > safe_radius and (safe_distance <= safe_radius or end_distance >= safe_distance):
                continue
        if any(_segment_distance(pos, point, p) < min(64, math.dist(pos, p)) for p in friends):
            continue
        if (brain.get('elite_final_push') or hold_flag) and hold_center is not None and hold_radius:
            cur_dist = math.dist(pos, hold_center)
            next_dist = math.dist(point, hold_center)
            if next_dist > hold_radius and (cur_dist <= hold_radius or next_dist >= cur_dist):
                continue
        risk, _ = _skillshot_risk(pos, point, shots, now, speed)
        if risk >= stay_risk - 10:
            continue
        penalty = math.dist(point, goal) * 0.02
        if hold_center is not None and hold_radius:
            penalty += max(0, math.dist(point, hold_center) - hold_radius) * 0.35
        candidates.append((risk + penalty, math.dist(point, goal), point, risk))

    memory = _cd_memory(brain)
    for source_id, source_gen, _, _ in skill_threats:
        _record_enemy_window(memory, source_id, source_gen, now, spell_down=True, baited=bool(candidates))

    if candidates:
        _, _, best_point, best_risk = min(candidates)
        if tuple(brain.get('goal') or pos) != best_point:
            brain['goal'] = best_point
            brain['repath_at'] = 0
        brain['v2_evade_until'] = now + 240
        if best_risk >= 28 and skill_threats:
            brain['v2_incoming_until'] = now + 220
        return True

    if skill_threats and stay_risk >= 32:
        brain['v2_incoming_until'] = now + 220
    return False


def tick_evade(arena, actor, brain, now):
    """Per-tick fast skillshot reflex between macro reactions."""
    if arena.pk.get('finished') or not actor.alive or actor.info.get('npc_template'):
        return False
    if now < brain.get('v2_evade_until', 0):
        return False
    if now - brain.get('v2_bullet_at', 0) >= 60:
        from bot_ai import observe_bullets
        brain['bullets'] = observe_bullets(arena, actor, now)
        brain['v2_bullet_at'] = now
        memory = _cd_memory(brain)
        for shot in brain['bullets']:
            if not shot.get('basic', True) and shot.get('source_id') is not None:
                _record_enemy_window(memory, shot['source_id'], shot.get('source_gen', 0), now, spell_down=True)
    return evade(arena, actor, brain, now)
