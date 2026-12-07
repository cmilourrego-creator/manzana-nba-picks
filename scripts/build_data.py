#!/usr/bin/env python3
"""Genera data/hoy.json para proyecciones.html con datos reales de ESPN.

- Box scores de toda la temporada regular (caché incremental en data/boxes.json).
- Partidos del día, cuotas (DraftKings vía ESPN), líneas reales de props por jugador y lesiones.
- Defensa del rival por posición, ritmo y eficiencia de cada equipo.
- Proyección (media y varianza) de cada jugador y mercado ajustada al rival:
  la página corre las simulaciones con esos parámetros.

Solo usa la biblioteca estándar. Uso: python3 scripts/build_data.py [--date YYYYMMDD]
"""
import json, math, os, sys, time, gzip, urllib.request, urllib.error
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
BOXES = os.path.join(DATA, 'boxes.json')
OUT = os.path.join(DATA, 'hoy.json')
SITE = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba'
CORE = 'https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba'
ET = ZoneInfo('America/New_York')

# fila compacta de un jugador en un partido
R_MIN, R_PTS, R_REB, R_AST, R_TPM, R_STL, R_BLK, R_TOV, R_FGA, R_FTA, R_OREB, R_ST = range(12)
MARKETS = {
    'pts': (R_PTS,), 'reb': (R_REB,), 'ast': (R_AST,), 'tpm': (R_TPM,),
    'stl': (R_STL,), 'blk': (R_BLK,), 'tov': (R_TOV,),
    'pra': (R_PTS, R_REB, R_AST), 'pr': (R_PTS, R_REB), 'pa': (R_PTS, R_AST), 'ra': (R_REB, R_AST),
}
PROP_TYPES = {
    'Total Points': 'pts', 'Total Rebounds': 'reb', 'Total Assists': 'ast',
    'Total 3-Point Field Goals': 'tpm', 'Total Steals': 'stl', 'Total Blocks': 'blk',
    'Total Turnovers': 'tov', 'Total Points, Rebounds, and Assists': 'pra',
    'Total Points and Rebounds': 'pr', 'Total Points and Assists': 'pa',
    'Total Assists and Rebounds': 'ra',
}
BUCKET = {'PG': 'G', 'SG': 'G', 'G': 'G', 'SF': 'F', 'PF': 'F', 'F': 'F', 'C': 'C'}


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept-Encoding': 'gzip'})
            with urllib.request.urlopen(req, timeout=30) as r:
                b = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    b = gzip.decompress(b)
                return json.loads(b)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if i == tries - 1:
                raise
        except Exception:
            if i == tries - 1:
                raise
        time.sleep(1.5 * (i + 1))


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def made_att(s):
    try:
        a, b = str(s).split('-')
        return float(a), float(b)
    except ValueError:
        return 0.0, 0.0


def am2dec(a):
    try:
        a = float(str(a).replace('+', ''))
    except (TypeError, ValueError):
        return None
    if a == 0:
        return None
    return round(1 + (a / 100 if a > 0 else 100 / -a), 3)


def team_info(t):
    return {'id': str(t['id']), 'abbr': t.get('abbreviation', ''), 'name': t.get('shortDisplayName') or t.get('displayName', ''),
            'full': t.get('displayName', ''), 'logo': t.get('logo', ''), 'color': t.get('color', ''), 'alt': t.get('alternateColor', '')}


# ---------------- box scores ----------------
def parse_box(j, ev_date):
    bs = (j or {}).get('boxscore') or {}
    out = {'d': ev_date[:10], 't': {}}
    teams = {str(t['team']['id']): t for t in bs.get('teams', [])}
    players = {}
    for tp in bs.get('players', []):
        tid = str(tp['team']['id'])
        st = (tp.get('statistics') or [None])[0]
        if not st:
            continue
        names = st.get('names') or st.get('labels') or []
        ix = {n: i for i, n in enumerate(names)}
        rows = {}
        for a in st.get('athletes', []):
            at = a.get('athlete') or {}
            pid = str(at.get('id', ''))
            if not pid:
                continue
            pos = (at.get('position') or {}).get('abbreviation', '')
            players[pid] = [at.get('displayName') or at.get('shortName') or pid, pos, at.get('jersey', ''), tid]
            s = a.get('stats') or []
            if a.get('didNotPlay') or not s:
                continue
            g = lambda n: s[ix[n]] if n in ix and ix[n] < len(s) else '0'
            mn = num(g('MIN'))
            if mn <= 0:
                continue
            _, fga = made_att(g('FG'))
            _, fta = made_att(g('FT'))
            tpm, _ = made_att(g('3PT'))
            rows[pid] = [mn, num(g('PTS')), num(g('REB')), num(g('AST')), tpm, num(g('STL')), num(g('BLK')),
                         num(g('TO')), fga, fta, num(g('OREB')), 1 if a.get('starter') else 0]
        me = teams.get(tid, {})
        out['t'][tid] = {'h': 1 if me.get('homeAway') == 'home' else 0, 'p': rows}
    hdr = ((j or {}).get('header') or {}).get('competitions') or [{}]
    for c in hdr[0].get('competitors', []):
        tid = str(c.get('id') or c['team']['id'])
        if tid in out['t']:
            out['t'][tid]['s'] = num(c.get('score'))
    tinfo = {tid: team_info(t['team']) for tid, t in teams.items()}
    return out, players, tinfo


def update_boxes(today):
    cache = {'boxes': {}, 'players': {}, 'teams': {}, 'done_dates': []}
    if os.path.exists(BOXES):
        with open(BOXES) as f:
            cache = json.load(f)
    sb = get(f'{SITE}/scoreboard?dates={today}')
    cal = sb['leagues'][0].get('calendar') or []
    dates = sorted({c[:10].replace('-', '') for c in cal if c[:10].replace('-', '') < today})
    todo = [d for d in dates if d not in cache['done_dates']]
    print(f'fechas por revisar: {len(todo)}', file=sys.stderr)

    def scan(d):
        j = get(f'{SITE}/scoreboard?dates={d}') or {}
        evs = []
        all_done = True
        for e in j.get('events', []):
            if (e.get('season') or {}).get('type') != 2:
                continue
            st = (e.get('status') or {}).get('type') or {}
            if not st.get('completed'):
                if st.get('state') != 'post':
                    all_done = False
                continue
            evs.append((str(e['id']), e['date']))
        return d, evs, all_done

    with ThreadPoolExecutor(8) as ex:
        scans = list(ex.map(scan, todo))
    need = [(gid, dt) for _, evs, _ in scans for gid, dt in evs if gid not in cache['boxes']]
    print(f'box scores nuevos: {len(need)}', file=sys.stderr)

    def fetch(item):
        gid, dt = item
        j = get(f'{SITE}/summary?event={gid}')
        return gid, dt, j

    with ThreadPoolExecutor(8) as ex:
        for gid, dt, j in ex.map(fetch, need):
            if not j:
                continue
            box, pl, ti = parse_box(j, datetime.fromisoformat(dt.replace('Z', '+00:00')).astimezone(ET).isoformat())
            if len(box['t']) != 2:
                continue
            cache['boxes'][gid] = box
            for pid, meta in pl.items():
                old = cache['players'].get(pid)
                # el equipo de un jugador es el de su partido más reciente
                if not old or len(old) < 5 or box['d'] >= old[4]:
                    cache['players'][pid] = meta + [box['d']]
            cache['teams'].update(ti)
    for d, _, all_done in scans:
        if all_done and d not in cache['done_dates']:
            cache['done_dates'].append(d)
    cache['done_dates'].sort()
    os.makedirs(DATA, exist_ok=True)
    with open(BOXES, 'w') as f:
        json.dump(cache, f, separators=(',', ':'))
    return cache, sb


# ---------------- día ----------------
def parse_games(sb):
    games = []
    for e in sb.get('events', []):
        c = e['competitions'][0]
        home = next(x for x in c['competitors'] if x['homeAway'] == 'home')
        away = next(x for x in c['competitors'] if x['homeAway'] == 'away')
        rec = lambda x: (x.get('records') or [{}])[0].get('summary', '')
        st = (e.get('status') or {}).get('type') or {}
        g = {'id': str(e['id']), 'date': e['date'], 'state': st.get('state', 'pre'), 'detail': st.get('shortDetail', ''),
             'home': dict(team_info(home['team']), rec=rec(home), score=home.get('score')),
             'away': dict(team_info(away['team']), rec=rec(away), score=away.get('score')), 'odds': None}
        o = (c.get('odds') or [None])[0]
        if o:
            cl = lambda side, k: (((o.get(k) or {}).get(side) or {}).get('close') or {}).get('odds')
            g['odds'] = {'book': (o.get('provider') or {}).get('displayName') or (o.get('provider') or {}).get('name', ''),
                         'spread': o.get('spread'), 'ou': o.get('overUnder'), 'details': o.get('details', ''),
                         'mlH': am2dec(cl('home', 'moneyline')), 'mlA': am2dec(cl('away', 'moneyline')),
                         'ov': am2dec(cl('over', 'total')), 'un': am2dec(cl('under', 'total'))}
        games.append(g)
    return games


def fetch_props(gid):
    """Líneas de DraftKings (proveedor 100). Cada mercado viene en pares: primero Más, luego Menos."""
    items = []
    page = 1
    while True:
        j = get(f'{CORE}/events/{gid}/competitions/{gid}/odds/100/propBets?limit=1000&page={page}')
        if not j:
            break
        items += j.get('items', [])
        if page >= j.get('pageCount', 1):
            break
        page += 1
    seen = {}
    for it in items:
        mk = PROP_TYPES.get((it.get('type') or {}).get('name'))
        if not mk:
            continue
        ref = (it.get('athlete') or {}).get('$ref', '')
        try:
            pid = ref.split('/athletes/')[1].split('?')[0]
        except IndexError:
            continue
        line = (it.get('current') or {}).get('target', {}).get('value')
        if line is None:
            line = num(((it.get('odds') or {}).get('total') or {}).get('value'))
        op = num((((it.get('odds') or {}).get('total') or {}).get('open')))
        dec = num((((it.get('odds') or {}).get('decimal') or {}).get('value'))) or None
        seen.setdefault((pid, mk), []).append((float(line), dec, op))
    out = {}
    for (pid, mk), v in seen.items():
        ov = v[0]
        un = next((x for x in v[1:] if x[0] == ov[0]), None)
        out.setdefault(pid, {})[mk] = {'line': ov[0], 'ov': ov[1], 'un': un[1] if un else None,
                                      'open': ov[2] if ov[2] and ov[2] != ov[0] else None}
    return out


def load_injuries():
    j = get(f'{SITE}/injuries') or {}
    m = {}
    for t in j.get('injuries', []):
        for i in t.get('injuries', []):
            a = i.get('athlete') or {}
            pid = None
            for l in a.get('links', []):
                h = l.get('href', '')
                if '/id/' in h:
                    pid = h.split('/id/')[1].split('/')[0]
                    break
            if not pid:
                continue
            d = i.get('details') or {}
            m[pid] = {'s': i.get('status', ''), 'd': ' · '.join(x for x in [d.get('type'), d.get('detail')] if x),
                      'r': d.get('returnDate', ''), 'c': i.get('shortComment', ''), 'n': a.get('displayName', ''),
                      't': t.get('displayName', '')}
    return m


# ---------------- modelo ----------------
def team_games(cache, before='9999'):
    """Por equipo: partidos (antes de la fecha dada) de más reciente a más antiguo con posesiones, puntos y filas del rival."""
    tg = {}
    for gid, b in cache['boxes'].items():
        if b['d'][:10] >= before:
            continue
        ids = list(b['t'])
        for tid in ids:
            oid = ids[1] if ids[0] == tid else ids[0]
            me, op = b['t'][tid], b['t'][oid]
            poss = lambda rows: sum(r[R_FGA] + 0.44 * r[R_FTA] - r[R_OREB] + r[R_TOV] for r in rows.values())
            pf = me.get('s') or sum(r[R_PTS] for r in me['p'].values())
            pa = op.get('s') or sum(r[R_PTS] for r in op['p'].values())
            tg.setdefault(tid, []).append({'gid': gid, 'd': b['d'], 'opp': oid, 'h': me['h'], 'pf': pf, 'pa': pa,
                                           'poss': (poss(me['p']) + poss(op['p'])) / 2, 'opp_rows': op['p'], 'rows': me['p']})
    for v in tg.values():
        v.sort(key=lambda x: x['d'], reverse=True)
    return tg


def bucket_of(cache, pid):
    meta = cache['players'].get(pid)
    return BUCKET.get(meta[1] if meta else '', 'F')


def team_ratings(tg):
    out = {}
    for tid, gs in tg.items():
        def agg(sub):
            poss = sum(g['poss'] for g in sub) or 1
            return {'n': len(sub), 'pace': sum(g['poss'] for g in sub) / len(sub), 'ortg': 100 * sum(g['pf'] for g in sub) / poss,
                    'drtg': 100 * sum(g['pa'] for g in sub) / poss, 'pf': sum(g['pf'] for g in sub) / len(sub),
                    'pa': sum(g['pa'] for g in sub) / len(sub), 'w': sum(1 for g in sub if g['pf'] > g['pa'])}
        out[tid] = {'season': agg(gs), 'l10': agg(gs[:10]),
                    'form': [('W' if g['pf'] > g['pa'] else 'L') for g in gs[:10]]}
    lg = {k: sum(v['season'][k] for v in out.values()) / len(out) for k in ('pace', 'ortg', 'drtg', 'pf')}
    for k in ('pace', 'ortg', 'drtg'):
        order = sorted(out, key=lambda t: out[t]['season'][k], reverse=(k != 'drtg'))
        for i, t in enumerate(order):
            out[t]['season'][k + '_rk'] = i + 1
    return out, lg


def defense_vs_pos(cache, tg):
    """Lo que permite cada equipo por partido a cada posición (G/F/C) en cada mercado, y su ranking 1-30.
    Ranking 1 = la defensa que menos permite (difícil); 30 = la que más permite (fácil)."""
    allowed = {}
    for tid, gs in tg.items():
        acc = {b: {mk: 0.0 for mk in MARKETS} for b in 'GFC'}
        mins = {b: 0.0 for b in 'GFC'}
        for g in gs:
            for pid, r in g['opp_rows'].items():
                b = bucket_of(cache, pid)
                mins[b] += r[R_MIN]
                for mk, idx in MARKETS.items():
                    acc[b][mk] += sum(r[i] for i in idx)
        n = len(gs)
        # por 48 minutos de esa posición, para no castigar rotaciones distintas
        allowed[tid] = {b: {mk: (acc[b][mk] / mins[b] * 48 if mins[b] else 0) for mk in MARKETS} for b in 'GFC'}
        allowed[tid]['n'] = n
    lg = {b: {mk: sum(allowed[t][b][mk] for t in allowed) / len(allowed) for mk in MARKETS} for b in 'GFC'}
    rank = {t: {b: {} for b in 'GFC'} for t in allowed}
    for b in 'GFC':
        for mk in MARKETS:
            order = sorted(allowed, key=lambda t: allowed[t][b][mk])
            for i, t in enumerate(order):
                rank[t][b][mk] = i + 1
    return allowed, lg, rank


def wavg(vals, ws):
    s = sum(ws)
    return sum(v * w for v, w in zip(vals, ws)) / s if s else 0


def project_player(pid, log, ctx):
    """log: partidos jugados del más reciente al más antiguo (filas compactas + contexto)."""
    n = len(log)
    if n == 0:
        return None
    w_rate = [0.5 ** (i / 10) for i in range(n)]
    w_min = [0.5 ** (i / 4) for i in range(n)]
    mins = [g['r'][R_MIN] for g in log]
    proj_min = wavg(mins, w_min)
    notes = []
    if ctx['b2b']:
        proj_min *= 0.97
        notes.append('b2b')
    inj = ctx['inj']
    if inj and inj['s'].lower().startswith(('doubt', 'question')):
        notes.append('duda')
    tot_min = sum(m * w for m, w in zip(mins, w_rate)) or 1
    out = {}
    for mk, idx in MARKETS.items():
        vals = [sum(g['r'][i] for i in idx) for g in log]
        rate = sum(v * w for v, w in zip(vals, w_rate)) / tot_min
        base = rate * proj_min
        raw = ctx['dvp'][mk] / ctx['dvp_lg'][mk] if ctx['dvp_lg'][mk] else 1
        k = ctx['dvp_n'] / (ctx['dvp_n'] + 8)
        f_opp = min(1.12, max(0.88, 1 + (raw - 1) * k * 0.6))
        f_pace = 1 + (ctx['pace_ratio'] - 1) * 0.9
        f_home = 1.012 if ctx['home'] else 0.988
        mu = base * f_opp * f_pace * f_home
        m = sum(vals) / n
        var = sum((v - m) ** 2 for v in vals) / max(n - 1, 1) if n > 1 else max(m, 1)
        # escalar la varianza a la nueva media; nunca menor que la de Poisson
        if m > 0:
            var *= (mu / m)
        var = max(var, mu * 1.05, 0.25)
        out[mk] = {'mu': round(mu, 2), 'var': round(var, 2), 'base': round(base, 2),
                   'f_opp': round(f_opp, 3), 'f_pace': round(f_pace, 3), 'f_home': f_home,
                   'rk': ctx['rank'][mk]}
    return {'min': round(proj_min, 1), 'mk': out, 'notes': notes}


# ---------------- probabilidades (las mismas fórmulas que usa la página) ----------------
MK_IDX = {'pts': [4], 'reb': [5], 'ast': [6], 'tpm': [7], 'stl': [8], 'blk': [9], 'tov': [10],
          'pra': [4, 5, 6], 'pr': [4, 5], 'pa': [4, 6], 'ra': [5, 6]}


def nb_cdf(mu, var, k):
    if k < 0:
        return 0.0
    if mu <= 1e-9:
        return 1.0
    s = 0.0
    if var <= mu * 1.0001:
        pm = math.exp(-mu)
        for i in range(k + 1):
            s += pm
            pm *= mu / (i + 1)
        return min(1.0, s)
    r = mu * mu / (var - mu)
    p = r / (r + mu)
    pm = p ** r
    for i in range(k + 1):
        s += pm
        pm *= (i + r) / (i + 1) * (1 - p)
    return min(1.0, s)


def nb_probs(mu, var, line):
    k = math.floor(line)
    if line == k:
        return 1 - nb_cdf(mu, var, k), nb_cdf(mu, var, k - 1)
    return 1 - nb_cdf(mu, var, k), nb_cdf(mu, var, k)


def boot_probs(vals, mu, line):
    w = [0.5 ** (i / 15) for i in range(len(vals))]
    sw = sum(w)
    avg = sum(v * x for v, x in zip(vals, w)) / sw if sw else 0
    if avg <= 0:
        return None
    s = mu / avg
    ov = un = 0.0
    for v, x in zip(vals, w):
        y = v * s
        fl = math.floor(y)
        fr = y - fl
        ov += x / sw * ((1 - fr if fl > line else 0) + (fr if fl + 1 > line else 0))
        un += x / sw * ((1 - fr if fl < line else 0) + (fr if fl + 1 < line else 0))
    return ov, un


def mix_probs(vals, mu, var, line):
    a = nb_probs(mu, var, line)
    b = boot_probs(vals, mu, line)
    if b is None:
        return a
    return 0.5 * a[0] + 0.5 * b[0], 0.5 * a[1] + 0.5 * b[1]


def market_adjust(player):
    """Por cada línea real: probabilidad de la cuota sin comisión (fo/fu), media que implica la cuota (mm)
    y probabilidades del modelo puro (po/pu) con su media y varianza (mu/v)."""
    for mk, L in player['lines'].items():
        m = player['proj']['mk'].get(mk)
        if not m:
            continue
        vals = [sum(r[i] for i in MK_IDX[mk]) for r in player['log']]
        ratio = m['var'] / max(m['mu'], 0.05)
        vf = lambda mu: max(mu * ratio, mu * 1.05)
        po, pu = mix_probs(vals, m['mu'], m['var'], L['line'])
        L.update({'mu': m['mu'], 'v': m['var'], 'po': round(po, 4), 'pu': round(pu, 4)})
        if L.get('ov') and L.get('un'):
            fo = (1 / L['ov']) / (1 / L['ov'] + 1 / L['un'])
            lo, hi = 0.02, L['line'] * 3 + 6
            for _ in range(40):
                mid = (lo + hi) / 2
                if mix_probs(vals, mid, vf(mid), L['line'])[0] < fo:
                    lo = mid
                else:
                    hi = mid
            L.update({'fo': round(fo, 4), 'fu': round(1 - fo, 4), 'mm': round((lo + hi) / 2, 2)})


def eligible(p):
    out = p.get('inj') and str(p['inj'].get('s', '')).lower().startswith('out')
    return not out and len(p['log']) >= 5 and p['proj']['min'] >= 14


def hits10(p, mk, line, side):
    vals = [sum(r[i] for i in MK_IDX[mk]) for r in p['log'][:10]]
    return sum(1 for v in vals if (v > line if side == 'ov' else v < line)), len(vals)


def picks_of_day(day):
    """Las mismas reglas que usa la portada. Devuelve (más probables, rachas, detector)."""
    cand = []
    for pid, p in day['players'].items():
        if not eligible(p):
            continue
        for mk, L in p['lines'].items():
            if 'fo' not in L:
                continue
            side = 'ov' if L['fo'] >= L['fu'] else 'un'
            prob = L['fo'] if side == 'ov' else L['fu']
            h, n = hits10(p, mk, L['line'], side)
            cand.append({'pid': pid, 'mk': mk, 'side': side, 'p': prob, 'dec': L['ov'] if side == 'ov' else L['un'],
                         'line': L['line'], 'h': h, 'n': n})
    top, seen = [], set()
    for c in sorted(cand, key=lambda c: -c['p']):
        if c['pid'] not in seen and len(top) < 10:
            seen.add(c['pid'])
            top.append(c)
    streak, seen = [], set()
    for c in sorted(cand, key=lambda c: (-c['h'], -c['p'])):
        if c['n'] >= 10 and c['h'] >= 8 and c['pid'] not in seen:
            seen.add(c['pid'])
            streak.append(c)
    det = []
    for pid, p in day['players'].items():
        if not eligible(p):
            continue
        for mk, L in p['lines'].items():
            if 'fo' not in L or 'po' not in L:
                continue
            for side, pm, pk, dec in (('ov', L['po'], L['fo'], L['ov']), ('un', L['pu'], L['fu'], L['un'])):
                if pm - pk >= 0.05:
                    det.append({'pid': pid, 'mk': mk, 'side': side, 'p': pk, 'dec': dec, 'line': L['line']})
    return top, streak, det


def performance(ddir):
    """Historial real de cada estrategia en días ya jugados (unidades: +cuota−1 si acierta, −1 si falla)."""
    strat = {k: {'w': 0, 'l': 0, 'u': 0.0, 'dias': []} for k in ('top', 'racha', 'detector')}
    calib = {}
    for fn in sorted(os.listdir(ddir)):
        with open(os.path.join(ddir, fn)) as f:
            day = json.load(f)
        res = day.get('res') or {}
        if not res:
            continue
        for pid, p in day['players'].items():
            r = res.get(pid)
            if not r or not eligible(p):
                continue
            for mk, L in p['lines'].items():
                if 'fo' not in L:
                    continue
                a = sum(r[i - 3] for i in MK_IDX[mk])
                if a == L['line']:
                    continue
                k = min(int(L['fo'] * 20) * 5, 95)
                c = calib.setdefault(k, [0, 0])
                c[0] += 1
                c[1] += a > L['line']
        for key, lst in zip(('top', 'racha', 'detector'), picks_of_day(day)):
            rec = {'d': day['date'], 'w': 0, 'l': 0, 'u': 0.0}
            for c in lst:
                r = res.get(c['pid'])
                if not r:
                    continue
                a = sum(r[i - 3] for i in MK_IDX[c['mk']])
                if a == c['line']:
                    continue
                won = a > c['line'] if c['side'] == 'ov' else a < c['line']
                rec['w' if won else 'l'] += 1
                rec['u'] += (c['dec'] - 1) if won else -1
            rec['u'] = round(rec['u'], 2)
            st = strat[key]
            st['dias'].append(rec)
            st['w'] += rec['w']
            st['l'] += rec['l']
            st['u'] = round(st['u'] + rec['u'], 2)
    return {'updated': datetime.now(ET).strftime('%Y-%m-%d %H:%M'), 'estrategias': strat,
            'calib': [[k, v[0], round(v[1] / v[0], 4)] for k, v in sorted(calib.items()) if v[0] >= 20]}


def build_day(date, cache, inj, sb=None):
    """Proyecciones de un día usando solo partidos anteriores a esa fecha (sin mirar el futuro)."""
    iso = f'{date[:4]}-{date[4:6]}-{date[6:]}'
    sb = sb or get(f'{SITE}/scoreboard?dates={date}') or {}
    games = parse_games(sb)
    tg = team_games(cache, iso)
    if not tg:
        return None
    ratings, lg = team_ratings(tg)
    allowed, dvp_lg, dvp_rank = defense_vs_pos(cache, tg)
    pre = [g['id'] for g in games]
    with ThreadPoolExecutor(6) as ex:
        props = dict(zip(pre, ex.map(fetch_props, pre)))
    yday = (datetime.strptime(date, '%Y%m%d') - timedelta(days=1)).strftime('%Y-%m-%d')
    teams = cache['teams']
    abbr = lambda t: teams.get(t, {}).get('abbr', '')
    players_out = {}
    for g in games:
        gp = props.get(g['id'], {})
        for side, oside in (('home', 'away'), ('away', 'home')):
            tid, oid = g[side]['id'], g[oside]['id']
            gs = tg.get(tid, [])
            b2b = bool(gs) and gs[0]['d'][:10] == yday
            # plantilla: jugadores cuyo último equipo es este y que jugaron en sus últimos 12 partidos
            recent = set()
            for x in gs[:12]:
                recent |= set(x['rows'])
            roster = [p for p in recent if cache['players'].get(p, [None] * 4)[3] == tid]
            roster += [p for p in gp if p not in roster and cache['players'].get(p, [None] * 4)[3] == tid]
            gr = ratings.get(tid, {}).get('l10') or {}
            orr = ratings.get(oid, {}).get('l10') or {}
            game_pace = (gr.get('pace', lg['pace']) * orr.get('pace', lg['pace'])) / lg['pace']
            for pid in roster:
                log = []
                # todos sus partidos anteriores, con cualquier equipo (traspasos incluidos)
                for gid, b in cache['boxes'].items():
                    if b['d'][:10] >= iso:
                        continue
                    for t2, tt in b['t'].items():
                        if pid in tt['p']:
                            o2 = [k for k in b['t'] if k != t2][0]
                            log.append({'r': tt['p'][pid], 'd': b['d'][:10], 'o': abbr(o2), 'h': tt['h']})
                log.sort(key=lambda x: x['d'], reverse=True)
                if not log:
                    continue
                avg_min = sum(x['r'][R_MIN] for x in log[:10]) / min(len(log), 10)
                if avg_min < 12 and pid not in gp:
                    continue
                bkt = bucket_of(cache, pid)
                ctx = {'b2b': b2b, 'inj': inj.get(pid), 'home': side == 'home',
                       'dvp': allowed.get(oid, {}).get(bkt, {}), 'dvp_lg': dvp_lg[bkt], 'dvp_n': allowed.get(oid, {}).get('n', 0),
                       'rank': dvp_rank.get(oid, {}).get(bkt, {}), 'pace_ratio': game_pace / max(gr.get('pace', lg['pace']), 1)}
                if not ctx['dvp']:
                    continue
                pr = project_player(pid, log, ctx)
                meta = cache['players'][pid]
                pl = {
                    'id': pid, 'name': meta[0], 'pos': meta[1], 'num': meta[2], 'team': tid, 'opp': oid, 'gid': g['id'],
                    'home': 1 if side == 'home' else 0, 'bkt': bkt, 'inj': inj.get(pid),
                    'proj': pr, 'lines': gp.get(pid, {}),
                    # registro: fecha, rival, local, min, pts, reb, ast, 3pt, rob, tap, pérd, titular
                    'log': [[x['d'], x['o'], x['h']] + [round(v, 1) if i == 0 else int(v) for i, v in enumerate(x['r'][:R_TOV + 1])] + [x['r'][R_ST]] for x in log],
                }
                market_adjust(pl)
                players_out[pid] = pl
    return {
        'updated': datetime.now(ET).strftime('%Y-%m-%d %H:%M'), 'date': date, 'games': games,
        'teams': {t: dict(teams[t], **{'rt': ratings.get(t)}) for t in teams if t in ratings},
        'league': lg, 'players': players_out, 'injuries': inj,
        'dvp': {t: {b: {mk: [round(allowed[t][b][mk], 2), dvp_rank[t][b][mk]] for mk in MARKETS} for b in 'GFC'} for t in allowed},
        'dvp_lg': {b: {mk: round(v, 2) for mk, v in dvp_lg[b].items()} for b in 'GFC'},
        'res': {},
    }


def freeze_started(day, path):
    """Partidos que ya empezaron: se conservan las cuotas, líneas y proyecciones de antes del juego
    (ESPN quita las cuotas al terminar y durante el partido las líneas son en vivo)."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        old = json.load(f)
    og = {g['id']: g for g in old.get('games', [])}
    for g in day['games']:
        o = og.get(g['id'])
        if g['state'] == 'pre' or not o or o.get('state') != 'pre' and not o.get('frozen'):
            continue
        g['odds'] = o.get('odds') or g.get('odds')
        g['frozen'] = True
        for pid in [k for k, p in day['players'].items() if p['gid'] == g['id']]:
            del day['players'][pid]
        for pid, p in old['players'].items():
            if p['gid'] == g['id']:
                day['players'][pid] = p


def add_results(day, cache, sb):
    """Marcadores finales y estadística real de cada jugador (para calificar picks y medir el modelo)."""
    fresh = {g['id']: g for g in parse_games(sb or {})}
    for i, g in enumerate(day['games']):
        f = fresh.get(g['id'])
        if f:
            g.update({k: f[k] for k in ('state', 'detail')})
            g['home']['score'], g['away']['score'] = f['home']['score'], f['away']['score']
    res = day.setdefault('res', {})
    for pid, p in day['players'].items():
        b = cache['boxes'].get(p['gid'])
        if not b or p['team'] not in b['t']:
            continue
        r = b['t'][p['team']]['p'].get(pid)
        res[pid] = [round(r[0], 1)] + [int(v) for v in r[1:R_TOV + 1]] if r else 0


def main():
    today = sys.argv[sys.argv.index('--date') + 1] if '--date' in sys.argv else datetime.now(ET).strftime('%Y%m%d')
    cache, sb_today = update_boxes(today)
    inj = load_injuries()
    ddir = os.path.join(DATA, 'd')
    os.makedirs(ddir, exist_ok=True)
    dt = datetime.strptime(today, '%Y%m%d')
    back = int(sys.argv[sys.argv.index('--backfill') + 1]) if '--backfill' in sys.argv else 1
    dates = [(dt + timedelta(days=k)).strftime('%Y%m%d') for k in range(-back, 2)]
    for date in dates:
        path = os.path.join(ddir, date + '.json')
        sb = sb_today if date == today else get(f'{SITE}/scoreboard?dates={date}')
        if date < today and os.path.exists(path):
            # día pasado ya generado: se conservan las proyecciones de antes del partido y solo se agregan resultados
            with open(path) as f:
                day = json.load(f)
        else:
            day = build_day(date, cache, inj, sb)
            if day is None:
                continue
            freeze_started(day, path)
            if date < today:
                day['late'] = True  # generado después de jugarse (sin datos posteriores, pero con lesiones de hoy)
        if date < today:
            add_results(day, cache, sb)
        with open(path, 'w') as f:
            json.dump(day, f, separators=(',', ':'), ensure_ascii=False)
        if date == today:
            with open(OUT, 'w') as f:
                json.dump(day, f, separators=(',', ':'), ensure_ascii=False)
        nprops = sum(len(p['lines']) for p in day['players'].values())
        print(f'{date}: {len(day["games"])} partidos, {len(day["players"])} jugadores, {nprops} props, {len(day.get("res", {}))} resultados', file=sys.stderr)
    with open(os.path.join(DATA, 'rendimiento.json'), 'w') as f:
        json.dump(performance(ddir), f, separators=(',', ':'))
    # índice de fechas (se guardan 45 días)
    files = sorted(f[:-5] for f in os.listdir(ddir) if f.endswith('.json'))
    for old in files[:-45]:
        os.remove(os.path.join(ddir, old + '.json'))
    idx = []
    for d in files[-45:]:
        with open(os.path.join(ddir, d + '.json')) as f:
            j = json.load(f)
        idx.append({'d': d, 'g': len(j['games']), 'r': bool(j.get('res'))})
    with open(os.path.join(DATA, 'fechas.json'), 'w') as f:
        json.dump({'hoy': today, 'updated': datetime.now(ET).strftime('%Y-%m-%d %H:%M'), 'dias': idx}, f, separators=(',', ':'))


if __name__ == '__main__':
    main()
