#!/usr/bin/env python3
"""Count Instagram group chat messages by member (Python 3.9+)."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
import sys
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from zipfile import ZipFile

MESSAGE_FILE = re.compile(r'message_\d+\.json$', re.I)
REACTION_EVENT = re.compile(r'^reacted\s+.+?\s+to\s+(?:(?:your|a|their|the)\s+)?message\b', re.I)
MAX_JSON = 64 * 1024 * 1024

def repair(value):
    if not isinstance(value, str): return ''
    try:
        return value.encode('latin-1').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value

def clean(value):
    return ' '.join(''.join(c if unicodedata.category(c) != 'Cc' else ' ' for c in repair(value)).split())

def read_json(raw, name):
    if len(raw) > MAX_JSON: raise ValueError(f'JSON too large: {name}')
    data = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(data, dict) or not isinstance(data.get('messages'), list):
        raise ValueError(f'Not an Instagram message export: {name}')
    return data

def load(path):
    groups = defaultdict(list)
    if path.is_dir():
        for p in sorted(path.rglob('*.json')):
            if MESSAGE_FILE.fullmatch(p.name):
                if p.stat().st_size > MAX_JSON: raise ValueError(f'JSON too large: {p}')
                groups[str(p.parent.relative_to(path))].append(read_json(p.read_bytes(),p.name))
    elif path.suffix.lower() == '.zip':
        with ZipFile(path) as z:
            for e in z.infolist():
                p = PurePosixPath(e.filename)
                if not e.is_dir() and MESSAGE_FILE.fullmatch(p.name):
                    if e.file_size > MAX_JSON: raise ValueError(f'JSON too large: {e.filename}')
                    with z.open(e) as f:
                        groups[str(p.parent)].append(read_json(f.read(MAX_JSON+1),e.filename))
    elif path.suffix.lower() == '.json':
        if path.stat().st_size > MAX_JSON: raise ValueError('JSON too large')
        groups[str(path.parent)].append(read_json(path.read_bytes(),path.name))
    if not groups: raise ValueError('No message_N.json files found. Export Instagram messages in JSON format.')
    return dict(groups)

def merge(parts):
    members, messages = set(), []
    title = next((clean(p.get('title')) for p in parts if p.get('title')), 'Group chat')
    skipped = 0
    for p in parts:
        members.update(clean(x.get('name')) for x in p.get('participants',[]) if isinstance(x,dict) and clean(x.get('name')))
        for m in p['messages']:
            if not isinstance(m,dict): skipped += 1; continue
            sender = clean(m.get('sender_name'))
            try: ts = datetime.fromtimestamp(m['timestamp_ms']/1000,timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError, OSError): skipped += 1; continue
            if not sender: skipped += 1; continue
            members.add(sender)
            messages.append((ts,sender,m))
    return title, members, sorted(messages,key=lambda x:x[0]),skipped

def report(title, members, messages, year, tz):
    counts = Counter({name: 0 for name in members})
    for ts, sender, message in messages:
        if year is not None and ts.astimezone(tz).year != year:
            continue
        if REACTION_EVENT.match(repair(message.get('content'))):
            continue
        counts[sender] += 1
    names = sorted(counts, key=lambda name: (-counts[name], name.casefold(), name))
    name_width = max([len('MEMBER'), 24] + [len(name) for name in names])
    width = max(name_width + 14, len(title), 42)
    lines = ['=' * width, title, f'MESSAGES SENT — {year if year is not None else "ALL TIME"}', '=' * width, '',
             f'{"MEMBER":<{name_width}}  {"MESSAGES":>12}', '-' * width]
    lines.extend(f'{name:<{name_width}}  {counts[name]:>12,}' for name in names)
    lines.extend(['-' * width, f'{"TOTAL":<{name_width}}  {sum(counts.values()):>12,}'])
    return '\n'.join(lines) + '\n'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path, help='Instagram ZIP, extracted folder, or message JSON')
    p.add_argument('--year', default=str(datetime.now().year), help='Calendar year or all')
    p.add_argument('--timezone', default='America/Vancouver', help='IANA time zone')
    p.add_argument('--chat', help='Exact chat folder path (if importing multiple chats)')
    p.add_argument('--list-chats', action='store_true')
    p.add_argument('-o', '--output', type=Path, default=Path('rewind.txt'))
    args = p.parse_args()
    try:
        year = None if args.year.lower() == 'all' else int(args.year)
        if year is not None and not 1 <= year <= 9999:
            raise ValueError('Invalid year')
        groups = load(args.input)
        if args.list_chats or (len(groups) > 1 and not args.chat):
            for key, parts in groups.items():
                print(f'{key}  |  {clean(parts[0].get("title"))}')
            if not args.list_chats:
                print('Choose a folder with --chat "folder".', file=sys.stderr)
            return 0 if args.list_chats else 2
        if args.chat and args.chat not in groups:
            raise ValueError('Unknown chat folder; use --list-chats.')
        if args.output.suffix.lower() != '.txt':
            raise ValueError('Output must end in .txt')
        title, members, messages, skipped = merge(groups[args.chat] if args.chat else next(iter(groups.values())))
        tz = ZoneInfo(args.timezone)
        args.output.write_text(report(title, members, messages, year, tz), encoding='utf-8')
        print(f'Saved {args.output}')
        if skipped:
            print(f'Warning: skipped {skipped} invalid entries.', file=sys.stderr)
        return 0
    except ZoneInfoNotFoundError:
        print('Time zone unavailable. Install tzdata: python -m pip install tzdata', file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as e:
        print(f'Error: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
