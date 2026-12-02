"""Wire envelope and signing shared by shop and inventory confirmations."""
import hashlib
import hmac
import json
import re
import secrets
import struct

import storage
from mail_rewards import RewardError

_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_HASH = re.compile(r'^[0-9a-f]{64}$')


def text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(text(value).encode('utf-8')).hexdigest()


def session():
    # Deliberately separate from session_state, which is checkpointed to disk.
    return dict(generation=secrets.token_hex(16), secret=secrets.token_bytes(32))


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def _ident(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _unique_pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f'nonfinite JSON constant: {value}')


def decode_request(body, *, version, limit, canonical, feature, action_label, proof_error):
    """Decode a confirmation request and preserve each feature's wire errors."""
    if len(body) < 2 or len(body) > limit + 2 or struct.unpack_from('<H', body)[0] != len(body) - 2:
        raise RewardError('request_invalid', f'Chiều dài gói {feature} không hợp lệ.')
    try:
        value = json.loads(body[2:].decode('utf-8'), object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RewardError('request_invalid', f'JSON {feature} không hợp lệ.') from exc
    base = {'v', 'request_id', 'action', 'operation_id'}
    if (not isinstance(value, dict) or type(value.get('v')) is not int or value['v'] != version
            or not _ident(value.get('request_id')) or not _ident(value.get('operation_id'))):
        raise RewardError('request_invalid', f'Phiên bản hoặc mã yêu cầu {feature} không hợp lệ.')
    action = value.get('action')
    if action == 'status':
        if set(value) != base:
            raise RewardError('request_invalid', 'Gói kiểm tra kết quả chứa trường ngoài hợp đồng.')
    elif action in ('preview', 'apply'):
        if set(value) != base | {'intent'} | ({'proof'} if action == 'apply' else set()):
            raise RewardError('request_invalid', f'Gói {action_label} chứa trường ngoài hợp đồng.')
        value['intent'] = canonical(value['intent'])
        if action == 'apply':
            proof = value['proof']
            if (not isinstance(proof, dict) or set(proof) != {'generation', 'revision', 'expires', 'token'}
                    or not isinstance(proof['generation'], str) or not re.fullmatch(r'[0-9a-f]{32}', proof['generation'])
                    or not integer(proof['expires'], 1, 0x7fffffffffffffff)
                    or any(not isinstance(proof[key], str) or not _HASH.fullmatch(proof[key]) for key in ('revision', 'token'))):
                raise RewardError('request_invalid', proof_error)
    else:
        raise RewardError('request_invalid', f'Thao tác {feature} chưa được hỗ trợ.')
    return value


def proof(context, operation_id, intent, value, expires):
    signed = dict(profile=storage.profile_id(), generation=context['generation'], operation_id=operation_id,
                  intent=digest(intent), revision=value['revision'], quote=value['quote'], expires=expires)
    return dict(generation=context['generation'], revision=value['revision'], expires=expires,
                token=hmac.new(context['secret'], text(signed).encode('utf-8'), hashlib.sha256).hexdigest())
