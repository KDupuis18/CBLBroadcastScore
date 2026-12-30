"""Headshots with the background removed, all 1000x1000 and filled by the player, made on this PC so there is no account, cost or limit.

Two free models vote on each photo (from the rembg project, downloaded once): one finds the main subject,
the other finds people. Together they keep white jerseys that either one alone can lose on a pale background.
"""
import hashlib
import io
import os
import queue
import re
import threading
import time

import requests

import disk

MODEL_URL = 'https://github.com/danielgatis/rembg/releases/download/v0.0.0/'
MODELS = {
    'silueta.onnx': '75da6c8d2f8096ec743d071951be73b4a8bc7b3e51d9a6625d63644f90ffeedb',
    'u2net_human_seg.onnx': '01eb6a29a5c4d8edb30b56adad9bb3a2a0535338e480724a213e0acfd2d1c73c',
}
SIZE = 320                  # what both models take
MAX_SIDE = 2400
BOX = 1000                  # finished pictures are this many pixels each way
ACTION = 1500               # an action photo's longest side
HEADROOM = 0.03             # space above the hat
THREADS = 2                 # leave the rest of the PC to vMix
RETRY_SECONDS = 300
IDLE_SECONDS = 60           # then free the memory the models use


class Headshots:
    def __init__(self, root):
        self.root = root
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._waiting = {}          # finished file -> when it may be tried again
        self._sessions = None
        self._worker = None
        self.message = ''

    def ready(self, source, name='', whole=False):
        """The finished picture for a web address or a file, or the original until it is done. whole keeps all of the player, for an action photo."""
        if not source:
            return ''
        web = source.startswith(('http://', 'https://'))
        try:
            version = '' if web else str(os.path.getmtime(source))
        except OSError:
            return source
        label = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'player'
        digest = hashlib.sha1((source + version).encode()).hexdigest()[:10]
        done = os.path.join(self.root, f'{label}-{digest}-{"action" if whole else BOX}.png')
        if os.path.isfile(done):
            return done
        with self._lock:
            if time.time() >= self._waiting.get(done, 0):
                self._waiting[done] = float('inf')
                self._queue.put((source, done))
                if not (self._worker and self._worker.is_alive()):
                    self._worker = threading.Thread(target=self._run, daemon=True)
                    self._worker.start()
        return source

    def status(self):
        try:
            finished = sum(f.endswith((f'-{BOX}.png', '-action.png')) for f in os.listdir(self.root))
        except OSError:
            finished = 0
        with self._lock:
            working = sum(t == float('inf') for t in self._waiting.values())
        return {'finished': finished, 'working': working, 'message': self.message}

    def _run(self):
        while True:
            try:
                source, done = self._queue.get(timeout=IDLE_SECONDS)
            except queue.Empty:
                self._sessions = None
                source, done = self._queue.get()
            try:
                self._make(source, done)
                with self._lock:
                    self._waiting.pop(done, None)
                self.message = ''
            except Exception as e:
                with self._lock:
                    self._waiting[done] = time.time() + RETRY_SECONDS
                missing = isinstance(e, ImportError)
                self.message = ('Background removal is not installed. Run: python -m pip install onnxruntime numpy pillow (if it can’t be found, this PC needs Python 3.14 or older)' if missing
                                else 'Some photos could not be prepared. Trying again in a few minutes.')
                print(f'[Headshots] {os.path.basename(done)}: {type(e).__name__}: {e}')

    def _make(self, source, done):
        from PIL import Image, ImageOps
        if source.startswith(('http://', 'https://')):
            reply = requests.get(source, timeout=20)
            reply.raise_for_status()
            data = reply.content
        else:
            with open(source, 'rb') as f:
                data = f.read()
        photo = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert('RGBA')
        photo.thumbnail((MAX_SIDE, MAX_SIDE))
        if not self._already_clear(photo):
            photo = photo.convert('RGB')
            photo.putalpha(self._player(photo) if done.endswith('-action.png') else self._person(photo))
        photo = self._trim(photo) if done.endswith('-action.png') else self._fill_box(photo)
        os.makedirs(self.root, exist_ok=True)
        part = done + '.part'
        photo.save(part, 'PNG')
        disk.swap_in(part, done)       # vMix never sees half a file

    @staticmethod
    def _already_clear(photo):
        see_through = sum(photo.getchannel('A').histogram()[:20])
        return see_through > 0.05 * photo.width * photo.height

    @staticmethod
    def _trim(photo):
        """All of the player and nothing around them."""
        box = photo.getchannel('A').point(lambda a: 255 if a > 100 else 0).getbbox()
        if not box:
            raise ValueError('no player found in the photo')
        photo = photo.crop(box)
        photo.thumbnail((ACTION, ACTION))
        return photo

    @staticmethod
    def _fill_box(photo):
        """The largest square that fits on the player, from just above the hat and centred on the head.
        A wide photo loses some shoulder and a tall one some jersey."""
        import numpy as np
        from PIL import Image
        solid = np.asarray(photo.getchannel('A')) > 128
        # Ignore specks: a row or column counts once 1% of it is the player
        rows = np.flatnonzero(solid.mean(axis=1) > 0.01)
        columns = np.flatnonzero(solid.mean(axis=0) > 0.01)
        if not len(rows) or not len(columns):
            raise ValueError('no player found in the photo')
        top, bottom, left, right = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
        side = min((bottom - top) / (1 - HEADROOM), right - left)
        head = solid[top:top + max(1, int(side * 0.4))].sum(axis=0)
        centre = (head * np.arange(len(head))).sum() / head.sum()
        x = min(max(centre - side / 2, left), right - side)
        y = top - side * HEADROOM
        # Blank space for the headroom when the hat touches the top of the photo
        pad = int(side * HEADROOM) + 2
        roomy = Image.new('RGBA', (photo.width, photo.height + pad))
        roomy.paste(photo, (0, pad))
        return roomy.resize((BOX, BOX), Image.LANCZOS, box=(x, max(y + pad, 0), x + side, min(y + pad + side, roomy.height)))

    def _person(self, photo):
        import numpy as np
        return self._mask(np.maximum(*self._look(photo)), photo.size)

    def _player(self, photo):
        """The player in an action photo. They are often small in it, so they are found first and then looked at again up close,
        where the models see far more of the edge."""
        import numpy as np
        from PIL import Image
        found = self._one(self._near(*self._look(photo)))
        rows, columns = np.flatnonzero((found > .4).any(axis=1)), np.flatnonzero((found > .4).any(axis=0))
        if not len(rows):
            raise ValueError('no player found in the photo')
        across, down, room = photo.width / SIZE, photo.height / SIZE, .08 * max(photo.width * len(columns), photo.height * len(rows)) / SIZE
        box = (max(0, int(columns[0] * across - room)), max(0, int(rows[0] * down - room)),
               min(photo.width, int((columns[-1] + 1) * across + room)), min(photo.height, int((rows[-1] + 1) * down + room)))
        close = self._one(self._near(*self._look(photo.crop(box))))
        close = np.clip((close - .35) / .5, 0, 1)                       # no glow of the background around them
        out = Image.new('L', photo.size)
        out.paste(self._mask(close, (box[2] - box[0], box[3] - box[1])), box[:2])
        return out

    @staticmethod
    def _mask(found, size):
        from PIL import Image
        return Image.fromarray((found * 255).astype('uint8')).resize(size, Image.LANCZOS)

    def _look(self, photo):
        """What each model makes of a photo, the main subject and then the people."""
        import numpy as np
        from PIL import Image
        small = np.asarray(photo.resize((SIZE, SIZE), Image.LANCZOS), np.float32)
        small = (small / max(small.max(), 1) - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
        small = small.transpose(2, 0, 1)[None].astype(np.float32)
        masks = []
        for session in self._load():
            mask = session.run(None, {session.get_inputs()[0].name: small})[0][0, 0]
            mask = (mask - mask.min()) / max(float(mask.max() - mask.min()), 1e-6)
            masks.append(np.clip((mask - 0.1) / 0.8, 0, 1))
        return masks

    @staticmethod
    def _one(found):
        """Only the biggest thing in the mask, with what is right beside it: not the ball, or a fielder in the distance."""
        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter
        blobs, best = Image.fromarray(((found > .4) * 255).astype('uint8')).filter(ImageFilter.MaxFilter(7)), None
        for _ in range(50):
            left = np.argwhere(np.asarray(blobs) == 255)
            if not len(left):
                break
            ImageDraw.floodfill(blobs, (int(left[0][1]), int(left[0][0])), 128)
            blob = np.asarray(blobs) == 128
            if best is None or (blob & (found > .4)).sum() > (best & (found > .4)).sum():
                best = blob
            blobs = Image.fromarray(np.where(blob, 0, np.asarray(blobs)).astype('uint8')).copy()        # one that can be drawn on
        return found if best is None else found * best

    @staticmethod
    def _near(subject, person):
        """Both masks of an action photo together. A bat or a glove stays. When the main subject is much more than the person,
        it has taken in the field or the crowd, and only what is close to them stays."""
        import numpy as np
        from PIL import Image, ImageFilter
        if (person > .5).mean() < .005 or (subject > .5).sum() <= 1.35 * (person > .5).sum():
            return np.maximum(subject, person)
        close = Image.fromarray(((person > .5) * 255).astype('uint8')).filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(2))
        return np.maximum(person, subject * (np.asarray(close, np.float32) / 255))

    def _load(self):
        if not self._sessions:
            # It sends usage statistics to Microsoft unless this is set before it loads. Its own off switch isn't enough by itself
            os.environ['ORT_DISABLE_TELEMETRY'] = '1'
            import onnxruntime
            onnxruntime.disable_telemetry_events()
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = THREADS
            self._sessions = [onnxruntime.InferenceSession(self._model(name), options, providers=['CPUExecutionProvider'])
                              for name in MODELS]
        return self._sessions

    def _model(self, name):
        folder = os.path.join(self.root, 'models')
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
        self.message = 'Downloading the background remover (220 MB, first time only)'
        os.makedirs(folder, exist_ok=True)
        digest = hashlib.sha256()
        with requests.get(MODEL_URL + name, stream=True, timeout=30) as reply:
            reply.raise_for_status()
            with open(path + '.part', 'wb') as f:
                for chunk in reply.iter_content(1 << 20):
                    digest.update(chunk)
                    f.write(chunk)
        if digest.hexdigest() != MODELS[name]:
            raise ValueError(f'{name} did not download correctly')
        disk.swap_in(path + '.part', path)
        return path
