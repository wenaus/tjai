#!/usr/bin/env python3
"""Mail filter decisions: definitions, baseline, trips, offline subscribers, notice text.

Exercises the pure part of tjai_app/mail_filters.py; no database is needed.
    python3 scripts/test_mail_filters.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tjai_app.mail_filters import message_texts, parse_filters, plan  # noqa: E402

F = parse_filters(json.dumps([{
    'name': 'epic-ops', 'query': 'label:epic-ops in:inbox', 'instructions': 'Act per skill epic-ops-mail.',
    'subscribers': [{'name': 'swf-1', 'host': 'swf-testbed'}]}]))[0]
KEY = 'swf-1@swf-testbed'


def msg(i, t=1797281232000):
    return {'id': i, 'thread_id': 't' + i, 'subject': f'subject {i}', 'from': 'A <a@x.org>',
            'date_ms': t, 'snippet': 'Hello &amp; thanks', 'link': 'https://mail.google.com/x#all/t' + i}


def main():
    # Definitions: defaults, and faults refused by name.
    assert F['enabled'] is True and F['subscribers'] == [{'name': 'swf-1', 'host': 'swf-testbed'}]
    assert parse_filters('') == []
    for bad, words in [('{}', 'list'), ('[{"name": "x"}]', 'query'),
                       ('[{"name":"x","query":"q"},{"name":"x","query":"q"}]', 'twice'),
                       ('[{"name":"x","query":"q","subscribers":[{"name":"s"}]}]', 'subscribers')]:
        try:
            parse_filters(bad)
            raise AssertionError(f'accepted {bad}')
        except ValueError as e:
            assert words in str(e), (bad, e)

    # First report: baseline, nothing sent, current matches recorded.
    p = plan(F, {}, [msg('a'), msg('b')], {KEY: 'sess'})
    assert p['sends'] == {} and p['baseline'] == [KEY] and p['reported'] == {KEY: ['a', 'b']}
    state = {'reported': p['reported']}

    # Nothing new: nothing sent; a match that left the inbox is dropped from the record.
    p = plan(F, state, [msg('a')], {KEY: 'sess'})
    assert p['sends'] == {} and p['reported'] == {KEY: ['a']} and not p['baseline']
    state = {'reported': p['reported']}

    # A new message trips the filter, including a later reply on a known thread.
    p = plan(F, state, [msg('a'), msg('c'), msg('a')], {KEY: 'sess'})
    assert [m['id'] for m in p['sends'][KEY]] == ['c'] and p['reported'] == {KEY: ['a', 'c']}

    # Offline subscriber: nothing sent, nothing recorded; it is sent once online.
    p = plan(F, state, [msg('a'), msg('c')], {KEY: None})
    assert p['sends'] == {} and p['waiting'] == {KEY: 1} and p['reported'] == {KEY: ['a']}
    p = plan(F, {'reported': p['reported']}, [msg('a'), msg('c')], {KEY: 'sess'})
    assert [m['id'] for m in p['sends'][KEY]] == ['c']

    # Notice text: ET time, unescaped snippet, link, instructions; split, never cut.
    [text] = message_texts(F, [msg('c')])
    assert text.startswith('mail-filter epic-ops: 1 new message(s) matching `label:epic-ops in:inbox`. '
                           'Act per skill epic-ops-mail.'), text
    assert '- 12/14 15:47 ET, A <a@x.org>: subject c' in text and 'Hello & thanks' in text
    assert 'https://mail.google.com/x#all/tc' in text
    many = [dict(msg(str(i)), snippet='x' * 190) for i in range(200)]
    texts = message_texts(F, many)
    assert len(texts) > 1 and all(len(t) <= 16000 for t in texts)
    assert sum(t.count('\n- ') for t in texts) == 200
    print('test_mail_filters: ok')


if __name__ == '__main__':
    main()
