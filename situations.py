"""How each batter does with the bases loaded, or with runners in scoring position.

The CBL doesn't add this up, but each finished game says who was on base for every plate appearance. The games are read
once in the background and only the sums are kept, in a file, so nothing that asks ever waits on the network.
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import cbl_feed
from live_stats import plain

HITS = {'single', 'bunt_single', 'double', 'ground_rule_double', 'triple', 'home_run'}
NOT_AT_BATS = {'walk', 'intentional_walk', 'hit_by_pitch', 'sacrifice_fly', 'sacrifice_bunt', 'catcher_interference'}
LOOK_AGAIN = 3 * 3600       # seconds until new finished games are looked for
RETRY = 120


def add_up(game):
    """{batter: {'full' or 'risp': [at-bats, hits, home runs, RBI]}} for one game's file."""
    snapshot = game.get('snapshot') or {}
    names = {p.get('id'): cbl_feed.career_name(p.get('name')) for side in ('awayTeam', 'homeTeam') for p in (snapshot.get(side) or {}).get('roster') or []}
    out = {}
    for event in (snapshot.get('liveGame') or {}).get('events') or []:
        play = event.get('data') or {}
        on, name = play.get('baseRunnersBeforePlay'), names.get(play.get('batterId'))
        if play.get('type') != 'at_bat_complete' or not on or not name:
            continue
        kinds = [k for k, there in (('full', on.get('first') and on.get('second') and on.get('third')), ('risp', on.get('second') or on.get('third'))) if there]
        result = play.get('outcome')
        for kind in kinds:
            line = out.setdefault(name, {}).setdefault(kind, [0, 0, 0, 0])
            for i, n in enumerate((result not in NOT_AT_BATS, result in HITS, result == 'home_run', play.get('rbiCount') or 0)):
                line[i] += int(n)
    return out


class Situations:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._due, self._ready, self._busy = {}, set(), False      # (year, team) -> when to look again
        try:
            with open(path, encoding='utf-8') as f:
                self.games = {str(k): v for k, v in json.load(f).items()}      # game id -> its sums
        except (OSError, ValueError, AttributeError):
            self.games = {}

    def line(self, name, team, kind, year):
        """[at-bats, hits, home runs, RBI] this regular season, or None until every one of the team's games is in."""
        self._look(str(year), team)
        if (str(year), plain(team)) not in self._ready:
            return None
        key, total = cbl_feed.career_name(name), [0, 0, 0, 0]
        for game_id, players in list(self.games.items()):
            if f'-{year}-' in game_id and key in players:
                total = [a + b for a, b in zip(total, players[key].get(kind) or [0, 0, 0, 0])]
        return total

    def _look(self, year, team):
        with self._lock:
            if self._busy or time.time() < self._due.get((year, team), 0):
                return
            self._busy = True
            self._due[year, team] = time.time() + RETRY
        threading.Thread(target=self._load, args=(year, team), daemon=True).start()

    def _load(self, year, team):
        try:
            ids = [g['publicGameId'] for g in cbl_feed.league('feed/game-ids', 'ids', seasonYear=year, **{'from': f'{year}-04-01', 'to': f'{year}-12-31'})
                   if g.get('status') == 'completed' and g.get('eventType') == 'regular_game' and g.get('publicGameId')
                   and plain(team) in (plain(g.get('homeTeam')), plain(g.get('awayTeam')))]
            new = [i for i in ids if i not in self.games]
            with ThreadPoolExecutor(3) as pool:
                for game_id, sums in zip(new, pool.map(lambda i: add_up(cbl_feed.game_file(i)), new)):
                    self.games[game_id] = sums
            self._ready.add((year, plain(team)))
            self._due[year, team] = time.time() + LOOK_AGAIN
            if new:
                with open(self.path + '.tmp', 'w', encoding='utf-8') as f:
                    json.dump(self.games, f)
                os.replace(self.path + '.tmp', self.path)
        except Exception as e:              # asked for again in a couple of minutes
            print(f'[Situations] {type(e).__name__}: {e}')
        finally:
            self._busy = False
