#!/usr/bin/env python3
"""Build offline Instagram chat recaps (Python 3.9+)."""
from html import escape
from math import log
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

WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
URL = re.compile(r'(?:https?://|www\.)\S+', re.I)
STOP = set("""a an the to for and or in of by with on at as it its it's that this is are
was were be been being i im i'm me my we our us you u ur your youre you're they them their
he she his her him do did does dont don't have has had will would could can just so but if
not no yes yeah ok okay what when how where why who which there here then than too like
lol lmao bro nah oh get got go going gonna about from up out all some more really also
thats that's now sent attachment message shared reel""".split())
NOTICE = re.compile(r"^(?:.+? )?(?:reacted\s+(\S+)\s+to\s+(?:(?:your|a|their|the)\s+)?message\b|liked (?:a|your) message$)", re.I)


def topics(daily, background, other_days):
    # Count distinct messages mentioning a term, discount everyday chat vocabulary.
    candidates = [term for term, n in daily.items() if n >= 2]
    def score(term):
        return daily[term] * (1 + log((other_days + 1) / (background[term] + 1))) * (
            1.4 if ' ' in term else 1)
    chosen = []
    for term in sorted(candidates, key=lambda t: (-score(t), t)):
        if not any(set(term.split()) & set(old.split()) for old in chosen):
            chosen.append(term)
        if len(chosen) == 3:
            break
    return ' · '.join(chosen) or 'No clear recurring topic'


def analyse(members, messages, year, tz):
    stats = defaultdict(Counter)
    words, given, received, phrases = (defaultdict(Counter) for _ in range(4))
    active = defaultdict(set)
    longest, previous = {}, {}
    days, terms = Counter(), defaultdict(Counter)
    last = last_sender = None
    run = 0
    notices, attached = Counter(), Counter()
    for ts, name, m in messages:
        local = ts.astimezone(tz)
        if year and local.year != year:
            continue
        body = repair(m.get('content')).strip()
        notice = NOTICE.match(body)
        if notice:
            notices[name, notice[1] or '❤'] += 1
            continue
        if REACTION_EVENT.match(body):
            continue
        day = local.date()
        days[day] += 1
        active[name].add(day)
        stats['messages'][name] += 1
        stats['night'][name] += local.hour < 5
        stats['early'][name] += 5 <= local.hour < 8
        audio = m.get('audio_files')
        stats['audio'][name] += len(audio) if isinstance(audio, list) else 0
        if last and (ts - last).total_seconds() >= 21600:
            stats['starts'][name] += 1
        if name in previous:
            gap = int((ts - previous[name]).total_seconds())
            stats['gap'][name] = max(stats['gap'][name], gap)
        previous[name] = last = ts
        run = run + 1 if name == last_sender else 1
        last_sender = name
        stats['run'][name] = max(run, stats['run'][name])

        for item in m.get('reactions') or []:
            if not isinstance(item, dict):
                continue
            emoji, actor = clean(item.get('reaction')), clean(item.get('actor'))
            if emoji:
                given[actor][emoji] += 1
                attached[actor, emoji.replace('\ufe0f', '')] += 1
                received[name][emoji] += 1
                stats['laugh'][name] += emoji in ('😂', '🤣', '😆')

        if re.fullmatch(r'(?:.* )?(?:sent (?:an attachment|a (?:photo|video|voice message))|shared a reel)\.?', body, re.I):
            continue
        tokens = WORD.findall(URL.sub(' ', body).casefold().replace('’', "'"))
        if not tokens:
            continue
        words[name].update(tokens)
        size = len(tokens)
        stats['words'][name] += size
        stats['texts'][name] += 1
        stats['single'][name] += size == 1
        if size > longest.get(name, (0,))[0]:
            longest[name] = (size, body)
        pairs = [' '.join(pair) for pair in zip(tokens, tokens[1:])]
        phrases[name].update(dict.fromkeys(pairs, 1))
        useful = {w for w in tokens if len(w) > 1 and w not in STOP and not w.isdigit()}
        terms[day].update(sorted(useful | {p for p in pairs if set(p.split()) <= useful}))

    # Some exports contain both notification rows and attached reactions.
    for (actor, emoji), count in notices.items():
        extra = max(0, count - attached[actor, emoji.replace('\ufe0f', '')])
        if extra:
            given[actor][emoji] += extra
    names = sorted((members | set(given)) - {''}, key=lambda n: (-stats['messages'][n], n.casefold(), n))
    for name in names:
        stats['active'][name] = len(active[name])
        stats['given'][name] = sum(given[name].values())
        stats['received'][name] = sum(received[name].values())
        if stats['texts'][name]:
            stats['avg'][name] = stats['words'][name] / stats['texts'][name]
        if phrases[name]:
            stats['npc'][name] = phrases[name].most_common(1)[0][1]

    def popular(collection, limit):
        return ', '.join(f'{w} ×{n:,}' for w, n in collection.most_common(limit)) or '—'

    def combined(collection):
        total = Counter()
        for counter in collection.values():
            total.update(counter)
        return total

    peak = days.most_common(1)
    background = Counter()
    if peak:
        date, volume = peak[0]
        for d, counter in terms.items():
            if d != date:
                background.update(counter.keys())
        peak_rows = [(date.isoformat(), f'{volume:,} messages'),
                     ('Estimated topic', topics(terms[date], background, len(days)-1))]
    else:
        peak_rows = [('No messages', '—')]

    awards, essays = [], []
    def award(title, key, unit, minimum=1):
        best = max(stats[key].values(), default=0)
        winners = [n for n in names if stats[key][n] == best and best >= minimum]
        for n in winners:
            detail = f'{best:,} {unit}'
            if best == 1:
                detail = re.sub(r'\b(messages|clips|reactions|laughs|restarts|texts|days)\b',
                                lambda match: match[0][:-1], detail)
            if key == 'npc':
                detail = popular(phrases[n], 1)
            if key == 'gap':
                detail = f'{best//86400}d {best//3600%24}h {best//60%60}m {best%60}s away'
            if key == 'avg':
                detail = f'{best:.2f} {"word" if best == 1 else "words"} per text'
                essays.append((n, f'{longest[n][0]:,} words', longest[n][1]))
            awards.append((title, n, detail))
        if not winners:
            awards.append((title, '—', 'No qualifying activity'))

    award('Night Owl', 'night', 'messages from midnight to 5 AM')
    award('Early Bird', 'early', 'messages from 5 to 8 AM')
    award('Podcaster', 'audio', 'audio clips')
    award('NPC', 'npc', '', 2)
    award('Reactor', 'given', 'reactions given')
    award('Celebrity', 'received', 'reactions received')
    award('Comedian', 'laugh', 'laughs received (😂 🤣 😆)')
    award('Conversation Starter', 'starts', 'restarts after 6+ hours')
    award('Spammer', 'run', 'messages in a row', 2)
    award('One Word Wonder', 'single', 'one-word texts')
    award('Comeback King', 'gap', '')
    award('Chronically Online', 'active', 'active days')
    award('Essayist', 'avg', '')

    reactions = combined(given)
    sections = [
        ('By the numbers', ('Group total', 'Count'),
         [('Messages', f'{sum(days.values()):,}'), ('Words', f'{sum(stats["words"].values()):,}'),
          ('Reactions', f'{sum(reactions.values()):,}'), ('Active days', str(len(days)))], ''),
        ('Busiest day', ('Local date', 'Activity'), peak_rows,
         'Estimated from repeated terms, weighted toward words unusual for this chat. Earliest day wins a tie.'),
        ('Leaderboard', ('Member', 'Messages', 'Words'),
         [(n, f'{stats["messages"][n]:,}', f'{stats["words"][n]:,}') for n in names],
         'Words exclude links and common attachment notices.'),
        ('In your words', ('Member', 'Most used words'),
         [('Whole chat', popular(combined(words), 10))] + [(n, popular(words[n], 5)) for n in names],
         'Counts ignore capitalization and include common words.'),
        ('Reactions', ('Member', 'Given', 'Received'),
         [('Whole chat', popular(reactions, 10), popular(combined(received), 10))] +
         [(n, f'{stats["given"][n]:,} · {popular(given[n], 3)}',
           f'{stats["received"][n]:,} · {popular(received[n], 3)}') for n in names],
         'Attached reactions use the message date. Extra notifications count toward given totals only. Missing recipient data can affect awards.'),
        ('The awards', ('Award', 'Winner', 'Record'), awards,
         'Ties share awards. NPC counts messages repeating the same two-word phrase. Comeback measures time between a member’s own posts.'),
        ('The Essayist', ('Author', 'Length', 'Longest message'), essays,
         'Highest average words per text. The full winning message appears here. Review before sharing.')]
    return sections


def plain(title, period, sections):
    lines = [title, period]
    for heading, columns, rows, note in sections:
        lines.extend(['', heading.upper(), ' | '.join(columns)])
        lines.extend(' | '.join(row) for row in rows)
        if note:
            lines.append(note)
    return '\n'.join(lines) + '\n'


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chat Wrapped</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#131217;color:#17151e;font:17px/1.4 Arial,sans-serif}
main{max-width:1040px;margin:auto;padding:18px 14px 100px}
section{position:relative;isolation:isolate;border-radius:30px;background:var(--bg,#c6b2ff);
padding:clamp(22px,5vw,64px);min-height:calc(100svh - 122px);overflow:hidden;margin-bottom:22px}
section:nth-child(3n+2){--bg:#ff956f}section:nth-child(3n){--bg:#e2fc79}
small,nav,th{font:700 12px/1.5 monospace;text-transform:uppercase;letter-spacing:.08em}
h1{font-size:clamp(42px,8vw,100px);letter-spacing:-.075em;line-height:.95;margin:40px 0;overflow-wrap:anywhere}
h2{font-size:clamp(23px,4vw,44px);letter-spacing:-.045em;line-height:1.1;margin:34px 0 16px;overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;table-layout:fixed}
td,th{padding:16px 8px 16px 0;text-align:left;border-bottom:1px solid #17151e55;overflow-wrap:anywhere;vertical-align:top}
td:first-child{font-weight:bold}th{border-bottom:2px solid}
p{max-width:65ch;font-size:14px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
article{border-radius:20px;background:#ffffff66;padding:22px;overflow-wrap:anywhere}
strong{display:block;font-size:clamp(28px,5vw,62px);line-height:1.1;letter-spacing:-.055em;margin-top:10px}
#s6 strong{font-size:30px;margin:14px 0 6px}#s6 article:first-child,#s1 article:first-child{background:#17151e;color:#e2fc79}
svg{position:absolute;z-index:-1;right:-9%;top:-110px;width:47%;opacity:.38;transform:rotate(-34deg)}
nav{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);display:flex;align-items:center;gap:18px;
background:#17151e;color:white;padding:8px;border-radius:48px;box-shadow:0 5px 25px #0003;white-space:nowrap}
button{font:24px Arial;border:0;background:#e2fc79;border-radius:50%;width:46px;height:46px;cursor:pointer}
details{margin:16px 0;background:#ffffff77;padding:20px;border-radius:18px;overflow-wrap:anywhere}
summary{cursor:pointer;font-weight:bold}blockquote{white-space:pre-wrap;margin:18px 0}
@media(max-width:620px){.grid{grid-template-columns:1fr}td{font-size:14px}th{font-size:10px;letter-spacing:0}article{padding:16px}}
@media(prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}section{animation:enter .55s ease-out}
@keyframes enter{from{opacity:.2;transform:translateY(18px)}}}
@media print{nav{display:none}section{break-before:page;min-height:0}article,tr{break-inside:avoid}}
</style>
<main>CONTENT</main>
<nav><button aria-label="Previous slide">←</button><span aria-live="polite">01 / 07</span><button aria-label="Next slide">→</button></nav>
<script>
const slides=[...document.querySelectorAll('section')], label=document.querySelector('nav span');
let current=0;
function track(){
 current=slides.reduce((i,s,j)=>s.getBoundingClientRect().top<innerHeight*.4?j:i,0);
 label.textContent=String(current+1).padStart(2,'0')+' / '+String(slides.length).padStart(2,'0');
}
function move(delta){slides[(current+delta+slides.length)%slides.length].scrollIntoView()}
document.querySelectorAll('button').forEach((b,i)=>b.onclick=()=>move(i?1:-1));
addEventListener('scroll',track);track();
addEventListener('keydown',e=>{if(e.key==='ArrowRight')move(1);if(e.key==='ArrowLeft')move(-1)});
</script></html>"""


def wrapped(title, period, sections):
    rings = ''.join(f'<ellipse cx="200" cy="200" rx="185" ry="{i}" />' for i in range(12,190,12))
    parts = []
    for i, (heading, columns, rows, note) in enumerate(sections, 1):
        parts.append(f'<section id="s{i}"><small>Chat Wrapped / {escape(period)} / {i:02}</small>')
        if i == 1:
            parts.append(f'<svg viewBox="0 0 400 400" fill="none" stroke="white" stroke-width="4" aria-hidden="true">{rings}</svg>')
            parts.append(f'<h1>{escape(title)}</h1><h2>{heading}</h2>')
        else:
            parts.append(f'<h1>{heading}</h1>')
        if note:
            parts.append(f'<p>{escape(note)}</p>')
        if i in (1, 2, 6):
            parts.append('<div class="grid">')
            for label, value, *detail in rows:
                parts.append(f'<article><small>{escape(label)}</small><strong>{escape(value)}</strong>{escape(" ".join(detail))}</article>')
            parts.append('</div>')
        elif i == 7:
            for name, length, body in rows:
                parts.append(f'<details><summary>{escape(name)} · {length} · Show message</summary><blockquote>{escape(body)}</blockquote></details>')
            if not rows:
                parts.append('<p>No qualifying text messages.</p>')
        else:
            parts.append('<table><thead><tr>' + ''.join(f'<th>{c}</th>' for c in columns) + '</tr></thead><tbody>')
            for row in rows:
                parts.append('<tr>' + ''.join(f'<td>{escape(cell)}</td>' for cell in row) + '</tr>')
            parts.append('</tbody></table>')
        parts.append('</section>')
    return PAGE.replace('CONTENT', ''.join(parts))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path, help='Instagram ZIP, extracted folder, or message JSON')
    p.add_argument('--year', default=str(datetime.now().year), help='Calendar year or all')
    p.add_argument('--timezone', default='America/Vancouver', help='IANA time zone')
    p.add_argument('--chat', help='Exact chat folder path (if importing multiple chats)')
    p.add_argument('--list-chats', action='store_true')
    p.add_argument('-o', '--output', type=Path, default=Path('rewind.txt'),
                   help='Write both .txt and .html using this filename stem')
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
        if args.output.suffix.lower() not in ('.txt', '.html'):
            raise ValueError('Output must end in .txt or .html')
        if args.output.suffix.lower() == '.html':
            args.output = args.output.with_suffix('.txt')
        title, members, messages, skipped = merge(groups[args.chat] if args.chat else next(iter(groups.values())))
        tz = ZoneInfo(args.timezone)
        sections = analyse(members, messages, year, tz)
        period = f'{year or "All time"} / {args.timezone}'
        page = args.output.with_suffix('.html')
        args.output.write_text(plain(title, period, sections), encoding='utf-8')
        page.write_text(wrapped(title, period, sections), encoding='utf-8')
        print(f'Saved {args.output} and {page}. Both may contain private messages.')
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

