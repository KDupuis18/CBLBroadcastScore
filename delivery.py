"""Gets each game's sponsor PDF to people: a copy in a folder, such as one Google Drive keeps in step, and an email from a Gmail account.

The copy follows every change to the PDF. The email goes once, when the PDF has stopped changing.
What still has to go is kept in report_delivery.json, so closing the scoreboard or losing the internet only delays it."""
import contextlib
import os
import re
import shutil
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

import disk

SETTLED = 300               # seconds without a change before it is emailed: the last break and the post-show are still to come at the final out
LATEST = 45 * 60            # after the game at the most, in case a logo is left on screen
SERVER = 'smtp.gmail.com', 465          # fixed, so changing the settings can't send the password anywhere else
KEPT = 60
_ADDRESS = re.compile(r'[^\s@,;<>"]+@[^\s@,;<>"]+\.[^\s@,;<>"]+')


def folder_path(typed):
    """A folder as it is pasted. Windows puts quotes around a copied path. Raises ValueError if it can't be used."""
    path = os.path.expanduser(str(typed or '').strip().strip('"\'').strip())
    if path and not os.path.isabs(path):
        raise ValueError('Paste the whole location of the reports folder')
    if path and not os.path.isdir(path):
        raise ValueError('That reports folder is not on this PC. Check that Google Drive is open and signed in')
    return path


def addresses(typed):
    """['a@x.ca', 'b@x.ca'] from however they were separated."""
    found = [a for a in re.split(r'[\s,;]+', str(typed or '')) if a]
    for a in found:
        if not _ADDRESS.fullmatch(a):
            raise ValueError(f'{a} is not an email address')
    return found


def clean(data):
    """The delivery settings in what was sent from Settings, checked."""
    out = {}
    if 'report_folder' in data:
        out['report_folder'] = folder_path(data['report_folder'])
    if 'report_email_from' in data:
        one = addresses(data['report_email_from'])
        if len(one) > 1:
            raise ValueError('The reports can only be sent from one address')
        out['report_email_from'] = ''.join(one)
    if 'report_email_to' in data:
        out['report_email_to'] = ', '.join(addresses(data['report_email_to']))
    if data.get('report_email_password'):
        out['report_email_password'] = re.sub(r'\s', '', str(data['report_email_password']))         # Google shows it in four groups
    return out


class Delivery:
    def __init__(self, path, reports, settings):
        """reports gives the folder the PDFs are in, and settings what is in config.json."""
        self.path, self._reports, self._settings = path, reports, settings
        self._lock = threading.RLock()
        self._sending = threading.Lock()
        self.errors, self._blocked, self._next = {'folder': '', 'email': ''}, False, 0
        self._fails = 0
        self.waiting = {name: r for name, r in (disk.read(path) or {}).items() if isinstance(r, dict)}

    def _set(self, name, **what):
        with self._lock:
            if name in self.waiting:
                self.waiting[name].update(what)
                disk.save(self.path, self.waiting, indent=1)

    def on(self):
        """(folder, email): which are filled in."""
        s = self._settings()
        return bool(s.get('report_folder')), all(s.get(k) for k in ('report_email_from', 'report_email_password', 'report_email_to'))

    def made(self, name, game, title, score, over, now=None):
        """A PDF was just written. over is whether the game has ended."""
        now, (folder, email) = now or time.time(), self.on()
        if not folder and not email:
            return
        with self._lock:
            r = self.waiting.pop(name, {'sent': 0, 'due': 0, 'ended': 0})           # the latest is last
            r.update(game=game, title=title, score=score, copy=folder, made=now)
            if over and email and not r.get('sent'):
                r['ended'] = r.get('ended') or now
                r['due'] = min(now + SETTLED, r['ended'] + LATEST)
            self.waiting = {**dict(list(self.waiting.items())[1 - KEPT:]), name: r}
            disk.save(self.path, self.waiting, indent=1)

    def retry(self):
        """The settings changed, so try straight away."""
        self.errors, self._blocked, self._next, self._fails = {'folder': '', 'email': ''}, False, 0, 0

    def round(self, playing='', now=None):
        """Do whatever is due. playing is the game under way, whose report waits: the end of it may have been undone."""
        now, (folder, email) = now or time.time(), self.on()
        if now < self._next:
            return
        failed = False
        for name, r in list(self.waiting.items()):
            if folder and r.get('copy'):
                failed |= not self._copy(name, r)
            if email and r.get('due') and r.get('game') == playing:
                r.update(due=now + SETTLED, ended=0)
            elif email and r.get('due') and now >= r['due'] and not self._blocked:
                try:
                    self.send(name)
                except ValueError:
                    failed = True
        self._fails = self._fails + 1 if failed else 0
        self._next = now + min(60 * self._fails, 600)

    def _copy(self, name, r):
        try:
            made = r.get('made')
            shutil.copyfile(os.path.join(self._reports(), name), os.path.join(folder_path(self._settings()['report_folder']), name))
            with self._lock:
                if r.get('made') == made:           # not written again meanwhile
                    self._set(name, copy=False)
            self.errors['folder'] = ''
            return True
        except (OSError, ValueError) as e:
            if not os.path.exists(os.path.join(self._reports(), name)):
                self._set(name, copy=False)         # the PDF was deleted
                return True
            self.errors['folder'] = str(e) if isinstance(e, ValueError) else f'The report could not be put in the folder: {e.strerror or e}'
            return False

    def send(self, name):
        """Email one now. Raises ValueError with the reason if it doesn't go."""
        with self._sending:
            r = self.waiting.get(name) or {}
            path = os.path.join(self._reports(), name)
            if not os.path.isfile(path):
                self._set(name, due=0)
                raise ValueError('That report is no longer in the reports folder')
            with open(path, 'rb') as f:
                pdf = f.read()
            self._email(f"Sponsor report: {r.get('title') or name.removesuffix('.pdf')}", '\n\n'.join(filter(None, [r.get('score'), 'The sponsor report is attached.'])), name, pdf)
            self._set(name, due=0, sent=time.time())

    def test(self):
        """What was tried. Raises ValueError with whatever is wrong."""
        folder, email = self.on()
        if not folder and not email:
            raise ValueError('Fill in the folder, or the three email boxes, first')
        done = []
        if folder:
            here = os.path.join(folder_path(self._settings()['report_folder']), 'Scoreboard test.txt')
            try:
                with open(here, 'w', encoding='utf-8') as f:
                    f.write('The scoreboard can put sponsor reports here. You can delete this file.\n')
            except OSError as e:
                raise ValueError(f'The scoreboard can\'t save in that folder: {e.strerror or e}')
            done.append('"Scoreboard test.txt" is in the folder')
        if email:
            self._email('Sponsor report test', 'The scoreboard can email sponsor reports. Each one comes by itself after the game.')
            done.append(f"a test email is on its way to {self._settings()['report_email_to']}")
        self.retry()
        return ', and '.join(done)

    def _email(self, subject, text, name='', pdf=b'', to=''):
        """to is for something that isn't a report, which goes to that address instead."""
        s = {**self._settings(), **({'report_email_to': to} if to else {})}
        if not all(s.get(k) for k in ('report_email_from', 'report_email_password', 'report_email_to')):
            raise ValueError('Fill in the email boxes in Settings first')
        message = EmailMessage()
        try:
            to = addresses(s['report_email_to'])
            message['Subject'] = ' '.join(subject.split())
            message['From'] = formataddr((str(s.get('team_name') or 'Broadcast'), s['report_email_from']))
            message['To'], message['Date'] = ', '.join(to), formatdate(localtime=True)
            message['Message-ID'] = make_msgid(domain=s['report_email_from'].rpartition('@')[2])
            message.set_content(text + '\n')
            if pdf:
                message.add_attachment(pdf, maintype='application', subtype='pdf', filename=name)
            secure = ssl.create_default_context()
            with contextlib.suppress(ImportError, OSError):         # Python on a Mac has no list of its own until it is installed
                import certifi
                secure.load_verify_locations(certifi.where())
            with smtplib.SMTP_SSL(*SERVER, timeout=30, context=secure) as mail:
                mail.login(s['report_email_from'], s['report_email_password'])
                refused = mail.send_message(message, s['report_email_from'], to)
            if refused:
                print(f"[Reports] Not accepted: {', '.join(refused)}")
            self.errors['email'], self._blocked = f"Gmail would not send to {', '.join(refused)}" if refused else '', False
        except smtplib.SMTPAuthenticationError:
            self._blocked = True            # asking again with a wrong password can lock the account
            self.errors['email'] = 'Gmail did not accept the address and app password. Type them again in Settings'
        except smtplib.SMTPRecipientsRefused:
            self._blocked = True
            self.errors['email'] = 'Gmail would not send to that address. Check it in Settings'
        except (smtplib.SMTPException, OSError, ValueError) as e:
            print(f'[Reports] {type(e).__name__}: {e}')
            self.errors['email'] = 'Gmail is not answering. It is sent when the internet is back' if isinstance(e, OSError) and not isinstance(e, smtplib.SMTPResponseException) else f'The email did not go: {e}'
        else:
            return
        raise ValueError(self.errors['email'])

    def state(self):
        """For the Sponsor report tab."""
        folder, email = self.on()
        with self._lock:
            name, r = next(reversed(self.waiting.items()), ('', {}))
            at = lambda t: time.strftime('%I:%M %p', time.localtime(t)).lstrip('0')
            said = []
            if name and folder:
                said.append('Not in the folder yet' if r.get('copy') else 'Copied to the folder')
            if name and email:
                said.append(f"emailed at {at(r['sent'])}" if r.get('sent') else 'to be emailed once it stops changing' if r.get('due') else 'not emailed')
            return {'folder': folder, 'email': email, 'last': name, 'said': ', '.join(said), 'sent': bool(r.get('sent')), 'error': '. '.join(filter(None, self.errors.values()))}
