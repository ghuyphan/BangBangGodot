"""M45 source-priced shop-v1; legacy cosmetic/Guild C250 stays unchanged.

The checked-in catalog is the only offer and box allowlist. An authenticated
GATE owns preview/proof/apply/status; price, quantity, wallet and reward pools
never come from the client. A profile-scoped receipt commits together with the
debit/consume and native inventory/garage grant. HTTP only exposes static data.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hmac
import json
from pathlib import Path
import re
import sqlite3
import struct
import time

from confirmation_protocol import (
    decode_request as decode_confirmation, digest, integer as _integer,
    proof as _proof, session, text,
)
from native_protocol import pstr, validate_packets as _validate_packets

import achievements
import cosmetic_shop
import economy_actions
import inventory
import mail_rewards
import shop_boxes
import storage
from crystals import bag_updates
from mail_rewards import RewardError
from storage_import import garage_payload

REQUEST, REPLY, VERSION = 60008, 60009, 1
MAX_INT = 0x7fffffff
PURCHASE_TOKEN_BYTES = 16
MAX_QUANTITY, MAX_REQUEST_BYTES, MAX_REPLY_BYTES, PREVIEW_SECONDS = 99, 32768, 60000, 120
CATALOG_PATH = Path(__file__).with_name('normal_shop_catalog.json')
COINS = {1: ('cash', 0), 2: ('golden', 1), 3: ('gift', 2)}
_HASH = re.compile(r'^[0-9a-f]{64}$')

def canonical(value):
    if not isinstance(value, dict):
        raise RewardError('intent_invalid', 'Thao tác shop không hợp lệ.')
    if value.get('kind') == 'buy':
        if (set(value) != {'kind', 'goods_id', 'payment', 'quantity'}
                or not _integer(value['goods_id'], 1, 0xffffffff)
                or value['payment'] not in ('primary', 'alternate')
                or not _integer(value['quantity'], 1, MAX_QUANTITY)):
            raise RewardError('intent_invalid', 'Mã hàng, cách trả hoặc số lượng mua không hợp lệ.')
        return dict(kind='buy', goods_id=value['goods_id'], payment=value['payment'], quantity=value['quantity'])
    if value.get('kind') == 'open_box':
        if set(value) != {'kind', 'item'}:
            raise RewardError('intent_invalid', 'Thao tác mở hộp chứa trường ngoài hợp đồng.')
        ref = economy_actions._ref(value['item'])
        if ref['container'] != 2:
            raise RewardError('container_blocked', 'Chỉ mở hộp được hỗ trợ trong ngăn Vật phẩm.')
        return dict(kind='open_box', item=ref)
    raise RewardError('intent_invalid', 'Thao tác shop chưa được hỗ trợ.')


def decode_request(body):
    return decode_confirmation(body, version=VERSION, limit=MAX_REQUEST_BYTES,
                               canonical=canonical, feature='shop',
                               action_label='shop', proof_error='Xác nhận mua/mở hộp không hợp lệ.')


def packet(value):
    raw = text(dict(v=VERSION, **value)).encode('utf-8')
    if len(raw) > MAX_REPLY_BYTES:
        raise RewardError('packet_limit', 'Kết quả vượt giới hạn gói tin; chưa thay đổi tiền hoặc vật phẩm.')
    return REPLY, struct.pack('<H', len(raw)) + raw


@lru_cache(maxsize=1)
def catalog():
    value = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    if (value.get('v') != VERSION or not isinstance(value.get('revision'), str)
            or not _HASH.fullmatch(value['revision'])
            or value['revision'] != digest({k: v for k, v in value.items() if k != 'revision'})):
        raise RewardError('catalog_invalid', 'Danh mục shop chưa khớp bản dữ liệu đã kiểm tra.')
    rewards, boxes, offers = value['rewards'], value['boxes'], value['offers']
    if not isinstance(rewards, dict) or not isinstance(boxes, dict) or not isinstance(offers, list):
        raise RewardError('catalog_invalid', 'Cấu trúc danh mục shop không hợp lệ.')
    seen = set()
    for offer in offers:
        ident = offer['goodsId']
        kind = 'tank' if offer['grantKind'] == 'tank' else 'item'
        descriptor = rewards.get(kind + ':' + str(offer['itemId']))
        if (not _integer(ident, 1, 0xffffffff) or ident in seen or offer['tab'] not in (1, 2, 4, 5, 6, 7)
                or not descriptor or offer.get('available') is not True
                or not _integer(offer.get('maxCount'), 1, MAX_QUANTITY)):
            raise RewardError('catalog_invalid', 'Mặt hàng chưa có quyền cấp hoặc giới hạn đã kiểm tra.')
        seen.add(ident)
        payments = offer['payments']
        if not isinstance(payments, list) or not 1 <= len(payments) <= 2:
            raise RewardError('catalog_invalid', 'Mặt hàng chưa có giá hợp lệ.')
        keys = set()
        for payment in payments:
            if (payment['key'] not in ('primary', 'alternate') or payment['key'] in keys
                    or not _integer(payment['coinType'], 1, 3)
                    or not _integer(payment['price'], 1, MAX_INT)
                    or not _integer(payment['quantity'], 1, descriptor['max_quantity'])):
                raise RewardError('catalog_invalid', 'Giá hoặc số lượng nguồn chưa hợp lệ.')
            keys.add(payment['key'])
        if offer.get('autoUse') and str(offer['itemId']) not in boxes:
            raise RewardError('catalog_invalid', 'Vật phẩm dùng ngay chưa có cơ chế được hỗ trợ.')
    for key, box in boxes.items():
        descriptor = rewards.get('item:' + key)
        if (not key.isdigit() or int(key) != box['itemId'] or not descriptor
                or descriptor['container'] != 2 or descriptor.get('unique')):
            raise RewardError('catalog_invalid', 'Cấu hình hộp chưa khớp vật phẩm gốc.')
        for _, grants in shop_boxes.outcomes(box):
            mail_rewards.normalize(grants, rewards)
            if any(row['kind'] == 'item' and rewards['item:' + str(row['id'])]['container'] == 2 for row in grants):
                raise RewardError('catalog_invalid', 'Phần thưởng hộp cùng ngăn chưa được hỗ trợ.')
        if box['mode'] == 'random' and box.get('duplicate_policy') != 'reject_owned_unique_main':
            raise RewardError('catalog_invalid', 'Hộp chưa có chính sách phần thưởng trùng đã duyệt.')
    return value


def _descriptor(reward, available):
    row = available[reward['kind'] + ':' + str(reward['id'])]
    ident = reward['id']
    if reward['kind'] == 'currency':
        ident = next(coin for coin, (key, _) in COINS.items() if key == ident)
    value = dict(kind=reward['kind'], id=ident, name=row['name'], quantity=reward['quantity'], category=row['category'])
    if row.get('container') is not None:
        value['container'] = row['container']
    return value


def _public_box(box, available):
    value = {key: deepcopy(box[key]) for key in ('itemId', 'name', 'mode', 'main_percent', 'material_percent', 'duplicate_policy') if key in box}
    for key in ('main_rewards', 'material_rewards', 'fixed_rewards'):
        if key in box:
            value[key] = [_descriptor(reward, available) for reward in box[key]]
    return value


import xml.etree.ElementTree as ET

def has_offer(goods_id):
    return any(row['goodsId'] == goods_id for row in catalog()['offers'])


def _skin_meta(db, offers):
    ids = [str(o['itemId']) for o in offers if o['grantKind'] == 'skin']
    if not ids:
        return {}
    rows = db.execute('SELECT nItemId, iReuseA, iReuseB FROM client_ItemTemplate_table WHERE nItemId IN (%s)' % ','.join('?' for _ in ids), ids).fetchall()
    return {int(r[0]): (int(r[1] or 0), int(r[2] or 0)) for r in rows}


def _offer_matches_subtab(offer, gt, st):
    if offer['tab'] != gt:
        return False
    if st == 1:
        return True
    if st == 100:
        return any(p['coinType'] == 3 for p in offer['payments'])
    if st == 4:
        return bool(offer.get('is_agio'))
    return False


def shop_query_xml(qs):
    try:
        gt = int(qs.get('gt', ['1'])[0])
        st = int(qs.get('st', ['1'])[0])
        page = max(0, int(qs.get('p', ['0'])[0]))
        size = max(1, min(10000, int(qs.get('r', ['10000'])[0])))
    except (ValueError, TypeError, IndexError):
        gt, st, page, size = 1, 1, 0, 100
    rows = [o for o in catalog()['offers'] if _offer_matches_subtab(o, gt, st)]
    skin_meta = {}
    if any(o['grantKind'] == 'skin' for o in rows):
        with storage.connection() as db:
            skin_meta = _skin_meta(db, rows)
    xml = ET.Element('query', amount=str(len(rows)), cur_time=str(int(time.time())))
    for o in rows[page * size:(page + 1) * size]:
        gk = o['grantKind']
        gtype = 2 if gk == 'tank' else (6 if gk == 'skin' else (5 if o['tab'] == 5 else 4))
        p1 = o['payments'][0]
        p2 = o['payments'][1] if len(o['payments']) > 1 else None
        attrs = dict(
            goods_id=o['goodsId'], goods_type=gtype, template_oid=o['itemId'],
            max_order_count=o['maxCount'], purchase_version=VERSION,
            slot_no=0, first_label=o['tab'], second_label=1,
            coin_type=p1['coinType'], price1=p1['price'], price2=0, price3=0,
            count_1=p1['quantity'], count_2=0, count_3=0,
            coin_type2=p2['coinType'] if p2 else 0, price2_1=p2['price'] if p2 else 0, price2_2=0, price2_3=0,
            agio_price1=0, agio_price2=0, agio_price3=0, agio_price2_1=0, agio_price2_2=0, agio_price2_3=0,
            is_agio=0, is_hot=1 if o['tab'] == 1 else 0, is_new=0,
            can_use_gift=0, is_limit_count=0, char_limit_count=0, is_limit_time=0,
            limit_level=0, vip_level=0, name=o['name'], desc=o.get('description', ''),
        )
        if gk == 'skin' and o['itemId'] in skin_meta:
            attrs['skin_tank'], attrs['skin_ext'] = skin_meta[o['itemId']]
        ET.SubElement(xml, 'row', {k: str(v) for k, v in attrs.items()})
    return ET.tostring(xml, encoding='utf-8', xml_declaration=True)


def purchase_token(payload):
    """Read the 16-byte operation ID, optionally followed by a status-only flag."""
    if len(payload) >= 22:
        entries, = struct.unpack_from('<H', payload, 20)
        end = 22 + entries * 8
        token_end = end + PURCHASE_TOKEN_BYTES
        if 1 <= entries <= 6 and (len(payload) == token_end or payload[token_end:] == b'\x01'):
            return payload[end:token_end]
    return b''


def apply_c250(state, payload, db):
    token = purchase_token(payload)
    vip_touched = False
    try:
        kind, goods_id, coin_type, price, count, entries = struct.unpack_from('<iIIiiH', payload)
        if not token:
            cosmetic_shop._end(payload, 22 + entries * 8)
        if kind != 1 or not 1 <= entries <= 6 or not 1 <= count <= MAX_QUANTITY:
            raise RewardError('request_invalid', 'Yêu cầu mua không hợp lệ.')

        status_only = bool(token) and len(payload) == 22 + entries * 8 + PURCHASE_TOKEN_BYTES + 1
        db.execute('BEGIN' if status_only else 'BEGIN IMMEDIATE')
        operation_id = 'c250-' + token.hex() if token else ''
        intent_hash = digest(dict(goods_id=goods_id, coin_type=coin_type, price=price, quantity=count))
        if token:
            if type(state.get('char_id')) is not int or state['char_id'] != storage.profile_id():
                raise RewardError('profile_mismatch', 'Phiên shop không khớp nhân vật đã đăng nhập.')
            submitted = struct.unpack_from('<Ii', payload, 22)
            if entries != 1 or not 1 <= price * count <= MAX_INT or submitted != (coin_type, price * count):
                raise RewardError('request_invalid', 'Yêu cầu thanh toán không hợp lệ.')
            receipt = _receipt(db, operation_id)
            if receipt is not None:
                if receipt['intent_hash'] != intent_hash:
                    raise RewardError('operation_conflict', 'Mã giao dịch đã dùng cho lần mua khác.')
                # Native updates precede the original reply on TCP. A reconnect
                # gets fresh balances and inventory during lobby sync.
                db.commit()
                return [(1041, struct.pack('<iI', 1, goods_id) + token)], None
            if status_only:
                raise RewardError('not_committed', 'Giao dịch chưa hoàn tất. Bạn có thể đặt mua lại.')

        if (state.get('battle') or state.get('tank_selection')
                or state.get('multiplayer_room_id') or state.get('started_room')):
            raise RewardError('shop_phase', 'Hãy về sảnh hoặc phòng chờ để mua vật phẩm.')
        source = catalog()
        offer = next((row for row in source['offers'] if row['goodsId'] == goods_id), None)
        if offer is None:
            raise RewardError('offer_unknown', 'Mặt hàng này chưa được bán.')
        payment = next((row for row in offer['payments'] if row['coinType'] == coin_type), None)
        if payment is None:
            raise RewardError('payment_invalid', 'Loại tiền hoặc số lượng mua không hợp lệ.')
        if token and price != payment['price']:
            raise RewardError('price_changed', 'Giá đã thay đổi. Mở lại cửa hàng để xem giá mới.')
        available = _available(db, source)
        before = _snapshot(db)
        value, quote = _plan_purchase(db, source, offer, payment, count, before, available, state if token else None)
        import events_state, quests
        purchase_state = state
        first_tank = None
        if not state.get('tank_id') and value['new_tanks']:
            from prebattle_selection import use_tank
            tank = value['new_tanks'][0][1]
            first_tank = {'selected_tank_uuid': tank['uuid']}
            use_tank(first_tank, tank)
            saved = json.loads(db.execute('SELECT state FROM worlds WHERE profile_id=?',
                                          (storage.profile_id(),)).fetchone()[0])
            saved.update(first_tank)
            db.execute('UPDATE worlds SET state=? WHERE profile_id=?', (text(saved), storage.profile_id()))
            purchase_state = dict(state, **first_tank)
        native = mail_rewards.commit_plan(db, purchase_state, value)
        grant_count = payment['quantity'] * count
        extra_packets, vip_touched = _activate_purchased_card(db, purchase_state, offer['itemId'], grant_count)
        extra_packets.extend(quests.record_event(db, purchase_state, 'buy', count))
        extra_packets.extend(achievements.refresh_packets(db))
        if token:
            receipt = dict(operation_id=operation_id, profile_id=storage.profile_id(), intent_hash=intent_hash,
                           committed_at=int(time.time()), quote=quote, outcome='purchase', rewards=quote['rewards'])
            db.execute('INSERT INTO settings(name,value) VALUES(?,?)', (_receipt_key(operation_id), text(receipt)))
        packets = native + extra_packets + [(1041, struct.pack('<iI', 1, goods_id) + token)]
        if not token:
            packets.append(cosmetic_shop.tip(250, f"Đã mua {offer['name']}."))
        _validate_packets(packets)
        db.commit()
    except (RewardError, ValueError, UnicodeError, struct.error, sqlite3.Error) as exc:
        db.rollback()
        msg = str(exc) if isinstance(exc, (RewardError, ValueError)) and not isinstance(exc, UnicodeError) else 'Không thể mua vật phẩm lúc này.'
        if token:
            retryable = isinstance(exc, sqlite3.Error)
            return [(1042, token + bytes([retryable]) + pstr(msg))], msg
        return [cosmetic_shop.tip(250, msg), (1042, b'')], msg
    except BaseException:
        db.rollback()
        raise
    if vip_touched:
        events_state.sync_session_vip(state, db)
    if first_tank:
        state.update(first_tank)
    return packets, None


def _activate_purchased_card(db, state, iid, grant_count):
    import events_state, quests
    if (iid not in (events_state.MONTHLY_CARD_ID, events_state.GROWTH_ITEM_ID)
            and iid not in events_state.VIP_CARDS and iid not in events_state.VIP_POINT_ITEMS):
        return [], False
    conts = inventory.load(db)
    before_c2 = {'2': [dict(i) for i in conts.get('2', [])]}
    consumed = False
    for row in list(conts.get('2', [])):
        if (int(row['template_id']) == iid and row['count'] >= grant_count
                and not (row.get('ext_flag', 0) & 2) and not row.get('life_time', 0)):
            row['count'] -= grant_count
            if row['count'] <= 0:
                conts['2'].remove(row)
            consumed = True
            break
    if not consumed:
        return [], False
    inventory.save(conts, db)
    extra_packets = bag_updates(before_c2, conts, {2})
    vip_touched = False
    if iid == events_state.GROWTH_ITEM_ID:
        extra_packets.extend(events_state.activate_growth(db, state))
        extra_packets.extend(quests.login_packets(db, state))
    elif iid == events_state.MONTHLY_CARD_ID:
        extra_packets.extend(events_state.activate_monthly_card(db, 30 * grant_count))
        extra_packets.extend(quests.stage_packets(db, state))
    elif iid in events_state.VIP_CARDS:
        vip_touched = True
        days, pts, is_super = events_state.VIP_CARDS[iid]
        extra_packets.extend(events_state.activate_vip(db, state, days * grant_count, pts * grant_count, super_vip=is_super, update_state=False))
        extra_packets.extend(quests.stage_packets(db, state))
    else:
        vip_touched = True
        extra_packets.extend(events_state.add_vip_points(db, state, events_state.VIP_POINT_ITEMS[iid] * grant_count, update_state=False))
        extra_packets.extend(quests.stage_packets(db, state))
    return extra_packets, vip_touched


def public_catalog():
    source = catalog()
    return dict(v=VERSION, revision=source['revision'], tabs=deepcopy(source['tabs']),
                offers=deepcopy(source['offers']),
                boxes={key: _public_box(box, source['rewards']) for key, box in source['boxes'].items()})


def _available(db, source):
    # Runtime consumer guards remain authoritative; the shop never extends mail.
    import events_state
    current = mail_rewards.catalog(db)
    items = {int(row['nItemId']): row for row in mail_rewards.rows(db, 'ItemTemplate_table.xml')}
    card_ids = {events_state.MONTHLY_CARD_ID, events_state.GROWTH_ITEM_ID, *events_state.VIP_CARDS, *events_state.VIP_POINT_ITEMS}
    result = {}
    for key, row in source['rewards'].items():
        if key.startswith('item:') and str(row['id']) in source['boxes']:
            item = items.get(row['id'], {})
            if (int(item.get('nType') or 0) not in (20, 27)
                    or int(item.get('nContType') or 0) != row.get('container')
                    or int(item.get('iStackMax') or 0) != row.get('stack_max')
                    or int(item.get('nAutoUse') or 0)):
                raise RewardError('catalog_mismatch', 'Hộp không khớp dữ liệu gốc hiện tại; chưa thay đổi gì.')
            result[key] = row
        elif key.startswith('item:') and row.get('id') in card_ids:
            item = items.get(row['id'], {})
            if (row.get('kind') != 'item'
                    or row.get('unique')
                    or int(item.get('nContType') or 0) != row.get('container')
                    or int(item.get('iStackMax') or 0) != row.get('stack_max')):
                raise RewardError('catalog_mismatch', 'Thẻ VIP/thẻ tháng không khớp dữ liệu gốc hiện tại; chưa thay đổi gì.')
            result[key] = row
        elif key in current:
            runtime = current[key]
            if any(row.get(field) != runtime.get(field) for field in ('kind', 'id', 'category', 'unique', 'level', 'container', 'stack_max')):
                raise RewardError('catalog_mismatch', 'Mặt hàng không khớp cơ chế hiện tại; chưa thay đổi gì.', {'key': key})
            result[key] = runtime
    result['currency:cash'] = current['currency:cash']
    return result


def _receipt_key(operation_id):
    return f'shop_v1:{storage.profile_id()}:{operation_id}'


def _receipt(db, operation_id):
    row = db.execute('SELECT value FROM settings WHERE name=?', (_receipt_key(operation_id),)).fetchone()
    return json.loads(row[0]) if row else None


def _snapshot(db):
    containers, wallet = inventory.load(db), cosmetic_shop.snapshot(db)
    garage = [dict(ordinal=row['ordinal'], data=json.loads(row['data']))
              for row in db.execute('SELECT ordinal,data FROM garage WHERE profile_id=? ORDER BY ordinal', (storage.profile_id(),))]
    return dict(containers=containers, wallet=wallet, garage=garage, capacity=inventory.grocery_capacity(db))


def _snapshot_packets(db, state):
    value = _snapshot(db)
    packets = [(1039, struct.pack('<HH6i', 2, 0, *value['wallet']['currency']))]
    packets += [(1100, inventory.list_payload(cont, value['containers'].get(str(cont), [])))
                for cont in (2, 3, 4, 5, 6, 7, 9, 10)]
    selected = state.get('selected_tank_uuid')
    visible = []
    for row in value['garage']:
        record = row['data']
        active = record['uuid'] == selected if selected else record['tank_id'] == state.get('tank_id')
        visible.append(dict(record, ext_flag=(record['ext_flag'] & ~2) | (2 if active else 0)))
    packets.append((1150, garage_payload(visible, mail_rewards.GARAGE_SNAPSHOT_TRAILER)))
    return packets


def _preflight_values(values, state):
    """Check each possible native update before choosing a lottery branch."""
    for branch in values:
        value = branch['value']
        packets = [(1039, struct.pack('<HH6i', 2, 0, *value['wallet']['currency']))]
        packets += bag_updates(value['before'], value['containers'],
                               {int(c) for c in set(value['before']) | set(value['containers'])})
        if value['new_tanks']:
            selected = state.get('selected_tank_uuid')
            visible = []
            for record in value['garage']:
                active = record['uuid'] == selected if selected else record['tank_id'] == state.get('tank_id')
                visible.append(dict(record, ext_flag=(record['ext_flag'] & ~2) | (2 if active else 0)))
            packets.append((1150, garage_payload(visible, mail_rewards.GARAGE_SNAPSHOT_TRAILER)))
        _validate_packets(packets)


def _purchase_error(exc):
    if exc.code == 'already_owned':
        return RewardError(exc.code, 'Bạn đã sở hữu vật phẩm/tank vĩnh viễn này; chưa trừ tiền.', exc.details)
    if exc.code == 'bag_full':
        return RewardError(exc.code, 'Túi không đủ chỗ cho số lượng đã chọn; chưa trừ tiền.', exc.details)
    return exc


def _plan_purchase(db, source, offer, payment, quantity, before, available, state):
    if quantity > offer['maxCount']:
        raise RewardError('payment_invalid', 'Cách trả hoặc số lượng không có trong mặt hàng hiện tại.')
    cost, count = payment['price'] * quantity, payment['quantity'] * quantity
    if not 1 <= cost <= MAX_INT or not 1 <= count <= MAX_INT:
        raise RewardError('quantity_invalid', 'Tổng giá hoặc số lượng vượt giới hạn native; chưa mua.')
    kind = 'tank' if offer['grantKind'] == 'tank' else 'item'
    if (state or {}).get('classic') and not before['garage'] and kind != 'tank':
        raise RewardError('first_tank_required', 'Dùng Xu Khóa mua tank đầu tiên trước khi mua vật phẩm khác.')
    rewards = [dict(kind=kind, id=offer['itemId'], quantity=count)]
    box = source['boxes'].get(str(offer['itemId']))
    if box is not None:
        shop_boxes.require_usable_main(box, before['containers'], [row['data'] for row in before['garage']], available)
    if offer.get('autoUse'):
        if box['mode'] != 'fixed':
            raise RewardError('offer_unsupported', 'Hộp ngẫu nhiên dùng ngay chưa được hỗ trợ.')
        rewards = [dict(row, quantity=row['quantity'] * count) for row in box['fixed_rewards']]
    import events_state
    if offer['itemId'] == events_state.GROWTH_ITEM_ID and events_state.is_growth_active(db):
        raise RewardError('already_owned', 'Bạn đã kích hoạt Nhiệm vụ trưởng thành rồi; chưa trừ tiền.')
    try:
        value = mail_rewards.plan(db, storage.profile_id(), rewards, available)
    except RewardError as exc:
        raise _purchase_error(exc) from exc
    index = COINS[payment['coinType']][1]
    if value['wallet']['currency'][index] < cost:
        raise RewardError('insufficient_funds', 'Không đủ ' + mail_rewards.CURRENCIES[COINS[payment['coinType']][0]][1] + '; chưa mua.')
    value['wallet']['currency'][index] -= cost
    quote = dict(kind='buy', profile_id=storage.profile_id(), policy='all_or_nothing',
                 goods_id=offer['goodsId'], item_id=offer['itemId'], name=offer['name'], quantity=quantity,
                 payment=payment['key'], coin_type=payment['coinType'], unit_price=payment['price'], total_price=cost,
                 rewards=[_descriptor(row, available) for row in value['rewards']])
    return value, quote


def plan(db, intent, state=None):
    """All plans use one read snapshot; no preview draw, debit or item mutation."""
    source = catalog()
    available = _available(db, source)
    before = _snapshot(db)
    revision = digest(dict(economy=before, catalog=source['revision']))
    if intent['kind'] == 'buy':
        offer = next((row for row in source['offers'] if row['goodsId'] == intent['goods_id']), None)
        if offer is None:
            raise RewardError('offer_unknown', 'Mặt hàng này chưa được bán hoặc chưa được runtime hỗ trợ.')
        payment = next((row for row in offer['payments'] if row['key'] == intent['payment']), None)
        if payment is None:
            raise RewardError('payment_invalid', 'Cách trả hoặc số lượng không có trong mặt hàng hiện tại.')
        value, quote = _plan_purchase(db, source, offer, payment, intent['quantity'], before, available, state)
        return dict(revision=revision, quote=quote, values=[dict(outcome='purchase', value=value)], available=available)
    if (state or {}).get('classic') and not before['garage']:
        raise RewardError('first_tank_required', 'Mua tank đầu tiên trước khi mở hộp.')
    ref = intent['item']
    box = source['boxes'].get(str(ref['template_id']))
    if box is None:
        raise RewardError('box_unsupported', 'Vật phẩm này chưa có cơ chế mở hộp được hỗ trợ.')
    item = economy_actions._lookup(before['containers'], ref)
    economy_actions._protection(item)
    values = shop_boxes.plans(db, box, ref, available)
    quote = dict(kind='open_box', profile_id=storage.profile_id(), policy='all_or_nothing', item_id=box['itemId'],
                 name=box['name'], quantity=1, box=_public_box(box, available))
    return dict(revision=revision, quote=quote, values=values, available=available)


def apply(state, body, db, context):
    request_id = action = operation_id = ''
    known_absent = False
    first_tank = None
    try:
        request = decode_request(body)
        request_id, action, operation_id = (request[key] for key in ('request_id', 'action', 'operation_id'))
        if type(state.get('char_id')) is not int or state['char_id'] != storage.profile_id():
            raise RewardError('profile_mismatch', 'Phiên shop không khớp nhân vật đã đăng nhập.')
        db.execute('BEGIN IMMEDIATE' if action == 'apply' else 'BEGIN')
        receipt = _receipt(db, operation_id)
        response = dict(request_id=request_id, operation_id=operation_id, action=action, ok=True, profile_id=storage.profile_id())
        native = []
        if action == 'status':
            response.update(status='committed' if receipt else 'not_committed', receipt=receipt)
            native = _snapshot_packets(db, state)
        elif receipt is not None:
            if receipt['intent_hash'] != digest(request['intent']):
                raise RewardError('operation_conflict', 'Mã thao tác đã dùng cho nội dung khác; không mua hoặc mở thêm.')
            response.update(status='committed', duplicate=True, receipt=receipt)
            native = _snapshot_packets(db, state)
        else:
            known_absent = True
            if (state.get('battle') or state.get('tank_selection') or state.get('room')
                    or state.get('multiplayer_room_id') or state.get('started_room')):
                raise RewardError('shop_phase', 'Về sảnh để mua hoặc mở vật phẩm.')
            value = plan(db, request['intent'], state)
            _preflight_values(value['values'], state)
            if action == 'preview':
                response.update(status='preview', intent_hash=digest(request['intent']), quote=value['quote'],
                                proof=_proof(context, operation_id, request['intent'], value, int(time.time()) + PREVIEW_SECONDS))
            else:
                proof, now = request['proof'], int(time.time())
                expected = _proof(context, operation_id, request['intent'], value, proof['expires'])
                if (proof['generation'] != context['generation'] or proof['revision'] != value['revision']
                        or not now <= proof['expires'] <= now + PREVIEW_SECONDS
                        or not hmac.compare_digest(proof['token'], expected['token'])):
                    raise RewardError('preview_stale', 'Xác nhận đã hết hạn hoặc túi/tiền/danh mục đã đổi; chưa tiêu gì. Hãy xem trước lại.')
                chosen = shop_boxes.select(value['values']) if request['intent']['kind'] == 'open_box' else value['values'][0]
                reward = chosen['value']
                purchase_state = state
                if state.get('classic') and not state.get('tank_id') and reward['new_tanks']:
                    from prebattle_selection import use_tank
                    tank = reward['new_tanks'][0][1]
                    first_tank = {'selected_tank_uuid': tank['uuid']}
                    use_tank(first_tank, tank)
                    saved = json.loads(db.execute('SELECT state FROM worlds WHERE profile_id=?',
                                                  (storage.profile_id(),)).fetchone()[0])
                    saved.update(first_tank)
                    db.execute('UPDATE worlds SET state=? WHERE profile_id=?', (text(saved), storage.profile_id()))
                    purchase_state = dict(state, **first_tank)
                native = mail_rewards.commit_plan(db, purchase_state, reward)
                if request['intent']['kind'] == 'buy':
                    card_packets, vip_touched = _activate_purchased_card(
                        db, purchase_state, int(value['quote']['item_id']), int(value['quote']['rewards'][0]['quantity'])
                    )
                    native = list(native) + card_packets
                    if vip_touched:
                        import events_state
                        events_state.sync_session_vip(state, db)
                receipt = dict(operation_id=operation_id, profile_id=storage.profile_id(), intent_hash=digest(request['intent']),
                               committed_at=now, quote=value['quote'], outcome=chosen['outcome'],
                               rewards=[_descriptor(row, value['available']) for row in chosen['value']['rewards']])
                db.execute('INSERT INTO settings(name,value) VALUES(?,?)', (_receipt_key(operation_id), text(receipt)))
                response.update(status='committed', duplicate=False, receipt=receipt)
        final = native + [packet(response)]
        _validate_packets(final)
        db.commit()
        if first_tank:
            state.update(first_tank)
        return final, None
    except (RewardError, ValueError, UnicodeError, struct.error, sqlite3.Error) as exc:
        db.rollback()
        error = exc if isinstance(exc, RewardError) else RewardError('shop_invalid', 'Không thể hoàn tất giao dịch; kiểm tra kết quả trước khi thử lại.')
        envelope = error.envelope()
        # A failed commit/connection must be resolved by status rather than
        # claiming certainty about absence from a failed SQLite operation.
        envelope['not_committed'] = known_absent and not isinstance(exc, sqlite3.Error)
        return [packet(dict(request_id=request_id, operation_id=operation_id, action=action, ok=False,
                            profile_id=storage.profile_id(), error=envelope))], str(error)
    except BaseException:
        db.rollback()
        raise


def settle_award_packet(rewards, op_type=10):
    """Build NotifySettleAward (1104) so Godot Bag shows a popup with opened box drops."""
    cash = gift = golden = glory = 0
    items = []
    item_totals = {}
    tanks = []
    for reward in rewards:
        kind = reward.get('kind')
        qty = int(reward.get('quantity', 1))
        if kind == 'currency':
            cid = reward.get('id')
            if cid == 'cash':
                cash += qty
            elif cid == 'gift':
                gift += qty
            elif cid == 'golden':
                golden += qty
            elif cid == 'glory':
                glory += qty
        elif kind == 'item':
            tid = int(reward['id'])
            if tid not in item_totals:
                items.append(tid)
                item_totals[tid] = 0
            item_totals[tid] += qty
        elif kind == 'tank':
            tanks.append(int(reward['id']))
    buf = bytearray(struct.pack('<I4iH', op_type, cash, gift, golden, glory, 1 if items else 0))
    if items:
        buf.extend(struct.pack('<IH', 0, len(items)))
        for tid in items:
            buf.extend(struct.pack('<Ii', tid, item_totals[tid]))
    buf.extend(struct.pack('<H', len(tanks)))
    for tid in tanks:
        buf.extend(struct.pack('<I', tid))
    buf.extend(struct.pack('<iHBI', 0, 0, 1, 0))
    return (1104, bytes(buf))


def try_use_box(state: dict, payload: bytes, db):
    """Handle mid=153 for shop boxes/eggs not covered by native ItemPresentTemplate."""
    import bag_items
    own_tx = not db.in_transaction
    try:
        container, slot, count, target = bag_items._parse(payload)
        if container != bag_items.BAG or slot < 0 or count > bag_items.MAX_USE or target not in ('', state['char_uuid']):
            return None, None
        source = catalog()
        if own_tx:
            db.execute('BEGIN IMMEDIATE')
        before_containers = inventory.load(db)
        item = next((i for i in before_containers.get(str(bag_items.BAG), [])
                     if i['slot_no'] == slot and i['count'] > 0), None)
        box = source['boxes'].get(str(int(item['template_id']))) if item else None
        if box is None:
            if own_tx and db.in_transaction:
                db.rollback()
            return None, None
        if (state.get('battle') or state.get('tank_selection') or state.get('room')
                or state.get('multiplayer_room_id') or state.get('started_room')):
            raise RewardError('shop_phase', 'Hãy về sảnh để mở hộp.')
        economy_actions._protection(item)
        if item['count'] < count:
            raise RewardError('item_missing', 'Không đủ số lượng vật phẩm.')
        before = _snapshot(db)
        if state.get('classic') and not before['garage']:
            raise RewardError('first_tank_required', 'Mua tank đầu tiên trước khi mở hộp.')
        available = _available(db, source)
        first_tank = None
        purchase_state = state
        all_rewards = []
        any_new_tank = False
        last_wallet = None
        last_containers = before_containers
        last_garage = None
        profile_id = storage.profile_id()
        for step in range(count):
            cur_item = next((i for i in last_containers.get(str(bag_items.BAG), [])
                             if i['uuid'] == item['uuid'] and i['count'] > 0), None)
            if cur_item is None or cur_item['count'] < (count - step):
                raise RewardError('item_missing', 'Không đủ số lượng vật phẩm.')
            ref = {
                'container': bag_items.BAG,
                'uuid': cur_item['uuid'],
                'template_id': int(cur_item['template_id']),
                'count': int(cur_item['count']),
                'slot_no': int(cur_item['slot_no']),
            }
            values = shop_boxes.plans(db, box, ref, available)
            _preflight_values(values, purchase_state)
            chosen = shop_boxes.select(values)
            reward = chosen['value']
            if purchase_state.get('classic') and not purchase_state.get('tank_id') and reward['new_tanks']:
                from prebattle_selection import use_tank
                tank = reward['new_tanks'][0][1]
                first_tank = {'selected_tank_uuid': tank['uuid']}
                use_tank(first_tank, tank)
                saved = json.loads(db.execute('SELECT state FROM worlds WHERE profile_id=?', (profile_id,)).fetchone()[0])
                saved.update(first_tank)
                db.execute('UPDATE worlds SET state=? WHERE profile_id=?', (text(saved), profile_id))
                purchase_state = dict(purchase_state, **first_tank)
            inventory.save(reward['containers'], db)
            cosmetic_shop._set(db, cosmetic_shop.PROFILE, reward['wallet'])
            for ordinal, tank in reward['new_tanks']:
                db.execute('INSERT INTO garage(profile_id,ordinal,uuid,tank_id,data) VALUES(?,?,?,?,?)',
                           (profile_id, ordinal, tank['uuid'], tank['tank_id'],
                            json.dumps(tank, ensure_ascii=False, separators=(',', ':'))))
            last_wallet = reward['wallet']
            last_containers = reward['containers']
            if reward['new_tanks']:
                any_new_tank = True
                last_garage = reward['garage']
            all_rewards.extend(reward['rewards'])
        packets = [(1039, struct.pack('<HH6i', 2, 0, *last_wallet['currency']))]
        packets.extend(bag_updates(
            before_containers, last_containers,
            {int(c) for c in set(before_containers) | set(last_containers)}
        ))
        if any_new_tank and last_garage is not None:
            selected = purchase_state.get('selected_tank_uuid')
            visible = []
            for record in last_garage:
                active = record['uuid'] == selected if selected else record['tank_id'] == purchase_state.get('tank_id')
                visible.append(dict(record, ext_flag=(record['ext_flag'] & ~2) | (2 if active else 0)))
            packets.append((1150, garage_payload(visible, mail_rewards.GARAGE_SNAPSHOT_TRAILER)))
            packets.extend(achievements.refresh_packets(db))
        packets.append(settle_award_packet(all_rewards))
        packets.append(cosmetic_shop.tip(153, f"Đã mở {box['name']} x{count}!" if count > 1 else f"Đã mở {box['name']}!"))
        _validate_packets(packets)
        if own_tx:
            db.commit()
        if first_tank:
            state.update(first_tank)
        return packets, None
    except (RewardError, ValueError, UnicodeError, struct.error, sqlite3.Error) as exc:
        if own_tx and db.in_transaction:
            db.rollback()
        msg = (str(exc) if isinstance(exc, (RewardError, ValueError)) and not isinstance(exc, UnicodeError)
               else 'Không thể mở hộp lúc này.')
        return [cosmetic_shop.tip(153, msg)], msg
    except BaseException:
        if own_tx and db.in_transaction:
            db.rollback()
        raise
