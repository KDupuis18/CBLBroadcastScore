"""Read a photographed lineup card with Google Gemini (free) or the Claude API.

The result is only ever a draft: the setup page shows it for correction before
anything reaches the scoreboard.
"""
import base64
import difflib
import json
from typing import List

import requests

from live_stats import bare, plain, split_name

MODEL = 'claude-opus-5-6'
# Google keeps these names pointed at its current models, so they outlast any one version.
# The light one reads real cards well in a few seconds and is rarely busy. The other is tried when
# it is, or when its free allowance for the day is used up.
GEMINI_MODELS = ('gemini-flash-lite-latest', 'gemini-flash-latest')
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent'
MEDIA_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}

# CBL cards give positions as scorekeeping numbers
POSITION_NUMBERS = dict(zip('123456789', ('P', 'C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF')))


class LineupPhotoError(Exception):
    """Message is written for the operator."""


def _prompt(team_name, opponent, roster):
    text = f"This is a photo of a baseball lineup card. Transcribe the starting batting order for {team_name or 'the team shown'}."
    if opponent:
        text += f" The opponent is {opponent}. If both lineups are visible, return only the one for {team_name}."
    text += """

Most cards are laid out like this: the left half has ten ruled rows, 1 to 9 and then SP (starting pitcher). Each row is one player: jersey number in the '#' column, name in the 'ORIGINAL' column, position in the 'POS' column. The name often takes two lines, first name above and last name below, and tall handwriting can spill over the line below it. Both lines belong to the same row, so never pair a last name with the first name from the next row. The right half ('ALSO ELIGIBLE' and 'COACHING STAFF') is not the lineup.

Go row by row. For each row:
- written: the name exactly as the letters look, first name then last name, even if it is not a name you know.
- number: the digits in that row's '#' cell. Read them from the card, never from the list of players.
- position: from that row's POS cell. Numbers mean 1=P, 2=C, 3=1B, 4=2B, 5=3B, 6=SS, 7=LF, 8=CF, 9=RF; give the abbreviation. DH stays DH. A small number in brackets beside a name is a note, not a position.
- name: the player's name. If one player on the list clearly fits the written letters, use that spelling. If none does, repeat what is written. The list can be out of date, so a player who is not on it is normal; never pick someone only because they are on it.
Return the starting pitcher separately, even if they do not bat.

Cards are often corrected by hand. Ignore anything crossed out or scribbled over and use what replaced it, which may be squeezed in above, below, beside it or in the CHANGE column. If a replacement player is also listed under ALSO ELIGIBLE, the number there is theirs. Each position appears only once, so use that to settle an unclear one.
Use an empty string for anything you cannot read. In 'unsure', list in a few words each row you had to guess at or that was corrected."""
    if roster:
        text += '\n\nPlayers known to be on the team: ' + ', '.join(roster[:80])
    return text


def read_lineup(image_bytes, media_type, team_name='', opponent='', roster=(), api_key='',
                client=None, gemini_key='', numbers=None):
    """Return {'batters': [...], 'pitcher': {...}, 'unsure': [...]}. Gemini is used when it has a key.
    numbers is {name: jersey number} for the roster, to point out any that don't agree."""
    if media_type not in MEDIA_TYPES:
        raise LineupPhotoError('Use a JPG, PNG or WEBP photo.')
    roster = list(roster)
    prompt = _prompt(team_name, opponent, roster)
    if gemini_key:
        return _tidy(_ask_gemini(image_bytes, media_type, prompt, gemini_key), roster, numbers or {})
    return _tidy(_ask_claude(image_bytes, media_type, prompt, api_key, client), roster, numbers or {})


def _ask_gemini(image_bytes, media_type, prompt, key):
    text = {'type': 'STRING'}
    fields = lambda **props: {'type': 'OBJECT', 'properties': props, 'required': list(props), 'propertyOrdering': list(props)}
    body = {
        'contents': [{'role': 'user', 'parts': [
            {'inlineData': {'mimeType': media_type, 'data': base64.standard_b64encode(image_bytes).decode('ascii')}},
            {'text': prompt}]}],
        'generationConfig': {'thinkingConfig': {'thinkingLevel': 'MEDIUM'}, 'responseMimeType': 'application/json', 'responseSchema': fields(
            batters={'type': 'ARRAY', 'items': fields(written=text, number=text, position=text, name=text)},
            starting_pitcher=fields(written=text, number=text, name=text),
            unsure={'type': 'ARRAY', 'items': text})},
    }
    reply = None
    for model in GEMINI_MODELS:
        try:
            reply = requests.post(GEMINI_URL.format(model), json=body, headers={'x-goog-api-key': key}, timeout=(10, 30))
        except requests.ReadTimeout:        # when it is busy it can hang rather than say so
            continue
        except (requests.RequestException, UnicodeError, ValueError):
            raise LineupPhotoError('Could not reach the photo reader. Check the internet connection.')
        if reply.status_code not in (404, 429, 500, 503):
            break
    if reply is None or reply.status_code in (500, 503):
        raise LineupPhotoError("Google's photo reader is busy. Try again in a minute.")
    if reply.status_code == 429:
        raise LineupPhotoError("Google's free limit has been reached. Wait a minute and try again. If it still says this, it resets overnight.")
    if reply.status_code in (401, 403) or reply.status_code == 400 and 'API_KEY_INVALID' in reply.text:
        raise LineupPhotoError('The Google Gemini key was not accepted. Check it in Settings.')
    if reply.status_code != 200:
        raise LineupPhotoError(f'The photo reader returned an error ({reply.status_code}).')
    try:
        answer = reply.json()['candidates'][0]
        if answer.get('finishReason') != 'STOP':
            raise ValueError
        read = json.loads(''.join(p.get('text', '') for p in answer['content']['parts'] if not p.get('thought')))
        word = lambda row, *names: {n: str(row.get(n) or '') for n in names}
        return {'batters': [word(b, 'written', 'name', 'number', 'position') for b in read['batters']],
                'starting_pitcher': word(read.get('starting_pitcher') or {}, 'written', 'name', 'number'),
                'unsure': [str(u) for u in read.get('unsure') or []]}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise LineupPhotoError('The photo could not be turned into a lineup. Try a clearer photo.')


def _ask_claude(image_bytes, media_type, prompt, api_key, client):
    try:
        import anthropic
        from pydantic import BaseModel, ValidationError
    except ImportError:
        raise LineupPhotoError('Photo reading needs one more package on this PC: '
                               'python -m pip install anthropic')

    class Batter(BaseModel):
        written: str = ''
        number: str
        position: str
        name: str

    class Pitcher(BaseModel):
        written: str = ''
        number: str
        name: str

    class Lineup(BaseModel):
        batters: List[Batter]
        starting_pitcher: Pitcher
        unsure: List[str]

    try:
        if client is None:
            client = anthropic.Anthropic(api_key=api_key or None, timeout=90.0, max_retries=1)
        response = client.beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            betas=['server-side-fallback-2026-07-01'],
            fallbacks='default',
            output_config={'effort': 'medium'},
            output_format=Lineup,
            messages=[{'role': 'user', 'content': [
                {'type': 'image', 'source': {
                    'type': 'base64', 'media_type': media_type,
                    'data': base64.standard_b64encode(image_bytes).decode('ascii')}},
                {'type': 'text', 'text': prompt},
            ]}],
        )
    except anthropic.AuthenticationError:
        raise LineupPhotoError('The Anthropic API key was not accepted. Check it in Settings.')
    except anthropic.RateLimitError:
        raise LineupPhotoError('The photo reader is busy or out of credit. Try again shortly.')
    except anthropic.APIStatusError as e:
        raise LineupPhotoError(f'The photo reader returned an error ({e.status_code}).')
    except anthropic.APIConnectionError:
        raise LineupPhotoError('Could not reach the photo reader. Check the internet connection.')
    except (ValidationError, ValueError):
        raise LineupPhotoError('The photo could not be turned into a lineup. Try a clearer photo.')
    except anthropic.AnthropicError:
        raise LineupPhotoError('Add a free Google Gemini key in Settings to read lineups from photos.')

    if response.stop_reason != 'end_turn' or response.parsed_output is None:
        raise LineupPhotoError('The photo could not be turned into a lineup. Try a clearer photo.')
    return response.parsed_output.model_dump()


def _tidy(card, roster, numbers):
    """Match what was read to the roster, and point out anything that can't be right."""
    people = [*card['batters'][:9], card['starting_pitcher']]
    for p in people:
        p['name'] = _supported(p.pop('written', ''), p['name'])
    if not any(b['name'].strip() for b in card['batters']):
        raise LineupPhotoError('No names could be read. Try a closer, brighter photo.')

    batters = [_match(b, roster) for b in card['batters'][:9]]
    for b in batters:
        position = b['position'].strip().upper()
        b['position'] = POSITION_NUMBERS.get(position, position)
    batters += [{'name': '', 'number': '', 'position': '', 'matched': False}] * (9 - len(batters))
    pitcher = _match(card['starting_pitcher'], roster)
    found = _conflicts(batters)
    for p in [*batters, pitcher]:
        known = str(numbers.get(p['name'], ''))
        if p['matched'] and p['number'] and known and known != p['number']:
            found.append(f"{p['name']} is #{p['number']} on the card but #{known} on the CBL roster")
    return {'batters': batters, 'pitcher': pitcher, 'unsure': card['unsure'] + found}


def _supported(written, name):
    """The name offered, or what is on the card when the letters don't back it up. A reader given a
    roster will otherwise turn messy writing into whoever on it looks closest."""
    written = ' '.join(written.split())
    if not written:
        return name
    if written.isupper():
        written = written.title()
    was, now = (n.replace('.', '').lower().split() for n in (written, name))
    if (now and was and now[0][0] == was[0][0]
            and difflib.SequenceMatcher(None, was[-1], now[-1]).ratio() >= 0.65):
        return name
    return written


def _conflicts(batters):
    """Things that cannot be right on a real card, usually a misread correction."""
    found = []
    for field, what in (('name', 'listed twice'), ('number', 'worn by two players'),
                        ('position', 'played by two players')):
        values = [b[field] for b in batters if b[field]]
        for v in dict.fromkeys(values):
            if values.count(v) > 1:
                found.append(f"{'#' if field == 'number' else ''}{v} {what}")
    return found


def _match(player, roster):
    """Swap in the roster spelling when it is clearly the same player.

    Stats are looked up by full name, so "J. Smith" has to become "Jordan Smith".
    """
    read = player['name'].strip()
    player['name'] = read
    player['matched'] = False
    if not read:
        return player
    by_name = {plain(r): r for r in roster}
    found = by_name.get(plain(read))
    if not found:
        parts = bare(read).split() or ['']
        same_last = [r for r in roster if plain(split_name(r)[1]) == plain(read)]          # just "De La Rosa"
        same_initial = [[r for r in roster if bare(r).split()[-1:] == [last] and (len(parts) == 1 or plain(r)[:1] == first[0])]
                        for last, first in ((parts[-1], parts[0]), (parts[0], parts[-1]))]
        fits = [same_last, *same_initial]
        found = next((same[0] for same in fits if len(same) == 1), None)
        # With two T. Smiths on the roster it is left for a person to pick
        initial_only = len(parts) == 1 or min(len(parts[0]), len(parts[-1])) == 1
        if not found and not same_last and not (initial_only and any(fits)):
            close = difflib.get_close_matches(plain(read), list(by_name), n=1, cutoff=0.82)
            found = by_name[close[0]] if close else None
    if found:
        player['matched'] = True
        if found != read:
            player['read_as'] = read
            player['name'] = found
    return player
