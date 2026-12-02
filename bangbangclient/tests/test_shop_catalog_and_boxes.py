"""Regression checks for deduplicated shop catalogs, extra cosmetics, and bag-opened shop boxes."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))

import bag_items  # noqa: E402
import cosmetic_shop  # noqa: E402
import guild_protocol  # noqa: E402
import inventory  # noqa: E402
import mail_rewards  # noqa: E402
import normal_shop  # noqa: E402
import storage  # noqa: E402


def _isolated_db(temp_dir):
    path = Path(temp_dir) / 'shop_test.sqlite3'
    source_uri = f'{storage.DEFAULT_DATABASE.as_uri()}?mode=ro'
    with closing(sqlite3.connect(source_uri, uri=True)) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target)
    return path


def _free_slot(items):
    used = {int(row['slot_no']) for row in items}
    slot = 0
    while slot in used:
        slot += 1
    return slot


def _use_payload(container, slot, count=1, target=''):
    raw = target.encode('utf-8')
    return struct.pack('<IhH', container, slot, len(raw)) + raw + struct.pack('<iB', count, 0)


def _decode_settle_award(body):
    op_type, cash, gift, golden, glory, vec_len = struct.unpack_from('<I4iH', body, 0)
    pos = struct.calcsize('<I4iH')
    items = []
    for _ in range(vec_len):
        _ntype, count = struct.unpack_from('<IH', body, pos)
        pos += 6
        for _ in range(count):
            tid, qty = struct.unpack_from('<Ii', body, pos)
            pos += 8
            items.append((tid, qty))
    tank_count, = struct.unpack_from('<H', body, pos)
    pos += 2
    tanks = list(struct.unpack_from(f'<{tank_count}I', body, pos))
    pos += 4 * tank_count
    exp, fizz, show, ext = struct.unpack_from('<iHBI', body, pos)
    pos += struct.calcsize('<iHBI')
    assert pos == len(body), (pos, len(body))
    return dict(op_type=op_type, cash=cash, gift=gift, golden=golden, glory=glory,
                items=items, tanks=tanks, exp=exp, fizz=fizz, show=show, ext=ext)


class ShopCatalogAndBoxesTest(unittest.TestCase):
    def test_normal_shop_catalog_unique_and_available(self):
        source = normal_shop.catalog()
        offers = source['offers']
        self.assertGreater(len(offers), 600)
        goods_ids = [o['goodsId'] for o in offers]
        self.assertEqual(len(goods_ids), len(set(goods_ids)))

        seen_tab_item = set()
        for o in offers:
            key = (o['tab'], o['grantKind'], o['itemId'])
            self.assertNotIn(key, seen_tab_item, f'Duplicate offer in same tab: {key}')
            seen_tab_item.add(key)

        with tempfile.TemporaryDirectory(prefix='bb-shop-cat-') as temp:
            path = _isolated_db(temp)
            with (patch.dict(os.environ, {'BB_DATABASE': str(path)}),
                  storage.for_profile(storage.PROFILE_ID), storage.connection() as db, closing(db)):
                skin_meta = normal_shop._skin_meta(db, offers)
                seen_skin_visual = set()
                for o in offers:
                    if o['tab'] == 7 and o['grantKind'] == 'skin' and o['itemId'] in skin_meta:
                        visual = skin_meta[o['itemId']]
                        self.assertNotIn(visual, seen_skin_visual, f'Duplicate skin visual in Tab 7: {visual}')
                        seen_skin_visual.add(visual)

                cat_items = {(o['grantKind'], o['itemId']) for o in offers if o['tab'] != 1}
                for o in offers:
                    if o['tab'] == 1:
                        self.assertIn((o['grantKind'], o['itemId']), cat_items,
                                      f"Tab 1 item missing category tab: {o['grantKind']}:{o['itemId']}")

                available = normal_shop._available(db, source)
                for o in offers:
                    kind = 'tank' if o['grantKind'] == 'tank' else 'item'
                    self.assertIn(f"{kind}:{o['itemId']}", available)

                for tab in (1, 2, 4, 5, 6, 7):
                    xml_bytes = normal_shop.shop_query_xml({'gt': [str(tab)], 'st': ['1'], 'p': ['0'], 'r': ['500']})
                    root = ET.fromstring(xml_bytes)
                    expected = sum(1 for o in offers if o['tab'] == tab)
                    self.assertEqual(len(root.findall('row')), expected)

    def test_cosmetic_shop_merged_catalog_query_buy_and_equip(self):
        with tempfile.TemporaryDirectory(prefix='bb-cosmetic-') as temp:
            path = _isolated_db(temp)
            with (patch.dict(os.environ, {'BB_DATABASE': str(path)}),
                  storage.for_profile(storage.PROFILE_ID), storage.connection() as db, closing(db)):
                merged = cosmetic_shop.merged_catalog(db=db)
                seen_items = set()
                for row in merged.values():
                    pair = (row['label'], row['id'])
                    self.assertNotIn(pair, seen_items)
                    seen_items.add(pair)

                for extra_id in (2802043, 2801009, 2900004, 2900014):
                    self.assertIn(f'item:{extra_id}', mail_rewards.catalog(db))
                    self.assertIn(extra_id, [r['id'] for r in merged.values()])

                qs_xml, qs_ct = guild_protocol.quickshop({'tid': ['2801009']})
                self.assertIn('xml', qs_ct)
                qs_root = ET.fromstring(qs_xml)
                self.assertEqual(int(qs_root.find('row').attrib['template_oid']), 2801009)

                xml_bytes = cosmetic_shop.shop_query({'gt': ['3'], 'st': ['1'], 'p': ['0'], 'r': ['200']})
                root = ET.fromstring(xml_bytes)
                tab3_count = sum(1 for r in merged.values() if r['label'] == 3)
                self.assertEqual(len(root.findall('row')), tab3_count)
                self.assertGreaterEqual(tab3_count, 90)
                self.assertTrue(any(int(el.attrib['template_oid']) == 2801009 for el in root.findall('row')))

                avatar_row = merged['2801009']
                state = {'char_uuid': 'test-char', 'char_id': storage.profile_id(), 'avatar_id': 2800001, 'decorate_id': 0}
                buy_payload = struct.pack('<iIIiiHIi', 1, cosmetic_shop.GOODS_BASE + avatar_row['id'],
                                          cosmetic_shop.SILVER, cosmetic_shop.PRICE, 1, 1,
                                          cosmetic_shop.SILVER, cosmetic_shop.PRICE)
                packets, err = cosmetic_shop.apply(state, 250, buy_payload, db)
                self.assertIsNone(err)
                self.assertTrue(any(pid == 1041 for pid, _ in packets))

                cont4 = inventory.load(db)['4']
                bought = next(i for i in cont4 if int(i['template_id']) == 2801009)
                equip_payload = _use_payload(4, int(bought['slot_no']), target=state['char_uuid'])
                packets, err = cosmetic_shop.apply(state, 153, equip_payload, db)
                self.assertIsNone(err)
                self.assertEqual(cosmetic_shop.snapshot(db)['avatar'], 2801009)

                decor_row = merged['2900004']
                buy_decor = struct.pack('<iIIiiHIi', 1, cosmetic_shop.GOODS_BASE + decor_row['id'],
                                        cosmetic_shop.SILVER, cosmetic_shop.PRICE, 1, 1,
                                        cosmetic_shop.SILVER, cosmetic_shop.PRICE)
                packets, err = cosmetic_shop.apply(state, 250, buy_decor, db)
                self.assertIsNone(err)
                bought_decor = next(i for i in inventory.load(db)['7'] if int(i['template_id']) == 2900004)
                packets, err = cosmetic_shop.apply(state, 153, _use_payload(7, int(bought_decor['slot_no']), target=state['char_uuid']), db)
                self.assertIsNone(err)
                self.assertEqual(cosmetic_shop.snapshot(db)['decorate'], 2900004)

    def test_try_use_box_opens_shop_eggs_and_rolls_back_when_already_owned(self):
        with tempfile.TemporaryDirectory(prefix='bb-boxes-') as temp:
            path = _isolated_db(temp)
            with (patch.dict(os.environ, {'BB_DATABASE': str(path)}),
                  storage.for_profile(storage.PROFILE_ID), storage.connection() as db, closing(db)):
                db.execute('BEGIN IMMEDIATE')
                containers = inventory.load(db)
                slot_helper = _free_slot(containers['2'])
                helper_box = dict.fromkeys(inventory.FIELDS, 0)
                helper_box.update(uuid='box-helper-1', template_id=2005001, count=2, slot_no=slot_helper,
                                  create_time=int(time.time()))
                containers['2'].append(helper_box)
                slot_tank = _free_slot(containers['2'])
                tank_box = dict.fromkeys(inventory.FIELDS, 0)
                tank_box.update(uuid='box-tank-1', template_id=2009300, count=1, slot_no=slot_tank,
                                create_time=int(time.time()))
                containers['2'].append(tank_box)
                inventory.save(containers, db)
                db.commit()

                state = {'char_uuid': 'test-char', 'char_id': storage.profile_id(), 'tank_id': 10000019}
                self.assertEqual(bag_items.try_use(state, _use_payload(2, slot_helper), db), (None, None))

                packets, err = normal_shop.try_use_box(state, _use_payload(2, slot_helper), db)
                self.assertIsNone(err)
                self.assertFalse(db.in_transaction)
                pids = [pid for pid, _ in packets]
                self.assertIn(1039, pids)
                self.assertIn(1100, pids)
                self.assertIn(1104, pids)
                self.assertEqual(pids[-1], 1501)
                settle = _decode_settle_award(next(body for pid, body in packets if pid == 1104))
                self.assertEqual(len(settle['items']) + len(settle['tanks']), 1)
                remaining = next(i for i in inventory.load(db)['2'] if i['uuid'] == 'box-helper-1')
                self.assertEqual(remaining['count'], 1)

                # If a main permanent tank is already owned, opening the tank egg must refuse cleanly.
                box_def = normal_shop.catalog()['boxes']['2009300']
                main_tank_id = int(box_def['main_rewards'][0]['id'])
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO garage(profile_id,ordinal,uuid,tank_id,data) VALUES(?,?,?,?,?)',
                           (storage.profile_id(), 999, 'owned-main-tank', main_tank_id,
                            json.dumps({'tank_id': main_tank_id, 'cont_type': 0, 'uuid': 'owned-main-tank'})))
                db.commit()

                packets, err = normal_shop.try_use_box(state, _use_payload(2, slot_tank), db)
                self.assertIsNotNone(err)
                self.assertFalse(db.in_transaction)
                self.assertEqual([pid for pid, _ in packets], [1501])
                still_there = next(i for i in inventory.load(db)['2'] if i['uuid'] == 'box-tank-1')
                self.assertEqual(still_there['count'], 1)

    def test_newly_added_skin_offer_purchase(self):
        with tempfile.TemporaryDirectory(prefix='bb-new-skin-') as temp:
            path = _isolated_db(temp)
            with (patch.dict(os.environ, {'BB_DATABASE': str(path)}),
                  storage.for_profile(storage.PROFILE_ID), storage.connection() as db, closing(db)):
                conts = inventory.load(db)
                owned_cont6 = {int(i['template_id']) for i in conts.get('6', [])}
                offer = next(
                    (o for o in normal_shop.catalog()['offers']
                     if o['tab'] == 7 and o['goodsId'] >= 950000290 and o['itemId'] not in owned_cont6),
                    None,
                )
                if offer is None:
                    offer = next(o for o in normal_shop.catalog()['offers'] if o['tab'] == 7 and o['goodsId'] >= 950000290)
                    db.execute('BEGIN IMMEDIATE')
                    conts[str(offer['containerType'])] = [
                        i for i in conts.get(str(offer['containerType']), [])
                        if int(i['template_id']) != offer['itemId']
                    ]
                    inventory.save(conts, db)
                    db.commit()
                payment = offer['payments'][0]
                coin, price = payment['coinType'], payment['price']
                wallet_slot = normal_shop.COINS[coin][1]
                db.execute('BEGIN IMMEDIATE')
                prof = cosmetic_shop.snapshot(db)
                prof['currency'][wallet_slot] = max(prof['currency'][wallet_slot], price + 1000)
                cosmetic_shop._set(db, cosmetic_shop.PROFILE, prof)
                db.commit()

                before_skin_qty = sum(i['count'] for i in inventory.load(db).get(str(offer['containerType']), [])
                                      if i['template_id'] == offer['itemId'])
                token = b'new-skin-offer16'
                body = struct.pack('<iIIiiHIi', 1, offer['goodsId'], coin, price, 1, 1, coin, price) + token
                state = {'char_id': storage.profile_id(), 'tank_id': 10000019}
                packets, err = normal_shop.apply_c250(state, body, db)
                self.assertIsNone(err)
                self.assertEqual(packets[-1], (1041, struct.pack('<iI', 1, offer['goodsId']) + token))
                after_skin_qty = sum(i['count'] for i in inventory.load(db).get(str(offer['containerType']), [])
                                     if i['template_id'] == offer['itemId'])
                self.assertEqual(after_skin_qty, before_skin_qty + payment['quantity'])


if __name__ == '__main__':
    unittest.main()
