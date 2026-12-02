"""GATE requests for quest, challenge, and event progression."""
import challenge
import events_state
import quests
from native_protocol import frame_packets

_REQUESTS = {
    74: quests.apply,
    280: quests.apply,
    281: quests.apply,
    285: quests.apply,
    356: challenge.apply,
    357: challenge.apply,
    359: challenge.apply,
    574: challenge.apply,
    360: events_state.apply_sign_in,
    361: events_state.apply_sign_in,
    362: events_state.apply_sign_in,
    161: events_state.apply_roulette,
    554: events_state.apply_roulette,
}


def handles(message_id):
    return message_id == 80 or message_id in _REQUESTS


def send(conn, state, message_id, payload, db):
    if message_id == 80:
        packets = events_state.apply_cashback(state, db)
    else:
        packets = _REQUESTS[message_id](state, message_id, payload, db)
    if packets or message_id in (80, 360, 361, 362):
        conn.sendall(frame_packets(packets))
