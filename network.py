"""Where the scoreboard is on this PC and on the ballpark network."""
import http.client
import socket

PORT = 5000


def in_use(port):
    """Whether anything on this PC is answering there."""
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(('127.0.0.1', port)) == 0


def is_scoreboard(port):
    """The scoreboard's process number if that is what answers, or 0. On a Mac it can be AirPlay."""
    there = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        there.request('GET', '/api/hello')
        name, _, number = there.getresponse().read(200).rpartition(b' ')
        return int(number) if name == b'CBL Broadcast Score' else 0
    except (OSError, ValueError, http.client.HTTPException):
        return 0
    finally:
        there.close()


def pc_address():
    """This PC's address on the ballpark network. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(('192.0.2.1', 9))
            return s.getsockname()[0]
        except OSError:
            return 'localhost'


def online():
    """Whether anything outside the building answers. Nothing is sent."""
    for host in ('cbl.ca', 'github.com', 'www.google.com'):
        try:
            socket.create_connection((host, 443), timeout=4).close()
            return True
        except OSError:
            continue
    return False
