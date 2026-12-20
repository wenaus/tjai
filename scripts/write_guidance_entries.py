#!/usr/bin/env python3
"""Write general AI guidance entries from one text file, through the TJAI MCP.

The file holds sections headed `=== <entry_id>`, optionally followed on the
same line by a JSON object of extra data keys (for example
`=== ai-worlds-practice {"scopes": ["worlds"]}`). The section's text, trimmed,
is the entry's content. An existing entry whose content differs is replaced
(its earlier content stays in version history); a missing entry is created as
kind=ai with no context, tag fromai, and data.entry_id plus the extra keys.

  write_guidance_entries.py FILE           # report what would change
  write_guidance_entries.py FILE --apply   # write it
"""
import json
import re
import subprocess
import sys
from pathlib import Path

MCP_CALL = Path(__file__).resolve().parent / 'mcp_call.py'
HEADER = re.compile(r'^=== (\S+)(?:\s+(\{.*\}))?\s*$')


def call(tool, args):
    r = subprocess.run([sys.executable, str(MCP_CALL), tool, json.dumps(args)],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f'{tool} failed: {r.stderr.strip() or r.stdout.strip()}')
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f'{tool}: unreadable answer ({exc}): {r.stdout[:300]}')
    if isinstance(data, dict) and isinstance(data.get('result'), str):
        data = json.loads(data['result'])
    return data


def sections(text):
    out, current = [], None
    for line in text.splitlines():
        m = HEADER.match(line)
        if m:
            current = {'entry_id': m.group(1), 'extra': json.loads(m.group(2) or '{}'), 'lines': []}
            out.append(current)
        elif current is not None:
            current['lines'].append(line)
    for s in out:
        s['content'] = '\n'.join(s['lines']).strip()
        if not s['content']:
            raise SystemExit(f"{s['entry_id']}: empty content")
    return out


def main():
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ['--apply']):
        raise SystemExit(__doc__)
    apply = sys.argv[2:] == ['--apply']
    total_before = total_after = 0
    for s in sections(Path(sys.argv[1]).read_text()):
        current = call('get_entry_by_entry_id', {'entry_id': s['entry_id']})
        if 'error' in current:
            action = 'create'
            before = 0
        else:
            before = len(current['content'])
            if current.get('kind') != 'ai' or current.get('context'):
                raise SystemExit(f"{s['entry_id']}: not general guidance "
                                 f"(kind={current.get('kind')}, context={current.get('context')})")
            action = 'same' if current['content'] == s['content'] else 'replace'
        after = len(s['content'])
        total_before += before
        total_after += after
        print(f"{action:8} {s['entry_id']}: {before} -> {after} chars")
        if not apply or action == 'same':
            continue
        if action == 'replace':
            result = call('replace_entry_content', {'entry_id': current['id'], 'content': s['content']})
        else:
            result = call('create_entry', {'content': s['content'], 'kind': 'ai', 'tags': 'fromai',
                                           'data': {'entry_id': s['entry_id'], **s['extra']}})
        if 'error' in result:
            raise SystemExit(f"{s['entry_id']}: {result['error']}")
    print(f'total: {total_before} -> {total_after} chars' + ('' if apply else ' (not applied)'))


if __name__ == '__main__':
    main()
