"""Persist a GATE-owned world and settle rewards in its checkpoint."""
import time

import pve_progress
import pve_stamina
import ranked_matches
import storage
import world_boss_store
from pve_catalog import MAPS as PVE_MAPS


def save(state, arena, saved_arena, db, *, selection_deadline, pending_pve_sync,
         pve_entry_map=None):
    if state.get('tank_selection') and selection_deadline is not None:
        state['tank_selection']['remaining'] = max(0, selection_deadline - time.monotonic())
    if pve_entry_map is not None:
        return storage.save_world(
            state, saved_arena, db=db,
            before_write=lambda conn: pve_stamina.debit_entry(conn, pve_entry_map),
        )
    if arena and arena.geometry.id == world_boss_store.MAP:
        storage.save_world(
            state, saved_arena, db=db,
            before_write=lambda conn: world_boss_store.checkpoint(conn, state, arena),
        )
    elif arena and arena.geometry.id in PVE_MAPS:
        # PvE rewards and its snapshot commit together; never write PvP rank
        # history for a solo run or replace the existing ranked transaction.
        packets = storage.save_world(
            state, saved_arena, db=db,
            before_write=lambda conn: pve_progress.complete(conn, state, arena),
        )
        pending_pve_sync.extend(packets or [])
    else:
        ranked_matches.checkpoint(state, arena, saved_arena, db)
