"""Generic bag "use" for gift packs: grant every ItemPresentTemplate reward of one item."""
from __future__ import annotations

import struct
from collections import defaultdict

import cosmetic_shop as shop
import inventory
import mail_rewards
import storage

BAG = 2
GIVE_ITEM, GIVE_COIN, GIVE_TANK = '1', '2', '3'
COIN_KEYS = {str(index): key for key, (index, _) in mail_rewards.CURRENCIES.items()}
MAX_USE = 9999


def _presents() -> dict[int, list[dict]]:
    """Present id -> reward rows, cached per template file by storage."""
    grouped = defaultdict(list)
    for row in storage.template_rows('ItemPresentTemplate_table.xml'):
        grouped[int(row['nPresentId'])].append(row)
    return grouped


def rewards_for(template_id: int, count: int = 1) -> list[dict] | None:
    """Merged reward rows for a gift item, or None when it is not a plain gift pack."""
    rows = _presents().get(template_id)
    if not rows or any(row.get('iTime') for row in rows):
        return None
    merged: dict[tuple, int] = defaultdict(int)
    for row in rows:
        give, ident = row['nGiveType'], int(row['nReuseA'])
        amount = int(row.get('iCount') or 1) * count
        if give == GIVE_COIN:
            key = ('currency', COIN_KEYS.get(str(ident)))
        elif give in (GIVE_ITEM, GIVE_TANK):
            key = ('item' if give == GIVE_ITEM else 'tank', ident)
        else:
            return None
        if key[1] is None:
            return None
        merged[key] += amount
    return [dict(kind=kind, id=ident, quantity=amount) for (kind, ident), amount in merged.items()]


def _parse(payload: bytes) -> tuple[int, int, int, str]:
    container, slot = struct.unpack_from('<Ih', payload)
    if len(payload) == 6:
        return container, slot, 1, ''
    size = struct.unpack_from('<H', payload, 6)[0]
    target = payload[8:8 + size].decode('utf-8')
    count, auto = struct.unpack_from('<iB', payload, 8 + size)
    if auto or size > 200:
        raise ValueError('Yêu cầu sử dụng không hợp lệ.')
    return container, slot, max(count, 1), target


def try_use(state: dict, payload: bytes, db):
    """Handle mid=153 for gift packs. Returns (None, None) when the item is not ours."""
    own_tx = not db.in_transaction
    try:
        container, slot, count, target = _parse(payload)
        if container != BAG or slot < 0 or count > MAX_USE or target not in ('', state['char_uuid']):
            return None, None
        if own_tx:
            db.execute('BEGIN IMMEDIATE')
        item = next((i for i in inventory.load(db).get(str(BAG), [])
                     if i['slot_no'] == slot and i['count'] > 0), None)
        rewards = rewards_for(int(item['template_id']), count) if item else None
        if rewards is None:
            if own_tx and db.in_transaction:
                db.rollback()
            return None, None
        if state.get('battle') or state.get('tank_selection'):
            raise ValueError('Hãy về sảnh để dùng vật phẩm.')
        if (item.get('ext_flag', 0) & 2) or item.get('life_time', 0):
            raise ValueError('Vật phẩm đang khóa hoặc có thời hạn không hợp lệ.')
        if item['count'] < count:
            raise ValueError('Không đủ số lượng vật phẩm.')
        plan = mail_rewards.plan(db, storage.profile_id(), rewards)
        # plan() simulated the grants on its own snapshot; consume the pack on that same snapshot.
        pack = next(i for i in plan['containers'][str(BAG)] if i['uuid'] == item['uuid'])
        pack['count'] -= count
        if pack['count'] <= 0:
            plan['containers'][str(BAG)].remove(pack)
        packets = mail_rewards.commit_plan(db, state, plan)
        packets.append(shop.tip(153, 'Đã mở vật phẩm và nhận quà!'))
        if own_tx:
            db.commit()
        return packets, None
    except (ValueError, struct.error, UnicodeError) as exc:  # RewardError is a ValueError
        if own_tx and db.in_transaction:
            db.rollback()
        return [shop.tip(153, str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError)
                         else 'Chưa dùng được vật phẩm.')], str(exc)
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
