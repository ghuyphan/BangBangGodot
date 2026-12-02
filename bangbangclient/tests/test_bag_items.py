"""Gift-pack use against an isolated copy of the DB (never the live file)."""
import os, shutil, sqlite3, struct, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
_tmp = tempfile.mkdtemp()
shutil.copy(ROOT / 'data' / 'bangbang.sqlite3', Path(_tmp) / 'db.sqlite3')
os.environ['BB_DATABASE'] = str(Path(_tmp) / 'db.sqlite3')

import bag_items, cosmetic_shop, inventory, mail_rewards  # noqa: E402

STATE = {'char_uuid': 'x'}


class BagItemsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(os.environ['BB_DATABASE'], isolation_level=None)
        self.db.row_factory = sqlite3.Row
        catalog = mail_rewards.catalog(self.db)
        self.pack = next(p for p in bag_items._presents()
                         if (r := bag_items.rewards_for(p)) and all(f"{x['kind']}:{x['id']}" in catalog for x in r))
        self.db.execute('BEGIN IMMEDIATE')
        containers = inventory.load(self.db)
        item = dict.fromkeys(inventory.FIELDS, 0)
        item.update(uuid='t-pack', template_id=self.pack, count=2, slot_no=30, create_time=int(time.time()))
        containers['2'].append(item)
        inventory.save(containers, self.db)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def count(self):
        return sum(i['count'] for i in inventory.load(self.db)['2'] if i['uuid'] == 't-pack')

    def test_consumes_one_pack(self):
        packets, error = bag_items.try_use(STATE, struct.pack('<Ih', 2, 30), self.db)
        self.assertIsNone(error)
        self.assertEqual(self.count(), 1)
        self.assertEqual(packets[-1][0], 1501)

    def test_non_pack_falls_through(self):
        self.assertEqual(bag_items.try_use(STATE, struct.pack('<Ih', 2, 0), self.db), (None, None))

    def test_unsupported_item_message(self):
        with self.assertRaises(ValueError):
            cosmetic_shop._use(struct.pack('<IhH', 7, -5, 0) + struct.pack('<iB', 1, 0), STATE)
        packets, error = cosmetic_shop.apply(STATE, 153, struct.pack('<IhH', 3, 0, 0) + struct.pack('<iB', 1, 0), self.db)
        self.assertEqual(error, cosmetic_shop.UNSUPPORTED_USE)


if __name__ == '__main__':
    unittest.main()
