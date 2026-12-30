"""Runs the scoreboard with an icon by the clock on Windows, or in the menu bar on a Mac, in place of a window.
Hover for the address to type on the iPad, click to open the scoreboard. The two Start Scoreboard files open this.

The scoreboard is a program of its own, so nothing that happens to the icon can stop a game."""
import importlib.util
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser

import updates
from network import PORT, in_use, is_scoreboard, pc_address

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, 'scoreboard.log')
HOLD = 5713             # held on this PC by the icon, so there is only ever one
PARTS = {'flask': 'flask', 'flask_cors': 'flask-cors', 'requests': 'requests', 'pystray': 'pystray', 'PIL': 'pillow'}
WINDOWS, MAC = os.name == 'nt', sys.platform == 'darwin'
WHERE = 'in the menu bar at the top of the screen' if MAC else 'by the clock. If you do not see it, click the ^ there and drag it out'


def python(window):
    """This Python, with or without a window of its own on Windows."""
    folder, name = os.path.split(sys.executable)
    if WINDOWS and name.lower() in ('python.exe', 'pythonw.exe'):
        other = os.path.join(folder, 'python.exe' if window else 'pythonw.exe')
        return other if os.path.exists(other) else sys.executable
    return sys.executable


def run(script, *args, window=False):
    """Start a program that carries on after this one closes. What it says goes in the log."""
    apart = {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {'start_new_session': True}
    with open(LOG, 'a', encoding='utf-8') as log:
        return subprocess.Popen([python(window), '-u', os.path.join(HERE, script), *args], cwd=HERE, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, env={**os.environ, 'PYTHONIOENCODING': 'utf-8', 'SCOREBOARD_ICON': '1'}, **apart)


def hold():
    """A socket while this is the only icon, or None."""
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', HOLD))
        s.listen()
        return s
    except OSError:
        s.close()
        return None


class Scoreboard:
    """The scoreboard itself, and how it is doing: 'starting', 'on', 'stopped' or 'taken' by another program."""
    def __init__(self):
        self.program, self.state, self.new = None, 'stopped', False           # new: it is opening for the first time since an update

    def start(self):
        if in_use(PORT):                # opened some other way, or left running by an icon that was closed
            self.state = 'on' if is_scoreboard(PORT) else 'taken'
            return
        self.program, self.state = run('baseball_scoreboard.py', window=True), 'starting'

    def look(self):
        if self.program and self.program.poll() is not None:
            ended, self.program, self.state = self.program.poll(), None, 'stopped'
            if ended == updates.RESTART:        # it closed itself to open again as the new version
                self.new = updates.just_updated()
                self.start()
            elif self.new:                      # the new version doesn't open here, so the one before it goes back on
                self.new = False
                try:
                    updates.go_back(failed=True)
                    print('[Update] The new version did not open, so the last one is back.')
                    self.start()
                except updates.Failed as e:
                    print(f'[Update] It could not go back: {e}')
        elif self.program:
            self.state = 'on' if self.state == 'on' or in_use(PORT) else 'starting'
            self.new = self.new and self.state != 'on'
        elif self.state != 'taken':
            self.state = 'on' if in_use(PORT) else 'stopped'

    def stop(self):
        if self.program:
            self.program.terminate()
            self.program.wait(10)
        elif number := is_scoreboard(PORT):
            os.kill(number, signal.SIGTERM)
        self.program, self.state, self.new = None, 'stopped', False

    def go_back(self):
        """Put the last version back and open it. Raises updates.Failed."""
        self.stop()
        until = time.time() + 10
        while in_use(PORT) and time.time() < until:         # it takes a moment to let go
            time.sleep(.2)
        try:
            updates.go_back()
        finally:
            self.start()

    def words(self):
        """What hovering says. Windows shows 127 letters at most."""
        address = pc_address()
        if self.state == 'on':
            return f'Scoreboard: http://{address}:{PORT}' if address != 'localhost' else 'Scoreboard is on, but this PC is not on a network'
        if self.state == 'taken':
            return 'Turn off AirPlay Receiver in System Settings, then click here' if MAC else f'Another program is using port {PORT}. Close it, then click here'
        return 'Scoreboard is starting' if self.state == 'starting' else 'Scoreboard has stopped. Click to start it again'


def picture(on, size=128):
    """A baseball on the scoreboard's red, or on grey while it is not running."""
    from PIL import Image, ImageDraw
    big = size * 4
    image = Image.new('RGBA', (big, big))
    draw = ImageDraw.Draw(image)
    at = lambda *box: [round(v * big) for v in box]
    draw.rounded_rectangle(at(0, 0, 1, 1), radius=big * .22, fill='#b3121d' if on else '#6b6f73')
    ball = Image.new('RGBA', (big, big))
    pen = ImageDraw.Draw(ball)
    pen.ellipse(at(.12, .12, .88, .88), fill='white')
    for left in (-.36, .72):
        pen.ellipse(at(left, .18, left + .64, .82), outline='#b3121d' if on else '#6b6f73', width=round(big * .065))
    mask = Image.new('L', (big, big))
    ImageDraw.Draw(mask).ellipse(at(.12, .12, .88, .88), fill=255)
    image.paste(ball, (0, 0), mask)
    return image.resize((size, size), Image.LANCZOS)


def mac_icon(pystray):
    """On a Mac a click would only ever open the menu. This makes it open the scoreboard, and a right click the menu."""
    import io
    import AppKit
    import Foundation

    class Icon(pystray.Icon):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._app.setActivationPolicy_(1)           # no second icon in the Dock
            self._status_item.button().sendActionOn_(1 << 2 | 1 << 4)           # either button, let go

        def _update_menu(self):
            super()._update_menu()
            self._status_item.setMenu_(None)            # it would open on every click

        def __call__(self):
            event = self._app.currentEvent()
            if self._menu_handle and event and (event.type() in (3, 4) or event.modifierFlags() & 1 << 18):         # right, or Control
                button = self._status_item.button()
                self._menu_handle[0].popUpMenuPositioningItem_atLocation_inView_(None, Foundation.NSMakePoint(0, button.bounds().size.height + 4), button)
            else:
                super().__call__()

        def _assert_image(self):
            data = io.BytesIO()
            self._icon.save(data, 'png')
            data = data.getvalue()
            self._icon_image = AppKit.NSImage.alloc().initWithData_(Foundation.NSData.dataWithBytes_length_(data, len(data)))
            self._icon_image.setSize_(Foundation.NSMakeSize(18, 18))            # sharp on a Retina screen
            self._status_item.button().setImage_(self._icon_image)
    return Icon


def show_icon():
    import pystray
    held = hold()
    if not held:
        return
    board, done, busy = Scoreboard(), threading.Event(), threading.Lock()
    Icon, on_main = pystray.Icon, lambda change: change()
    if MAC:
        from PyObjCTools import AppHelper
        Icon, on_main = mac_icon(pystray), AppHelper.callAfter            # a Mac only lets the main thread touch the menu bar
    pictures = {on: picture(on) for on in (True, False)}

    def show():
        words, on = board.words(), board.state in ('on', 'starting')
        def change():
            if icon.title != words:
                icon.title = words
                icon.update_menu()
            if icon.icon is not pictures[on]:
                icon.icon = pictures[on]
        on_main(change)

    def click(*_):
        if board.state == 'on':
            webbrowser.open(f'http://localhost:{PORT}')
        elif board.state != 'starting':
            def again():
                with busy:
                    board.start()
                show()
            threading.Thread(target=again, daemon=True).start()

    def open_log(*_):
        if WINDOWS:
            os.startfile(LOG)
        else:
            subprocess.Popen(['open', LOG] if MAC else ['xdg-open', LOG])

    def go_back(*_):
        def change():
            with busy:
                try:
                    board.go_back()
                    said = f'Going back to version {updates.running()}'
                except updates.Failed as e:
                    said = str(e)
            show()
            icon.notify(said, 'CBL Broadcast Score')
        threading.Thread(target=change, daemon=True).start()

    def leave(*_):
        done.set()
        with busy:
            board.stop()
        icon.stop()

    def watch(icon):
        on_main(lambda: setattr(icon, 'visible', True))
        with busy:
            board.start()
        told = False
        while not done.is_set():
            with busy:
                if not done.is_set():
                    board.look()
            show()
            if board.state != 'starting' and not told:
                told = True
                try:
                    icon.notify(board.words(), 'CBL Broadcast Score')
                except Exception as e:          # notifications may be turned off, and the icon says it too
                    print(f'[Icon] No notification: {e}')
            done.wait(1 if board.state == 'starting' else 4)

    item, menu = pystray.MenuItem, pystray.Menu
    icon = Icon('CBL Scoreboard', pictures[True], 'Scoreboard is starting', menu(
        item(lambda i: board.words(), None, enabled=False),
        item('Open the scoreboard', click, default=True),
        item('Open the commentators\' page', lambda *_: webbrowser.open(f'http://localhost:{PORT}/stats')),
        item('Open the manual', lambda *_: webbrowser.open(f'http://localhost:{PORT}/help')),
        menu.SEPARATOR,
        *([item(lambda i: f'Version {updates.running()}', None, enabled=False)] if updates.VERSION else []),
        item('Show the log', open_log),
        *([item('Go back to the last version', menu(item('Yes, go back', go_back)))] if updates.from_git() else []),
        item('Stop the scoreboard', menu(item('Yes, stop it', leave)))))
    icon.run(watch)


def start():
    """What the Start Scoreboard files run, in the window they open. 0 when all is well."""
    if sys.version_info < (3, 11):
        print('The scoreboard needs Python 3.11 or newer. Install it from python.org, then open this again.')
        return 1
    missing = [name for part, name in PARTS.items() if not importlib.util.find_spec(part)]
    if missing:
        print(f"Installing what the scoreboard needs ({', '.join(missing)}). This happens once and needs the internet.\n")
        updates.fetch_parts()
        importlib.invalidate_caches()
        if not all(importlib.util.find_spec(part) for part in PARTS):
            print('\nThat did not work. The lines above say why.')
            return 1
    held = hold()
    if not held:
        if is_scoreboard(PORT):
            webbrowser.open(f'http://localhost:{PORT}')
            print('The scoreboard was already on, so it is open in your browser.')
            return 0
        print(f'The scoreboard\'s icon is already {WHERE}. Click it to start the scoreboard again.')
        return 1
    held.close()
    with open(LOG, 'w', encoding='utf-8'):
        pass
    print('Starting the scoreboard...')
    icon = run('launcher.py', 'icon')
    until = time.time() + 60
    while time.time() < until and icon.poll() is None:
        if in_use(PORT):
            if not is_scoreboard(PORT):
                print(f'Another program is using port {PORT}. ' + ('Turn off AirPlay Receiver in System Settings > General > AirDrop & Handoff' if MAC else 'Close it') + ', then click the icon.')
                return 1
            print(f'\nThe scoreboard is on.\n\n  On the iPad:          http://{pc_address()}:{PORT}\n  For the commentators: http://{pc_address()}:{PORT}/stats\n')
            print(f'Its icon is {WHERE}.\nYou can close this window.')
            return 0
        time.sleep(.5)
    print('The scoreboard did not start. This is what it said:\n')
    with open(LOG, encoding='utf-8', errors='replace') as log:
        print(log.read()[-3000:])
    return 1


if __name__ == '__main__':
    if sys.argv[1:] == ['icon']:
        show_icon()
    else:
        raise SystemExit(start())
