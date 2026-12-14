#!/usr/bin/env python3
"""Publish weeks to the work-hours-highlights page, written for it, after checking the text.

Usage:
  work_hours_highlights.py --draft [--spec PATH]      print the reports' kept sections, the draft to write from
  work_hours_highlights.py --text FILE [--replace] [--dry-run]

The page is Torre's own log, read by BNL colleagues: the skill `work-hours-highlights` says how a week is written.
The workweek_<yyyymmdd> reports are third-person drafts and are never published as they stand. --draft assembles the
sections the spec keeps; the week is then written in FILE, one "## Mon D YYYY - 16hrs" block per week, and published:
a week not on the page is inserted above the newest, and with --replace a week already there is replaced whole.
The text is refused for any line the checks below find.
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
WEEK = re.compile(r'(?m)^## [A-Z][a-z]+ \d{1,2} \d{4} - \d+hrs\s*$')
# What the page never carries (skill work-hours-highlights § Never): the author's name or a narrator, first person,
# the AI team's internal machinery, calendar housekeeping, intensifiers, profanity.
CHECKS = [
    (r'\bTorre\b', "the author's own name: the page is written as him"),
    (r'\b(we|our|ours|us|my|I)\b', 'first person'),
    (r'\b(Pouch|Poke|poke|inflight|TeamComms|tjai)\b', 'internal tooling a BNL reader does not know'),
    (r'\b(swf|ec2|mac|mini|lap|max|gem)-\d+\b|\bswf-watch\b|\bsessions? (was |were )?(ended|terminated|restarted)\b',
     'AI sessions'),
    (r'\b(Calendar|calendar|moved to \d|entry was added|entries were added)\b', 'calendar housekeeping'),
    (r'\b(really|genuinely|actually|quietly|beautiful|great|neat)\b', 'intensifier or color'),
    (r'\b(fuck\w*|shit\w*|bullshit|damn\w*|crap\w*|asshole\w*)\b', 'profanity'),
    # a quantity is written with thousands commas, an identifier (task, job, PR) without: only the first is checked
    (r'\b\d{1,3}(?:,\d{3}){2,}\b|\b(?:[1-9]\d,|[1-9]\d\d,)\d{3}\b', 'a 5, 6 or 7 digit number: round to k'),
]


def get_entry(entry_id):
    data = json.loads(call('get_entry_by_entry_id', {'entry_id': entry_id}))
    if 'error' in data:
        sys.exit(f'{entry_id}: {data["error"]}')
    return data


def sections(content):
    """Split a report into its first line and {heading: section text}."""
    parts = re.split(r'(?m)^(?=### )', content)
    return content.splitlines()[0].strip(), {p.splitlines()[0][4:].strip(): p.strip() for p in parts[1:]}


def draft(spec):
    """The reports' kept sections and the spec's meetings, as a draft to write the week from."""
    for week in sorted(spec['weeks'], key=lambda w: w['workweek'], reverse=True):
        start = datetime.datetime.strptime(week['workweek'], '%Y%m%d').date()
        title = start + datetime.timedelta(days=7)
        first_line, found = sections(get_entry(f'workweek_{week["workweek"]}')['content'])
        print(f'## {title.strftime("%b")} {title.day} {title.year} - {spec.get("hours", 16)}hrs\n\n{first_line}\n')
        for heading in week['keep']:
            print(found.get(heading, f'### {heading}\n(no such section in workweek_{week["workweek"]})') + '\n')
        for part in week.get('keep_bullets', []):
            print(f'### {part["heading"]}\n(from "{part["from"]}")\n' + found.get(part['from'], '') + '\n')
        print('### Meetings\n\n' + '\n'.join(f'- {m}' for m in week['meetings']) + '\n')


def weeks_of(text):
    """{heading: block} for each week in the text, in order, each block ending with one blank line."""
    heads = list(WEEK.finditer(text))
    if not heads or text[:heads[0].start()].strip():
        sys.exit('the text must start with a week heading like "## Dec 12 2026 - 16hrs"')
    out = {}
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out[h.group(0).strip()] = text[h.start():end].strip() + '\n\n'
    return out


def checked(weeks):
    faults = []
    for head, block in weeks.items():
        if not re.search(r'(?m)^Workweek \d{4}-\d{2}-\d{2} \(Sat ', block):
            faults.append(f'{head}: no "Workweek YYYY-MM-DD (Sat ... – Fri ...)" line')
        for n, line in enumerate(block.splitlines(), 1):
            line = re.sub(r'\]\([^)]*\)|https?://\S+', ']', line)      # a link's target is a reference, not prose
            for pattern, why in CHECKS:
                hit = re.search(pattern, line)
                if hit:
                    faults.append(f'{head} line {n}: "{hit.group(0)}" ({why}): {line.strip()[:120]}')
    if faults:
        sys.exit('refused, nothing written:\n  ' + '\n  '.join(faults))


def committed_weeks(path):
    """The weeks as the text file last committed them: what is on the page unless Torre has edited it since."""
    import subprocess
    here = os.path.dirname(os.path.abspath(path))
    shown = subprocess.run(['git', '-C', here, 'show', f'HEAD:./{os.path.basename(path)}'], capture_output=True, text=True)
    return weeks_of(shown.stdout) if shown.returncode == 0 and WEEK.search(shown.stdout) else {}


def publish(weeks, replace, dry_run, before):
    for head, block in weeks.items():
        page = get_entry(PAGE)
        content = page['content']
        at = [m for m in re.finditer(rf'(?m)^{re.escape(head)}\s*$', content)]
        if at:
            if not replace:
                sys.exit(f'{head!r} is already on the page: --replace replaces it')
            start = at[0].start()
            nxt = re.search(r'(?m)^## ', content[at[0].end():])
            old = content[start:at[0].end() + nxt.start()] if nxt else content[start:]
            if old.strip() != before.get(head, '').strip():
                sys.exit(f'{head}: the page differs from the last committed text of this week, so it was edited there '
                         '(his edits): put them into the text file and commit it before --replace')
            new, what = block, 'replaced'
        else:
            newest = re.search(r'(?m)^## .*$', content)
            if not newest:
                sys.exit(f'{PAGE}: no week heading to insert above')
            old = newest.group(0)
            new, what = block + old, 'inserted'
        if content.count(old) != 1:
            sys.exit(f'{head}: the text to replace is not unique on the page')
        if dry_run:
            print(f'{head}: would be {what} ({len(block)} characters)')
            continue
        res = json.loads(call('replace_text_in_entry', {'entry_id': page['id'], 'old_text': old, 'new_text': new,
                                                        'expected_modified_at': page['modified']}))
        if 'error' in res:
            sys.exit(f'{head}: write failed: {res["error"]} ({res.get("code")})')
        print(f'{head}: {what} ({len(block)} characters)')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--spec', default=DEFAULT_SPEC)
    ap.add_argument('--draft', action='store_true', help="print the reports' kept sections; write nothing")
    ap.add_argument('--text', help='the weeks as written for the page')
    ap.add_argument('--replace', action='store_true', help='replace a week already on the page')
    ap.add_argument('--dry-run', action='store_true', help='check and say what would be written; write nothing')
    args = ap.parse_args()
    if args.draft:
        with open(args.spec) as f:
            draft(json.load(f))
        return
    if not args.text:
        sys.exit('give --text FILE with the weeks written for the page (--draft prints the reports to write from)')
    with open(args.text) as f:
        weeks = weeks_of(f.read())
    checked(weeks)
    publish(weeks, args.replace, args.dry_run, committed_weeks(args.text))


if __name__ == '__main__':
    main()
