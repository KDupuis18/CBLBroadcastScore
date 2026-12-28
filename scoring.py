"""How each run scored, for the scoring summary.

Each entry is one trip to the plate, or one run nobody is credited with. A runner waved home after a hit
joins the hit's entry, so a double that clears the bases is one line and not three.
"""
from live_stats import AB_RESULTS, NON_AB_RESULTS

OUTCOMES = AB_RESULTS + NON_AB_RESULTS
MOST = 16                       # lines that fit on the graphic


def add(log, side, inning, top, runs, score, batter='', turn=0, result='', runner='', how=''):
    """Put runs in the log. With a batter they are from that trip to the plate. Without one, `how` says what happened."""
    last = log[-1] if log else None
    same = last and (last['side'], last['inning']) == (side, inning) and (
        (last['batter'], last['turn']) == (batter, turn) if batter else not last['batter'] and last['how'] == how == 'manual')
    if same:
        last['runs'] += runs
        last['score'] = dict(score)
    else:
        log.append({'side': side, 'inning': inning, 'top': top, 'runs': runs, 'score': dict(score),
                    'batter': batter, 'turn': turn, 'result': result, 'runner': runner, 'how': how})


def take_off(log, side, runs, score):
    """The score was lowered by hand: the latest runs of that team go first."""
    for e in reversed(log):
        if runs < 1:
            break
        if e['side'] == side:
            gone = min(runs, e['runs'])
            e['runs'] -= gone
            e['score'] = {**e['score'], side: e['score'][side] - gone}
            runs -= gone
    log[:] = [e for e in log if e['runs'] > 0]


def follow(player):
    """Keep each trip's result in order. The CBL only sends totals, so what went up since the last look is the trip that just ended.
    Two that arrive together can't be told apart, and are left as unknown."""
    counts = {r: player['game_stats'].get(r) or 0 for r in OUTCOMES}
    trips, seen = player.get('plate_appearances') or 0, player.get('trips') or {'counts': {}, 'log': []}
    log, up, down = list(seen['log']), [], []
    for r in OUTCOMES:
        n = counts[r] - (seen['counts'].get(r) or 0)
        up += [r] * n
        down += [r] * -n
    more = trips - len(log)
    if more > 0:
        log += up if more == len(up) == 1 and not down else [''] * more
    elif more < 0:
        log = log[:trips]
    elif len(up) == 1 and log:                      # a ruling changed, or the kind of out came in late
        at = next((i for i in range(len(log) - 1, -1, -1) if log[i] == (down[0] if down else '')), None)
        if at is not None:
            log[at] = up[0]
    player['trips'] = {'counts': counts, 'log': log}


def words(result, runs):
    """'2-run double'"""
    many = 'run scores' if runs == 1 else f'{runs} runs score'
    if result == 'HR':
        return {1: 'Solo home run', 4: 'Grand slam'}.get(runs, f'{runs}-run home run')
    plain = {'1B': 'single', '2B': 'double', '3B': 'triple', 'GO': 'groundout', 'FO': 'fly out', 'FC': "fielder's choice"}.get(result)
    if plain:
        return f"{'RBI' if runs == 1 else f'{runs}-run'} {plain}"
    if result in ('BB', 'HBP') and runs == 1:
        return 'Bases-loaded walk' if result == 'BB' else 'Hit by pitch, run scores'
    known = {'SF': 'Sacrifice fly', 'SAC': 'Sacrifice', 'BB': 'Walk', 'HBP': 'Hit by pitch', 'GIDP': 'Double play', 'ROE': 'Reaches on an error', 'K': 'Strikeout'}.get(result)
    if known:
        return known if result in ('SF', 'SAC') and runs == 1 else f'{known}, {many}'
    return 'Brings in a run' if runs == 1 else f'Brings in {runs}'


def fit(plays, most=MOST):
    """The plays as groups to draw, one each. In a wild game the busiest half innings share a line until they all fit."""
    groups = [[p] for p in plays]
    half = lambda g: (g[0]['inning'], g[0]['top'])
    while len(groups) > most:
        sizes = {}
        for g in groups:
            sizes[half(g)] = sizes.get(half(g), 0) + 1
        busy = max(sizes, key=sizes.get)
        if sizes[busy] < 2:
            return groups[-most:]
        at = next(i for i, g in enumerate(groups) if half(g) == busy)
        groups[at:at + sizes[busy]] = [[p for g in groups[at:at + sizes[busy]] for p in g]]
    return groups
