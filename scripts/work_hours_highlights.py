#!/usr/bin/env python3
"""Add weeks to the work-hours-highlights page from the workweek_<yyyymmdd> reports.

Usage: work_hours_highlights.py [--spec PATH] [--dry-run]

Each week in the spec names its weekly report (workweek_<yyyymmdd>, the Saturday that starts
the Sat-Fri week), the report sections to keep word for word, optional bullets to keep from
a mixed section, and the week's meetings. The page section is titled with the Saturday after
the week ("## Nov 14 2026 - 16hrs") and inserted above the newest week already on the page.
Refuses a week already present, a kept heading the report lacks, and profanity in kept text.
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_call import call  # noqa: E402

PAGE = 'work-hours-highlights'
DEFAULT_SPEC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'work_hours_highlights.json')
PROFANITY = re.compile(r'\b(fuck\w*|shit\w*|bullshit|damn\w*|crap\w*|asshole\w*)\b', re.I)


def get_entry(entry_id):
    data = json.loads(call('get_entry_by_entry_id', {'entry_id': entry_id}))
    if 'error' in data:
        sys.exit(f'{entry_id}: {data["error"]}')
    return data


def sections(content):
    """Split a report into its first line and {heading: section text}."""
    parts = re.split(r'(?m)^(?=### )', content)
    found = {}
    for p in parts[1:]:
        found[p.splitlines()[0][4:].strip()] = p.strip()
    return content.splitlines()[0].strip(), found


def week_block(week, hours):
    start = datetime.datetime.strptime(week['workweek'], '%Y%m%d').date()
    title = start + datetime.timedelta(days=7)
    first_line, found = sections(get_entry(f'workweek_{week["workweek"]}')['content'])
    if not first_line.startswith('Workweek '):
        sys.exit(f'workweek_{week["workweek"]}: first line is not a Workweek line: {first_line!r}')
    out = [f'## {title.strftime("%b")} {title.day} {title.year} - {hours}hrs', first_line]
    for heading in week['keep']:
        if heading not in found:
            sys.exit(f'workweek_{week["workweek"]}: no section "{heading}"; has {list(found)}')
        out.append(found[heading])
    for part in week.get('keep_bullets', []):
        src = found.get(part['from'])
        if src is None:
            sys.exit(f'workweek_{week["workweek"]}: no section "{part["from"]}"')
        bullets = [b for b in re.split(r'(?m)^(?=- )', src)[1:] if b.startswith(tuple(part['prefixes']))]
        if len(bullets) != len(part['prefixes']):
            sys.exit(f'workweek_{week["workweek"]}: "{part["from"]}" lacks a bullet in {part["prefixes"]}')
        out.append(f'### {part["heading"]}\n' + ''.join(bullets).strip())
    for extra in week.get('added', []):
        out.append(f'### {extra["heading"]}\n' + '\n'.join(f'- {b}' for b in extra['bullets']))
    out.append('### Meetings\n\n' + '\n'.join(f'- {m}' for m in week['meetings']))
    block = '\n\n'.join(out) + '\n\n'
    bad = sorted(set(m.group(0) for m in PROFANITY.finditer(block)))
    if bad:
        sys.exit(f'{out[0]}: profanity in kept text, sanitize first: {bad}')
    return out[0], block


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--spec', default=DEFAULT_SPEC)
    ap.add_argument('--dry-run', action='store_true', help='print the text, write nothing')
    args = ap.parse_args()
    with open(args.spec) as f:
        spec = json.load(f)

    page = get_entry(PAGE)
    content = page['content']
    anchor = re.search(r'(?m)^## .*$', content)
    if not anchor:
        sys.exit(f'{PAGE}: no week heading to insert above')
    anchor = anchor.group(0)
    if content.count(anchor) != 1:
        sys.exit(f'{PAGE}: heading {anchor!r} is not unique')

    weeks = sorted(spec['weeks'], key=lambda w: w['workweek'], reverse=True)
    blocks = []
    for week in weeks:
        title, block = week_block(week, spec.get('hours', 16))
        if re.search(rf'(?m)^{re.escape(title)}\s*$', content):
            sys.exit(f'{PAGE}: {title!r} is already on the page')
        blocks.append(block)
        print(f'{title}: {len(block)} characters')
    new_text = ''.join(blocks)

    if args.dry_run:
        print(new_text)
        return
    res = json.loads(call('replace_text_in_entry', {
        'entry_id': page['id'], 'old_text': anchor, 'new_text': new_text + anchor,
        'expected_modified_at': page['modified']}))
    if 'error' in res:
        sys.exit(f'{PAGE}: write failed: {res["error"]} ({res.get("code")})')
    print(f'{PAGE}: inserted {len(weeks)} weeks above {anchor!r}; replaced_count={res.get("replaced_count")}')


if __name__ == '__main__':
    main()
