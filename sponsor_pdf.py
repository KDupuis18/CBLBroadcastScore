"""The sponsor report for one game, as a PDF: a summary, the ad breaks as they aired, proof of every ad, and the graphics."""
from io import BytesIO
from xml.sax.saxutils import escape

from PIL import Image as Picture
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import disk

RED, DARK, LINE, PALE = (colors.HexColor(c) for c in ('#890000', '#2b2c2f', '#c9cbd0', '#f3f3f5'))
GOOD, BAD = colors.HexColor('#1f7a3a'), colors.HexColor('#b3261e')
WIDE = letter[0] - 80
BODY = ParagraphStyle('body', fontName='Helvetica', fontSize=9.5, leading=12)
RIGHT = ParagraphStyle('right', BODY, alignment=2)
HEAD = ParagraphStyle('head', BODY, fontName='Helvetica-Bold', textColor=colors.white)
HEAD_RIGHT = ParagraphStyle('head-right', HEAD, alignment=2)
TITLE = ParagraphStyle('title', BODY, fontName='Helvetica-Bold', fontSize=20, leading=24)
SECTION = ParagraphStyle('section', BODY, fontName='Helvetica-Bold', fontSize=14, leading=18, spaceAfter=6, textColor=RED)
NOTE = ParagraphStyle('note', BODY, textColor=colors.HexColor('#55585f'), fontSize=9, spaceAfter=6)


def _p(text, style=BODY, bold=False, colour=None):
    text = escape(str(text))
    if colour:
        text = f'<font color="{colour.hexval().replace("0x", "#")}">{text}</font>'
    return Paragraph(f'<b>{text}</b>' if bold else text, style)


def _picture(path, wide, high):
    """A logo to fit a box, or nothing if it can't be read."""
    try:
        with Picture.open(path) as im:
            im = im.convert('RGBA')
            im.thumbnail((wide * 4, high * 4))
            flat = Picture.new('RGB', im.size, 'white')
            flat.paste(im, mask=im.getchannel('A'))
        out = BytesIO()
        flat.save(out, 'PNG')
        out.seek(0)
        scale = min(wide / flat.width, high / flat.height)
        return Image(out, flat.width * scale, flat.height * scale)
    except (OSError, ValueError):
        return ''


def _table(heads, rows, widths, left=1):
    """The first few columns are words, and the rest numbers."""
    made = [[_p(h, HEAD if i < left else HEAD_RIGHT) for i, h in enumerate(heads)]]
    made += [[c if not isinstance(c, (str, int)) else _p(c, BODY if i < left else RIGHT) for i, c in enumerate(r)] for r in rows]
    t = Table(made, [w * WIDE for w in widths], repeatRows=1)
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), DARK), ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, PALE]), ('LINEBELOW', (0, 1), (-1, -1), .5, LINE),
                           ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))
    return t


def _state(owed, played):
    if not owed:
        return _p('Extra', RIGHT)
    return _p('Yes' if played >= owed else f'{owed - played} short', RIGHT, True, GOOD if played >= owed else BAD)


def write(path, d):
    """d is {title, game, score, made, logo, sponsors, breaks, total, ads, graphics}. See sponsor_pdf_data in baseball_scoreboard.py."""
    red = colors.HexColor(d.get('colour') or '#890000')
    section = ParagraphStyle('section', SECTION, textColor=red)
    story = []
    top = Table([[[_p(d['title'], TITLE), _p(d['game']), _p(d['score'])], _picture(d['logo'], 130, 48)]], [WIDE - 140, 140])
    top.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('ALIGN', (1, 0), (1, 0), 'RIGHT'), ('LINEBELOW', (0, 0), (-1, 0), 2, red),
                             ('LEFTPADDING', (0, 0), (0, 0), 0), ('RIGHTPADDING', (1, 0), (1, 0), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
    story += [top, Spacer(1, 14), _p('Summary', section)]
    if d['sponsors']:
        story.append(_table(['Sponsor', 'Ads owed', 'Ads played', 'All played', 'Ad time', 'Logo on screen', 'Logo time'],
                            [[s['name'], s['owed'] or '-', s['played'], _state(s['owed'], s['played']) if s['owed'] or s['played'] else '-', s['ad_time'], s['times'], s['logo_time']]
                             for s in d['sponsors']], [.28, .1, .115, .125, .11, .15, .12]))
    else:
        story.append(_p('No ads or sponsor logos were on screen in this game.'))

    story += [PageBreak(), _p('Ad breaks', section), _p('What went to air in each break. An ad that was cut away from is marked.', NOTE)]
    half, blocks = (WIDE - 16) / 2, []
    for b in d['breaks']:
        rows = [[_p(b['name'] + ('' if b['plays'] else ': no break' if b['skip'] else ': no ads played'), HEAD), '', _p(b['total'] if b['plays'] else '', HEAD_RIGHT)]]
        for x in b['plays']:
            rows.append([_p(x['name'] + ('' if x['full'] else ' (cut short)'), colour=None if x['full'] else BAD), _p(x['at'], RIGHT), _p(x['time'], RIGHT)])
        t = Table(rows, [half * .58, half * .28, half * .14])
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), DARK if b['plays'] else colors.HexColor('#8d9096')), ('SPAN', (0, 0), (1, 0)), ('LINEBELOW', (0, 0), (-1, -1), .5, LINE),
                               ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                               ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
        blocks.append(t)
    if blocks:          # the pre-show, then each inning with its top on the left and its bottom on the right, then after the game
        first, *innings, last = blocks if len(blocks) > 1 else [*blocks, '']
        innings += [''] * (len(innings) % 2)
        rows = [[first, ''], *([innings[i], innings[i + 1]] for i in range(0, len(innings), 2)), [last, '']]
        story.append(Table(rows, [half + 8, half + 8], style=[('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (0, -1), 0), ('RIGHTPADDING', (0, 0), (0, -1), 8), ('LEFTPADDING', (1, 0), (1, -1), 8),
                                                              ('RIGHTPADDING', (1, 0), (1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
    story += [Spacer(1, 8), Table([[_p('Commercial time', bold=True), _p(d['total'], RIGHT, True)]], [WIDE * .7, WIDE * .3], style=[('LINEABOVE', (0, 0), (-1, 0), 1.5, red)])]

    story += [PageBreak(), _p('Ad confirmation', section), _p('Counted from what vMix played on air. Only ads that ran to the end count.', NOTE)]
    if d['ads']:
        story.append(_table(['Ad', 'Owed', 'Time owed', 'Played', 'Time played', 'All played', 'Extra'],
                            [[a['name'], a['owed'] or '-', a['time_owed'], a['played'], a['time_played'], _state(a['owed'], a['played']) if not a['missing'] else _p('No video', RIGHT, True, BAD),
                              max(0, a['played'] - a['owed']) if a['owed'] else '-'] for a in d['ads']], [.34, .08, .13, .1, .14, .13, .08]))
        story += [PageBreak(), _p('Air times', section),
                  _table(['Ad', 'Aired at'], [[a['name'], _p(', '.join(a['at']))] for a in d['ads'] if a['at']] or [['None', '']], [.34, .66], left=2)]
    else:
        story.append(_p('No ads were sold or played.'))

    story += [PageBreak(), _p('Sponsor graphics', section), _p('How long each logo was on screen in the graphics and the scorebug.', NOTE)]
    for g in d['graphics']:
        story.append(KeepTogether([Table([[_picture(g['file'], 90, 36), _p(g['name'], bold=True)]], [100, WIDE - 100], style=[('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (0, 0), 0)]),
                                   _table(['Where', 'Times on screen', 'Time on screen'], [*([p['place'], p['times'], p['clock']] for p in g['places']),
                                                                                           [_p('Total', bold=True), _p(g['times'], RIGHT, True), _p(g['clock'], RIGHT, True)]], [.5, .25, .25]), Spacer(1, 14)]))
    if not d['graphics']:
        story.append(_p('No sponsor logos were on screen.'))

    def foot(canvas, doc):
        canvas.setFont('Helvetica', 8)
        canvas.setFillColor(colors.HexColor('#55585f'))
        canvas.drawString(40, 24, f"{d['game']}. Made {d['made']}")
        canvas.drawRightString(letter[0] - 40, 24, f'Page {doc.page}')
    part = path + '.part'
    SimpleDocTemplate(part, pagesize=letter, leftMargin=40, rightMargin=40, topMargin=36, bottomMargin=44, title=f"{d['title']}: {d['game']}", author='').build(story, onFirstPage=foot, onLaterPages=foot)
    disk.swap_in(part, path)
