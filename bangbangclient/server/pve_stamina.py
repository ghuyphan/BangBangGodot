"""Persistent native C78 stamina purchase and PvE entry stamina spending."""
from __future__ import annotations

import json
import sqlite3
import struct

import cosmetic_shop
import storage

REQUEST = 78
NOTIFY = 1027
PROFILE = 'pve_stamina'
CASH = 1  # CurrencyTool: m_iCash (Xu) at currency[0]
GIFT = 3  # CurrencyTool: m_iSilver (Xu Khóa) at currency[2]
COIN_INDEX = {CASH: 0, GIFT: 2}
TIER_COSTS = (30, 30, 60, 60, 100, 100, 150, 150, 150, 200)
GAIN = 200
THEW_OFFSET = 76  # CHAR_BASIC fixed prefix: thew:i16, thewBuy:i16.
MAX_THEW = 32767

# Matches client pve_room_atlas.gd MAPS[map_id][0].
MAP_COSTS = {
    201: 10, 203: 10, 204: 5, 205: 10, 206: 15,
    211: 5, 212: 10, 213: 15, 5211: 10, 5212: 15, 5213: 20,
    301: 5, 302: 10, 303: 15, 304: 5, 305: 10, 306: 15,
    5301: 10, 5302: 15, 5303: 20, 5304: 10, 5305: 15, 5306: 20,
    401: 5, 402: 10, 403: 15, 404: 5, 405: 10, 406: 15,
    5401: 10, 5402: 15, 5403: 20, 5404: 10, 5405: 15, 5406: 20,
    501: 5, 502: 10, 503: 15, 504: 5, 505: 10, 506: 15,
    5501: 10, 5502: 15, 5503: 20, 5504: 10, 5505: 15, 5506: 20,
    601: 5, 602: 10, 603: 15, 5601: 10, 5602: 15, 5603: 20,
    701: 5, 702: 10, 703: 15, 5701: 10, 5702: 15, 5703: 20,
    30101: 5, 30102: 10, 30103: 15, 31101: 10, 31102: 15, 31103: 20,
    31201: 5, 31202: 10, 31203: 15, 32201: 10, 32202: 15, 32203: 20,
    31301: 5, 31302: 10, 31303: 15, 32301: 10, 32302: 15, 32303: 20,
    31401: 5, 31402: 10, 31403: 15, 32401: 10, 32402: 15, 32403: 20,
    31501: 5, 31502: 10, 31503: 15, 32501: 10, 32502: 15, 32503: 20,
    31601: 10, 31602: 10, 32601: 15, 32602: 15,
}


def _validate(value):
    if not isinstance(value, dict) or value.get('version') != 1:
        raise ValueError('Dữ liệu thể lực chưa hợp lệ; chưa trừ xu.')
    for name in ('thew', 'thew_buy', 'thew_vip'):
        number = value.get(name)
        if type(number) is not int or not 0 <= number <= MAX_THEW:
            raise ValueError('Dữ liệu thể lực ngoài giới hạn native; chưa trừ xu.')
    return value


def _load(db):
    raw = storage.read_setting(db, PROFILE)
    if raw is not None:
        return _validate(json.loads(raw))
    # Bootstrap only the new personal key from the same native login record
    # that supplied the character's previous displayed stamina. No new grant.
    for frame_row in db.execute('SELECT frame FROM lobby_frames ORDER BY ordinal'):
        frame = bytes(frame_row[0])
        if len(frame) >= 8 and struct.unpack_from('<H', frame, 2)[0] == 1016:
            thew, thew_buy = struct.unpack_from('<hh', frame, 8 + THEW_OFFSET)
            return _validate(dict(version=1, thew=thew, thew_buy=thew_buy, thew_vip=0))
    raise ValueError('Không có dữ liệu thể lực native để khởi tạo; chưa trừ xu.')


def _save(db, value):
    storage.save_setting(db, PROFILE, value)


def initialize():
    with storage.connection(write=True) as db:
        value = _load(db)
        _save(db, value)


def snapshot(db=None):
    if db is None:
        with storage.connection() as opened:
            return snapshot(opened)
    return _load(db)


def login_payload(body, profile):
    value = _validate(profile)
    data = bytearray(body)
    struct.pack_into('<hh', data, THEW_OFFSET, value['thew'], value['thew_buy'])
    return bytes(data)


def notify(value):
    return NOTIFY, struct.pack('<iii', value['thew'], value['thew_buy'], value['thew_vip'])


def cost_of(thew_buy):
    idx = max(0, min(int(thew_buy), len(TIER_COSTS) - 1))
    return TIER_COSTS[idx]


def cost_for_map(map_id):
    return MAP_COSTS.get(int(map_id or 0), 0)


def _check_available(value, cost):
    if value['thew'] < cost:
        raise ValueError(f'Thể lực không đủ (cần {cost} thể lực). Hãy mua thêm thể lực.')


def check_map(db, map_id):
    cost = cost_for_map(map_id)
    if cost > 0:
        _check_available(_load(db), cost)


def debit_entry(db, map_id):
    """Charge an entry in the same transaction as its battle checkpoint."""
    cost = cost_for_map(map_id)
    if cost <= 0:
        return None
    if not db.in_transaction:
        raise RuntimeError('PvE entry debit requires the world-save transaction')
    value = _load(db)
    _check_available(value, cost)
    value['thew'] -= cost
    _save(db, value)
    return notify(value)


def _parse_coins(payload):
    if len(payload) < 2:
        raise ValueError('Gói mua thể lực không hợp lệ.')
    count, = struct.unpack_from('<H', payload, 0)
    if count < 1 or count > 2 or len(payload) != 2 + count * 8:
        raise ValueError('Số loại tiền mua thể lực không hợp lệ.')
    pairs = {}
    for i in range(count):
        ctype, amount = struct.unpack_from('<Ii', payload, 2 + i * 8)
        if ctype not in COIN_INDEX or amount <= 0 or ctype in pairs:
            raise ValueError('Loại tiền hoặc số lượng mua thể lực không hợp lệ.')
        pairs[ctype] = amount
    return pairs


def apply(state, payload, db):
    """Authenticated GATE owner only; atomic wallet + personal stamina update."""
    try:
        if (state.get('battle') or state.get('tank_selection')
                or (state.get('room') and state['room'].get('state', 0) != 0)):
            raise ValueError('Chỉ mua thể lực ở sảnh hoặc phòng chờ.')
        pairs = _parse_coins(payload)
        db.execute('BEGIN IMMEDIATE')
        wallet, value = cosmetic_shop.snapshot(db), _load(db)
        expected = cost_of(value['thew_buy'])
        if sum(pairs.values()) != expected:
            raise ValueError(f'Cần đúng {expected} Xu/Xu Khóa để mua {GAIN} thể lực.')
        currency = wallet.get('currency')
        if (not isinstance(currency, list) or len(currency) != 6
                or any(type(v) is not int or not -0x80000000 <= v <= 0x7fffffff
                       for v in currency)):
            raise ValueError('Dữ liệu xu chưa hợp lệ; chưa trừ xu.')
        new_currency = list(currency)
        for ctype, amount in pairs.items():
            idx = COIN_INDEX[ctype]
            if new_currency[idx] < amount:
                label = 'Xu Khóa' if ctype == GIFT else 'Xu'
                raise ValueError(f'Bạn không đủ {amount} {label} để mua {GAIN} thể lực.')
            new_currency[idx] -= amount
        if value['thew'] > MAX_THEW - GAIN or value['thew_buy'] == MAX_THEW:
            raise ValueError('Thể lực đã gần giới hạn native (32767); chưa trừ xu.')
        value = {**value, 'thew': value['thew'] + GAIN, 'thew_buy': value['thew_buy'] + 1}
        wallet['currency'] = new_currency
        _save(db, value)
        cosmetic_shop._set(db, cosmetic_shop.PROFILE, wallet)
        # Serialize before commit too: a corrupt record cannot consume payment
        # and then fail while constructing the acknowledgement.
        packets = [(1039, struct.pack('<HH6i', 2, 0, *wallet['currency'])), notify(value)]
        db.commit()
        return packets, None
    except (ValueError, UnicodeError, struct.error, sqlite3.Error) as exc:
        db.rollback()
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else 'Yêu cầu mua thể lực không hợp lệ.'
        return [cosmetic_shop.tip(REQUEST, message)], message
    except BaseException:
        db.rollback()
        raise
