"""Read a photographed lineup card with Google Gemini (free) or the Claude API.

The result is only ever a draft: the setup page shows it for correction before
anything reaches the scoreboard.
"""
import base64
import difflib
import json
from typing import List

import requests

MODEL = 'claude-opus-5-6'
# Google keeps these names pointed at its current models, so they outlast any one version.
# The second is tried when the first is busy or its free allowance for the day is used up.
GEMINI_MODELS = ('gemini-flash-latest', 'gemini-flash-lite-latest')
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent'
MEDIA_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}

# CBL cards give positions as scorekeeping numbers
POSITION_NUMBERS = dict(zip('123456789', ('P', 'C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF')))


class LineupPhotoError(Exception):
    """Message is written for the operator."""


def _prompt(team_name, opponent, roster):
    text = (
        "This is a photo of a baseball lineup card, printed or handwritten.\n"
        f"Transcribe the starting batting order for: {team_name or 'the team shown'}."
    )
    if opponent:
        text += (f" The opponent is {opponent}. If both lineups are visible, return only "
                 f"the one for {team_name}.")
    text += (
        "\nReturn the nine starters in batting order, not substitutes or bench players. "
        "Use position abbreviations (P, C, 1B, 2B, 3B, SS, LF, CF, RF, DH). "
        "Positions written as numbers mean 1=P, 2=C, 3=1B, 4=2B, 5=3B, 6=SS, 7=LF, 8=CF, 9=RF. "
        "Return the starting pitcher separately, even if they do not bat.\n"
        "Cards are often corrected by hand. Ignore any name, number or position that is crossed "
        "out or scribbled over, and use what replaced it, which may be squeezed above, below or "
        "beside it, sometimes in different ink. Each batting slot has exactly one current player "
        "and one current position. When a player was written in as a replacement, the number left "
        "in that slot may belong to the player who was crossed out: if the replacement is also "
        "listed under 'Also Eligible', use the number from there. "
        "Each fielding position should appear only once, so use that to settle an unclear "
        "correction, and say so in 'unsure'. Mention every slot that had a correction in 'unsure'.\n"
        "Use an empty string for anything you cannot read; do not guess. "
        "List anything uncertain in 'unsure' in a few words each."
    )
    if roster:
        text += ("\nPlayers known to be on this roster, to help with unclear handwriting "
                 "(the card may include others): " + ', '.join(roster[:80]))
    return text


def read_lineup(image_bytes, media_type, team_name='', opponent='', roster=(), api_key='',
                client=None, gemini_key=''):
    """Return {'batters': [...], 'pitcher': {...}, 'unsure': [...]}. Gemini is used when it has a key."""
    if media_type not in MEDIA_TYPES:
        raise LineupPhotoError('Use a JPG, PNG or WEBP photo.')
    roster = list(roster)
    prompt = _prompt(team_name, opponent, roster)
    if gemini_key:
        return _tidy(_ask_gemini(image_bytes, media_type, prompt, gemini_key), roster)
    return _tidy(_ask_claude(image_bytes, media_type, prompt, api_key, client), roster)


def _ask_gemini(image_bytes, media_type, prompt, key):
    text = {'type': 'STRING'}
    fields = lambda **props: {'type': 'OBJECT', 'properties': props, 'required': list(props), 'propertyOrdering': list(props)}
    body = {
        'contents': [{'role': 'user', 'parts': [
            {'inlineData': {'mimeType': media_type, 'data': base64.standard_b64encode(image_bytes).decode('ascii')}},
            {'text': prompt}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': fields(
            batters={'type': 'ARRAY', 'items': fields(name=text, number=text, position=text)},
            starting_pitcher=fields(name=text, number=text),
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
        return {'batters': [word(b, 'name', 'number', 'position') for b in read['batters']],
                'starting_pitcher': word(read.get('starting_pitcher') or {}, 'name', 'number'),
                'unsure': [str(u) for u in read.get('unsure') or []]}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise LineupPhotoError('The photo could not be turned into a lineup. Try a clearer photo.')


def _ask_claude(image_bytes, media_type, prompt, api_key, client):
    try:
        import anthropic
        from pydantic import BaseModel, ValidationError
    except ImportError:
        raise LineupPhotoError('Photo reading needs one more package on this PC: '
                               'pip install anthropic')

    class Batter(BaseModel):
        name: str
        number: str
        position: str

    class Pitcher(BaseModel):
        name: str
        number: str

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


def _tidy(card, roster):
    """Match what was read to the roster, and point out anything that can't be right."""
    if not any(b['name'].strip() for b in card['batters']):
        raise LineupPhotoError('No names could be read. Try a closer, brighter photo.')

    batters = [_match(b, roster) for b in card['batters'][:9]]
    for b in batters:
        position = b['position'].strip().upper()
        b['position'] = POSITION_NUMBERS.get(position, position)
    batters += [{'name': '', 'number': '', 'position': '', 'matched': False}] * (9 - len(batters))
    return {'batters': batters,
            'pitcher': _match(card['starting_pitcher'], roster),
            'unsure': card['unsure'] + _conflicts(batters)}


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
    by_lower = {r.lower(): r for r in roster}
    found = None
    if read.lower() in by_lower:
        found = by_lower[read.lower()]
    else:
        parts = read.replace('.', ' ').replace(',', ' ').lower().split()
        for last, first in ((parts[-1], parts[0]), (parts[0], parts[-1])):
            same = [r for r in roster if r.lower().split()[-1] == last
                    and (len(parts) == 1 or r.lower().startswith(first[0]))]
            if len(same) == 1:
                found = same[0]
                break
        if not found:
            close = difflib.get_close_matches(read.lower(), list(by_lower), n=1, cutoff=0.82)
            found = by_lower[close[0]] if close else None
    if found:
        player['matched'] = True
        if found != read:
            player['read_as'] = read
            player['name'] = found
    return player
