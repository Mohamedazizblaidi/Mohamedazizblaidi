#!/usr/bin/env python3
"""
Render the animated SVG cards for the GitHub profile README.

    python scripts/render_readme_cards.py            # writes cards/*.svg and README.md
    STATIC=1 python scripts/render_readme_cards.py   # final frame only -> cards-static/ + preview.html

Everything is drawn from data/contributions.json and data/repos.json, which
scripts/fetch_contributions.py refreshes daily from a GitHub Action.

The cards are displayed through <img> tags, so they may only use what an
image-SVG supports: an inline <style> block (CSS keyframes), SMIL <animate>
elements, and fonts embedded as base64 WOFF data URIs. No scripts, no external
requests.

Every card's natural (un-animated) state IS its final frame, and the keyframes
only describe the way in. That is what makes `prefers-reduced-motion` and
STATIC=1 trivial: remove the animation and the finished card is what remains.
"""
from __future__ import annotations

import base64
import datetime as dt
import html
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = os.environ.get("STATIC") == "1"
OUT = ROOT / ("cards-static" if STATIC else "cards")
DATA_FILE = ROOT / "data" / "contributions.json"
REPOS_FILE = ROOT / "data" / "repos.json"

# =============================================================================
# CONFIG - everything you will want to edit lives in this block
# =============================================================================
PROFILE = {
    "login": "Mohamedazizblaidi",
    # Inferred from the username: correct it if your name is spelled differently.
    "name_lines": ["Mohamed Aziz", "Blaidi"],
    "kicker": "Biomedical engineering  /  Machine learning",
    # Taken from your current README.
    "tagline": "Biomedical Engineering student. Building intelligent solutions "
               "for real-world healthcare.",
    # Optional. Square-ish photo; it is cropped, resized and embedded.
    # Leave the file absent and initials empty to show no circle at all.
    "portrait": ROOT / "assets" / "portrait.jpg",
    "initials": "",
}

# Colours. Kept from the kit's teal/ECG palette; edit to match your site if you add one.
# `accent` is the "brand colour" used for the contribution graph and bars.
THEME = {
    "light": {
        "bg": "#F7F3EA", "card": "#FFFDF8", "ink": "#14212B", "mute": "#667380",
        "line": "#E3DCCB", "accent": "#0F766E", "soft": "#BFDCD7", "cell0": "#ECE6D8",
    },
    "dark": {
        "bg": "#0E1418", "card": "#151D23", "ink": "#EAF0F2", "mute": "#8D9BA6",
        "line": "#26323A", "accent": "#2DD4BF", "soft": "#21444A", "cell0": "#1F2A31",
    },
    # Three solid tile colours (white text on each).
    "tiles": ["#0F766E", "#B4401F", "#2B4C7E"],
}

# Three tiles. `big` is either text or "@contributions" (counts up from zero).
# `href` is only used in the generated README.md.
TILES = [
    {"label": "01 / BUILD", "big": "@contributions",
     "sub": ["contributions on GitHub,", "across code and notebooks"],
     "href": "https://github.com/Mohamedazizblaidi?tab=repositories"},
    {"label": "02 / MODELS", "big": "Models",
     "sub": ["Notebooks and datasets on", "Kaggle and Hugging Face"],
     "href": "https://huggingface.co/TunisianCoder"},
    {"label": "03 / FOCUS", "big": "Biosignals",
     "sub": ["EEG, ECG and medical imaging", "for real-world healthcare"],
     "href": "https://github.com/Mohamedazizblaidi?tab=repositories"},
]

# Repos to feature, in order. Empty list = first FEATURED_MAX of data/repos.json
# (the fetch script fills that with your pinned repos).
FEATURED_REPOS: list[str] = []
FEATURED_MAX = 4

# Browsers do not reliably apply a prefers-reduced-motion rule that lives INSIDE an
# SVG shown through <img> (Chromium ignores it there). So the README wraps each card
# in <picture> with a reduced-motion <source> pointing at the static frame, which the
# browser decides at page level. The in-SVG rule is kept as a second layer.
# Set False to emit plain <img> tags (then also skip the STATIC step in the Action).
REDUCED_MOTION_PICTURE = True

# Fonts. Names are verified against each file's name table at subset time.
FONT_BASE = "https://raw.githubusercontent.com/google/fonts/main/ofl/"
FONTS = {
    "serif": dict(family="DM Serif Display", weight=400, file="DMSerifDisplay-Regular.ttf",
                  url="dmserifdisplay/DMSerifDisplay-Regular.ttf"),
    "sans":  dict(family="IBM Plex Sans", weight=400, file="IBMPlexSans-VF.ttf",
                  url="ibmplexsans/IBMPlexSans%5Bwdth,wght%5D.ttf", axes={"wght": 400, "wdth": 100}),
    "mono":  dict(family="IBM Plex Mono", weight=400, file="IBMPlexMono-Regular.ttf",
                  url="ibmplexmono/IBMPlexMono-Regular.ttf"),
    "monob": dict(family="IBM Plex Mono", weight=500, file="IBMPlexMono-Medium.ttf",
                  url="ibmplexmono/IBMPlexMono-Medium.ttf"),
}
# Printable ASCII, Latin-1 (accents), dashes, curly quotes, ellipsis, bullet.
SUBSET_UNICODES = ("U+0020-007E,U+00A0-00FF,U+2013,U+2014,U+2018,U+2019,"
                   "U+201C,U+201D,U+2022,U+2026")

# Page timeline (seconds): the cards play top to bottom.
T_HERO, T_GRAPH, T_ACT, T_TILES, T_REPOS = 0.0, 1.1, 2.0, 3.0, 4.0

W = 900  # width of the full-width cards


# =============================================================================
# Fonts: subset with pyftsubset, embed as base64 WOFF
# =============================================================================
FONT_SRC = ROOT / "fonts" / "src"
FONT_SUB = ROOT / "fonts" / "subset"


def ensure_font(key: str) -> Path:
    """Return the subset WOFF for `key`, building it with pyftsubset if needed."""
    spec = FONTS[key]
    out = FONT_SUB / f"{key}.woff"
    if out.exists():
        return out
    from fontTools.ttLib import TTFont

    FONT_SRC.mkdir(parents=True, exist_ok=True)
    FONT_SUB.mkdir(parents=True, exist_ok=True)
    src = FONT_SRC / spec["file"]
    if not src.exists():
        print(f"  downloading {spec['file']}")
        urllib.request.urlretrieve(FONT_BASE + spec["url"], src)

    font = TTFont(src)
    # Name ID 16 (typographic family) wins over ID 1, which carries the weight in static fonts.
    family = font["name"].getDebugName(16) or font["name"].getDebugName(1)
    if family != spec["family"]:
        sys.exit(f"{src.name} is '{family}', expected '{spec['family']}'")
    if "fvar" in font:  # variable font: pin it to one static instance first
        from fontTools.varLib import instancer
        font = instancer.instantiateVariableFont(font, spec["axes"])
    with tempfile.TemporaryDirectory() as tmp:
        static = Path(tmp) / "static.ttf"
        font.save(static)
        subprocess.run(
            [sys.executable, "-m", "fontTools.subset", str(static),
             f"--unicodes={SUBSET_UNICODES}", "--flavor=woff", f"--output-file={out}",
             "--layout-features=kern,liga", "--no-hinting", "--drop-tables+=DSIG"],
            check=True)
    print(f"  subset {key}: {out.stat().st_size / 1024:.1f} KB")
    return out


_metric_cache: dict = {}


def text_width(key: str, text: str, size: float, tracking: float = 0.0) -> float:
    """Advance width of `text` in px, from the real glyph metrics."""
    from fontTools.ttLib import TTFont
    if key not in _metric_cache:
        f = TTFont(ensure_font(key))
        _metric_cache[key] = (f.getBestCmap(), f["hmtx"], f["head"].unitsPerEm)
    cmap, hmtx, upem = _metric_cache[key]
    total = 0
    for ch in text:
        g = cmap.get(ord(ch))
        total += hmtx[g][0] if g else upem * 0.5
    return total / upem * size + tracking * len(text)


def wrap(text: str, key: str, size: float, max_w: float, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if text_width(key, trial, size) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and text_width(key, last + "\u2026", size) > max_w:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last + "\u2026"
    return lines


def font_css(keys: set[str]) -> str:
    css = []
    for k in sorted(keys):
        spec = FONTS[k]
        b64 = base64.b64encode(ensure_font(k).read_bytes()).decode()
        css.append(f"@font-face{{font-family:'{spec['family']}';font-weight:{spec['weight']};"
                   f"src:url(data:font/woff;base64,{b64}) format('woff')}}")
    return "".join(css)


# =============================================================================
# CSS
# =============================================================================
def theme_css() -> str:
    def block(d):
        return ";".join(f"--{k}:{v}" for k, v in d.items())
    tiles = ";".join(f"--t{i + 1}:{c}" for i, c in enumerate(THEME["tiles"]))
    return (":root{" + block(THEME["light"]) + ";" + tiles + "}"
            "@media (prefers-color-scheme:dark){:root{" + block(THEME["dark"]) + "}}")


BASE_CSS = """
.serif{font-family:'DM Serif Display',Georgia,serif;font-weight:400}
.sans{font-family:'IBM Plex Sans',system-ui,-apple-system,'Segoe UI',sans-serif;font-weight:400}
.mono{font-family:'IBM Plex Mono',ui-monospace,Menlo,Consolas,monospace;font-weight:400}
.mm{font-weight:500}
.ink{fill:var(--ink)}.mute{fill:var(--mute)}.acc{fill:var(--accent)}.wh{fill:#fff}
.fb{transform-box:fill-box}
.bar{transform-box:fill-box;transform-origin:50% 100%}
.cc{transform-box:fill-box;transform-origin:50% 50%}
.shine{transform:translateX(-100%)}
.l0{fill:var(--cell0)}
.l1{fill:var(--accent);fill-opacity:.26}.l2{fill:var(--accent);fill-opacity:.5}
.l3{fill:var(--accent);fill-opacity:.75}.l4{fill:var(--accent)}
"""

ANIM_CSS = """
@keyframes rise{from{opacity:0;transform:translateY(18px)}to{opacity:1;transform:none}}
@keyframes fade{from{opacity:0}to{opacity:1}}
@keyframes slide{from{opacity:0;transform:translateX(-18px)}to{opacity:1;transform:none}}
@keyframes pop{0%{opacity:0;transform:scale(.2)}70%{opacity:1;transform:scale(1.18)}100%{opacity:1;transform:scale(1)}}
@keyframes grow{from{transform:scaleY(0)}to{transform:scaleY(1)}}
@keyframes draw{from{stroke-dashoffset:1}to{stroke-dashoffset:0}}
@keyframes swing{0%{opacity:0;transform:translateY(46px) rotate(-4deg)}
  60%{opacity:1;transform:translateY(-6px) rotate(.8deg)}80%{transform:translateY(2px) rotate(-.2deg)}
  100%{opacity:1;transform:none}}
@keyframes cpop{0%{opacity:0;transform:scale(.3)}100%{opacity:1;transform:scale(1)}}
@keyframes sweepName{0%{transform:translateX(-100%)}32%,100%{transform:translateX(120%)}}
@keyframes sweepTile{0%{transform:translateX(-110%)}38%,100%{transform:translateX(330%)}}
@keyframes nudge{0%,100%{transform:translateX(0)}50%{transform:translateX(5px)}}
@keyframes beat{0%,100%{transform:scale(1);opacity:1}50%{transform:scale(1.7);opacity:.45}}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes cfk{from{opacity:1}to{opacity:1}}
@keyframes cfin{from{opacity:0}to{opacity:1}}
.a-rise{animation:rise .75s cubic-bezier(.2,.8,.2,1) both}
.a-fade{animation:fade .8s ease-out both}
.a-slide{animation:slide .7s cubic-bezier(.2,.8,.2,1) both}
.a-pop{animation:pop .5s cubic-bezier(.2,.9,.3,1.2) both}
.a-grow{animation:grow .8s cubic-bezier(.2,.8,.2,1) both}
.a-draw{animation:draw 1.5s ease-in-out both}
.a-swing{animation:swing 1s cubic-bezier(.2,.8,.2,1) both;transform-box:fill-box;transform-origin:50% 100%}
.a-sweepName{animation:sweepName 7s ease-in-out infinite}
.a-sweepTile{animation:sweepTile 6.5s ease-in-out infinite}
.a-nudge{animation:nudge 1.8s ease-in-out infinite}
.a-beat{animation:beat 1.6s ease-in-out infinite;transform-box:fill-box;transform-origin:50% 50%}
.a-spin{animation:spin 60s linear infinite;transform-box:fill-box;transform-origin:50% 50%}
.c{animation:cpop .4s cubic-bezier(.2,.9,.3,1.25) both;animation-delay:var(--d,0s)}
.cf{opacity:0;animation:cfk .035s linear}
.cfin{animation:cfin .01s linear both}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation:none!important}
  .smil,.cf{display:none!important}
}
"""
# per-row stagger inside a heatmap column
ANIM_CSS += "".join(f".r{i}{{animation-delay:calc(var(--d,0s) + {i * 0.022:.3f}s)}}" for i in range(7))


def an(cls: str, delay: float = 0.0, extra: str = "") -> str:
    """class/style attributes for an animated element. STATIC drops the delay."""
    style = f"animation-delay:{delay:.2f}s;{extra}" if (delay and not STATIC) else extra
    return f'class="{cls}"' + (f' style="{style}"' if style else "")


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def svg_doc(w: int, h: int, body: str, fonts: set[str], title: str, defs: str = "") -> str:
    css = font_css(fonts) + theme_css() + BASE_CSS + ("" if STATIC else ANIM_CSS)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'role="img" aria-label="{esc(title)}">\n<title>{esc(title)}</title>\n'
            f'<style>{css}</style>\n<defs>{defs}</defs>\n{body}\n</svg>\n')


def card_bg(w: int, h: int, r: int = 22) -> str:
    return (f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="{r}" '
            f'fill="var(--card)" stroke="var(--line)"/>')


# =============================================================================
# Data
# =============================================================================
def load_data():
    if not DATA_FILE.exists():
        sys.exit(f"Missing {DATA_FILE.relative_to(ROOT)}. Run scripts/fetch_contributions.py first.")
    raw = json.loads(DATA_FILE.read_text())
    counts = {dt.date.fromisoformat(d["date"]): int(d["count"]) for d in raw["days"]}
    to = dt.date.fromisoformat(raw["to"]) if raw.get("to") else max(counts)
    start = min(counts)
    days, d = [], start
    while d <= to:
        days.append((d, counts.get(d, 0)))
        d += dt.timedelta(days=1)
    repos = []
    if REPOS_FILE.exists():
        repos = json.loads(REPOS_FILE.read_text())
    if FEATURED_REPOS:
        by_name = {r["name"]: r for r in repos}
        repos = [by_name[n] for n in FEATURED_REPOS if n in by_name]
    return days, repos[:FEATURED_MAX]


def fmt_date(d: dt.date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def month_label(d: dt.date) -> str:
    return f"{d:%b} {d.year}"


def stats(days):
    total = sum(c for _, c in days)
    active = sum(1 for _, c in days if c > 0)
    # Current streak: today may still be empty, so start from yesterday then.
    i = len(days) - 1
    if days[i][1] == 0:
        i -= 1
    streak = 0
    while i >= 0 and days[i][1] > 0:
        streak += 1
        i -= 1
    busiest = max(days, key=lambda x: (x[1], x[0]))
    months: dict[tuple[int, int], int] = {}
    for d, c in days:
        months[(d.year, d.month)] = months.get((d.year, d.month), 0) + c
    return dict(total=total, active=active, span=len(days), streak=streak,
                busiest=busiest, months=sorted(months.items()))


def level(count: int, peak: int) -> int:
    if count <= 0:
        return 0
    r = count / peak
    return 1 if r <= .25 else 2 if r <= .5 else 3 if r <= .75 else 4


# =============================================================================
# Card: hero
# =============================================================================
def ecg_path(x0: float, x1: float, y: float, period: float = 134, amp: float = 34) -> str:
    beat = [(0, 0), (18, 0), (26, -5), (34, 0), (44, 0), (48, 4), (54, -amp),
            (60, amp * .55), (66, 0), (84, 0), (96, -9), (108, 0), (period, 0)]
    n = int((x1 - x0) // period)
    pts = [f"M{x0:.0f} {y:.0f}"]
    for b in range(n):
        for dx, dy in beat[1:]:
            pts.append(f"L{x0 + b * period + dx:.1f} {y + dy:.1f}")
    pts.append(f"L{x1:.0f} {y:.0f}")
    return " ".join(pts)


def portrait_image(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        from PIL import Image
    except ImportError:
        print("  (Pillow missing: portrait skipped. pip install pillow)")
        return None
    im = Image.open(path).convert("RGB")
    s = min(im.size)
    left, top = (im.width - s) // 2, (im.height - s) // 4  # bias the crop upward (faces)
    im = im.crop((left, max(0, top), left + s, max(0, top) + s)).resize((360, 360))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=84, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def card_hero() -> str:
    h, t0 = 376, T_HERO
    lines = PROFILE["name_lines"]
    size = 96
    while max(text_width("serif", l, size) for l in lines) > 800 and size > 40:
        size -= 2
    lead = size * 1.02
    name_w = max(text_width("serif", l, size) for l in lines)
    y1 = 132
    name_svg, clip_texts = [], []
    for i, line in enumerate(lines):
        y = y1 + i * lead
        name_svg.append(f'<text x="450" y="{y:.0f}" text-anchor="middle" font-size="{size}" '
                        f'{an("serif ink a-rise", t0 + .25 + i * .18)}>{esc(line)}</text>')
        clip_texts.append(f'<text x="450" y="{y:.0f}" text-anchor="middle" font-size="{size}" class="serif">{esc(line)}</text>')
    y_tag = y1 + (len(lines) - 1) * lead + 42
    tag_lines = wrap(PROFILE["tagline"], "sans", 18, 560, 3)
    tag_svg = "".join(
        f'<text x="450" y="{y_tag + i * 27:.0f}" text-anchor="middle" font-size="18" {an("sans mute a-rise", t0 + .8 + i * .1)}>{esc(l)}</text>'
        for i, l in enumerate(tag_lines))

    cx, cy, r = 726, 158, 104
    img64 = portrait_image(PROFILE["portrait"])
    show_face = bool(img64 or PROFILE["initials"].strip())
    rings = ""
    if show_face:
        rings = (f'<circle cx="{cx}" cy="{cy}" r="{r + 22}" fill="none" stroke="var(--accent)" stroke-opacity=".35" stroke-dasharray="3 9" stroke-linecap="round" {an("a-spin", 0)}/>\n'
                 f'<circle cx="{cx}" cy="{cy}" r="{r + 5}" fill="none" stroke="var(--accent)" stroke-width="2" {an("a-fade", t0 + .5)}/>')
    if img64:
        face = (f'<g {an("a-pop cc", t0 + .35)}>'
                f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="var(--soft)"/>'
                f'<image href="data:image/jpeg;base64,{img64}" x="{cx - r}" y="{cy - r}" width="{2 * r}" '
                f'height="{2 * r}" clip-path="url(#face)" preserveAspectRatio="xMidYMid slice"/></g>')
    elif show_face:
        face = (f'<g {an("a-pop cc", t0 + .35)}><circle cx="{cx}" cy="{cy}" r="{r}" fill="var(--soft)"/>'
                f'<text x="{cx}" y="{cy + 30}" text-anchor="middle" font-size="86" class="serif acc">'
                f'{esc(PROFILE["initials"])}</text></g>')
    else:
        face = ""

    ecg = ecg_path(48, 852, 346)
    dot = ""
    if not STATIC:  # SMIL pulse that travels along the trace after it has drawn in
        dot = (f'<g class="smil"><circle r="5" fill="var(--accent)" opacity="0">'
               f'<set attributeName="opacity" to="1" begin="{t0 + 2.6:.1f}s" fill="freeze"/>'
               f'<animateMotion path="{ecg}" dur="7s" begin="{t0 + 2.6:.1f}s" repeatCount="indefinite"/>'
               f'</circle></g>')

    body = f"""{card_bg(W, h)}
{rings}
{face}
<text x="450" y="58" text-anchor="middle" font-size="13" letter-spacing="2.2" {an("mono mm acc a-fade", t0 + .1)}>{esc(PROFILE["kicker"].upper())}</text>
{"".join(name_svg)}
<g clip-path="url(#nm)"><rect x="{W // 2 - name_w / 2 - 10:.0f}" y="40" width="{name_w + 20:.0f}" height="{int(lead * len(lines) + 40)}" fill="url(#sg)" {an("shine a-sweepName", t0 + 3.2)}/></g>
{tag_svg}
<path d="{ecg}" pathLength="1" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="1" stroke-dashoffset="0" {an("a-draw", t0 + 1.0)}/>
{dot}"""
    face_clip = f'<clipPath id="face"><circle cx="{cx}" cy="{cy}" r="{r}"/></clipPath>' if img64 else ""
    defs = (face_clip + f'<clipPath id="nm">{"".join(clip_texts)}</clipPath>'
            '<linearGradient id="sg" x1="0" x2="1" y1="0" y2="0">'
            '<stop offset="0" stop-color="var(--accent)" stop-opacity="0"/>'
            '<stop offset=".5" stop-color="var(--accent)" stop-opacity=".95"/>'
            '<stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient>')
    return svg_doc(W, h, body, {"serif", "sans", "mono", "monob"},
                   f'{" ".join(lines)}. {PROFILE["tagline"]}', defs)


# =============================================================================
# Card: contribution graph (heatmap)
# =============================================================================
def card_heatmap(days, st) -> str:
    t0 = T_GRAPH
    h = 248
    left, top = 44, 78
    first = days[0][0]
    row0 = (first.weekday() + 1) % 7                  # Sunday-first rows
    origin = first - dt.timedelta(days=row0)
    ncols = (days[-1][0] - origin).days // 7 + 1
    step = (W - left - 28) / ncols
    cell = step - 3
    peak = max(c for _, c in days) or 1

    cols: dict[int, list[str]] = {}
    for d, c in days:
        col = (d - origin).days // 7
        row = (d.weekday() + 1) % 7
        x, y = left + col * step, top + row * step
        cols.setdefault(col, []).append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell:.1f}" height="{cell:.1f}" rx="3" '
            f'class="c cc l{level(c, peak)} r{row}"/>')
    grid = "".join(
        f'<g style="--d:{t0 + .35 + col * .014:.3f}s">{"".join(rs)}</g>' if not STATIC
        else f'<g>{"".join(rs)}</g>'
        for col, rs in sorted(cols.items()))

    labels, last_c = [], -9
    for col in range(ncols):
        d = origin + dt.timedelta(days=col * 7 + 6)   # month the column mostly belongs to
        prev = origin + dt.timedelta(days=(col - 1) * 7 + 6)
        if (col == 0 or d.month != prev.month) and col - last_c >= 3:
            labels.append(f'<text x="{left + col * step:.1f}" y="{top - 12}" font-size="11" '
                          f'class="mono mute">{d:%b}</text>')
            last_c = col
    wd = "".join(f'<text x="{left - 10}" y="{top + r * step + cell * .78:.1f}" text-anchor="end" '
                 f'font-size="10" class="mono mute">{n}</text>'
                 for r, n in ((1, "Mon"), (3, "Wed"), (5, "Fri")))

    ly = top + 7 * step + 22
    right = W - 28
    cells_x = right - 38 - 5 * 16
    legend = (f'<text x="{cells_x - 6}" y="{ly + 10}" text-anchor="end" font-size="11" class="mono mute">Less</text>'
              + "".join(f'<rect x="{cells_x + i * 16}" y="{ly}" width="12" height="12" rx="3" class="l{i}"/>'
                        for i in range(5))
              + f'<text x="{right}" y="{ly + 10}" text-anchor="end" font-size="11" class="mono mute">More</text>')

    body = f"""{card_bg(W, h)}
<text x="40" y="46" font-size="28" {an("serif ink a-rise", t0)}>Contribution graph</text>
<text x="{W - 40}" y="44" text-anchor="end" font-size="13" {an("mono mute a-fade", t0 + .2)}>{st["total"]:,} contributions, {month_label(days[0][0])} to {month_label(days[-1][0])}</text>
<g {an("a-fade", t0 + .25)}>{"".join(labels)}{wd}</g>
{grid}
<g {an("a-fade", t0 + 1.2)}>{legend}</g>"""
    return svg_doc(W, h, body, {"serif", "mono"}, f'Contribution graph: {st["total"]} contributions')


# =============================================================================
# Card: monthly activity
# =============================================================================
def card_activity(days, st) -> str:
    t0 = T_ACT
    h = 312
    months = st["months"][-12:]
    vals = [v for _, v in months]
    vmax = max(vals) or 1
    best = max(range(len(vals)), key=lambda i: (vals[i], i))
    x0, cw, base, top = 40, 540, 250, 108
    slot = cw / len(months)
    bw = min(30, slot * .64)

    grid = ""
    for f in (0, .5, 1):
        y = base - f * (base - top)
        grid += f'<line x1="{x0}" x2="{x0 + cw}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--line)" stroke-dasharray="{"0" if f == 0 else "2 5"}"/>'
    grid += (f'<text x="{x0}" y="{top - 8}" font-size="11" class="mono mute">{vmax:,}</text>')

    bars, labs = [], []
    for i, ((yy, mm), v) in enumerate(months):
        bx = x0 + i * slot + (slot - bw) / 2
        bh = max(3.0, v / vmax * (base - top)) if v else 3.0
        fill = "var(--accent)" if i == best else "var(--soft)"
        bars.append(f'<rect x="{bx:.1f}" y="{base - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="6" '
                    f'fill="{fill}" {an("bar a-grow", t0 + .35 + i * .06)}/>')
        labs.append(f'<text x="{bx + bw / 2:.1f}" y="{base + 22}" text-anchor="middle" font-size="11" '
                    f'class="mono {"acc mm" if i == best else "mute"}">{dt.date(yy, mm, 1):%b}</text>')
        if i == best:
            cls = "serif acc cc" + ("" if STATIC else " a-pop")
            bars.append(f'<text x="{bx + bw / 2:.1f}" y="{base - bh - 10:.1f}" text-anchor="middle" '
                        f'font-size="20" {an(cls, t0 + 1.35)}>{v:,}</text>')

    bx0 = 616
    b_count, b_day = st["busiest"][1], st["busiest"][0]
    blocks = [
        ("CURRENT STREAK", f'{st["streak"]}', "day" + ("" if st["streak"] == 1 else "s")),
        ("ACTIVE DAYS", f'{st["active"]}', f'of {st["span"]} days'),
        ("BUSIEST DAY", f'{b_count}', fmt_date(b_day)),
    ]
    side = ""
    for i, (lab, big, sub) in enumerate(blocks):
        y = 104 + i * 66
        d = t0 + .6 + i * .22
        side += (f'<text x="{bx0}" y="{y}" font-size="11" letter-spacing="1.6" {an("mono mm mute a-slide", d)}>{lab}</text>'
                 f'<text x="{bx0}" y="{y + 36}" font-size="38" {an("serif ink a-slide", d + .06)}>{esc(big)}</text>'
                 f'<text x="{bx0 + text_width("serif", big, 38) + 10:.0f}" y="{y + 34}" font-size="13" '
                 f'{an("mono mute a-fade", d + .25)}>{esc(sub)}</text>')

    body = f"""{card_bg(W, h)}
<text x="40" y="52" font-size="28" {an("serif ink a-rise", t0)}>Contributions per month</text>
<text x="{W - 40}" y="50" text-anchor="end" font-size="13" {an("mono mute a-fade", t0 + .2)}>last {len(months)} months</text>
<g {an("a-fade", t0 + .2)}>{grid}</g>
{"".join(bars)}
<g {an("a-fade", t0 + .5)}>{"".join(labs)}</g>
<line x1="596" x2="596" y1="84" y2="{base + 8}" stroke="var(--line)" {an("a-fade", t0 + .4)}/>
{side}"""
    return svg_doc(W, h, body, {"serif", "mono", "monob"},
                   f'Contributions per month. Streak {st["streak"]} days, {st["active"]} active days, '
                   f'busiest day {b_count} contributions on {fmt_date(b_day)}')


# =============================================================================
# Tiles
# =============================================================================
TW, TH = 292, 200


def count_frames(n: int, t_start: float, frames: int = 18, step: float = 0.035):
    """Count-up as CSS-timed text frames (CSS cannot change text content)."""
    out = []
    for i in range(frames):
        v = round(n * (1 - (1 - i / frames) ** 3))
        out.append((f"{v:,}", t_start + i * step))
    return out, t_start + frames * step


def card_tile(i: int, tile: dict, contributions: int) -> str:
    t0 = T_TILES + i * .16
    color = f"var(--t{i + 1})"
    big = tile["big"]
    y_big = 118
    parts = []
    if big == "@contributions":
        size = 60
        frames, t_end = count_frames(contributions, t0 + .55)
        final = f"{contributions:,}"
        if not STATIC:
            parts += [f'<text x="24" y="{y_big}" font-size="{size}" {an("serif wh cf", d)}>{esc(txt)}</text>'
                      for txt, d in frames]
        final_attrs = 'class="serif wh"' if STATIC else an("serif wh cfin", t_end)
        parts.append(f'<text x="24" y="{y_big}" font-size="{size}" {final_attrs}>{esc(final)}</text>')
    else:
        parts.append(f'<text x="24" y="{y_big}" font-size="54" {an("serif wh a-rise", t0 + .5)}>{esc(big)}</text>')
    sub = "".join(f'<text x="24" y="{146 + k * 20}" font-size="14" fill-opacity=".88" '
                  f'{an("sans wh a-fade", t0 + .9 + k * .1)}>{esc(s)}</text>' for k, s in enumerate(tile["sub"]))
    ring = ""
    if not STATIC:  # SMIL: a ring that pulses out of the corner
        ring = ('<g class="smil"><circle cx="258" cy="36" r="6" fill="none" stroke="#fff" stroke-width="1.5" opacity="0">'
                f'<animate attributeName="r" values="6;30" dur="3s" begin="{t0 + 1:.2f}s" repeatCount="indefinite"/>'
                f'<animate attributeName="opacity" values="0.7;0" dur="3s" begin="{t0 + 1:.2f}s" repeatCount="indefinite"/>'
                '</circle></g>')
    body = f"""<g {an("a-swing", t0)}>
<rect width="{TW}" height="{TH}" rx="20" fill="{color}"/>
<g clip-path="url(#cl)"><circle cx="{TW - 20}" cy="{TH + 24}" r="96" fill="#fff" fill-opacity=".07"/>
<circle cx="{TW - 20}" cy="{TH + 24}" r="58" fill="#fff" fill-opacity=".07"/>
<rect x="0" y="0" width="100" height="{TH}" fill="url(#tg)" {an("shine a-sweepTile", t0 + 1.6)}/></g>
<text x="24" y="38" font-size="12" letter-spacing="1.8" fill-opacity=".8" {an("mono mm wh a-fade", t0 + .3)}>{esc(tile["label"])}</text>
{ring}
{"".join(parts)}
{sub}
<g transform="translate({TW - 52} {TH - 32})"><path d="M0 0H18M11 -7L18 0L11 7" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" {an("a-nudge", t0 + 1.4)}/></g>
</g>"""
    defs = (f'<clipPath id="cl"><rect width="{TW}" height="{TH}" rx="20"/></clipPath>'
            '<linearGradient id="tg" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
            '<stop offset=".5" stop-color="#fff" stop-opacity=".28"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>')
    return svg_doc(TW, TH, body, {"serif", "sans", "mono", "monob"},
                   f'{tile["label"]}: {tile["big"] if big != "@contributions" else contributions} '
                   f'{" ".join(tile["sub"])}', defs)


# =============================================================================
# Repo cards
# =============================================================================
RW, RH = 446, 214


def card_repo(i: int, repo: dict) -> str:
    t0 = T_REPOS + i * .18
    desc = repo.get("description") or "No description yet."
    lines = wrap(desc, "sans", 14, RW - 64, 3)
    name_size = 26
    while text_width("serif", repo["name"], name_size) > RW - 100 and name_size > 12:
        name_size -= 1
    desc_svg = "".join(f'<text x="30" y="{116 + k * 21}" font-size="14" {an("sans mute a-fade", t0 + .55 + k * .1)}>{esc(l)}</text>'
                       for k, l in enumerate(lines))
    lang = repo.get("language")
    color = repo.get("color") or "var(--accent)"
    fx = 30
    foot = ""
    if lang:
        foot += (f'<circle cx="{fx + 5}" cy="{RH - 30}" r="5" fill="{esc(color)}"/>'
                 f'<text x="{fx + 17}" y="{RH - 26}" font-size="12" class="mono mm ink">{esc(lang)}</text>')
        fx += 17 + text_width("monob", lang, 12) + 22
    star = "M8 .6l2.3 4.8 5.2.7-3.8 3.7.9 5.2L8 12.5 3.4 15l.9-5.2L.5 6.1l5.2-.7z"
    foot += (f'<g transform="translate({fx} {RH - 37}) scale(.82)"><path d="{star}" fill="none" stroke="var(--mute)" stroke-width="1.6" stroke-linejoin="round"/></g>'
             f'<text x="{fx + 18}" y="{RH - 26}" font-size="12" class="mono mute">{int(repo.get("stars", 0)):,}</text>')
    fx += 18 + text_width("mono", f'{int(repo.get("stars", 0)):,}', 12) + 20
    fork = "M4 3.2a1.8 1.8 0 1 0 0 .01M12 3.2a1.8 1.8 0 1 0 0 .01M8 13.2a1.8 1.8 0 1 0 0 .01M4 5v1.2c0 1 .8 1.8 1.8 1.8h4.4c1 0 1.8-.8 1.8-1.8V5M8 8v3.4"
    foot += (f'<g transform="translate({fx} {RH - 37}) scale(.82)"><path d="{fork}" fill="none" stroke="var(--mute)" stroke-width="1.6" stroke-linecap="round"/></g>'
             f'<text x="{fx + 18}" y="{RH - 26}" font-size="12" class="mono mute">{int(repo.get("forks", 0)):,}</text>')

    body = f"""{card_bg(RW, RH, 18)}
<g {an("a-slide", t0)}>
<rect x="0" y="22" width="5" height="{RH - 44}" rx="2.5" fill="var(--accent)" {an("bar a-grow", t0 + .2)}/>
<text x="30" y="46" font-size="11" letter-spacing="1.6" class="mono mm acc">FEATURED</text>
<g transform="translate({RW - 52} 42)"><path d="M0 0H18M11 -7L18 0L11 7" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" {an("a-nudge", t0 + 1)}/></g>
<text x="30" y="84" font-size="{name_size}" class="serif ink">{esc(repo["name"])}</text>
</g>
{desc_svg}
<g {an("a-fade", t0 + .9)}>{foot}</g>"""
    return svg_doc(RW, RH, body, {"serif", "sans", "mono", "monob"},
                   f'Repository {repo["name"]}: {desc}')


# =============================================================================
# README / preview layout
# =============================================================================
def layout(prefix: str, repos: list[dict], picture: bool = False) -> str:
    """HTML block for README.md (picture=True) or the STATIC preview page."""
    def img(name: str, width: str, alt: str) -> str:
        tag = f'<img src="{prefix}{name}" width="{width}" alt="{esc(alt)}">'
        if not picture:
            return tag
        return (f'<picture><source media="(prefers-reduced-motion: reduce)" srcset="cards-static/{name}">'
                f'{tag}</picture>')

    def link(href: str, inner: str) -> str:
        return f'<a href="{esc(href)}">{inner}</a>'

    who = " ".join(PROFILE["name_lines"])
    rows = [
        f'<p align="center">{img("hero.svg", "100%", who + ". " + PROFILE["tagline"])}</p>',
        f'<p align="center">{img("heatmap.svg", "100%", "Contribution graph")}</p>',
        f'<p align="center">{img("activity.svg", "100%", "Contributions per month, with streak, active days and busiest day")}</p>',
        '<p align="center">\n' + "\n".join(
            link(t["href"], img(f"tile-{i + 1}.svg", "32.5%", t["label"]))
            for i, t in enumerate(TILES)) + "\n</p>",
    ]
    for a in range(0, len(repos), 2):  # one paragraph per pair so rows get spacing
        rows.append('<p align="center">\n' + "\n".join(
            link(r["url"], img(f"repo-{a + j + 1}.svg", "49.5%", r["name"]))
            for j, r in enumerate(repos[a:a + 2])) + "\n</p>")
    return "\n\n".join(rows) + "\n"


PREVIEW = """<!doctype html><meta charset="utf-8"><title>README preview (STATIC)</title>
<style>body{{max-width:838px;margin:24px auto;background:#fff;font-family:system-ui}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117}}}}
p{{margin:0 0 16px}}img{{vertical-align:top}}</style>
{body}"""


# =============================================================================
def main():
    print("STATIC (final frame)" if STATIC else "Animated build")
    days, repos = load_data()
    st = stats(days)
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.svg"):
        old.unlink()

    files = {"hero.svg": card_hero(), "heatmap.svg": card_heatmap(days, st),
             "activity.svg": card_activity(days, st)}
    for i, t in enumerate(TILES):
        files[f"tile-{i + 1}.svg"] = card_tile(i, t, st["total"])
    for i, r in enumerate(repos):
        files[f"repo-{i + 1}.svg"] = card_repo(i, r)
    for name, svg in files.items():
        (OUT / name).write_text(svg, encoding="utf-8")
        print(f"  {OUT.name}/{name}  {len(svg.encode()) / 1024:.1f} KB")

    if STATIC:
        (OUT / "preview.html").write_text(PREVIEW.format(body=layout("", repos)), encoding="utf-8")
        print(f"\nOpen {OUT.name}/preview.html and screenshot it.")
    else:
        (ROOT / "README.md").write_text(
            "<!-- Generated by scripts/render_readme_cards.py. Edit the CONFIG block there. -->\n"
            + layout("cards/", repos, picture=REDUCED_MOTION_PICTURE), encoding="utf-8")
        print("  README.md")


if __name__ == "__main__":
    main()
