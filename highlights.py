"""Plays worth finding again, as times into the stream and as YouTube chapters."""
SHORTEST = 10               # YouTube ignores every chapter if one is shorter than this
FEWEST = 3                  # and it wants at least this many
INNING_LEAD = 5             # an inning starts this many seconds before its first pitch is pressed


def stamp(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    return f'{hours}:{rest // 60:02d}:{rest % 60:02d}' if hours else f'{rest // 60}:{rest % 60:02d}'


def times(entries, start, lead):
    """Each entry with where it is in the stream. A play is pressed after it happens, so it starts `lead` seconds earlier."""
    out = []
    for e in sorted(entries, key=lambda e: e['at']):
        at = e['at'] - start - (INNING_LEAD if e['kind'] == 'inning' else lead) if start else None
        out.append({**e, 'seconds': at, 'time': stamp(at) if at is not None and at >= 0 else ''})
    return out


def chapters(entries, start, lead, kinds):
    """The lines to paste into the video's description, or [] until there are enough of them."""
    out = [[0, 'Pre-game', 'first']]
    for e in times(entries, start, lead):
        if e['kind'] not in kinds or e['seconds'] is None or e['seconds'] < 0:
            continue
        at, last = int(e['seconds']), out[-1]
        if at - last[0] >= SHORTEST:
            out.append([at, e['text'], e['kind']])
        elif last[2] == 'inning' and e['kind'] != 'inning':
            last[1:] = [f"{last[1]}: {e['text']}", e['kind']]           # a home run on the inning's first pitch
    return [f'{stamp(at)} {text}' for at, text, _ in out] if len(out) >= FEWEST else []
