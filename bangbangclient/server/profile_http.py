"""HTTP endpoints that keep the legacy profile response contracts."""
import json

import bot_setup
import characters
import offline_mail
import sandbox
from storage import connection, for_profile, profile_id


def _world_state(db):
    row = db.execute('SELECT state FROM worlds WHERE profile_id=?', (profile_id(),)).fetchone()
    return json.loads(row[0]) if row else {}


def _sandbox(ident, payload, *, write):
    with for_profile(ident), connection(write=write) as db:
        world = _world_state(db)
        if not write:
            return sandbox.catalog_summary(db, ident, world)
        result = sandbox.grant_preset(db, ident, world, payload)
    offline_mail.notify(ident)
    return result


def _bots(ident, payload, *, write):
    with for_profile(ident):
        setup = bot_setup.save_setup(payload) if write else bot_setup.load_setup()
        with connection() as db:
            row = db.execute(
                "SELECT json_extract(state, '$.classic') FROM worlds WHERE profile_id=?",
                (profile_id(),),
            ).fetchone()
        setup['classic'] = bool(row and row[0])
    return dict(success=True, setup=setup, tanks=list(bot_setup.AI_TANKS.values()))


def handle_profile_post(handler, path, payload, store):
    if path in ('/api/sandbox/info', '/api/sandbox/grant'):
        action = _sandbox
        missing_session = 'Đăng nhập lại để nhận quà sandbox.'
        write = path.endswith('/grant')
    elif path in ('/api/bots/get', '/api/bots/save'):
        action = _bots
        missing_session = 'Đăng nhập lại để thiết lập trận.'
        write = path.endswith('/save')
    else:
        return False

    session = store.session_from_cookie(handler._cookie())
    if not session:
        handler._json(401, dict(success=False, message=missing_session))
        return True
    try:
        ident = characters.for_username(session['username'])
        handler._json(200, action(ident, payload, write=write))
    except ValueError as exc:
        handler._json(400, dict(success=False, message=str(exc)))
    return True


def handle_legacy_post(handler, path, payload, store):
    if path == "/api/login":
        result = store.login(str(payload.get("username") or ""), str(payload.get("password") or ""))
        if result.get("success"):
            cookie = result.pop("cookie")
            handler._json(200, result, set_cookie=cookie)
            return True
        handler._json(200, result, clear_cookie=True)
        return True
    if path == "/api/session":
        result = store.refresh_from_cookie(handler._cookie())
        if result is None:
            handler._json(200, {"success": False}, clear_cookie=True)
            return True
        handler._json(200, result)
        return True
    if path == "/api/logout":
        store.logout_cookie(handler._cookie())
        handler._json(200, {"success": True}, clear_cookie=True)
        return True
    if path == "/capi":
        handler._json(200, {"ok": True})
        return True
    return False
