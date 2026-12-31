"""The league's replay wipes, one for the CBL and one for each team.

wipes/ holds, for each one:
    <id>.webp   see-through, 30 frames a second. The assets page plays it, and vMix's pictures are made from it
    <id>.webm   the same at 60 frames a second, for OBS and for the on-air pages
    <id>.jpg    how it looks when it covers the screen
and wipes.json, which lists them in order: id, team ('' for the league's), name, about, cut, length, and hold: the frame a break
roll-out stops on, with the logo settled (milliseconds). rollout-full.webm and rollout-short.webm are its sound, with and without a broadcast logo.
"""
import io
import json
import os
import threading
import zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wipes')
_making = threading.Lock()              # one at a time: a frame is 8 MB, and scoring comes first


def all():
    with open(os.path.join(ROOT, 'wipes.json'), encoding='utf-8') as f:
        return json.load(f)


def get(wipe_id):
    return next((w for w in all() if w['id'] == wipe_id), None)


def file(wipe_id, kind):
    """Its path, or ''."""
    path = os.path.join(ROOT, f'{wipe_id}.{kind}')
    return path if kind in ('webp', 'webm', 'jpg') and get(wipe_id) and os.path.isfile(path) else ''


def pictures(wipe):
    """A zip of numbered see-through pictures, which vMix's Image Sequence plays."""
    from PIL import Image
    out = io.BytesIO()
    folder = f"{wipe['name']} wipe"
    with _making, Image.open(file(wipe['id'], 'webp')) as film, zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED) as z:
        for n in range(film.n_frames):
            film.seek(n)
            png = io.BytesIO()
            film.convert('RGBA').save(png, 'PNG', compress_level=1)
            z.writestr(f'{folder}/wipe_{n + 1:03}.png', png.getvalue())
        z.writestr(f'{folder}/Read me.txt', f"{wipe['name']} wipe, 1920 x 1080, 30 frames a second\r\n\r\nIn vMix: Add Input, Image Sequence / Stinger, and choose wipe_001.png.\r\n"
                   f"Duration: {wipe['length']} ms\r\nStinger cut point: {wipe['cut']} ms\r\n")
    out.seek(0)
    return out
