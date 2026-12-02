"""Export server walking terrain for the Godot client's movement prediction."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bangbangclient/server'))
OUTPUT = ROOT / 'bangbangclient/client_godot/battle/map_collision_data.gd'


def render_collision_data():
    from battle_map import BattleMap, STANDARD_MAPS
    from pve_catalog import MAPS

    lines = [
        '# Regenerate with: python3 tool/export_map_collision.py --database bangbangclient/data/bangbang.sqlite3',
        'const MAPS = {',
    ]
    for map_id in sorted((*STANDARD_MAPS, *MAPS, 101, 40002)):
        geometry = BattleMap(map_id)
        values = (geometry.bounds, geometry._playable_exterior, geometry._walk_terrain)
        lines.append(f'\t"{map_id}": {json.dumps(values, separators=(",", ":"))},')
    return '\n'.join([*lines, '}', ''])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='bb-export-maps-') as directory:
        database = Path(directory) / 'maps.sqlite3'
        with closing(sqlite3.connect(args.database.resolve().as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(database)) as copy:
                source.backup(copy)
        os.environ['BB_DATABASE'] = str(database)
        content = render_collision_data()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text() != content:
            parser.exit(1, 'Godot walking geometry is out of date. Regenerate it with this command without --check.\n')
    else:
        OUTPUT.write_text(content)


if __name__ == '__main__':
    main()
