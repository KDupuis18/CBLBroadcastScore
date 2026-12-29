"""QR codes for a web address, drawn as an SVG so they stay sharp. Built in, so there is nothing to install."""
from urllib.parse import quote

# Version (size): correction bytes in each block, then (how many blocks, data bytes in each). All at level M, which still reads with 15% of it lost
BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]),
          8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)])}
SQUARES = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
MASKS = [lambda r, c: (r + c) % 2, lambda r, c: r % 2, lambda r, c: c % 3, lambda r, c: (r + c) % 3, lambda r, c: (r // 2 + c // 3) % 2,
         lambda r, c: r * c % 2 + r * c % 3, lambda r, c: (r * c % 2 + r * c % 3) % 2, lambda r, c: ((r + c) % 2 + r * c % 3) % 2]

EXP, LOG = [1] * 512, [0] * 256
for _i in range(1, 512):
    EXP[_i] = EXP[_i - 1] * 2 ^ (0x11d if EXP[_i - 1] > 127 else 0)
for _i in range(255):
    LOG[EXP[_i]] = _i


def _correction(data, count):
    by = [1]
    for i in range(count):
        by = [a ^ (EXP[LOG[b] + i] if b else 0) for a, b in zip(by + [0], [0] + by)]
    rest = list(data) + [0] * count
    for i in range(len(data)):
        if rest[i]:
            shift = LOG[rest[i]]
            for j, g in enumerate(by):
                rest[i + j] ^= EXP[LOG[g] + shift]
    return rest[-count:]


def _codewords(raw):
    """The version it fits, and every byte in the order it is drawn."""
    for version, (extra, blocks) in BLOCKS.items():
        room, wide = sum(n * size for n, size in blocks), 8 if version < 10 else 16
        if 4 + wide + 8 * len(raw) <= room * 8:
            break
    else:
        raise ValueError('That web address is too long for a QR code')
    bits = '0100' + f'{len(raw):0{wide}b}' + ''.join(f'{b:08b}' for b in raw)
    bits += '0' * min(4, room * 8 - len(bits))
    bits += '0' * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [(0xec, 0x11)[i % 2] for i in range(room - len(data))]
    parts, at = [], 0
    for n, size in blocks:
        for _ in range(n):
            parts.append(data[at:at + size])
            at += size
    checks = [_correction(p, extra) for p in parts]
    return version, [p[i] for i in range(max(map(len, parts))) for p in parts if i < len(p)] + [c[i] for i in range(extra) for c in checks]


def _check_bits(value, by, length):
    rest = value << length
    while rest.bit_length() > length:
        rest ^= by << rest.bit_length() - length - 1
    return value << length | rest


def _penalty(grid):
    """How hard it is to read: long runs, solid blocks, shapes like the corner squares, and too much of one colour."""
    size, score = len(grid), 0
    for lines in (grid, list(zip(*grid))):
        for line in lines:
            text = ''.join(map(str, line))
            score += sum(len(run) - 2 for run in text.replace('01', '0 1').replace('10', '1 0').split() if len(run) > 4)
            score += 40 * sum(text.startswith(shape, i) for shape in ('10111010000', '00001011101') for i in range(size - 10))
    score += 3 * sum(grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1] for r in range(size - 1) for c in range(size - 1))
    return score + 10 * int(abs(sum(map(sum, grid)) * 20 / size ** 2 - 10))


def grid(text):
    """Rows of 1 for black and 0 for white."""
    version, words = _codewords(text.encode())
    size = 17 + 4 * version
    base = [[None] * size for _ in range(size)]

    def square(r, c, reach, rings):
        for y in range(max(0, r - reach), min(size, r + reach + 1)):
            for x in range(max(0, c - reach), min(size, c + reach + 1)):
                base[y][x] = int(max(abs(y - r), abs(x - c)) in rings)
    for r, c in ((3, 3), (3, size - 4), (size - 4, 3)):
        square(r, c, 4, (0, 1, 3))
    corners = {(6, 6), (6, size - 7), (size - 7, 6)}
    for r in SQUARES[version]:
        for c in SQUARES[version]:
            if (r, c) not in corners:
                square(r, c, 2, (0, 2))
    for i in range(8, size - 8):
        base[6][i] = base[i][6] = 1 - i % 2
    if version > 6:
        about = _check_bits(version, 0x1f25, 12)
        for i in range(18):
            base[i // 3][size - 11 + i % 3] = base[size - 11 + i % 3][i // 3] = about >> i & 1
    # Where the mask number goes, twice
    places = ([(i, 8) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, i) for i in (7, 5, 4, 3, 2, 1, 0)], [(8, size - 1 - i) for i in range(8)] + [(size - 7 + i, 8) for i in range(7)])
    for spots in places:
        for r, c in spots:
            base[r][c] = 0
    base[size - 8][8] = 1
    free, up = [], True
    for right in (c for c in range(size - 1, 0, -2)):
        right -= right <= 6                     # the dotted line down the left is skipped
        free += [(r, c) for r in (range(size - 1, -1, -1) if up else range(size)) for c in (right, right - 1) if base[r][c] is None]
        up = not up
    bits = [w >> i & 1 for w in words for i in range(7, -1, -1)]
    bits += [0] * (len(free) - len(bits))
    best = None
    for n, mask in enumerate(MASKS):
        out = [row[:] for row in base]
        for (r, c), bit in zip(free, bits):
            out[r][c] = bit ^ (not mask(r, c))
        about = _check_bits(n, 0x537, 10) ^ 0x5412              # level M is 00
        for spots in places:
            for i, (r, c) in enumerate(spots):
                out[r][c] = about >> i & 1
        score = _penalty(out)
        if best is None or score < best[0]:
            best = score, out
    return best[1]


def picture(text):
    """The code as an address an <img> can load, with the white edge a phone needs around it."""
    rows = grid(text)
    size = len(rows) + 8
    dots = ''.join(f'M{c + 4} {r + 4}h1v1h-1z' for r, row in enumerate(rows) for c, on in enumerate(row) if on)
    return 'data:image/svg+xml,' + quote(f'<svg xmlns="http://www.w3.org/2000/svg" width="{size * 20}" height="{size * 20}" viewBox="0 0 {size} {size}" shape-rendering="crispEdges"><path fill="#fff" d="M0 0h{size}v{size}H0z"/><path d="{dots}"/></svg>', safe=" /:='")
