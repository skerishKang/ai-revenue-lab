"""Compare only binding name/type metadata against an approved baseline.

No binding values are emitted or persisted. This verifier is only one piece of
an update gate; no live read, update, or rollback is performed here.
"""
import json
import hashlib
import sys


#: Plain-text on/off switches that joined the approved contract after the first
#: baseline (#9378). The value is the only one the update gate reviews for them.
#: A live Worker, or an older version that a rollback returns to, may not carry
#: them yet; that absence is accepted. Whenever one is present it must still be
#: the kind the baseline names. No other binding is optional.
REVIEWED_SWITCH_VALUES = {
    'PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED': 'true',
    'PADIEM_AUTH_EMAIL_RECOVERY_ENABLED': 'true',
    'PADIEM_AUTH_PASSWORD_FIND_ENABLED': 'true',
}


def binding_pairs(bindings):
    if not isinstance(bindings, list):
        raise ValueError('bindings missing')
    pairs = []
    for item in bindings:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not isinstance(item.get('type'), str):
            raise ValueError('invalid binding metadata')
        kind = item['type']
        if kind == 'service':
            target = tuple(item.get(k) for k in ('service', 'environment', 'entrypoint'))
            if not target[0]:
                raise ValueError('service target missing')
        elif kind == 'durable_object_namespace':
            target = tuple(item.get(k) for k in ('class_name', 'script_name', 'namespace_id'))
            if not target[0]:
                raise ValueError('durable object class missing')
        elif kind == 'plain_text':
            # Baseline uses a digest. Never emit or persist the raw value here.
            if isinstance(item.get('sha256'), str):
                target = (item['sha256'],)
            elif isinstance(item.get('text'), str):
                target = (hashlib.sha256(item['text'].encode()).hexdigest(),)
            else:
                raise ValueError('plain binding digest missing')
        elif kind == 'secret_text':
            target = ()  # Secret values are never read or compared.
        else:
            raise ValueError('unreviewed binding type')
        pairs.append((item['name'], kind, target))
    if len({pair[0] for pair in pairs}) != len(pairs):
        raise ValueError('duplicate binding name')
    return sorted(pairs)


def verify(settings, baseline):
    if not isinstance(baseline, dict) or baseline.get('status') != 'approved':
        raise ValueError('baseline not approved')
    if not isinstance(settings, dict) or settings.get('success') is not True or not isinstance(settings.get('result'), dict):
        raise ValueError('settings unavailable')
    kinds = {'service', 'durable_object_namespace', 'plain_text', 'secret_text'}
    def metadata(items, baseline_items=False):
        if not isinstance(items, list) or not items:
            raise ValueError('bindings missing')
        pairs = []
        for item in items:
            if not isinstance(item, dict) or (baseline_items and set(item) != {'name', 'type'}):
                raise ValueError('invalid baseline binding fields')
            name, kind = item.get('name'), item.get('type')
            if not isinstance(name, str) or not name.strip() or kind not in kinds:
                raise ValueError('invalid binding metadata')
            pairs.append((name, kind))
        if len({name for name, _ in pairs}) != len(pairs):
            raise ValueError('duplicate binding name')
        return sorted(pairs)
    live_list = metadata(settings['result'].get('bindings'))
    live_names = {name for name, _ in live_list}
    # The reviewed switches (#9378) may be absent live; every other approved name
    # must be there with the approved kind.
    approved_list = [pair for pair in metadata(baseline.get('bindings'), True)
                     if pair[0] not in REVIEWED_SWITCH_VALUES or pair[0] in live_names]
    if live_list != approved_list:
        # #8906: 이름·종류 차이만 출력한다. 값·목적지·비밀값은 이 함수가
        # 애초에 읽지 않으므로 출력될 수 없다. 판정 자체는 그대로 실패다.
        live_pairs = set(live_list)
        baseline_pairs = set(approved_list)
        for name, kind in sorted(live_pairs - baseline_pairs):
            print(f'binding only in live: {name} ({kind})', file=sys.stderr)
        for name, kind in sorted(baseline_pairs - live_pairs):
            print(f'binding only in baseline: {name} ({kind})', file=sys.stderr)
        raise ValueError('binding metadata mismatch')
    return True


def main():
    if len(sys.argv) != 3:
        raise SystemExit('usage: checker SETTINGS BASELINE')
    with open(sys.argv[1], encoding='utf-8') as f:
        settings = json.load(f)
    with open(sys.argv[2], encoding='utf-8') as f:
        baseline = json.load(f)
    verify(settings, baseline)
    print('binding metadata matches approved baseline')


if __name__ == '__main__':
    main()
