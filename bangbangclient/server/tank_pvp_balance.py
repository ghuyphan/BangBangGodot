"""Versioned base HP and attack tuning for playable tanks in PvP."""

CURRENT_VERSION = 3

# Signed percentages of the strengthened base row, before equipment bonuses.
# Solo results established the outliers. Team results temper adjustments for
# ally-dependent kits and tanks that already perform well in a group.
_VERSION_1 = {
    10000019: (5, 3),     # Gundam
    10000030: (6, 6),     # Dark Knight
    10000032: (10, 6),    # Teddy Bear
    10000034: (-6, -8),   # Hulk
    10000035: (-7, -13),  # Pegasus
    10000036: (-3, -5),   # Ngộ Không
    10000038: (-12, -15), # Ghost Rider
    10000041: (8, 0),     # Legolas
    10000047: (5, 5),     # Pikachu
    10000048: (4, 5),     # Sát thủ
    10000049: (5, 0),     # Transformer
    10000054: (-4, -3),   # Ông già Noel
    10000057: (-7, -11),  # Dracula
    10000058: (20, 24),   # Medusa
    10000063: (6, 0),     # Thạch Sanh
    10000067: (-8, -14),  # Triệu Vân
    10000076: (7, 0),     # Kaneki - Ghoul
    10000077: (5, 7),     # Zoro
    10000078: (-7, -12),  # Mikasa
    10000083: (6, 0),     # Doctor Strange
    10000087: (8, 12),    # Dương Tiễn
    10000089: (12, 14),   # Star Lord
    10000091: (-3, -5),   # Tào Tháo
    10000093: (-5, -10),  # Sasuke
    10000105: (15, 20),   # Hỏa Thần
    10000107: (5, 0),     # Hikari
    10000111: (5, 6),     # Tsubasa
    10000114: (-5, -8),   # Night Wing
}

_VERSION_2 = {
    **_VERSION_1,
    10000001: (12, 12),   # Iron Man
    10000019: (10, 10),   # Gundam
    10000029: (-7, -9),   # Chopper
    10000031: (14, 13),   # Captain
    10000032: (15, 12),   # Teddy Bear
    10000034: (-16, -23), # Hulk
    10000035: (-18, -28), # Pegasus
    10000037: (-8, -11),  # Hồ Lô
    10000038: (-20, -24), # Ghost Rider
    10000041: (14, 14),   # Legolas
    10000044: (12, 14),   # Naruto
    10000048: (12, 14),   # Sát thủ
    10000049: (12, 9),    # Transformer
    10000054: (-11, -13), # Ông già Noel
    10000057: (-15, -23), # Dracula
    10000058: (36, 43),   # Medusa
    10000067: (-13, -21), # Triệu Vân
    10000078: (-12, -19), # Mikasa
    10000080: (13, 10),   # Doraemon
    10000089: (24, 28),   # Star Lord
    10000091: (-11, -15), # Tào Tháo
    10000093: (-12, -19), # Sasuke
    10000101: (12, 8),    # Sniper
    10000103: (-8, -10),  # Ngưu Ma Vương
    10000105: (20, 26),   # Hỏa Thần
    10000114: (-10, -14), # Night Wing
}

_VERSION_3 = {
    **_VERSION_2,
    10000031: (24, 24),   # Captain
    10000032: (24, 17),   # Teddy Bear
    10000036: (-7, -10),  # Ngộ Không
    10000064: (-6, -9),   # Ichigo
    10000076: (17, 10),   # Kaneki - Ghoul
    10000080: (20, 17),   # Doraemon
    10000082: (8, 7),     # Na Tra
    10000083: (12, 7),    # Doctor Strange
    10000091: (-15, -20), # Tào Tháo
    10000093: (-18, -27), # Sasuke
    10000114: (-15, -21), # Night Wing
    10000115: (-4, -6),   # Daredevil
}

# Checkpoints keep the rules that produced their saved combat state.
_RULES = {0: {}, 1: _VERSION_1, 2: _VERSION_2, 3: _VERSION_3}
_FIRE_INTERVAL = {1: {10000058: 88}, 2: {10000058: 78}, 3: {10000058: 78}}


def validate(version):
    if type(version) is not int or version not in _RULES:
        raise ValueError(f'Unsupported PvP tank balance version: {version!r}')


def apply(stats, tank_id, version):
    change = _RULES[version].get(tank_id)
    if change is None:
        return
    hp, attack = change
    for field, change_pct in (('iHp', hp), ('iAttack', attack), ('iEgAtk', attack)):
        stats[field] = str((int(stats[field]) * (100 + change_pct) + 50) // 100)
    interval_pct = _FIRE_INTERVAL.get(version, {}).get(tank_id)
    if interval_pct is not None:
        stats['iFireInterv'] = str((int(stats['iFireInterv']) * interval_pct + 50) // 100)
