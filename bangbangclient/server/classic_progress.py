"""Account-local rules for the optional level-one progression."""
import json

import cosmetic_shop
import inventory
import mail_rewards
import storage
import tank_upgrade
from combat_data import table_row


def _needed_exp(db, level):
    row = db.execute('SELECT iNeedExp FROM client_CharLevelTemplate_table '
                     'WHERE CAST(nLevel AS INTEGER)=?', (level,)).fetchone()
    if row is not None and int(row[0]) > 0:
        return int(row[0])
    return 0


MAX_TANK_FALLBACK_ITEMS = ((3700001, 2), (3800001, 1), (3900001, 1))


def reward_match(db, state, arena, outcome):
    room = state.get('room') or {}
    if room.get('tank_test'):
        return
    battle = state.setdefault('battle', {})
    if battle.get('forfeit') and arena.pk.get('elapsed', 0) < 15:
        return
    won = outcome == 'win'
    silver = 140 if won else 90
    if state.get('multiplayer_left'):
        return
    with storage.for_profile(state['char_id']):
        wallet = cosmetic_shop.snapshot(db)
        for slot, amount in ((1, 50), (2, silver)):
            wallet['currency'][slot] = min(0x7fffffff, wallet['currency'][slot] + amount)
        cosmetic_shop._set(db, cosmetic_shop.PROFILE, wallet)
        items = grant_upgrade_materials(db, state)

    level = max(1, min(40, int(state.get('level', 1))))
    needed_now = _needed_exp(db, min(39, level))
    gain = max(120 if won else 75, round(max(1, needed_now) * (0.25 if won else 0.14)))
    if level < 40:
        exp = int(state.get('classic_exp', 0)) + gain
        while level < 40:
            needed = _needed_exp(db, level)
            if needed <= 0 or exp < needed:
                break
            exp -= needed
            level += 1
        if level >= 40:
            level, exp = 40, 0
        state.update(level=level, classic_exp=exp)
    else:
        state.update(level=40, classic_exp=0)

    battle['pvp_awards'] = dict(
        silver=silver,
        exp=gain,
        merit=20 if won else 10,
        items=[[int(ident), int(qty)] for ident, qty in items],
        wallet=[int(v) for v in wallet['currency']],
    )


def pvp_award_packets(state):
    import struct
    from crystals import award_packet
    awards = ((state or {}).get('battle') or {}).get('pvp_awards')
    if not awards:
        return []
    items = [(int(ident), int(qty)) for ident, qty in awards.get('items', ()) if qty > 0]
    if not items:
        items = [(8000005, max(1, int(awards.get('silver', 90))))]
    packets = [award_packet(items, kind=7, show=0)]
    wallet = awards.get('wallet')
    if isinstance(wallet, list) and len(wallet) == 6:
        packets.append((1039, struct.pack('<HH6i', 2, 0, *wallet)))
    return packets


def grant_upgrade_materials(db, state):
    tank_uuid = state.get('match_tank_uuid') or state.get('selected_tank_uuid')
    row = db.execute('SELECT data FROM garage WHERE profile_id=? AND uuid=?',
                     (state['char_id'], tank_uuid)).fetchone()
    if not row:
        return []
    tank = json.loads(row[0])
    rewards = []
    if tank['level'] < 6:
        recipe = tank_upgrade.next_strength(tank)
        if recipe is None:
            try:
                recipe = table_row('TankUpTemplate_table.xml', nTankId=tank['tank_id'], nLevel=tank['level'])
            except ValueError:
                recipe = None
        if recipe is not None:
            rewards = [dict(kind='item', id=ident, quantity=(count + 2) // 3)
                       for ident, count in tank_upgrade.costs(recipe).items()]
    if not rewards:
        rewards = [dict(kind='item', id=ident, quantity=qty) for ident, qty in MAX_TANK_FALLBACK_ITEMS]
    try:
        value = mail_rewards.plan(db, state['char_id'], rewards)
    except mail_rewards.RewardError:
        return []  # A full bag or an unsupported material does not block other rewards.
    inventory.save(value['containers'], db)
    return [(int(r['id']), int(r['quantity'])) for r in rewards]
