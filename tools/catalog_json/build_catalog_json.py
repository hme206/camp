#!/usr/bin/env python3
"""Build downloads/catalog.json from the catalog HTML pages.

The course advising assistant reads this one file. It contains:
  courses      every entry on acadcourselistings.html (title, description, credits,
               prerequisites, corequisites)
  programs     every program page (prog*.html) and every certificate section on the
               progreq*.html pages, with its semester-by-semester required courses
  gen_ed       the Passport / General Education table from acadproggencoursetable.html
  term_notes   hand-entered "typically offered" notes from course-terms.json

Run:  python tools/catalog_json/build_catalog_json.py
      python tools/catalog_json/build_catalog_json.py --src . --out downloads/catalog.json
"""
import argparse, datetime, glob, json, os, re, sys
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))


def norm(s):
    return re.sub(r'\s+', ' ', (s or '').replace('\xa0', ' ')).strip()


def load(path):
    with open(path, encoding='utf-8') as f:
        soup = BeautifulSoup(f.read(), 'html.parser')
    for sup in soup.find_all('sup'):          # keep footnote markers visible: "Title[1]"
        sup.string = '[' + sup.get_text().strip() + ']'
    return soup


def lines_of(tag):
    """Text of a tag split on <br> into clean lines."""
    for br in tag.find_all('br'):
        br.replace_with('\n')
    return [norm(l) for l in tag.get_text().split('\n') if norm(l)]


# ───────────────────────── courses ─────────────────────────
TITLE_RE = re.compile(r'^([A-Z]{2,4})\s*([0-9]+[A-Z]?(?:-[0-9]+)?)\s*[–—-]\s*(.+)$')


def parse_courses(src):
    soup = load(os.path.join(src, 'acadcourselistings.html'))
    out, seen = [], set()
    for entry in soup.select('.course-entry'):
        title = norm(entry.select_one('.course-title').get_text())
        m = TITLE_RE.match(title)
        if not m:
            print('  ! could not parse course title:', title, file=sys.stderr)
            continue
        dept, num, name = m.groups()
        code = f'{dept} {num}'
        desc = entry.select_one('.course-desc')
        meta = entry.select_one('.course-meta')
        mlines = lines_of(meta) if meta else []
        c = {'code': code, 'title': name, 'description': norm(desc.get_text()) if desc else ''}
        prereq, coreq, credits, hours, other = [], [], None, None, []
        for ln in mlines:
            low = ln.lower()
            if low.startswith('prerequisite'):
                prereq.append(re.sub(r'^prerequisites?:\s*', '', ln, flags=re.I))
            elif low.startswith('corequisite') or low.startswith('co-requisite'):
                coreq.append(re.sub(r'^co-?requisites?:\s*', '', ln, flags=re.I))
            elif re.search(r'\bcredits?\b', low) and not low.startswith('(') and len(ln) < 40:
                credits = credits or ln
            elif low.startswith('lecture') or low.startswith('laboratory') or 'hours' in low[:40]:
                hours = hours or ln
            else:
                other.append(ln)
        if credits: c['credits'] = credits
        if hours: c['hours'] = hours
        if prereq: c['prerequisites'] = ' '.join(prereq)
        if coreq: c['corequisites'] = ' '.join(coreq)
        if other: c['notes'] = ' '.join(other)
        if code in seen:
            print('  ! duplicate course entry (kept first):', code, file=sys.stderr)
            continue
        seen.add(code)
        out.append(c)
    return out


# ───────────────────────── programs ─────────────────────────
def parse_meta(tag):
    meta = {}
    if not tag:
        return meta
    for ln in lines_of(tag):
        if ':' in ln:
            k, v = ln.split(':', 1)
            meta[norm(k).lower().replace(' ', '_')] = norm(v)
    return meta


def parse_table(table):
    """Return (terms, program_total). A th row with one cell starts a new term."""
    terms, cur, total = [], None, None
    cap = table.find('caption')

    def start(label):
        nonlocal cur
        cur = {'term': label, 'courses': []}
        terms.append(cur)

    for tr in table.select('tbody tr'):
        ths, tds = tr.find_all('th'), tr.find_all('td')
        if ths and not tds:
            start(norm(ths[0].get_text()))
            continue
        if not tds:
            continue
        first = norm(tds[0].get_text())
        if 'total' in first.lower():
            nums = re.findall(r'\d+(?:\.\d+)?', norm(tds[-1].get_text()))
            if 'program' in first.lower() and nums:
                total = nums[0]
            elif cur is not None and nums:
                cur['total_credits'] = nums[0]
            continue
        if len(tds) >= 3:
            if cur is None:
                start('Required courses')
            cur['courses'].append({'code': first, 'title': norm(tds[1].get_text()), 'credits': norm(tds[2].get_text())})
    return terms, total, norm(cap.get_text()) if cap else ''


def program_from(container, source, default_name):
    meta = parse_meta(container.select_one('.course-meta'))
    h = container.find(['h1', 'h2'])
    name = norm(h.get_text()) if h else default_name
    p = {'name': name, 'source': source}
    if 'plan_code' in meta: p['plan_code'] = meta['plan_code']
    p['details'] = meta
    # Purpose / admissions blurbs
    for hd in container.find_all(['h2', 'h3']):
        if norm(hd.get_text()).lower() == 'purpose':
            para = hd.find_next('p')
            if para: p['purpose'] = norm(para.get_text())
            break
    for strong in container.find_all('strong'):
        t = norm(strong.get_text()).lower()
        if t.startswith('admission') and strong.parent.name == 'p':
            p['admission_requirements'] = norm(strong.parent.get_text()).split(':', 1)[-1].strip()
            break
    tables = container.select('.program-map table') or container.select('table')
    schedules = []
    for t in tables:
        terms, total, cap = parse_table(t)
        if terms:
            schedules.append({'caption': cap, 'terms': terms, **({'program_total_credits': total} if total else {})})
    if schedules:
        p['schedule'] = schedules[0] if len(schedules) == 1 else schedules
    notes = container.select('.program-map .course-outline')
    if notes:
        p['footnotes'] = [norm(n.get_text(' ')) for n in notes]
    return p


def parse_programs(src):
    programs = []
    files = sorted(glob.glob(os.path.join(src, 'prog*.html')))
    for path in files:
        fn = os.path.basename(path)
        if fn in ('progchg.html',) or fn.startswith('progreq') or fn.startswith('program_map'):
            continue
        soup = load(path)
        main = soup.select_one('main') or soup
        if not main.select('table'):
            continue
        t = soup.find('title')
        programs.append(program_from(main, fn, norm(t.get_text()) if t else fn))
    for path in sorted(glob.glob(os.path.join(src, 'progreq*.html'))):
        fn = os.path.basename(path)
        soup = load(path)
        for sec in soup.select('section.program-section'):
            if sec.select('table'):
                programs.append(program_from(sec, f"{fn}#{sec.get('id', '')}", fn))
        if not soup.select('section.program-section'):
            main = soup.select_one('main') or soup
            if main.select('.program-map table'):
                programs.append(program_from(main, fn, fn))
    return programs


# ───────────────────────── gen-ed table ─────────────────────────
def parse_gen_ed(src):
    path = os.path.join(src, 'acadproggencoursetable.html')
    if not os.path.exists(path):
        return []
    soup = load(path)
    out = []
    for tr in soup.select('tbody tr'):
        tds = [norm(td.get_text()) for td in tr.find_all('td')]
        if len(tds) >= 7:
            out.append({'code': f'{tds[0]} {tds[1]}', 'type': tds[3], 'general_education': tds[4], 'passport': tds[5], 'ucgs': tds[6]})
    return out


# ───────────────────────── main ─────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', default=os.path.abspath(os.path.join(HERE, '..', '..')))
    ap.add_argument('--out', default=None)
    ap.add_argument('--terms', default=os.path.join(HERE, 'course-terms.json'))
    ap.add_argument('--pretty', action='store_true')
    ap.add_argument('--lean', action='store_true', help='smaller file: drop purpose/admission text, program details other than award and length, hours, and the gen-ed table')
    a = ap.parse_args()
    out_path = a.out or os.path.join(a.src, 'downloads', 'catalog.json')

    courses = parse_courses(a.src)
    programs = parse_programs(a.src)
    gen_ed = parse_gen_ed(a.src)

    term_notes, offering_note = {}, ''
    if os.path.exists(a.terms):
        raw = json.load(open(a.terms, encoding='utf-8'))
        term_notes = {k: v for k, v in raw.items() if not k.startswith('_')}
        offering_note = raw.get('_general_note', '')
    known = {c['code'] for c in courses}
    for k in term_notes:
        if k not in known:
            print('  ! course-terms.json lists a course not in the catalog:', k, file=sys.stderr)

    if a.lean:
        for p in programs:
            p.pop('purpose', None); p.pop('admission_requirements', None)
            p['details'] = {k: v for k, v in p['details'].items() if k in ('award', 'length', 'plan_code', 'program', 'specialization')}
        for c in courses:
            c.pop('hours', None)
        gen_ed = []

    # Data-quality report: simple course codes used in programs but missing from the course list
    codes_used = set()
    for p in programs:
        sch = p.get('schedule', [])
        for s in (sch if isinstance(sch, list) else [sch]):
            for t in s['terms']:
                for c in t['courses']:
                    if re.fullmatch(r'[A-Z]{2,4} \d{2,3}[A-Z]?', c['code']):
                        codes_used.add(c['code'])
    missing = sorted(codes_used - known)

    catalog = {
        'about': 'Paul D. Camp Community College catalog data, generated from the catalog web pages. '
                 'Course offering terms are NOT in the source pages; see term_notes for the few that are recorded.',
        'generated': datetime.date.today().isoformat(),
        'offering_note': offering_note,
        'term_notes': term_notes,
        'programs': programs,
        'courses': courses,
        'gen_ed': gen_ed,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(catalog, f, ensure_ascii=False, indent=1 if a.pretty else None, separators=None if a.pretty else (',', ':'))
    size = os.path.getsize(out_path)
    print(f'courses: {len(courses)} | programs: {len(programs)} | gen-ed rows: {len(gen_ed)} | {size/1024:.0f} KB (~{size//4:,} tokens)')
    if missing:
        print(f'  ! {len(missing)} course code(s) appear in program tables but not in the course listing:', ', '.join(missing))


if __name__ == '__main__':
    main()
