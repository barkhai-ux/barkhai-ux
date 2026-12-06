#!/usr/bin/env python3
"""Render the animated SVG cards of the GitHub profile README.

Every card is a self-contained SVG that works inside GitHub's image sandbox:
no JavaScript, one inline <style> block (CSS keyframes) plus SMIL, fonts
subset to the exact characters each card uses and embedded as base64 WOFF,
text laid out from the font's hmtx advance widths.

    python profile/render.py                  render every card into profile/cards/
    STATIC=1 python profile/render.py         render the final frame only (no motion)
    python profile/render.py --refresh-icons  rebuild profile/icons.json from simple-icons

Environment:
    GITHUB_TOKEN   token for the GitHub GraphQL API (sample data is used without it)
    PROFILE_LOGIN  GitHub login (defaults to "login" in profile/profile.json)
    CARDS_DIR      output folder (defaults to profile/cards)
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import math
import os
import random
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

from fontTools import subset as ftsubset
from fontTools.ttLib import TTFont
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = Path(os.environ.get("CARDS_DIR") or HERE / "cards")
FONT_DIR = HERE / "fonts"
STATIC = os.environ.get("STATIC") == "1"
UA = "Mozilla/5.0 (X11; Linux x86_64) profile-cards/1.0"

# ----------------------------------------------------------------- palette
BG = "#0F1012"
BORDER = "#26292E"
PANEL = "#16181B"
PANEL2 = "#1C1E22"
TEXT = "#F3EEE6"
MUTED = "#A29C94"
DIM = "#5F5A54"
TANG = "#FF8A3D"
BUTTER = "#FFD45C"
SAGE = "#8FD694"
BLUSH = "#FF9EB1"
INK = "#1A1410"
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]
ACCENT = {"tangerine": TANG, "butter": BUTTER, "sage": SAGE, "blush": BLUSH}
SOLIDS = [TANG, BLUSH, SAGE, BUTTER]
LANG_COLORS = [TANG, BUTTER, SAGE, BLUSH, "#E8DCC8", "#C98B5B", "#7E776F"]
W, HALF, RADIUS = 1280, 630, 18

# ------------------------------------------------------------------ helpers


def n(v) -> str:
    """Compact number for SVG attributes."""
    if isinstance(v, int):
        return str(v)
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def pts(points) -> str:
    return " ".join(f"{n(x)},{n(y)}" for x, y in points)


def esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def pct(t: float, total: float) -> str:
    return n(max(0.0, min(100.0, t / total * 100)))


def rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def hexc(r, g, b) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, round(v))) for v in (r, g, b))


def mix(a: str, b: str, t: float) -> str:
    ra, rb = rgb(a), rgb(b)
    return hexc(*(x + (y - x) * t for x, y in zip(ra, rb)))


def lighten(c, t):
    return mix(c, "#FFFFFF", t)


def darken(c, t):
    return mix(c, "#000000", t)


def luminance(c: str) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb(c)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def fmt(v) -> str:
    if isinstance(v, float) and not v.is_integer():
        return f"{v:,.1f}"
    v = int(v)
    if v >= 100_000:
        return f"{v / 1000:.0f}k"
    if v >= 10_000:
        return f"{v / 1000:.1f}k"
    return f"{v:,}"


def ddate(d: dt.date, year=False) -> str:
    s = f"{d.strftime('%b')} {d.day}"
    return f"{s}, {d.year}" if year else s


def http_get(url: str, headers=None, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def warn(msg: str):
    print(f"  ! {msg}", file=sys.stderr)


# -------------------------------------------------------------------- fonts
FONT_FILES = {
    "B5": ("bricolage-grotesque", "bricolage-grotesque-latin-500-normal.woff"),
    "B7": ("bricolage-grotesque", "bricolage-grotesque-latin-700-normal.woff"),
    "B8": ("bricolage-grotesque", "bricolage-grotesque-latin-800-normal.woff"),
    "M": ("fragment-mono", "fragment-mono-latin-400-normal.woff"),
}
FONT_CDN = "https://cdn.jsdelivr.net/npm/@fontsource/{pkg}@5/files/{file}"


class Font:
    def __init__(self, key: str):
        pkg, file = FONT_FILES[key]
        self.key = key
        self.path = FONT_DIR / file
        if not self.path.exists():
            FONT_DIR.mkdir(parents=True, exist_ok=True)
            print(f"  downloading {file}")
            self.path.write_bytes(http_get(FONT_CDN.format(pkg=pkg, file=file)))
        tt = TTFont(self.path)
        self.upm = tt["head"].unitsPerEm
        self.cmap = tt.getBestCmap()
        self.adv = {g: m[0] for g, m in tt["hmtx"].metrics.items()}
        self.cap_ratio = tt["OS/2"].sCapHeight / self.upm
        self._cache = {}

    def width(self, s: str, size: float, ls: float = 0.0) -> float:
        total = 0
        for ch in s:
            g = self.cmap.get(ord(ch))
            if g is None:
                warn(f"font {self.key} has no glyph for {ch!r}")
                g = ".notdef"
            total += self.adv.get(g, self.upm // 2)
        return total * size / self.upm + ls * len(s)

    def cap(self, size: float) -> float:
        return self.cap_ratio * size

    def data_uri(self, chars) -> str:
        text = "".join(sorted(set(chars) | {" "}))
        if text in self._cache:
            return self._cache[text]
        opts = ftsubset.Options()
        opts.flavor = "woff"
        opts.layout_features = []
        opts.hinting = False
        opts.desubroutinize = True
        opts.notdef_outline = True
        opts.name_IDs = [0, 1, 2, 3, 4, 5, 6]
        font = TTFont(self.path)
        sub = ftsubset.Subsetter(opts)
        sub.populate(text=text)
        sub.subset(font)
        font.flavor = "woff"
        buf = io.BytesIO()
        font.save(buf)
        uri = "data:font/woff;base64," + base64.b64encode(buf.getvalue()).decode()
        self._cache[text] = uri
        return uri


FONTS: dict[str, Font] = {}


def font(key: str) -> Font:
    if key not in FONTS:
        FONTS[key] = Font(key)
    return FONTS[key]


def tw(s: str, f: str, size: float, ls: float = 0.0) -> float:
    return font(f).width(s, size, ls)


def fit(s: str, f: str, size: float, maxw: float, ls: float = 0.0, minsize: float = 9) -> float:
    while size > minsize and tw(s, f, size, ls) > maxw:
        size -= 0.5
    if tw(s, f, size, ls) > maxw:
        warn(f"text does not fit {maxw}px: {s!r}")
    return size


def wrap(s: str, f: str, size: float, maxw: float, maxlines: int = 99) -> list[str]:
    words, lines, cur = s.split(), [], ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if tw(cand, f, size) <= maxw or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > maxlines:
        lines = lines[:maxlines]
        last = lines[-1]
        while last and tw(last + "…", f, size) > maxw:
            last = last[:-1].rstrip()
        lines[-1] = last.rstrip(" ,.;:—-") + "…"
    return lines


# -------------------------------------------------------------------- icons
ICON_SOURCES = ["https://cdn.jsdelivr.net/npm/simple-icons@16/", "https://cdn.jsdelivr.net/npm/simple-icons@10.4.0/"]
ICON_COLOR_OVERRIDES = {"docker": "2496ED", "csharp": "239120", "css": "1572B6"}
ICONS: dict = {}


def load_icons():
    global ICONS
    path = HERE / "icons.json"
    ICONS = json.loads(path.read_text()) if path.exists() else {}


def icon(slug: str, x: float, y: float, size: float, fill: str, extra: str = "") -> str:
    """Simple-icons logo with its 24x24 box placed at x, y (top-left)."""
    data = ICONS.get(slug)
    if not data:
        warn(f"icon {slug!r} missing from icons.json")
        return (f'<rect x="{n(x)}" y="{n(y)}" width="{n(size)}" height="{n(size)}" '
                f'rx="{n(size / 4)}" fill="{fill}"{extra}/>')
    return (f'<path transform="translate({n(x)} {n(y)}) scale({n(size / 24)})" '
            f'd="{data["path"]}" fill="{fill}"{extra}/>')


def brand(slug: str) -> str:
    return "#" + ICONS.get(slug, {}).get("hex", "A29C94")


def brand_on_light(slug: str) -> str:
    c = brand(slug)
    while luminance(c) > 0.42:
        c = darken(c, 0.18)
    return c


def brand_on_dark(slug: str) -> str:
    c = brand(slug)
    if luminance(c) < 0.03:
        return TEXT
    while luminance(c) < 0.16:
        c = lighten(c, 0.2)
    return c


def refresh_icons(slugs: set[str]):
    """Build profile/icons.json from simple-icons (npm, via jsDelivr)."""
    meta = {}
    for base in ICON_SOURCES:
        for rel in ("data/simple-icons.json", "_data/simple-icons.json"):
            try:
                raw = json.loads(http_get(base + rel))
            except Exception:
                continue
            items = raw["icons"] if isinstance(raw, dict) else raw
            for it in items:
                slug = it.get("slug") or slugify_title(it["title"])
                meta.setdefault(slug, it)
            break
    out = {}
    for slug in sorted(slugs):
        for base in ICON_SOURCES:
            try:
                svg = http_get(f"{base}icons/{slug}.svg").decode()
            except Exception:
                continue
            m = re.search(r'<path d="([^"]+)"', svg)
            if not m:
                continue
            it = meta.get(slug, {})
            out[slug] = {
                "title": it.get("title", slug),
                "hex": ICON_COLOR_OVERRIDES.get(slug, it.get("hex", "A29C94")).upper(),
                "path": m.group(1),
            }
            break
        else:
            warn(f"simple-icons has no {slug!r}")
    (HERE / "icons.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"wrote {len(out)} icons to profile/icons.json")


def slugify_title(title: str) -> str:
    repl = {"+": "plus", ".": "dot", "&": "and", "đ": "d", "ħ": "h", "ı": "i", "ĸ": "k",
            "ŀ": "l", "ł": "l", "ß": "ss", "ŧ": "t"}
    s = "".join(repl.get(c, c) for c in title.lower())
    return re.sub(r"[^a-z0-9]", "", s)


# --------------------------------------------------------------------- card
RM_CSS = ("@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}"
          ".smil{display:none}.rm-only{display:inline}}")


class Card:
    def __init__(self, name: str, w: int, h: int, title: str, frame: bool = True):
        self.name, self.w, self.h, self.title, self.frame = name, w, h, title, frame
        self.defs: list[str] = []
        self.body: list[str] = []
        self.css: list[str] = []
        self.anim: list[str] = []
        self.chars: dict[str, set] = defaultdict(set)
        self._n = 0

    def uid(self, p: str = "i") -> str:
        self._n += 1
        return f"{p}{self._n}"

    def add(self, *parts: str):
        self.body.extend(parts)

    def keyframes(self, css: str):
        """Animation CSS: dropped in STATIC mode so the base markup is the final frame."""
        if not STATIC:
            self.anim.append(css)

    def text(self, x, y, s, f="B5", size=16, fill=TEXT, anchor=None, ls=0.0,
             cls=None, opacity=None, attrs="") -> str:
        s = str(s)
        self.chars[f].update(s)
        a = [f'x="{n(x)}"', f'y="{n(y)}"', f'font-family="{f}"', f'font-size="{n(size)}"', f'fill="{fill}"']
        if anchor:
            a.append(f'text-anchor="{anchor}"')
        if ls:
            a.append(f'letter-spacing="{n(ls)}"')
        if cls:
            a.append(f'class="{cls}"')
        if opacity is not None:
            a.append(f'opacity="{n(opacity)}"')
        if attrs:
            a.append(attrs)
        return f"<text {' '.join(a)}>{esc(s)}</text>"

    def spans(self, x, y, parts, f="B5", size=16, anchor=None, ls=0.0, attrs="") -> str:
        """One <text> with coloured <tspan>s: parts = [(text, fill), ...]."""
        inner = []
        for s, fill in parts:
            self.chars[f].update(s)
            inner.append(f'<tspan fill="{fill}">{esc(s)}</tspan>')
        a = f'x="{n(x)}" y="{n(y)}" font-family="{f}" font-size="{n(size)}"'
        if anchor:
            a += f' text-anchor="{anchor}"'
        if ls:
            a += f' letter-spacing="{n(ls)}"'
        return f"<text {a} {attrs}>{''.join(inner)}</text>"

    def motion(self, animated: str, still: str) -> str:
        """SMIL markup with a still twin that shows under reduced motion / STATIC=1."""
        if STATIC:
            return still
        return f'<g class="smil">{animated}</g><g class="rm-only">{still}</g>'

    def eyebrow(self, x, y, label, color=TANG) -> str:
        return (f'<rect x="{n(x)}" y="{n(y - 8)}" width="7" height="7" rx="1.5" fill="{color}"/>'
                + self.text(x + 15, y, label.upper(), "M", 12, MUTED, ls=2))

    def header(self, num: int, label: str, title: str, sub: str = "", x: float = 40,
               color=TANG, sample: bool = False):
        self.add(self.eyebrow(x, 42, f"{num:02d} / {label}", color))
        size = fit(title, "B7", 28, self.w - 2 * x - (tw(sub, "M", 13) + 24 if sub else 0))
        self.add(self.text(x, 80, title, "B7", size))
        right = self.w - x
        if sample:
            self.add(self.sample_chip(right, 30))
        if sub:
            self.add(self.text(right, 80, sub, "M", 13, MUTED, anchor="end"))

    def sample_chip(self, right, top, dark=False) -> str:
        label = "SAMPLE DATA"
        w = tw(label, "M", 10, 1.2) + 18
        col = INK if dark else BUTTER
        return (f'<rect x="{n(right - w)}" y="{n(top)}" width="{n(w)}" height="20" rx="10" fill="none" '
                f'stroke="{col}" stroke-opacity=".8"/>'
                + self.text(right - w / 2, top + 14, label, "M", 10, col, anchor="middle", ls=1.2))

    def render(self) -> str:
        faces = []
        for key in ("B5", "B7", "B8", "M"):
            if self.chars.get(key):
                faces.append(f"@font-face{{font-family:{key};src:url({font(key).data_uri(self.chars[key])}) "
                             f"format('woff')}}")
        css = "".join(faces) + "text{font-kerning:none;font-variant-ligatures:none;white-space:pre}"
        css += "".join(self.css)
        if not STATIC:
            css += ".rm-only{display:none}" + "".join(self.anim) + RM_CSS
        w, h = self.w, self.h
        frame = clip = ""
        if self.frame:
            frame = (f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="{RADIUS}" fill="{BG}" '
                     f'stroke="{BORDER}"/>')
            clip = f'<clipPath id="cardclip"><rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="{RADIUS - 1}"/></clipPath>'
        body = "".join(self.body)
        if self.frame:
            body = f'<g clip-path="url(#cardclip)">{body}</g>'
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
                f'fill="none" role="img" aria-label="{esc(self.title)}"><title>{esc(self.title)}</title>'
                f'<style>{css}</style><defs>{clip}{"".join(self.defs)}</defs>{frame}{body}</svg>')

    def save(self):
        OUT.mkdir(parents=True, exist_ok=True)
        svg = self.render()
        (OUT / f"{self.name}.svg").write_text(svg)
        print(f"  {self.name}.svg  {len(svg) / 1024:.0f} KB")


# ===================================================================== data
GRAPHQL = "https://api.github.com/graphql"

Q_USER = """
query($login: String!) {
  user(login: $login) {
    login name bio location company createdAt avatarUrl databaseId
    followers { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    repositoriesContributedTo(contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]) { totalCount }
    allRepos: repositories(ownerAffiliations: OWNER, privacy: PUBLIC) { totalCount }
    contributionsCollection {
      totalPullRequestReviewContributions
      contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
    }
  }
}"""

Q_REPOS = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false) {
      pageInfo { hasNextPage endCursor }
      nodes { name stargazerCount
        languages(first: 12, orderBy: {field: SIZE, direction: DESC}) { edges { size node { name } } } }
    }
  }
}"""

Q_YEAR = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      contributionCalendar { weeks { contributionDays { date contributionCount } } }
    }
  }
}"""


def gql(token: str, query: str, **variables) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(GRAPHQL, data=body, headers={
        "Authorization": f"bearer {token}", "User-Agent": UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.load(r)
    if d.get("errors"):
        raise RuntimeError(d["errors"][0].get("message", "GraphQL error"))
    return d["data"]


def days_of(cal: dict) -> dict[dt.date, int]:
    return {dt.date.fromisoformat(d["date"]): d["contributionCount"]
            for w in cal["weeks"] for d in w["contributionDays"]}


def fetch_github(login: str, token: str, today: dt.date) -> dict:
    u = gql(token, Q_USER, login=login)["user"]
    if not u:
        raise RuntimeError(f"user {login!r} not found")
    repos, cursor = [], None
    while True:
        r = gql(token, Q_REPOS, login=login, cursor=cursor)["user"]["repositories"]
        repos += r["nodes"]
        if not r["pageInfo"]["hasNextPage"]:
            break
        cursor = r["pageInfo"]["endCursor"]
    created = dt.datetime.fromisoformat(u["createdAt"].replace("Z", "+00:00")).date()
    calendar: dict[dt.date, int] = {}
    commits = 0
    for year in range(created.year, today.year + 1):
        start = max(created, dt.date(year, 1, 1))
        end = min(today, dt.date(year, 12, 31))
        c = gql(token, Q_YEAR, login=login, **{"from": f"{start}T00:00:00Z", "to": f"{end}T23:59:59Z"})
        cc = c["user"]["contributionsCollection"]
        commits += cc["totalCommitContributions"]
        calendar.update(days_of(cc["contributionCalendar"]))
    calendar.update(days_of(u["contributionsCollection"]["contributionCalendar"]))
    langs: dict[str, int] = defaultdict(int)
    for repo in repos:
        for e in repo["languages"]["edges"]:
            langs[e["node"]["name"]] += e["size"]
    return {
        "sample": False,
        "login": u["login"],
        "name": u["name"] or u["login"],
        "bio": u["bio"] or "",
        "location": u["location"] or "",
        "company": u["company"] or "",
        "avatar_url": f"https://avatars.githubusercontent.com/u/{u['databaseId']}?s=320&v=4",
        "created": created,
        "followers": u["followers"]["totalCount"],
        "prs": u["pullRequests"]["totalCount"],
        "issues": u["issues"]["totalCount"],
        "reviews": u["contributionsCollection"]["totalPullRequestReviewContributions"],
        "contributed_to": u["repositoriesContributedTo"]["totalCount"],
        "repos": u["allRepos"]["totalCount"],
        "stars": sum(r["stargazerCount"] for r in repos),
        "commits": commits,
        "year_total": u["contributionsCollection"]["contributionCalendar"]["totalContributions"],
        "calendar": {d: c for d, c in calendar.items() if d <= today},
        "languages": sorted(langs.items(), key=lambda kv: -kv[1]),
    }


def sample_github(login: str, today: dt.date) -> dict:
    rnd = random.Random(42)
    created = today - dt.timedelta(days=700)
    cal = {}
    d = created
    while d <= today:
        busy = 0.55 + 0.35 * math.sin(d.toordinal() / 23)
        cal[d] = 0 if rnd.random() > busy else int(rnd.expovariate(0.22)) + 1
        d += dt.timedelta(days=1)
    for k in range(9):
        cal[today - dt.timedelta(days=k)] = rnd.randint(2, 9)
    year = sum(c for d, c in cal.items() if d > today - dt.timedelta(days=365))
    return {
        "sample": True, "login": login, "name": login, "bio": "", "location": "", "company": "",
        "avatar_url": None, "created": created, "followers": 24, "prs": 38, "issues": 17, "reviews": 9,
        "contributed_to": 6, "repos": 31, "stars": 42, "commits": 864, "year_total": year, "calendar": cal,
        "languages": [("TypeScript", 812000), ("Python", 301000), ("JavaScript", 120000),
                      ("CSS", 64000), ("Dart", 41000), ("HTML", 18000), ("Shell", 6000)],
    }


ACH_NAMES = {
    "pull-shark": "Pull Shark", "pair-extraordinaire": "Pair Extraordinaire", "quickdraw": "Quickdraw",
    "yolo": "YOLO", "starstruck": "Starstruck", "galaxy-brain": "Galaxy Brain",
    "public-sponsor": "Public Sponsor", "arctic-code-vault-contributor": "Arctic Code Vault",
    "heart-on-your-sleeve": "Heart On Your Sleeve", "open-sourcerer": "Open Sourcerer",
    "mars-2020-contributor": "Mars 2020",
}
ACH_DESC = {
    "pull-shark": "merged pull requests", "pair-extraordinaire": "co-authored PRs",
    "quickdraw": "closed fast", "yolo": "merged unreviewed", "starstruck": "starred repository",
    "galaxy-brain": "accepted answers", "public-sponsor": "sponsored open source",
    "arctic-code-vault-contributor": "2020 code vault", "heart-on-your-sleeve": "reacted with heart",
    "open-sourcerer": "PRs in many repos", "mars-2020-contributor": "helped Ingenuity fly",
}


def fetch_achievements(login: str) -> list[dict]:
    page = http_get(f"https://github.com/{login}?tab=achievements").decode("utf-8", "replace")
    found: dict[str, dict] = {}
    pat = re.compile(r'<a[^>]*href="/%s\?achievement=([a-z0-9-]+)[^"]*"[^>]*>(.*?)</a>' % re.escape(login),
                     re.S | re.I)
    for m in pat.finditer(page):
        slug, inner = m.group(1).lower(), m.group(2)
        name = re.search(r'alt="Achievement: ([^"]+)"', inner)
        tier = re.search(r"achievement-tier-label[^>]*>\s*x(\d+)", inner)
        item = found.setdefault(slug, {"slug": slug, "name": ACH_NAMES.get(slug, slug.replace("-", " ").title()),
                                       "tier": 1})
        if name:
            item["name"] = name.group(1).replace("&amp;", "&")
        if tier:
            item["tier"] = max(item["tier"], int(tier.group(1)))
    if not found and "achievement" not in page:
        raise RuntimeError("achievements page has no achievements markup")
    return list(found.values())


SAMPLE_ACH = [{"slug": "pull-shark", "name": "Pull Shark", "tier": 2},
              {"slug": "quickdraw", "name": "Quickdraw", "tier": 1},
              {"slug": "yolo", "name": "YOLO", "tier": 1},
              {"slug": "pair-extraordinaire", "name": "Pair Extraordinaire", "tier": 1}]


def load_avatar(url: str | None, name: str) -> tuple[Image.Image, bool]:
    if url:
        try:
            img = Image.open(io.BytesIO(http_get(url))).convert("RGB")
            s = min(img.size)
            img = img.crop(((img.width - s) // 2, (img.height - s) // 2,
                            (img.width + s) // 2, (img.height + s) // 2))
            return img.resize((320, 320), Image.LANCZOS), False
        except Exception as e:  # noqa: BLE001
            warn(f"avatar download failed ({e}); using a sample avatar")
    # sample avatar: warm radial blobs, clearly not a photo
    img = Image.new("RGB", (320, 320), rgb(PANEL2))
    px = img.load()
    for y in range(320):
        for x in range(320):
            a = math.hypot(x - 110, y - 100) / 260
            b = math.hypot(x - 230, y - 240) / 220
            c = mix(mix(TANG, PANEL2, min(1, a)), BUTTER, max(0, 0.7 - b))
            px[x, y] = rgb(c)
    return img, True


def jpeg_uri(img: Image.Image, size: int, q: int = 82) -> str:
    buf = io.BytesIO()
    img.resize((size, size), Image.LANCZOS).save(buf, "JPEG", quality=q, optimize=True, progressive=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# ------------------------------------------------------------ derived stats

def streaks(cal: dict[dt.date, int], today: dt.date) -> dict:
    days = sorted(d for d in cal if d <= today)
    longest = (0, today, today)
    run, start = 0, None
    for d in days:
        if cal[d] > 0:
            if run == 0:
                start = d
            run += 1
            if run > longest[0]:
                longest = (run, start, d)
        else:
            run = 0
    # current streak: today may still be empty without breaking it
    cur, end = 0, today if cal.get(today, 0) > 0 else today - dt.timedelta(days=1)
    d = end
    while cal.get(d, 0) > 0:
        cur += 1
        d -= dt.timedelta(days=1)
    first = days[0] if days else today
    return {
        "total": sum(cal.values()), "first": first,
        "current": cur, "current_start": d + dt.timedelta(days=1), "current_end": end,
        "longest": longest[0], "longest_start": longest[1], "longest_end": longest[2],
    }


def rank_of(s: dict) -> tuple[str, float]:
    """github-readme-stats style rank: weighted CDFs of the user's numbers."""
    def expo(x):
        return 1 - 2 ** -x

    def lognorm(x):
        return x / (1 + x)
    parts = [(2, expo(s["commits"] / 250)), (3, expo(s["prs"] / 50)), (1, expo(s["issues"] / 25)),
             (1, expo(s["reviews"] / 2)), (4, lognorm(s["stars"] / 50)), (1, lognorm(s["followers"] / 10))]
    score = sum(w * v for w, v in parts) / sum(w for w, _ in parts)
    percentile = (1 - score) * 100
    for limit, level in ((1, "S"), (12.5, "A+"), (25, "A"), (37.5, "A-"), (50, "B+")):
        if percentile <= limit:
            return level, percentile
    return "B", percentile


def levels(values: list[int]) -> list[int]:
    """Heat level 0-5 per value, by quartiles of the non-zero days."""
    nz = sorted(v for v in values if v > 0)
    if not nz:
        return [0] * len(values)
    qs = [nz[min(len(nz) - 1, int(len(nz) * f))] for f in (0.25, 0.5, 0.75, 0.92)]
    out = []
    for v in values:
        if v <= 0:
            out.append(0)
        else:
            out.append(1 + sum(v > q for q in qs))
    return out


# ==================================================================== cards

def kf(name: str, total: float, stops: list[tuple[float, str]]) -> str:
    """@keyframes from (seconds, declarations) stops; times are clamped to [0, total]."""
    merged: dict[str, list[str]] = {}
    for t, decl in sorted(stops, key=lambda s: s[0]):
        merged.setdefault(pct(t, total), []).append(decl)
    body = "".join(f"{p}%{{{';'.join(d)}}}" for p, d in merged.items())
    return f"@keyframes {name}{{{body}}}"


def rounded_path(x, y, w, h, radii) -> str:
    tl, tr, br, bl = radii
    return (f"M{n(x + tl)} {n(y)}H{n(x + w - tr)}Q{n(x + w)} {n(y)} {n(x + w)} {n(y + tr)}"
            f"V{n(y + h - br)}Q{n(x + w)} {n(y + h)} {n(x + w - br)} {n(y + h)}"
            f"H{n(x + bl)}Q{n(x)} {n(y + h)} {n(x)} {n(y + h - bl)}V{n(y + tl)}Q{n(x)} {n(y)} {n(x + tl)} {n(y)}Z")


PIN = ('<path d="M9 1.6c-3.3 0-6 2.6-6 5.9 0 4.4 6 9 6 9s6-4.6 6-9c0-3.3-2.7-5.9-6-5.9Z"/>'
       '<circle cx="9" cy="7.4" r="2.2"/>')
CAP = '<path d="M1 7l8-4 8 4-8 4-8-4Z"/><path d="M4.5 9.2v3.9c0 1.4 2 2.6 4.5 2.6s4.5-1.2 4.5-2.6V9.2M17 7v5"/>'
BOOK = ('<path d="M9 4.6C7.5 3.4 5.2 3 2 3v11c3.2 0 5.5.4 7 1.6 1.5-1.2 3.8-1.6 7-1.6V3c-3.2 0-5.5.4-7 1.6Z"/>'
        '<path d="M9 4.6v11"/>')


def line_icon(markup: str, x, y, color, sw=1.6) -> str:
    return (f'<g transform="translate({n(x)} {n(y)})" stroke="{color}" stroke-width="{sw}" '
            f'stroke-linecap="round" stroke-linejoin="round" fill="none">{markup}</g>')


def weekly(cal: dict, today: dt.date, weeks: int = 52) -> list[int]:
    out = []
    for k in range(weeks):
        end = today - dt.timedelta(days=7 * (weeks - 1 - k))
        out.append(sum(cal.get(end - dt.timedelta(days=i), 0) for i in range(7)))
    return out


# ------------------------------------------------------------------ header
def card_header(ctx) -> Card:
    cfg, g = ctx["cfg"], ctx["gh"]
    name = cfg.get("name") or g["name"]
    c = Card("header", W, 560, f"{name} — GitHub profile header")
    CX, CY, R = 290, 280, 118
    rnd = random.Random(f"{g['login']}-tiles")

    c.defs.append(
        f'<radialGradient id="glow" cx="{CX}" cy="{CY}" r="300" gradientUnits="userSpaceOnUse">'
        f'<stop offset="0" stop-color="{TANG}" stop-opacity=".16"/><stop offset="1" stop-color="{TANG}" stop-opacity="0"/>'
        f'</radialGradient>'
        f'<pattern id="dots" width="22" height="22" patternUnits="userSpaceOnUse">'
        f'<circle cx="2" cy="2" r="1.1" fill="#24272C"/></pattern>'
        f'<radialGradient id="dotfade" cx="{CX}" cy="{CY}" r="290" gradientUnits="userSpaceOnUse">'
        f'<stop offset=".35" stop-color="#fff"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>'
        f'<mask id="dotmask"><rect width="600" height="560" fill="url(#dotfade)"/></mask>'
        f'<linearGradient id="ringG" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{TANG}"/>'
        f'<stop offset=".5" stop-color="{BUTTER}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient>'
        f'<linearGradient id="scanG" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
        f'<stop offset=".7" stop-color="#FFF6E8" stop-opacity=".45"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>'
        f'</linearGradient>'
        f'<clipPath id="av"><circle cx="{CX}" cy="{CY}" r="{R}"/></clipPath>')
    c.add(f'<rect width="600" height="560" fill="url(#dots)" mask="url(#dotmask)"/>',
          f'<circle cx="{CX}" cy="{CY}" r="300" fill="url(#glow)"/>')

    # halo: 52 weekly bars in heat colours
    weeks = weekly(g["calendar"], ctx["today"])
    lv = levels(weeks)
    top = max(weeks) or 1
    bars = []
    for i, (v, l) in enumerate(zip(weeks, lv)):
        ang = i * 360 / 52
        ln = 7 + 27 * math.sqrt(v / top)
        bars.append(f'<g transform="rotate({n(ang)} {CX} {CY})"><rect class="hb" style="--d:{n(i * .025)}s;--w:{n(i * 3.2 / 52)}s" '
                    f'x="{CX - 2.5}" y="{n(CY - 147 - ln)}" width="5" height="{n(ln)}" rx="2.5" '
                    f'fill="{HEAT[max(l, 1)] if v else HEAT[0]}"/></g>')
    c.add(f'<g>{"".join(bars)}</g>')
    c.keyframes(".hb{transform-box:fill-box;transform-origin:50% 100%;"
                "animation:hbg 1.1s cubic-bezier(.2,.9,.3,1.2) var(--d) both,hbw 3.2s ease-in-out var(--w) infinite}"
                "@keyframes hbg{from{transform:scaleY(0)}}@keyframes hbw{0%,100%{opacity:1}50%{opacity:.55}}")

    # orbit: 8 tech logos on a dashed circle
    orbit = cfg.get("orbit", [])[:8]
    chips = []
    for i, slug in enumerate(orbit):
        a = math.radians(-90 + i * 360 / max(1, len(orbit)))
        x, y = CX + 218 * math.cos(a), CY + 218 * math.sin(a)
        chips.append(f'<g transform="translate({n(x)} {n(y)})"><g class="cr">'
                     f'<circle r="20" fill="#17191C" stroke="#30343A"/>'
                     f'{icon(slug, -11, -11, 22, brand_on_dark(slug))}</g></g>')
    c.add(f'<circle cx="{CX}" cy="{CY}" r="218" stroke="#2C2F35" stroke-dasharray="3 9"/>',
          f'<g class="orb">{"".join(chips)}</g>')
    c.keyframes(f".orb{{transform-origin:{CX}px {CY}px;animation:spin 60s linear infinite}}"
                ".cr{transform-box:fill-box;transform-origin:center;animation:spin 60s linear infinite reverse}"
                "@keyframes spin{to{transform:rotate(360deg)}}")

    # spinning gradient ring
    c.add(f'<circle cx="{CX}" cy="{CY}" r="{R + 21}" stroke="#2A2D32" stroke-dasharray="1 5"/>',
          f'<g class="ring"><circle cx="{CX}" cy="{CY}" r="{R + 12}" stroke="url(#ringG)" stroke-width="6"/></g>')
    c.keyframes(f".ring{{transform-origin:{CX}px {CY}px;animation:spin 9s linear infinite}}")

    # avatar mosaic -> photo
    img = ctx["avatar"]
    step = math.sqrt(math.pi * R * R / 468)
    cols = int(2 * R / step) + 1
    small = img.resize((cols, cols), Image.BOX).load()
    tiles = []
    for gy in range(cols):
        for gx in range(cols):
            x = CX - R + gx * step
            y = CY - R + gy * step
            mx, my = x + step / 2, y + step / 2
            dist = math.hypot(mx - CX, my - CY)
            if dist > R - step * 0.2:
                continue
            col = hexc(*small[min(gx, cols - 1), min(gy, cols - 1)])
            ang = math.atan2(my - CY, mx - CX) + rnd.uniform(-.6, .6)
            fly = rnd.uniform(90, 260)
            dx, dy = math.cos(ang) * fly, math.sin(ang) * fly
            d = dist / R * 0.9 + rnd.uniform(0, .3)
            tiles.append(f'<rect class="tl" style="--dx:{n(dx)}px;--dy:{n(dy)}px;--r:{rnd.randint(-200, 200)}deg;'
                         f'--d:{n(d)}s" x="{n(x + .5)}" y="{n(y + .5)}" width="{n(step - 1)}" height="{n(step - 1)}" '
                         f'rx="1.6" fill="{col}"/>')
    ctx["tile_count"] = len(tiles)
    c.add(f'<circle cx="{CX}" cy="{CY}" r="{R}" fill="#121316"/>',
          f'<g>{"".join(tiles)}</g>',
          f'<image class="ph" href="{ctx["avatar_uri"]}" x="{CX - R}" y="{CY - R}" width="{2 * R}" height="{2 * R}" '
          f'clip-path="url(#av)" preserveAspectRatio="xMidYMid slice"/>',
          f'<g clip-path="url(#av)"><rect class="scan" x="{CX - R}" y="{CY - R - 70}" width="{2 * R}" height="70" '
          f'fill="url(#scanG)" opacity="0"/></g>',
          f'<circle cx="{CX}" cy="{CY}" r="{R - 1}" stroke="#000" stroke-opacity=".25" stroke-width="2"/>')
    c.keyframes(".tl{transform-box:fill-box;transform-origin:center;"
                "animation:tl 14s cubic-bezier(.2,.75,.25,1) var(--d) infinite both}"
                "@keyframes tl{0%{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.3);opacity:0}"
                "4%{opacity:1}16%,78%{transform:none;opacity:1}"
                "90%,100%{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.3);opacity:0;"
                "animation-timing-function:ease-in}}"
                ".ph{animation:ph 14s ease-in-out infinite both}"
                "@keyframes ph{0%,24%{opacity:0}34%,73%{opacity:1}80%,100%{opacity:0}}"
                ".scan{animation:scan 14s linear infinite both}"
                f"@keyframes scan{{0%,38%{{opacity:0;transform:none}}40%{{opacity:1}}"
                f"54%{{opacity:1;transform:translateY({2 * R + 70}px)}}"
                f"55%,100%{{opacity:0;transform:translateY({2 * R + 70}px)}}}}")

    # status bubble on the ring
    status = cfg.get("status", "")
    if status:
        a = math.radians(50)
        bx, by = CX + (R + 12) * math.cos(a) - 14, CY + (R + 12) * math.sin(a)
        bw = 30 + tw(status, "M", 13) + 14
        c.add(f'<g><rect x="{n(bx)}" y="{n(by - 17)}" width="{n(bw)}" height="34" rx="17" fill="#17191C" '
              f'stroke="{BORDER}" stroke-width="1.5"/>'
              f'<circle class="pulse" cx="{n(bx + 17)}" cy="{n(by)}" r="7" fill="{SAGE}" opacity=".35"/>'
              f'<circle cx="{n(bx + 17)}" cy="{n(by)}" r="4.5" fill="{SAGE}"/>'
              + c.text(bx + 30, by + 4.5, status, "M", 13, TEXT) + "</g>")
        c.keyframes(".pulse{transform-box:fill-box;transform-origin:center;animation:pulse 2s ease-out infinite}"
                    "@keyframes pulse{0%{transform:scale(.6);opacity:.6}100%{transform:scale(1.9);opacity:0}}")

    # right column
    x0 = 600
    right = W - 48
    fu = []
    fu.append(c.spans(x0, 104, [("~/github", SAGE), (" $ ", MUTED), ("whoami", TEXT)], "M", 17))
    size = fit(name, "B8", 70, right - x0)
    fu.append(c.text(x0 - 3, 182, name, "B8", size, TEXT, ls=-1))

    # typewriter: a card-coloured cover slides right in steps and carries the cursor
    roles = cfg.get("roles", [])[:4] or [g["bio"] or "Developer"]
    ty = 234
    pre = "> "
    tx = x0 + tw(pre, "M", 22)
    cw = tw("M", "M", 22)
    maxw = max(len(r) for r in roles) * cw
    c.defs.append(f'<clipPath id="twc"><rect x="{n(tx - 2)}" y="{ty - 26}" width="{n(maxw + 24)}" height="36"/></clipPath>')
    slot = 16 / len(roles)
    tw_groups = []
    for i, role in enumerate(roles):
        L = len(role) * cw
        s0 = i * slot
        td = min(1.6, 0.075 * len(role))
        tw_groups.append(
            f'<g class="tr{i}" opacity="{1 if i == 0 else 0}">' + c.text(tx, ty, role, "M", 22, TEXT)
            + f'<g class="tc{i}" transform="translate({n(L) if i == 0 else 0} 0)">'
            f'<rect x="{n(tx)}" y="{ty - 24}" width="{n(maxw + 30)}" height="32" fill="{BG}"/>'
            f'<rect class="cur" x="{n(tx + 2)}" y="{ty - 19}" width="11" height="24" rx="1.5" fill="{TANG}"/></g></g>')
        vis = [(s0, "opacity:1"), (s0 + slot - .3, "opacity:0"), (16, "opacity:0")]
        if i > 0:
            vis.insert(0, (0, "opacity:0"))
        c.keyframes(kf(f"tr{i}", 16, vis)
                    + kf(f"tc{i}", 16, [(0, "transform:translateX(0)"),
                                       (s0, f"transform:translateX(0);animation-timing-function:steps({len(role)},end)"),
                                       (s0 + td, f"transform:translateX({n(L)}px)"),
                                       (s0 + slot - .9, f"transform:translateX({n(L)}px);animation-timing-function:steps({len(role)},end)"),
                                       (s0 + slot - .45, "transform:translateX(0)"),
                                       (16, "transform:translateX(0)")])
                    + f".tr{i}{{animation:tr{i} 16s step-end infinite}}.tc{i}{{animation:tc{i} 16s linear infinite}}")
    c.keyframes(".cur{animation:blink 1s step-end infinite}@keyframes blink{50%{opacity:0}}")
    fu.append(c.text(x0, ty, pre, "M", 22, TANG) + f'<g clip-path="url(#twc)">{"".join(tw_groups)}</g>')

    # info lines
    years = cfg.get("college_years", "")
    lines = [
        (PIN, TANG, [(cfg.get("location") or g["location"] or "Earth", TEXT)]),
        (CAP, BUTTER, [(cfg.get("college") or g["company"] or "", TEXT)] + ([(f"  ·  {years}", MUTED)] if years else [])),
        (BOOK, SAGE, [("Learning  ", MUTED), (cfg.get("learning", ""), TEXT)]),
    ]
    for k, (ic, col, parts) in enumerate(lines):
        y = 296 + k * 36
        fu.append(line_icon(ic, x0, y - 14, col) + c.spans(x0 + 30, y, parts, "B5", 18))

    # numbers
    stats = [(g["followers"], "FOLLOWERS", TANG), (g["stars"], "STARS", BUTTER),
             (g["repos"], "PUBLIC REPOS", SAGE), (g["year_total"], "CONTRIBS / YEAR", BLUSH)]
    row = []
    for k, (v, label, col) in enumerate(stats):
        x = x0 + k * 160
        row.append(f'<rect x="{x}" y="414" width="22" height="3" rx="1.5" fill="{col}"/>'
                   + c.text(x, 458, fmt(v), "B7", 34, TEXT) + c.text(x, 482, label, "M", 11, MUTED, ls=1.4))
    fu.append("".join(row))
    for k, part in enumerate(fu):
        c.add(f'<g class="fu" style="--d:{n(.15 + k * .12)}s">{part}</g>')
    c.keyframes(".fu{animation:fu .9s cubic-bezier(.2,.8,.2,1) var(--d) both}"
                "@keyframes fu{from{opacity:0;transform:translateY(14px)}}")
    if g["sample"]:
        c.add(c.sample_chip(W - 40, 26))
    return c


# ------------------------------------------------------------------- about
def card_about(ctx) -> Card:
    cfg, g = ctx["cfg"], ctx["gh"]
    msgs = []
    for q, a in cfg.get("about", [])[:4]:
        msgs += [("q", q), ("a", a)]
    F, SZ, LH, PX, PY = "B5", 18, 27, 20, 14
    cap = font(F).cap(SZ)
    layout, y = [], 122
    for i, (side, txt) in enumerate(msgs):
        if i and side == "q":
            y += 12
        lines = wrap(txt, F, SZ, 600)
        bw = max(tw(l, F, SZ) for l in lines) + 2 * PX
        bh = 2 * PY + (len(lines) - 1) * LH + cap + 8
        bx = 48 if side == "q" else W - 48 - bw
        layout.append((side, lines, bx, y, bw, bh))
        y += bh + 12
    H = int(y + 92)
    name = cfg.get("name") or g["name"]
    c = Card("about", W, H, f"About {name} — a chat")
    c.defs.append(f'<clipPath id="mav"><circle cx="64" cy="48" r="24"/></clipPath>')

    # app chrome
    c.add(f'<rect x="1" y="1" width="{W - 2}" height="94" fill="#131417"/>',
          f'<path d="M1 95H{W - 1}" stroke="{BORDER}"/>',
          f'<circle cx="64" cy="48" r="25" fill="{PANEL2}"/>',
          f'<image href="{ctx["avatar_uri_small"]}" x="40" y="24" width="48" height="48" clip-path="url(#mav)"/>',
          f'<circle class="on" cx="83" cy="67" r="7" fill="{SAGE}" opacity=".4"/>',
          f'<circle cx="83" cy="67" r="6.5" fill="{SAGE}" stroke="#131417" stroke-width="3"/>',
          c.text(104, 44, name, "B7", 20),
          c.spans(104, 69, [("online", SAGE), (" · usually replies in a commit", MUTED)], "M", 13),
          c.eyebrow(W - 40 - tw("02 / ABOUT ME", "M", 12, 2) - 15, 52, "02 / ABOUT ME"))
    c.keyframes(".on{transform-box:fill-box;transform-origin:center;animation:on 2.4s ease-out infinite}"
                "@keyframes on{0%{transform:scale(.7);opacity:.6}100%{transform:scale(2);opacity:0}}")

    total, gap = 22.0, 2.3
    parts = []
    for i, (side, lines, bx, by, bw, bh) in enumerate(layout):
        t = 1.2 + i * gap
        q = side == "q"
        fill, col = (PANEL2, TEXT) if q else (TANG, INK)
        radii = (18, 18, 18, 5) if q else (18, 18, 5, 18)
        base = by + (bh - (len(lines) - 1) * LH) / 2 + cap / 2
        txt = "".join(c.text(bx + PX, base + k * LH, l, F, SZ, col) for k, l in enumerate(lines))
        origin = "left bottom" if q else "right bottom"
        parts.append(f'<g class="bb{i}" style="transform-origin:{origin}"><path d="{rounded_path(bx, by, bw, bh, radii)}" '
                     f'fill="{fill}"/>{txt}</g>')
        # typing indicator in the same slot
        iw, ih = 70, 40
        ix = bx if q else W - 48 - iw
        dots = "".join(f'<circle class="dt" style="animation-delay:{n(k * .15)}s" cx="{ix + 21 + k * 14}" '
                       f'cy="{by + ih / 2}" r="4.5" fill="{MUTED if q else TANG}"/>' for k in range(3))
        parts.append(f'<g class="ty{i}" opacity="0"><path d="{rounded_path(ix, by, iw, ih, radii)}" '
                     f'fill="{PANEL2 if q else "#3A2617"}"/>{dots}</g>')
        c.keyframes(kf(f"bb{i}", total, [
            (0, "opacity:0;transform:translateY(10px) scale(.9)"),
            (t, "opacity:0;transform:translateY(10px) scale(.9);animation-timing-function:cubic-bezier(.2,.9,.3,1.25)"),
            (t + .4, "opacity:1;transform:none"), (total - 1.3, "opacity:1;transform:none"),
            (total - .6, "opacity:0;transform:translateY(-6px)"), (total, "opacity:0")])
            + kf(f"ty{i}", total, [(0, "opacity:0"), (t - 1.15, "opacity:0"), (t - 1.0, "opacity:1"),
                                    (t - .08, "opacity:1"), (t, "opacity:0"), (total, "opacity:0")])
            + f".bb{i}{{transform-box:fill-box;animation:bb{i} {n(total)}s linear infinite both}}"
            f".ty{i}{{animation:ty{i} {n(total)}s linear infinite both}}")
    c.keyframes(".dt{transform-box:fill-box;transform-origin:center;animation:dt .9s ease-in-out infinite}"
                "@keyframes dt{0%,60%,100%{transform:none;opacity:.55}30%{transform:translateY(-5px);opacity:1}}")
    c.add(*parts)

    # composer bar
    yb = H - 70
    c.add(f'<rect x="40" y="{yb}" width="{W - 80}" height="46" rx="23" fill="{PANEL}" stroke="{BORDER}"/>',
          c.text(66, yb + 28, f"Message {name.split()[0]}…", "M", 14, DIM),
          f'<circle cx="{W - 64}" cy="{yb + 23}" r="17" fill="{TANG}"/>',
          f'<path d="M{W - 71} {yb + 23}h13M{W - 64} {yb + 16}l7 7-7 7" stroke="{INK}" stroke-width="2.2" '
          f'stroke-linecap="round" stroke-linejoin="round"/>')
    return c


# --------------------------------------------------------------- tech stack
def ball_defs(slugs) -> str:
    out = [
        '<radialGradient id="ballG" cx=".4" cy=".34" r=".72" fx=".33" fy=".27">'
        '<stop offset="0" stop-color="#FFFFFF"/><stop offset=".32" stop-color="#F6F1E9"/>'
        '<stop offset=".7" stop-color="#DCD3C6"/><stop offset="1" stop-color="#B7AD9E"/></radialGradient>',
        '<radialGradient id="rimG" cx=".5" cy=".5" r=".5"><stop offset=".74" stop-color="#3B3127" stop-opacity="0"/>'
        '<stop offset="1" stop-color="#3B3127" stop-opacity=".42"/></radialGradient>',
        '<radialGradient id="specG"><stop offset="0" stop-color="#fff" stop-opacity=".95"/>'
        '<stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>',
        '<radialGradient id="shadowG"><stop offset="0" stop-color="#000" stop-opacity=".55"/>'
        '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>',
    ]
    for s in slugs:
        out.append(f'<g id="ball-{s}"><ellipse cx="0" cy="34" rx="23" ry="5.5" fill="url(#shadowG)"/>'
                   f'<circle r="27" fill="url(#ballG)"/><circle r="27" fill="url(#rimG)"/>'
                   f'{icon(s, -14, -14, 28, brand_on_light(s))}'
                   f'<ellipse cx="-9" cy="-15" rx="10" ry="5.5" transform="rotate(-28 -9 -15)" fill="url(#specG)"/></g>')
    return "".join(out)


def card_stack(ctx) -> Card:
    rings = ctx["cfg"].get("stack", [])[:3]
    total = sum(len(r["items"][:12]) for r in rings)
    c = Card("tech-stack", W, 846, "Tech stack — tools on three spinning rings")
    c.header(3, "TECH STACK", "Tools I build with", f"{total} tools · 3 rings")
    slugs = sorted({s for r in rings for s in r["items"][:12]})
    c.defs.append(ball_defs(slugs))
    CX, RX, RY, N = 640, 500, 80, 72
    tilts, periods, dirs = [-2.5, 2, -2], [44, 50, 46], [1, -1, 1]
    anim_layers, still_layers = [], []
    for k, ring in enumerate(rings):
        cy = 240 + k * 232
        tilt = math.radians(tilts[k % 3])
        ct, st = math.cos(tilt), math.sin(tilt)
        color = ACCENT.get(ring.get("color"), TANG)
        items = ring["items"][:12]
        m = len(items)
        T, d = periods[k % 3], dirs[k % 3]

        def P(th):
            lx, ly = RX * math.cos(th), RY * math.sin(th)
            return CX + lx * ct - ly * st, cy + lx * st + ly * ct, math.sin(th)

        rot = f"translate({CX} {cy}) rotate({n(math.degrees(tilt))})"
        c.defs.append(f'<clipPath id="bk{k}"><rect transform="{rot}" x="-720" y="-240" width="1440" height="240"/></clipPath>'
                      f'<clipPath id="fr{k}"><rect transform="{rot}" x="-720" y="0" width="1440" height="240"/></clipPath>'
                      f'<linearGradient id="trk{k}" x1="0" x2="1"><stop offset="0" stop-color="{color}" stop-opacity=".1"/>'
                      f'<stop offset=".5" stop-color="{color}" stop-opacity=".85"/>'
                      f'<stop offset="1" stop-color="{color}" stop-opacity=".1"/></linearGradient>')
        back_arc = (f'<g transform="{rot}"><ellipse rx="{RX + 30}" ry="{RY + 22}" fill="{color}" fill-opacity=".035"/>'
                    f'<path d="M{-RX} 0A{RX} {RY} 0 0 1 {RX} 0" stroke="{color}" stroke-opacity=".28" '
                    f'stroke-dasharray="2 6"/></g>')
        front_arc = (f'<g transform="{rot}"><path d="M{-RX} 0A{RX} {RY} 0 0 0 {RX} 0" stroke="url(#trk{k})" '
                     f'stroke-width="2"/><path d="M{-RX} 0A{RX} {RY} 0 0 0 {RX} 0" stroke="{color}" '
                     f'stroke-opacity=".08" stroke-width="10"/></g>')
        # title above the ring
        tx, ty = 48, cy - 112
        title = c.text(tx + 15, ty, ring["title"].upper(), "M", 12, color, ls=2)
        title += f'<rect x="{tx}" y="{ty - 8}" width="7" height="7" rx="1.5" fill="{color}"/>'
        title += c.text(tx + 15 + tw(ring["title"].upper(), "M", 12, 2) + 10, ty, f"· {m}", "M", 12, DIM)

        moving = []
        still = []
        for j, slug in enumerate(items):
            th0 = 2 * math.pi * j / m + k * 0.4
            tr, sc, op = [], [], []
            for s in range(N + 1):
                x, y, z = P(th0 + d * 2 * math.pi * s / N)
                f = (z + 1) / 2
                tr.append(f"{n(x)},{n(y)}")
                sc.append(n(0.52 + 0.46 * f))
                op.append(n(0.4 + 0.6 * f))
            dur = f'dur="{T}s" repeatCount="indefinite"'
            moving.append(f'<g><animateTransform attributeName="transform" type="translate" values="{";".join(tr)}" {dur}/>'
                          f'<animateTransform attributeName="transform" type="scale" values="{";".join(sc)}" '
                          f'additive="sum" {dur}/><animate attributeName="opacity" values="{";".join(op)}" {dur}/>'
                          f'<use href="#ball-{slug}"/></g>')
            x, y, z = P(th0)
            f = (z + 1) / 2
            still.append((z, f'<g transform="translate({n(x)} {n(y)}) scale({n(.52 + .46 * f)})" opacity="{n(.4 + .6 * f)}">'
                             f'<use href="#ball-{slug}"/></g>'))
        mv = "".join(moving)
        anim_layers.append(title + back_arc + f'<g clip-path="url(#bk{k})">{mv}</g>' + front_arc
                           + f'<g clip-path="url(#fr{k})">{mv}</g>')
        still.sort(key=lambda t: t[0])
        still_layers.append(title + back_arc + "".join(s for z, s in still if z < 0) + front_arc
                            + "".join(s for z, s in still if z >= 0))
    c.add(c.motion("".join(anim_layers), "".join(still_layers)))
    return c


# -------------------------------------------------------------------- stats
def card_stats(ctx) -> Card:
    g = ctx["gh"]
    c = Card("stats", HALF, 380, "GitHub stats with rank")
    c.header(4, "GITHUB STATS", "By the numbers", x=32, sample=g["sample"])
    metrics = [("COMMITS", g["commits"]), ("PRS", g["prs"]), ("ISSUES", g["issues"]),
               ("STARS", g["stars"]), ("REVIEWS", g["reviews"]), ("CONTRIB", g["contributed_to"])]
    top = math.log1p(max(v for _, v in metrics) or 1)
    FY, S, HX = 292, 10, 17.3
    cols = [TANG, BUTTER, SAGE, BLUSH, TANG, BUTTER]
    out = []
    for i, ((label, v), col) in enumerate(zip(metrics, cols)):
        x = 62 + i * 56
        h = 14 + 150 * math.log1p(v) / top if top else 14
        Wp, Sp, Ep, Np = (x - HX, FY), (x, FY + S), (x + HX, FY), (x, FY - S)
        up = lambda p: (p[0], p[1] - h)  # noqa: E731
        tile = [(x, FY - S - 6), (x + HX + 10, FY), (x, FY + S + 6), (x - HX - 10, FY)]
        delay = .2 + i * .12
        out.append(f'<polygon points="{pts(tile)}" fill="#17191C" stroke="{BORDER}"/>'
                   f'<g class="bar" style="--d:{n(delay)}s">'
                   f'<polygon points="{pts([Wp, Sp, up(Sp), up(Wp)])}" fill="{col}"/>'
                   f'<polygon points="{pts([Sp, Ep, up(Ep), up(Sp)])}" fill="{darken(col, .38)}"/>'
                   f'<polygon points="{pts([up(Np), up(Ep), up(Sp), up(Wp)])}" fill="{lighten(col, .35)}"/>'
                   f'<path d="M{n(Wp[0])} {n(FY - h)}L{n(x)} {n(FY + S - h)}L{n(Ep[0])} {n(FY - h)}" '
                   f'stroke="#fff" stroke-opacity=".35"/></g>'
                   f'<g class="val" style="--d:{n(delay + .9)}s">'
                   + c.text(x, FY - S - h - 9, fmt(v), "B7", 16, TEXT, anchor="middle") + "</g>"
                   + c.text(x, FY + 40, label, "M", 10, MUTED, anchor="middle", ls=1))
    c.add(*out)
    c.keyframes(".bar{transform-box:fill-box;transform-origin:50% 100%;"
                "animation:grow 1.3s cubic-bezier(.2,.9,.25,1.12) var(--d) both}"
                "@keyframes grow{from{transform:scaleY(.03)}}"
                ".val{transform-box:fill-box;transform-origin:center;animation:pop .55s cubic-bezier(.3,1.6,.5,1) var(--d) both}"
                "@keyframes pop{from{opacity:0;transform:translateY(8px) scale(.4)}}")

    # gold rank coin
    level, percentile = rank_of(g)
    CX, CY, R = 508, 196, 66
    c.defs.append('<linearGradient id="gold" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#FFF1B8"/>'
                  '<stop offset=".38" stop-color="#FFD45C"/><stop offset=".72" stop-color="#E2A53A"/>'
                  '<stop offset="1" stop-color="#B97A1C"/></linearGradient>'
                  '<linearGradient id="goldIn" x1="1" y1="1" x2="0" y2="0"><stop offset="0" stop-color="#FFE9A0"/>'
                  '<stop offset=".5" stop-color="#F5C04A"/><stop offset="1" stop-color="#C98D24"/></linearGradient>'
                  '<linearGradient id="shine" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#fff" stop-opacity=".7"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>'
                  f'</linearGradient><clipPath id="coin"><circle cx="{CX}" cy="{CY}" r="{R}"/></clipPath>')

    def engraved(x, y, s, f, size):
        return (c.text(x, y + 1.6, s, f, size, "#FFF6D6", anchor="middle", opacity=.75)
                + c.text(x, y, s, f, size, "#8A5A12", anchor="middle"))
    lsize = fit(level, "B8", 64, 96)
    face_a = engraved(CX, CY + font("B8").cap(lsize) / 2, level, "B8", lsize)
    top_pct = f"{max(1, round(percentile))}%"
    face_b = (engraved(CX, CY - 14, "TOP", "M", 12) + engraved(CX, CY + 22, top_pct, "B8", 34))
    c.add(f'<ellipse cx="{CX}" cy="{CY + R + 24}" rx="{R - 6}" ry="9" fill="url(#shadowC)"/>')
    c.defs.append('<radialGradient id="shadowC"><stop offset="0" stop-color="#000" stop-opacity=".6"/>'
                  '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>')
    c.add(f'<g class="bob"><g class="flip">'
          f'<circle cx="{CX}" cy="{CY + 7}" r="{R}" fill="#9A6614"/>'
          f'<circle cx="{CX}" cy="{CY + 4}" r="{R}" fill="#B9801E"/>'
          f'<circle cx="{CX}" cy="{CY}" r="{R}" fill="url(#gold)"/>'
          f'<circle cx="{CX}" cy="{CY}" r="{R - 7}" stroke="#FFF3C4" stroke-opacity=".55" stroke-dasharray="1 5"/>'
          f'<circle cx="{CX}" cy="{CY}" r="{R - 13}" fill="url(#goldIn)" stroke="#A8721A" stroke-opacity=".7" stroke-width="2"/>'
          f'<g class="fa">{face_a}</g><g class="fb" opacity="0">{face_b}</g>'
          f'<g clip-path="url(#coin)"><rect class="sh" x="{CX - R - 60}" y="{CY - R - 10}" width="40" '
          f'height="{2 * R + 20}" fill="url(#shine)" transform="rotate(18 {CX} {CY})" opacity="0"/></g>'
          f'</g></g>',
          c.text(CX, 312, "GITHUB RANK", "M", 11, MUTED, anchor="middle", ls=3),
          c.text(CX, 332, f"top {percentile:.0f}% · readme-stats scale", "M", 10, DIM, anchor="middle"))
    c.keyframes(".flip{transform-box:fill-box;transform-origin:center;animation:flip 6s ease-in-out infinite}"
                "@keyframes flip{0%,78%{transform:scaleX(1)}87%{transform:scaleX(.04)}96%,100%{transform:scaleX(1)}}"
                ".fa{animation:fa 12s step-end infinite}.fb{animation:fb 12s step-end infinite}"
                "@keyframes fa{0%{opacity:1}43.5%{opacity:0}93.5%{opacity:1}}"
                "@keyframes fb{0%{opacity:0}43.5%{opacity:1}93.5%{opacity:0}}"
                ".sh{animation:sh 6s ease-in-out 1s infinite}"
                f"@keyframes sh{{0%,20%{{opacity:1;transform:rotate(18deg) translateX(0)}}"
                f"45%,100%{{opacity:1;transform:rotate(18deg) translateX({2 * R + 120}px)}}}}"
                + f".sh{{transform-box:view-box;transform-origin:{CX}px {CY}px}}"
                ".bob{animation:bob 4s ease-in-out infinite}@keyframes bob{50%{transform:translateY(-6px)}}")
    return c


# ---------------------------------------------------------------- languages
def ell(cx, cy, rx, ry, a):
    return cx + rx * math.cos(a), cy + ry * math.sin(a)


def card_languages(ctx) -> Card:
    g, cfg = ctx["gh"], ctx["cfg"]
    c = Card("languages", HALF, 380, "Most used languages")
    c.header(5, "LANGUAGES", "Most used languages", x=32, sample=g["sample"])
    ignore = {x.lower() for x in cfg.get("ignore_languages", [])}
    langs = [(k, v) for k, v in g["languages"] if k.lower() not in ignore and v > 0]
    total = sum(v for _, v in langs) or 1
    items = langs[:6]
    rest = sum(v for _, v in langs[6:])
    if rest:
        items.append(("Other", rest))
    if not items:
        items = [("No public code yet", 1)]
    CX, CY, RX, RY, IRX, IRY, D = 178, 214, 128, 70, 60, 33, 24
    c.add(f'<ellipse cx="{CX}" cy="{CY + D + 14}" rx="{RX + 14}" ry="{RY - 26}" fill="url(#dsh)"/>')
    c.defs.append('<radialGradient id="dsh"><stop offset="0" stop-color="#000" stop-opacity=".55"/>'
                  '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>')
    a = -math.pi / 2
    inner, slices = [], []
    for i, (name, v) in enumerate(items):
        frac = v / total if name != "No public code yet" else 1
        span = 2 * math.pi * frac
        col = LANG_COLORS[i % len(LANG_COLORS)] if name != "Other" else LANG_COLORS[-1]
        a0, a1 = a, a + span
        a = a1
        pieces = []  # split into <= pi pieces for clean arcs
        k = max(1, math.ceil(span / (math.pi * .98)))
        for p in range(k):
            pieces.append((a0 + span * p / k, a0 + span * (p + 1) / k))
        top_d, wall_d, in_d = "", "", ""
        for s0, s1 in pieces:
            o0, o1 = ell(CX, CY, RX, RY, s0), ell(CX, CY, RX, RY, s1)
            i0, i1 = ell(CX, CY, IRX, IRY, s0), ell(CX, CY, IRX, IRY, s1)
            top_d += (f"M{n(o0[0])} {n(o0[1])}A{RX} {RY} 0 0 1 {n(o1[0])} {n(o1[1])}"
                      f"L{n(i1[0])} {n(i1[1])}A{IRX} {IRY} 0 0 0 {n(i0[0])} {n(i0[1])}Z")
            # outer front wall: angles with sin > 0, i.e. (0, pi) and (2pi, 3pi)
            for lo, hi in ((0, math.pi), (2 * math.pi, 3 * math.pi)):
                s, e = max(s0, lo), min(s1, hi)
                if e - s > 1e-3:
                    p0, p1 = ell(CX, CY, RX, RY, s), ell(CX, CY, RX, RY, e)
                    wall_d += (f"M{n(p0[0])} {n(p0[1])}A{RX} {RY} 0 0 1 {n(p1[0])} {n(p1[1])}"
                               f"V{n(p1[1] + D)}A{RX} {RY} 0 0 0 {n(p0[0])} {n(p0[1] + D)}Z")
            # inner back wall seen through the hole: sin < 0
            for lo, hi in ((-math.pi, 0), (math.pi, 2 * math.pi)):
                s, e = max(s0, lo), min(s1, hi)
                if e - s > 1e-3:
                    p0, p1 = ell(CX, CY, IRX, IRY, s), ell(CX, CY, IRX, IRY, e)
                    in_d += (f"M{n(p0[0])} {n(p0[1])}A{IRX} {IRY} 0 0 1 {n(p1[0])} {n(p1[1])}"
                             f"V{n(p1[1] + D)}A{IRX} {IRY} 0 0 0 {n(p0[0])} {n(p0[1] + D)}Z")
        mid = (a0 + a1) / 2
        lift = i == 0 and len(items) > 1
        lift_cls = ' class="lift"' if lift else ""
        delay = n(.15 + i * .14)
        if in_d:
            inner.append(f'<g class="drop" style="--d:{delay}s"><g{lift_cls}><path d="{in_d}" fill="{darken(col, .55)}"/></g></g>')
        slices.append(f'<g class="drop" style="--d:{delay}s"><g{lift_cls}>'
                      + (f'<path d="{wall_d}" fill="{darken(col, .36)}"/>' if wall_d else "")
                      + f'<path d="{top_d}" fill="{col}" stroke="{BG}" stroke-opacity=".5" stroke-width="1.2"/></g></g>')
        if lift:
            dx, dy = math.cos(mid) * 12, math.sin(mid) * 7 - 10
            c.keyframes(f".lift{{animation:lift 8s ease-in-out 2s infinite}}"
                        f"@keyframes lift{{0%,40%{{transform:none}}55%,82%{{transform:translate({n(dx)}px,{n(dy)}px)}}"
                        f"97%,100%{{transform:none}}}}")
    c.add(*inner, *slices)
    c.add(f'<ellipse cx="{CX}" cy="{CY}" rx="{RX}" ry="{RY}" fill="url(#gloss)" pointer-events="none"/>')
    c.defs.append('<radialGradient id="gloss" cx=".35" cy=".25" r=".7"><stop offset="0" stop-color="#fff" stop-opacity=".16"/>'
                  '<stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>')
    c.keyframes(".drop{animation:drop .9s cubic-bezier(.3,1.3,.5,1) var(--d) both}"
                "@keyframes drop{from{opacity:0;transform:translateY(-46px)}}")

    # legend
    lx, rx = 344, HALF - 32
    for i, (name, v) in enumerate(items):
        y = 120 + i * 33
        col = LANG_COLORS[i % len(LANG_COLORS)] if name != "Other" else LANG_COLORS[-1]
        share = v / total * 100
        label = f"{share:.1f}%" if share >= 0.1 else "<0.1%"
        nm_size = fit(name, "B5", 15, rx - lx - 22 - tw(label, "M", 13) - 10)
        c.add(f'<g class="drop" style="--d:{n(.3 + i * .1)}s">'
              f'<rect x="{lx}" y="{y - 11}" width="12" height="12" rx="3" fill="{col}"/>'
              + c.text(lx + 22, y, name, "B5", nm_size, TEXT)
              + c.text(rx, y, label, "M", 13, MUTED, anchor="end")
              + f'<rect x="{lx + 22}" y="{y + 8}" width="{n(rx - lx - 22)}" height="3" rx="1.5" fill="{PANEL2}"/>'
              f'<rect x="{lx + 22}" y="{y + 8}" width="{n(max(3, (rx - lx - 22) * share / 100))}" height="3" rx="1.5" '
              f'fill="{col}"/></g>')
    return c


# ------------------------------------------------------------------- streak
def card_streak(ctx) -> Card:
    g, today = ctx["gh"], ctx["today"]
    st = streaks(g["calendar"], today)
    c = Card("streak", W, 290, "Contribution streak")
    c.add(c.eyebrow(40, 42, "06 / STREAK"))
    if g["sample"]:
        c.add(c.sample_chip(W - 40, 26))
    c.add(f'<path d="M426 78V244M853 78V244" stroke="{BORDER}"/>')

    def rng(a, b):
        if b < a:
            return "Start one today"
        return f"{ddate(a, a.year != b.year)} – {'Today' if b == today else ddate(b, a.year != b.year)}"

    # total
    c.add(f'<g class="fu" style="--d:.1s">'
          + c.text(213, 162, fmt(st["total"]), "B8", 56, TEXT, anchor="middle")
          + c.text(213, 226, "Total Contributions", "B7", 18, TANG, anchor="middle")
          + c.text(213, 252, f"{ddate(st['first'], True)} – Present", "M", 13, MUTED, anchor="middle") + "</g>")
    # current streak with ring + flame
    CX, CY, R = 640, 132, 56
    C = 2 * math.pi * R
    ratio = 1.0 if st["longest"] == 0 else min(1.0, st["current"] / st["longest"])
    c.defs.append(f'<linearGradient id="ringS" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{BUTTER}"/>'
                  f'<stop offset="1" stop-color="{TANG}"/></linearGradient>'
                  f'<linearGradient id="fl1" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{TANG}"/>'
                  f'<stop offset="1" stop-color="{BLUSH}"/></linearGradient>'
                  f'<linearGradient id="fl2" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{BUTTER}"/>'
                  f'<stop offset="1" stop-color="#FFF3C4"/></linearGradient>')
    off = C * (1 - ratio)
    c.add(f'<circle cx="{CX}" cy="{CY}" r="{R}" stroke="{PANEL2}" stroke-width="9"/>',
          f'<circle class="prog" cx="{CX}" cy="{CY}" r="{R}" stroke="url(#ringS)" stroke-width="9" stroke-linecap="round" '
          f'stroke-dasharray="{n(C)}" stroke-dashoffset="{n(off)}" transform="rotate(-90 {CX} {CY})"/>',
          f'<circle cx="{CX}" cy="{CY - R}" r="21" fill="{BG}"/>',
          f'<g transform="translate({CX} {CY - R - 4})"><g class="fl1"><path d="M0-34C9-23 20-14 17 0 15 11 8 16 0 16'
          f'-8 16-15 11-17 0-19-12-6-18 0-34Z" fill="url(#fl1)"/></g>'
          f'<g class="fl2"><path d="M0-14C5-8 10-3 8 4 7 9 4 12 0 12-4 12-7 9-8 4-9-3-3-7 0-14Z" fill="url(#fl2)"/></g></g>',
          c.text(CX, CY + font("B8").cap(44) / 2, fmt(st["current"]), "B8", 44, TEXT, anchor="middle"),
          c.text(CX, 226, "Current Streak", "B7", 18, BUTTER, anchor="middle"),
          c.text(CX, 252, rng(st["current_start"], st["current_end"]), "M", 13, MUTED, anchor="middle"))
    c.keyframes(f".prog{{animation:prog 1.6s cubic-bezier(.3,.8,.3,1) .3s both}}@keyframes prog{{from{{stroke-dashoffset:{n(C)}}}}}"
                ".fl1{transform-box:fill-box;transform-origin:50% 100%;animation:fl 1.3s ease-in-out infinite alternate}"
                ".fl2{transform-box:fill-box;transform-origin:50% 100%;animation:fl 0.9s ease-in-out .2s infinite alternate-reverse}"
                "@keyframes fl{0%{transform:scale(1,1) skewX(-3deg)}50%{transform:scale(1.05,.94) skewX(2deg)}"
                "100%{transform:scale(.96,1.08) skewX(-1deg)}}")
    # longest
    c.add(f'<g class="fu" style="--d:.3s">'
          + c.text(1067, 162, fmt(st["longest"]), "B8", 56, TEXT, anchor="middle")
          + c.text(1067, 226, "Longest Streak", "B7", 18, SAGE, anchor="middle")
          + c.text(1067, 252, rng(st["longest_start"], st["longest_end"]) if st["longest"] else "No streak yet",
                   "M", 13, MUTED, anchor="middle") + "</g>")
    c.keyframes(".fu{animation:fu .9s cubic-bezier(.2,.8,.2,1) var(--d) both}"
                "@keyframes fu{from{opacity:0;transform:translateY(14px)}}")
    return c


# ------------------------------------------------------------------- tetris
def card_tetris(ctx) -> Card:
    g, today = ctx["gh"], ctx["today"]
    cal = g["calendar"]
    start = today - dt.timedelta(days=(today.weekday() + 1) % 7 + 52 * 7)
    days = [start + dt.timedelta(days=i) for i in range((today - start).days + 1)]
    vals = [cal.get(d, 0) for d in days]
    lv = levels(vals)
    year = sum(vals)
    c = Card("contribution-tetris", W, 414, "Contribution Tetris — the last year of contributions")
    c.header(7, "CONTRIBUTION TETRIS", f"{fmt(year)} contributions in the last year",
             f"{ddate(days[0], True)} – {ddate(today, True)}", sample=g["sample"])
    P, S = 19, 15
    X0, Y0 = 152, 192
    CLAW = 156  # top of the block held by the claw
    T = 16.0
    cols = (len(days) + 6) // 7

    def cell_xy(i):
        return X0 + (i // 7) * P, Y0 + (i % 7) * P

    def drop_t(col):
        return 0.5 + col * 0.155

    def clear_t(col):
        return 12.0 + col * 0.022

    # board slots, then the falling cells (clipped below the claw)
    slots = "".join(f'<rect x="{x}" y="{y}" width="{S}" height="{S}" rx="3" fill="#141619"/>'
                    for x, y in (cell_xy(i) for i in range(len(days))))
    c.add(f"<g>{slots}</g>")
    cells, mask = [], []
    delta = CLAW - (Y0 + 6 * P)
    for i, (d, v, l) in enumerate(zip(days, vals, lv)):
        x, y = cell_xy(i)
        cells.append(f'<rect class="k k{i // 7}" x="{x}" y="{y}" width="{S}" height="{S}" rx="3" fill="{HEAT[l]}"/>')
        mask.append(f'<rect x="{x}" y="{y}" width="{S}" height="{S}" rx="3" fill="#fff"/>')
    c.defs.append(f'<clipPath id="below"><rect x="0" y="{CLAW}" width="{W}" height="{414 - CLAW}"/></clipPath>'
                  f'<mask id="cellmask">{"".join(mask)}</mask>'
                  f'<linearGradient id="sweep" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
                  f'<stop offset=".5" stop-color="#FFF6E8" stop-opacity=".55"/><stop offset="1" stop-color="#fff" '
                  f'stop-opacity="0"/></linearGradient>')
    c.add(f'<g clip-path="url(#below)">{"".join(cells)}</g>')
    css = [".k{transform-box:fill-box;transform-origin:center}"]
    for col in range(cols):
        t, cl = drop_t(col), clear_t(col)
        css.append(kf(f"c{col}", T, [
            (0, f"opacity:0;transform:translateY({delta}px)"),
            (t, f"opacity:0;transform:translateY({delta}px)"),
            (t + .01, f"opacity:1;transform:translateY({delta}px);animation-timing-function:cubic-bezier(.55,0,1,.6)"),
            (t + .42, "transform:translateY(0);animation-timing-function:ease-out"),
            (t + .54, "transform:translateY(-6px);animation-timing-function:ease-in"),
            (t + .66, "transform:translateY(0)"),
            (cl, "opacity:1;transform:translateY(0) scale(1)"),
            (cl + .18, "opacity:1;transform:translateY(0) scale(1.4)"),
            (cl + .42, "opacity:0;transform:translateY(0) scale(0)"),
            (T, "opacity:0;transform:translateY(0) scale(0)")]))
        css.append(f".k{col}{{animation:c{col} {n(T)}s linear infinite both}}")
    c.keyframes("".join(css))

    # light sweep through the squares
    gx1 = X0 + cols * P
    c.add(f'<g mask="url(#cellmask)"><rect class="sw" x="{X0 - 220}" y="{Y0 - 4}" width="200" height="{7 * P + 4}" '
          f'fill="url(#sweep)" opacity="0"/></g>')
    c.keyframes(kf("sw", T, [(0, "opacity:0;transform:none"), (9.4, "opacity:0;transform:none"),
                             (9.5, "opacity:1;transform:none"),
                             (11.3, f"opacity:1;transform:translateX({gx1 - X0 + 240}px)"),
                             (11.4, f"opacity:0;transform:translateX({gx1 - X0 + 240}px)"),
                             (T, "opacity:0")])
                + f".sw{{animation:sw {n(T)}s linear infinite both}}")

    # today pulse + busiest-day tooltip
    ti = len(days) - 1
    tx, ty = cell_xy(ti)
    c.add(f'<rect class="today" x="{tx - 2}" y="{ty - 2}" width="{S + 4}" height="{S + 4}" rx="4.5" stroke="{TEXT}" '
          f'stroke-width="1.6"/>')
    pulse = [(0, "opacity:0;transform:scale(1)"), (9.0, "opacity:0;transform:scale(1)")]
    for k in range(3):
        b = 9.1 + k * .9
        pulse += [(b, "opacity:1;transform:scale(1)"), (b + .8, "opacity:0;transform:scale(1.8)")]
    pulse += [(T, "opacity:0")]
    c.keyframes(kf("today", T, pulse) + f".today{{transform-box:fill-box;transform-origin:center;"
                                       f"animation:today {n(T)}s ease-out infinite both}}")
    bi = max(range(len(vals)), key=lambda i: (vals[i], i))
    if vals[bi] > 0:
        bx, by = cell_xy(bi)
        label = f"{vals[bi]} contribution{'s' if vals[bi] != 1 else ''} · {days[bi].strftime('%a')}, {ddate(days[bi])}"
        lw = tw(label, "M", 12) + 22
        lx = min(max(bx + S / 2 - lw / 2, X0 - 8), gx1 - lw + 4)
        ly = by - 40
        tip = (f'<rect x="{bx - 2}" y="{by - 2}" width="{S + 4}" height="{S + 4}" rx="4.5" stroke="{BUTTER}" stroke-width="1.6"/>'
               f'<rect x="{n(lx)}" y="{ly}" width="{n(lw)}" height="30" rx="8" fill="#22252A" stroke="#3A3E45"/>'
               f'<path d="M{n(bx + S / 2 - 6)} {ly + 30}l6 6 6-6Z" fill="#22252A"/>'
               + c.text(lx + 11, ly + 19.5, label, "M", 12, TEXT))
        c.add(f'<g class="tip">{tip}</g>')
        c.keyframes(kf("tip", T, [(0, "opacity:0;transform:translateY(6px)"), (9.3, "opacity:0;transform:translateY(6px)"),
                                  (9.6, "opacity:1;transform:none"), (11.7, "opacity:1;transform:none"),
                                  (11.95, "opacity:0;transform:none"), (T, "opacity:0")])
                    + f".tip{{animation:tip {n(T)}s ease-out infinite both}}")

    # gantry crane riding the rail
    xa = X0 + S / 2
    xb = X0 + (cols - 1) * P + S / 2
    c.add(f'<rect x="{X0 - 40}" y="104" width="{gx1 - X0 + 76}" height="5" rx="2.5" fill="#2A2D32"/>',
          f'<path d="M{X0 - 40} 104H{gx1 + 36}" stroke="#3A3E45"/>',
          f'<path d="M{X0 - 34} 109V122M{gx1 + 30} 109V122" stroke="#2A2D32" stroke-width="5" stroke-linecap="round"/>')
    crane = (f'<circle cx="{n(xa - 10)}" cy="103" r="4" fill="#4A4F57"/><circle cx="{n(xa + 10)}" cy="103" r="4" fill="#4A4F57"/>'
             f'<rect x="{n(xa - 19)}" y="107" width="38" height="15" rx="4" fill="{BUTTER}"/>'
             f'<path d="M{n(xa - 13)} 114.5h26" stroke="{INK}" stroke-opacity=".35" stroke-width="3" stroke-dasharray="4 3"/>'
             f'<path d="M{n(xa)} 122V{CLAW - 9}" stroke="{MUTED}" stroke-width="1.5"/>'
             f'<path d="M{n(xa - 11)} {CLAW + 6}V{CLAW - 5}H{n(xa + 11)}V{CLAW + 6}" stroke="{TEXT}" stroke-width="2.2" '
             f'stroke-linecap="round" stroke-linejoin="round"/>'
             f'<path d="M{n(xa - 11)} {CLAW + 6}l3 4M{n(xa + 11)} {CLAW + 6}l-3 4" stroke="{TEXT}" stroke-width="2.2" '
             f'stroke-linecap="round"/>'
             f'<rect x="{n(xa - 7.5)}" y="{CLAW - 2}" width="15" height="15" rx="3" fill="{TANG}"/>')
    run = xb - xa
    c.add(f'<g class="crane" transform="translate({n(run)} 0)">{crane}</g>')
    c.keyframes(kf("crane", T, [(0, "transform:translateX(0)"), (drop_t(0), "transform:translateX(0)"),
                                (drop_t(cols - 1), f"transform:translateX({n(run)}px)"),
                                (11.8, f"transform:translateX({n(run)}px);animation-timing-function:ease-in-out"),
                                (15.2, "transform:translateX(0)"), (T, "transform:translateX(0)")])
                + f".crane{{animation:crane {n(T)}s linear infinite both}}")

    # labels
    for r, name in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        c.add(c.text(X0 - 12, Y0 + r * P + 11.5, name, "M", 11, MUTED, anchor="end"))
    last_x = -99
    for col in range(cols):
        d0 = start + dt.timedelta(days=col * 7)
        prev = start + dt.timedelta(days=(col - 1) * 7)
        x = X0 + col * P
        if (col == 0 or d0.month != prev.month) and x - last_x >= 34 and col < cols - 1:
            c.add(c.text(x, Y0 + 7 * P + 18, d0.strftime("%b"), "M", 11, MUTED))
            last_x = x
    by = 380
    peak = vals[bi]
    c.add(c.spans(X0, by, [("busiest ", MUTED), (f"{peak} on {ddate(days[bi])}" if peak else "—", TEXT),
                           ("   ·   today ", MUTED), (str(vals[-1]), TEXT)], "M", 12))
    lx = gx1 - 6 * 19 - tw("More", "M", 12) - 10
    c.add(c.text(lx - 10, by, "Less", "M", 12, MUTED, anchor="end"))
    for k in range(6):
        c.add(f'<rect x="{lx + k * 19}" y="{by - 12}" width="{S}" height="{S}" rx="3" fill="{HEAT[k]}"/>')
    c.add(c.text(lx + 6 * 19 + 4, by, "More", "M", 12, MUTED))
    return c


# ----------------------------------------------------------------- activity
def card_activity(ctx) -> Card:
    g, today = ctx["gh"], ctx["today"]
    days = [today - dt.timedelta(days=59 - i) for i in range(60)]
    vals = [g["calendar"].get(d, 0) for d in days]
    top = max(vals) or 1
    c = Card("activity", W, 420, "Contribution activity, last 60 days")
    c.header(8, "ACTIVITY", "Contribution activity",
             f"last 60 days · {fmt(sum(vals))} contributions · {sum(1 for v in vals if v)} active days",
             sample=g["sample"])
    X0, X1, FY, HM, DX, DY = 100, 1140, 352, 176, 34, -24
    step = (X1 - X0) / 59
    Pp = [(X0 + i * step, FY - max(2.5, HM * v / top)) for i, v in enumerate(vals)]
    Qp = [(x + DX, y + DY) for x, y in Pp]
    # isometric floor grid
    grid = []
    for f in (0, .5, 1, 1.5, 2):
        grid.append(f'<path d="M{n(X0 - 24 + f * DX)} {n(FY + f * DY)}H{n(X1 + 24 + f * DX)}" stroke="#1F2226"/>')
    for i in range(0, 60, 5):
        x = X0 + i * step
        grid.append(f'<path d="M{n(x)} {FY}l{2 * DX} {2 * DY}" stroke="#1F2226"/>')
    c.add(*grid)
    c.add(f'<path d="M{X0} {FY - HM}H{X1}" stroke="#2A2D32" stroke-dasharray="3 6"/>',
          f'<path d="M{X0} {FY - HM / 2}H{X1}" stroke="#202327" stroke-dasharray="3 6"/>',
          c.text(X0 - 16, FY - HM + 4, fmt(top), "M", 11, MUTED, anchor="end"),
          c.text(X0 - 16, FY - HM / 2 + 4, fmt(top / 2) if top % 2 else fmt(top // 2), "M", 11, DIM, anchor="end"),
          c.text(X0 - 16, FY + 4, "0", "M", 11, DIM, anchor="end"))
    c.defs.append(f'<linearGradient id="front" x1="0" y1="{FY - HM}" x2="0" y2="{FY}" gradientUnits="userSpaceOnUse">'
                  f'<stop offset="0" stop-color="{TANG}" stop-opacity=".92"/>'
                  f'<stop offset="1" stop-color="#3A1F0E" stop-opacity=".95"/></linearGradient>')
    roof = []
    for i in range(59):
        h = ((FY - Pp[i][1]) + (FY - Pp[i + 1][1])) / 2 / HM
        col = mix(BUTTER, TANG, min(1, h))
        roof.append(f'<polygon points="{pts([Pp[i], Pp[i + 1], Qp[i + 1], Qp[i]])}" fill="{col}" stroke="{col}" '
                    f'stroke-width=".6" stroke-linejoin="round"/>')
    cap = [Pp[-1], Qp[-1], (Qp[-1][0], FY + DY), (Pp[-1][0], FY)]
    front = [(X0, FY)] + Pp + [(X1, FY)]
    ribbon = ("".join(roof) + f'<polygon points="{pts(cap)}" fill="{darken(TANG, .5)}"/>'
              + f'<polygon points="{pts(front)}" fill="url(#front)"/>'
              + f'<polyline points="{pts(Pp)}" stroke="#FFE7A6" stroke-width="1.6" stroke-linejoin="round"/>')
    c.add(f'<g class="rise">{ribbon}</g>')
    c.keyframes(f".rise{{transform-origin:0 {FY}px;animation:rise 1.5s cubic-bezier(.2,.9,.25,1.08) .2s both}}"
                "@keyframes rise{from{transform:scaleY(0)}}")
    # date labels
    for i in list(range(0, 60, 10)) + [59]:
        x = X0 + i * step
        c.add(c.text(x, FY + 26, "today" if i == 59 else ddate(days[i]), "M", 11, MUTED, anchor="middle"))
    # peak tag
    m = max(range(60), key=lambda i: (vals[i], i))
    px, py = Pp[m]
    label = f"PEAK · {vals[m]} on {ddate(days[m])}"
    lw = tw(label, "M", 12, .6) + 22
    lx = min(max(px - lw / 2, X0 - 10), X1 + 20 - lw)
    ly = py - 58
    c.add(f'<g class="peak"><path d="M{n(px)} {n(py - 6)}V{n(ly + 28)}" stroke="{BUTTER}" stroke-dasharray="2 3"/>'
          f'<rect x="{n(lx)}" y="{n(ly)}" width="{n(lw)}" height="28" rx="14" fill="{BUTTER}"/>'
          + c.text(lx + 11, ly + 18.5, label, "M", 12, INK, ls=.6) + "</g>")
    c.keyframes(".peak{transform-box:fill-box;transform-origin:50% 100%;animation:pop .6s cubic-bezier(.3,1.6,.5,1) 1.5s both}"
                "@keyframes pop{from{opacity:0;transform:translateY(10px) scale(.6)}}")
    # dot riding the ridge
    ridge = "M" + "L".join(f"{n(x)} {n(y)}" for x, y in Pp)
    dot = (f'<circle r="11" fill="{BUTTER}" opacity=".22"/><circle r="5.5" fill="{BUTTER}" stroke="{BG}" '
           f'stroke-width="2"/>')
    moving = (f'<g class="dotin"><g>{dot}<animateMotion dur="12s" repeatCount="indefinite" '
              f'path="{ridge}" keyPoints="0;1;1" keyTimes="0;.92;1" calcMode="linear"/></g></g>')
    c.add(c.motion(moving, f'<g transform="translate({n(px)} {n(py)})">{dot}</g>'))
    c.keyframes(".dotin{animation:dotin .5s 1.6s both}@keyframes dotin{from{opacity:0}}")
    return c


# ----------------------------------------------------------------- trophies
METALS = {
    3: ("GOLD", ["#7A5210", "#B98320", "#FFD45C", "#FFF1B8"]),
    2: ("SILVER", ["#55524D", "#9A958D", "#D9D6D0", "#FFFFFF"]),
    1: ("BRONZE", ["#5E3116", "#A85E2C", "#E0955E", "#FFD2B0"]),
    0: ("UNRANKED", ["#2A2D32", "#4A4F57", "#7A7F87", "#B4B8BE"]),
}


def card_trophies(ctx) -> Card:
    g, today = ctx["gh"], ctx["today"]
    years = round((today - g["created"]).days / 365.25, 1)
    defs = [("COMMITS", g["commits"], (50, 300, 1000)), ("STARS", g["stars"], (1, 10, 50)),
            ("PULL REQUESTS", g["prs"], (1, 20, 100)), ("REPOSITORIES", g["repos"], (5, 20, 50)),
            ("FOLLOWERS", g["followers"], (1, 10, 50)), ("ISSUES", g["issues"], (1, 10, 50)),
            ("YEARS ON GITHUB", years, (1, 2, 4))]
    rows = []
    for label, v, th in defs:
        tier = sum(v >= t for t in th)
        lo = th[tier - 1] if tier else 0
        hi = th[tier] if tier < 3 else None
        prog = 1.0 if hi is None else max(0.0, min(1.0, (v - lo) / (hi - lo)))
        rows.append({"label": label, "v": v, "tier": tier, "prog": prog, "next": hi,
                     "next_name": METALS[min(3, tier + 1)][0].lower()})
    rows.sort(key=lambda r: (-r["tier"], -r["prog"]))
    c = Card("trophies", W, 432, "Trophy cabinet")
    c.header(9, "TROPHY CABINET", "Trophy cabinet", "auto-ranked from GitHub numbers", sample=g["sample"])
    c.defs.append('<linearGradient id="cone" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF6E8" stop-opacity=".2"/>'
                  '<stop offset="1" stop-color="#FFF6E8" stop-opacity="0"/></linearGradient>'
                  '<linearGradient id="ped" x1="0" x2="1"><stop offset="0" stop-color="#121316"/>'
                  '<stop offset=".35" stop-color="#2A2D33"/><stop offset=".6" stop-color="#1D1F23"/>'
                  '<stop offset="1" stop-color="#101113"/></linearGradient>'
                  '<linearGradient id="stripe" x1="0" x2="72" gradientUnits="userSpaceOnUse" spreadMethod="repeat">'
                  '<stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".42"/>'
                  '<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>')
    for tier, (_, (deep, dark, mid, light)) in METALS.items():
        c.defs.append(f'<linearGradient id="m{tier}" x1="0" x2="1"><stop offset="0" stop-color="{deep}"/>'
                      f'<stop offset=".18" stop-color="{dark}"/><stop offset=".42" stop-color="{light}"/>'
                      f'<stop offset=".62" stop-color="{mid}"/><stop offset=".86" stop-color="{dark}"/>'
                      f'<stop offset="1" stop-color="{deep}"/></linearGradient>')
    for i, r in enumerate(rows):
        x = 640 + (i - 3) * 172
        tier = r["tier"]
        name, (deep, dark, mid, light) = METALS[tier]
        cup = (f"M{x - 36} 186C{x - 36} 232 {x - 18} 254 {x - 6} 258H{x + 6}"
               f"C{x + 18} 254 {x + 36} 232 {x + 36} 186Z")
        c.defs.append(f'<clipPath id="cup{i}"><path d="{cup}"/></clipPath>')
        rank = f"#{i + 1}"
        c.add(f'<rect x="{x - 12}" y="92" width="24" height="7" rx="3" fill="#2A2D32"/>'
              f'<g class="spot" style="--d:{n(.1 + i * .12)}s">'
              f'<ellipse cx="{x}" cy="100" rx="10" ry="3" fill="#FFF6E8" opacity=".55"/>'
              f'<polygon points="{pts([(x - 10, 100), (x + 10, 100), (x + 66, 330), (x - 66, 330)])}" fill="url(#cone)"/>'
              f'<ellipse cx="{x}" cy="330" rx="56" ry="11" fill="#FFF6E8" opacity=".07"/></g>'
              f'<ellipse cx="{x}" cy="362" rx="52" ry="10" fill="url(#ped)"/>'
              f'<rect x="{x - 52}" y="330" width="104" height="32" fill="url(#ped)"/>'
              f'<ellipse cx="{x}" cy="330" rx="52" ry="10" fill="#2B2E34" stroke="#3A3E45"/>'
              + c.text(x, 354, fmt(r["v"]), "B7", 15, TEXT, anchor="middle")
              + f'<ellipse class="tsh" style="--d:{n(i * .35)}s" cx="{x}" cy="328" rx="26" ry="4.5" fill="#000" opacity=".55"/>')
        trophy = (f'<rect x="{x - 28}" y="304" width="56" height="12" rx="2" fill="{dark}"/>'
                  f'<polygon points="{pts([(x - 22, 304), (x + 22, 304), (x + 16, 293), (x - 16, 293)])}" fill="url(#m{tier})"/>'
                  f'<rect x="{x - 5}" y="262" width="10" height="31" fill="url(#m{tier})"/>'
                  f'<ellipse cx="{x}" cy="266" rx="11" ry="4.5" fill="url(#m{tier})"/>'
                  f'<path d="M{x - 34} 198C{x - 60} 195 {x - 58} 236 {x - 20} 238M{x + 34} 198C{x + 60} 195 {x + 58} 236 {x + 20} 238" '
                  f'stroke="{mid}" stroke-width="6" stroke-linecap="round"/>'
                  f'<path d="{cup}" fill="url(#m{tier})"/>'
                  f'<g clip-path="url(#cup{i})"><rect class="turn" x="{x - 108}" y="186" width="216" height="72" fill="url(#stripe)"/></g>'
                  f'<ellipse cx="{x}" cy="186" rx="36" ry="7" fill="{light}" stroke="{dark}"/>'
                  f'<ellipse cx="{x}" cy="187.5" rx="30" ry="4.5" fill="{deep}"/>'
                  + c.text(x, 229.4, rank, "B8", 19, light, anchor="middle", opacity=.85)
                  + c.text(x, 228, rank, "B8", 19, deep, anchor="middle"))
        c.add(f'<g class="bobt" style="--d:{n(i * .35)}s">{trophy}</g>')
        # caption
        c.add(c.text(x, 390, r["label"], "M", 10.5, MUTED, anchor="middle", ls=1.1),
              f'<rect x="{x - 52}" y="399" width="104" height="5" rx="2.5" fill="{PANEL2}"/>'
              f'<rect class="pg" style="--d:{n(.6 + i * .1)}s" x="{x - 52}" y="399" width="{n(max(4, 104 * r["prog"]))}" '
              f'height="5" rx="2.5" fill="{mid if tier else MUTED}"/>',
              c.text(x, 421, f"{name.lower()} · max tier" if r["next"] is None
                     else f"{name.lower()} · {r['next_name']} at {fmt(r['next'])}", "M", 10, DIM, anchor="middle"))
    c.keyframes(".spot{animation:spot 1.2s steps(1) var(--d) both}"
                "@keyframes spot{0%{opacity:0}30%{opacity:.6}45%{opacity:.1}60%,100%{opacity:1}}"
                ".turn{animation:turn 2.8s linear infinite}@keyframes turn{to{transform:translateX(72px)}}"
                ".bobt{animation:bobt 4.2s ease-in-out var(--d) infinite}@keyframes bobt{50%{transform:translateY(-7px)}}"
                ".tsh{transform-box:fill-box;transform-origin:center;animation:tsh 4.2s ease-in-out var(--d) infinite}"
                "@keyframes tsh{50%{transform:scale(.78);opacity:.3}}"
                ".pg{animation:pg 1.2s cubic-bezier(.3,.8,.3,1) var(--d) both}@keyframes pg{from{width:0}}")
    return c


# ------------------------------------------------------------- achievements
GLYPHS = {
    "pull-shark": '<path d="M4 15.5c3.2-1 6-5 8-11.5 1.2 4.4 3.3 8.8 7.5 11.5"/>'
                  '<path d="M3 19.5c2 0 2-1.6 4.5-1.6S9.5 19.5 12 19.5s2.5-1.6 4.5-1.6 2.5 1.6 4.5 1.6"/>',
    "pair-extraordinaire": '<circle cx="8.5" cy="7.5" r="3"/><circle cx="16" cy="8.5" r="2.5"/>'
                           '<path d="M3 20c0-3.4 2.5-5.8 5.5-5.8S14 16.6 14 20M14.3 13.3c3.4-.2 6.2 2 6.2 5.7"/>',
    "quickdraw": '<path d="M13.5 2.5 5 13.5h6.5l-1.5 8 9-11.5h-6.5l1-7.5Z"/>',
    "yolo": '<circle cx="6" cy="5" r="2.2"/><circle cx="6" cy="19" r="2.2"/><circle cx="18" cy="12" r="2.2"/>'
            '<path d="M6 7.2v9.6M6 9.5c0 2.5 4.5 2.5 9.8 2.5"/>',
    "starstruck": '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9Z"/>',
    "galaxy-brain": '<path d="M12 12a1.2 1.2 0 1 1 1.2 1.2c-2.6 0-3.6-3.3-1.2-4.6 3.2-1.6 6.3 1.6 4.8 4.8-1.8 3.8-8 3.6-9.4-.6'
                    '-1.6-4.8 3.2-9 8-7.4"/>',
    "public-sponsor": '<path d="M12 20s-7.5-4.6-7.5-10.2A4.2 4.2 0 0 1 12 7.3a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20Z"/>',
    "heart-on-your-sleeve": '<path d="M12 20s-7.5-4.6-7.5-10.2A4.2 4.2 0 0 1 12 7.3a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20Z"/>',
    "arctic-code-vault-contributor": '<path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5"/>',
    "open-sourcerer": '<path d="M4 20 15 9M14 3.5v3M20.5 9h-3M18.5 5l-2.2 2.2M9 4.5l1 2M19.5 14.5l-2-1"/>',
    "mars-2020-contributor": '<path d="M12 3c3 2 4.6 5.6 4 10.2L14 16h-4l-2-2.8C7.4 8.6 9 5 12 3Z"/><circle cx="12" cy="9.5" r="1.6"/>'
                             '<path d="M10 16l-2 4.5M14 16l2 4.5"/>',
}
DEFAULT_GLYPH = '<path d="M12 4l7 4v8l-7 4-7-4V8Z"/><path d="M12 9v6M9 12h6"/>'
LOCKED_ORDER = ["starstruck", "galaxy-brain", "pull-shark", "pair-extraordinaire", "quickdraw", "yolo",
                "public-sponsor", "open-sourcerer", "heart-on-your-sleeve"]


def hexagon(cx, cy, r):
    return pts([(cx + r * math.cos(math.radians(-90 + 60 * k)), cy + r * math.sin(math.radians(-90 + 60 * k)))
                for k in range(6)])


def card_achievements(ctx) -> Card:
    earned = sorted(ctx["ach"], key=lambda a: -a["tier"])[:8]
    have = {a["slug"] for a in earned}
    slots = [dict(a, locked=False) for a in earned]
    for slug in LOCKED_ORDER:
        if len(slots) >= 7:
            break
        if slug not in have:
            slots.append({"slug": slug, "name": ACH_NAMES[slug], "tier": 0, "locked": True})
    c = Card("achievements", W, 336, "GitHub achievements")
    c.header(10, "ACHIEVEMENTS", "GitHub achievements", f"{len(earned)} earned · scraped from github.com",
             sample=ctx["ach_sample"])
    m = len(slots)
    gap = min(160, (W - 120) / max(1, m))
    CY = 184
    for i, a in enumerate(slots):
        x = 640 + (i - (m - 1) / 2) * gap
        col = SOLIDS[i % 4]
        gid = c.uid("hx")
        glyph = GLYPHS.get(a["slug"], DEFAULT_GLYPH)
        if a["locked"]:
            hexes = (f'<polygon points="{hexagon(x, CY, 56)}" fill="{PANEL}" stroke="{DIM}" stroke-width="1.5" '
                     f'stroke-dasharray="4 5"/>'
                     f'<g transform="translate({n(x - 27.6)} {n(CY - 27.6)}) scale(2.3)" stroke="{DIM}" stroke-width=".9" '
                     f'fill="none" stroke-linecap="round" stroke-linejoin="round">{glyph}</g>')
        else:
            c.defs.append(f'<linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{lighten(col, .35)}"/>'
                          f'<stop offset="1" stop-color="{col}"/></linearGradient>')
            hexes = (f'<polygon points="{hexagon(x, CY + 7, 56)}" fill="{darken(col, .45)}"/>'
                     f'<polygon points="{hexagon(x, CY, 56)}" fill="url(#{gid})"/>'
                     f'<polygon points="{hexagon(x, CY, 46)}" stroke="#fff" stroke-opacity=".45" stroke-width="1.5"/>'
                     f'<g transform="translate({n(x - 27.6)} {n(CY - 27.6)}) scale(2.3)" stroke="{INK}" stroke-width=".95" '
                     f'fill="none" stroke-linecap="round" stroke-linejoin="round">{glyph}</g>'
                     f'<polygon points="{hexagon(x - 14, CY - 22, 16)}" fill="#fff" opacity=".16"/>')
        chip = ""
        if a["tier"] > 1:
            chip = (f'<g class="chip" style="--d:{n(1.2 + i * .12)}s"><rect x="{n(x + 20)}" y="{CY + 26}" width="38" height="24" '
                    f'rx="12" fill="{INK}" stroke="{col}" stroke-width="1.5"/>'
                    + c.text(x + 39, CY + 43, f"x{a['tier']}", "B8", 13, col, anchor="middle") + "</g>")
        c.add(f'<g class="spin" style="--d:{n(.15 + i * .12)}s"><g class="flp" style="--f:{n(3 + i * 1.7)}s">{hexes}</g></g>{chip}')
        name_size = fit(a["name"], "B7", 15, gap - 10)
        c.add(c.text(x, CY + 94, a["name"], "B7", name_size, MUTED if a["locked"] else TEXT, anchor="middle"),
              c.text(x, CY + 114, "locked" if a["locked"] else ACH_DESC.get(a["slug"], "achievement"),
                     "M", 10.5, DIM if a["locked"] else MUTED, anchor="middle"))
    c.keyframes(".spin{transform-box:fill-box;transform-origin:center;animation:spin-in 1.1s cubic-bezier(.2,.9,.3,1.15) var(--d) both}"
                "@keyframes spin-in{from{opacity:0;transform:rotate(-200deg) scale(.2)}}"
                ".flp{transform-box:fill-box;transform-origin:center;animation:flp 12s ease-in-out var(--f) infinite}"
                "@keyframes flp{0%,88%{transform:none}92%{transform:scaleX(.04)}96%,100%{transform:none}}"
                ".chip{transform-box:fill-box;transform-origin:center;animation:chip .5s cubic-bezier(.3,1.7,.5,1) var(--d) both}"
                "@keyframes chip{from{opacity:0;transform:scale(0)}}")
    return c


# -------------------------------------------------------------- competitive
def shine_defs(c: Card):
    c.defs.append('<linearGradient id="shn" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#fff" stop-opacity=".38"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>'
                  '</linearGradient>')


def card_competitive(ctx) -> Card:
    items = ctx["cfg"].get("competitive", [])[:4]
    c = Card("competitive", W, 336, "Competitive programming")
    c.header(11, "COMPETITIVE PROGRAMMING", "Problem solving", " · ".join(i["platform"] for i in items))
    shine_defs(c)
    cw, ch, y = (W - 80 - 3 * 24) / 4, 200, 106
    for i, it in enumerate(items):
        x = 40 + i * (cw + 24)
        col = SOLIDS[i % 4]
        cid = c.uid("cp")
        c.defs.append(f'<clipPath id="{cid}"><rect x="{n(x)}" y="{y}" width="{n(cw)}" height="{ch}" rx="18"/></clipPath>')
        slug = it.get("slug", "")
        goal = max(1, it.get("goal") or it.get("solved", 0) or 1)
        prog = min(1.0, it.get("solved", 0) / goal)
        bar_w = cw - 44 - 70
        inner = (f'<rect x="{n(x)}" y="{y}" width="{n(cw)}" height="{ch}" rx="18" fill="{col}"/>'
                 f'<g clip-path="url(#{cid})">'
                 f'<g transform="rotate(-12 {n(x + cw - 60)} {y + 110})" opacity=".11">{icon(slug, x + cw - 140, y + 30, 168, INK)}</g>'
                 f'<rect class="shn" style="--d:{n(1 + i * .9)}s;transform-origin:{n(x)}px {y}px" x="{n(x - 120)}" y="{y - 20}" width="90" height="{ch + 40}" '
                 f'fill="url(#shn)" transform="rotate(14 {n(x)} {y})" opacity="0"/></g>'
                 + icon(slug, x + 22, y + 22, 26, INK)
                 + c.text(x + 58, y + 42, it["platform"], "B7", fit(it["platform"], "B7", 19, cw - 80), INK)
                 + c.text(x + 22, y + 72, f"@{it.get('handle', '')}", "M", 12, INK, opacity=.62)
                 + c.text(x + 20, y + 126, fmt(it.get("solved", 0)), "B8", 52, INK, ls=-1)
                 + c.text(x + 22, y + 148, "PROBLEMS SOLVED", "M", 10.5, INK, ls=1.3, opacity=.72)
                 + c.text(x + 22, y + 170, it.get("detail", ""), "B5", fit(it.get("detail", ""), "B5", 14, cw - 44), INK)
                 + f'<rect x="{n(x + 22)}" y="{y + 180}" width="{n(bar_w)}" height="6" rx="3" fill="{INK}" fill-opacity=".15"/>'
                 f'<rect class="pg" style="--d:{n(.6 + i * .15)}s" x="{n(x + 22)}" y="{y + 180}" width="{n(max(6, bar_w * prog))}" '
                 f'height="6" rx="3" fill="{INK}" fill-opacity=".8"/>'
                 + c.text(x + cw - 22, y + 187, f"goal {fmt(goal)}", "M", 10, INK, anchor="end", opacity=.7))
        if it.get("sample"):
            inner += c.sample_chip(x + cw - 18, y + 57, dark=True)
        c.add(f'<g class="flt" style="--d:{n(-i * 1.4)}s">{inner}</g>')
    c.keyframes(".flt{animation:flt 6s ease-in-out var(--d) infinite}@keyframes flt{50%{transform:translateY(-5px)}}"
                ".shn{animation:shn 7s ease-in-out var(--d) infinite}"
                "@keyframes shn{0%{opacity:1;transform:rotate(14deg) translateX(0)}30%,100%{opacity:1;"
                f"transform:rotate(14deg) translateX({n(cw + 260)}px)}}}}"
                ".pg{animation:pg 1.3s cubic-bezier(.3,.8,.3,1) var(--d) both}@keyframes pg{from{width:0}}")
    return c


# ----------------------------------------------------------------- projects
REPO_ICON = ('<path d="M4 3.5A1.5 1.5 0 0 1 5.5 2H18v15.5H5.5A1.5 1.5 0 0 0 4 19V3.5Z"/>'
             '<path d="M4 19a1.5 1.5 0 0 0 1.5 1.5H18M8 6.5h6"/>')


def card_project(ctx, i: int, p: dict) -> Card:
    login = ctx["gh"]["login"]
    col = SOLIDS[i % 4]
    c = Card(f"project-{i + 1}", HALF, 210, f"Project {p['repo']}", frame=False)
    shine_defs(c)
    c.defs.append(f'<clipPath id="pc"><rect width="{HALF}" height="210" rx="{RADIUS}"/></clipPath>')
    main = (p.get("tech") or ["github"])[0]
    c.add(f'<rect width="{HALF}" height="210" rx="{RADIUS}" fill="{col}"/>',
          f'<g clip-path="url(#pc)"><g transform="rotate(-14 520 150)" opacity=".09">{icon(main, 430, 60, 190, INK)}</g>'
          f'<rect class="shn" x="-140" y="-20" width="110" height="250" fill="url(#shn)" transform="rotate(14 0 0)" opacity="0"/></g>')
    c.add(line_icon(REPO_ICON, 26, 28, INK, 1.8))
    name = p["repo"]
    nsize = fit(name, "B7", 23, HALF - 58 - 150)
    nw = tw(name, "B7", nsize)
    c.add(c.text(56, 47, name, "B7", nsize, INK))
    chip_x = 56 + nw + 12
    c.add(f'<rect x="{n(chip_x)}" y="31" width="{n(tw("Public", "M", 11) + 18)}" height="22" rx="11" stroke="{INK}" '
          f'stroke-opacity=".5"/>' + c.text(chip_x + 9, 46, "Public", "M", 11, INK, opacity=.8))
    c.add(f'<g class="arw"><circle cx="{HALF - 42}" cy="42" r="17" fill="{INK}"/>'
          f'<path d="M{HALF - 48} 48l12-12M{HALF - 46} 36h10v10" stroke="{col}" stroke-width="2.2" stroke-linecap="round" '
          f'stroke-linejoin="round"/></g>')
    for k, line in enumerate(wrap(p.get("description", ""), "B5", 16.5, HALF - 56, 2)):
        c.add(c.text(28, 92 + k * 24, line, "B5", 16.5, INK, opacity=.88))
    lang = p.get("language", "")
    if lang:
        lw = tw(lang, "M", 12) + 38
        c.add(f'<rect x="28" y="150" width="{n(lw)}" height="30" rx="15" fill="{INK}"/>'
              f'<circle cx="45" cy="165" r="5" fill="{col}"/>' + c.text(57, 169.5, lang, "M", 12, TEXT))
        tx = 28 + lw + 12
    else:
        tx = 28
    for k, slug in enumerate(p.get("tech", [])[:6]):
        x = tx + k * 38
        c.add(f'<rect x="{n(x)}" y="150" width="30" height="30" rx="9" fill="{INK}" fill-opacity=".12"/>'
              + icon(slug, x + 6, 156, 18, INK))
    c.add(c.text(HALF - 28, 170, f"github.com/{login}", "M", 11, INK, anchor="end", opacity=.55))
    c.keyframes(f".shn{{animation:shn 8s ease-in-out {n(1 + i * 1.3)}s infinite}}"
                "@keyframes shn{0%{opacity:1;transform:rotate(14deg) translateX(0)}28%,100%{opacity:1;"
                "transform:rotate(14deg) translateX(900px)}}"
                ".arw{transform-box:fill-box;transform-origin:center;animation:arw 3s ease-in-out infinite}"
                "@keyframes arw{0%,70%,100%{transform:none}80%{transform:translate(3px,-3px)}}")
    return c


# ------------------------------------------------------------------ buttons
def card_button(ctx, i: int, link: dict) -> Card:
    label, slug = link["label"], link["slug"]
    c = Card(f"link-{slug}", 200, 72, f"{label} link", frame=False)
    c.add(f'<rect x=".75" y=".75" width="198.5" height="70.5" rx="16" fill="#15171A" stroke="{BORDER}" stroke-width="1.5"/>')
    size = fit(label, "B7", 19, 200 - 24 - 10 - 36)
    lw = tw(label, "B7", size)
    total = 24 + 10 + lw
    x0 = (200 - total) / 2
    c.add(icon(slug, x0, 22, 24, brand_on_dark(slug)), c.text(x0 + 34, 41, label, "B7", size, TEXT))
    uw = lw + 34
    c.defs.append(f'<linearGradient id="ul" x1="0" x2="1"><stop offset="0" stop-color="{TANG}"/>'
                  f'<stop offset="1" stop-color="{BUTTER}"/></linearGradient>'
                  '<filter id="blur" x="-20%" y="-300%" width="140%" height="700%"><feGaussianBlur stdDeviation="3"/></filter>')
    bar = f'<rect x="{n(100 - uw / 2)}" y="55" width="{n(uw)}" height="3" rx="1.5" fill="url(#ul)"/>'
    c.add(f'<g class="ul"><g filter="url(#blur)" opacity=".9">{bar}</g>{bar}</g>')
    c.keyframes(f".ul{{transform-box:fill-box;transform-origin:center;animation:ul 3.6s ease-in-out {n(i * .4)}s infinite both}}"
                "@keyframes ul{0%,100%{transform:scaleX(.3);opacity:.55}50%{transform:scaleX(1);opacity:1}}")
    return c


# ------------------------------------------------------------------- footer
def card_footer(ctx) -> Card:
    msg = ctx["cfg"].get("footer", "Thanks for stopping by.")
    c = Card("footer", W, 120, "Footer")
    pre = "$ "
    size = fit(pre + msg + "  ", "M", 20, W - 120)
    cw = tw("M", "M", size)
    full = tw(pre + msg, "M", size)
    x0 = (W - full - 14) / 2
    tx = x0 + tw(pre, "M", size)
    L = len(msg) * cw
    y = 60
    T = 12.0
    c.defs.append(f'<clipPath id="ftc"><rect x="{n(tx - 2)}" y="{y - 26}" width="{n(L + 24)}" height="36"/></clipPath>')
    c.add(c.text(x0, y, pre, "M", size, TANG),
          f'<g clip-path="url(#ftc)">' + c.text(tx, y, msg, "M", size, TEXT)
          + f'<g class="fc" transform="translate({n(L)} 0)"><rect x="{n(tx)}" y="{y - 24}" width="{n(L + 30)}" height="32" fill="{BG}"/>'
          f'<rect class="cur" x="{n(tx + 2)}" y="{y - 18}" width="{n(size * .5)}" height="{n(size * 1.1)}" rx="1.5" fill="{TANG}"/></g></g>',
          c.text(W / 2, 96, f"rendered by profile/render.py · {ddate(ctx['today'], True)}", "M", 11, DIM, anchor="middle"))
    c.keyframes(kf("fc", T, [(0, "transform:translateX(0)"),
                             (.6, f"transform:translateX(0);animation-timing-function:steps({len(msg)},end)"),
                             (4.6, f"transform:translateX({n(L)}px)"),
                             (10.6, f"transform:translateX({n(L)}px);animation-timing-function:steps({len(msg)},end)"),
                             (11.6, "transform:translateX(0)"), (T, "transform:translateX(0)")])
                + f".fc{{animation:fc {n(T)}s linear infinite both}}"
                ".cur{animation:blink 1s step-end infinite}@keyframes blink{50%{opacity:0}}")
    return c


# ------------------------------------------------------------------- readme
def write_readme(ctx):
    cfg, g = ctx["cfg"], ctx["gh"]
    login = g["login"]
    name = cfg.get("name") or g["name"]
    base = "profile/cards"

    def img(file, alt, width="100%"):
        return f'<img src="{base}/{file}" width="{width}" alt="{esc(alt)}"/>'

    def block(*inner):
        return '<p align="center">\n  ' + "\n  ".join(inner) + "\n</p>\n"

    views = (f'<img src="https://komarev.com/ghpvc/?username={login}&amp;color=FF8A3D&amp;style=flat-square'
             f'&amp;label=PROFILE+VIEWS" alt="Profile views"/>')
    projects = [card for card in ctx["project_cards"]]
    proj_rows = []
    for k in range(0, len(projects), 2):
        pair = []
        for (file, p) in projects[k:k + 2]:
            url = p.get("url") or f"https://github.com/{login}/{p['repo']}"
            pair.append(f'<a href="{esc(url)}">{img(file, p["repo"], "49%")}</a>')
        proj_rows.append(block(*pair))
    buttons = []
    for link in cfg.get("links", [])[:7]:
        file = "link-" + link["slug"] + ".svg"
        buttons.append(f'<a href="{esc(link["url"])}">{img(file, link["label"], "13.4%")}</a>')
    parts = [
        f"<!-- Generated by profile/render.py. Edit profile/profile.json, not this file. -->\n",
        block(img("header.svg", f"{name} — header")),
        block(views),
        block(img("about.svg", f"About {name}")),
        block(img("tech-stack.svg", "Tech stack")),
        block(img("stats.svg", "GitHub stats", "49%"), img("languages.svg", "Most used languages", "49%")),
        block(img("streak.svg", "Contribution streak")),
        block(img("contribution-tetris.svg", "Contribution Tetris")),
        block(img("activity.svg", "Contribution activity, last 60 days")),
        block(img("trophies.svg", "Trophy cabinet")),
        block(img("achievements.svg", "GitHub achievements")),
        block(img("competitive.svg", "Competitive programming")),
        *proj_rows,
        block(*buttons),
        block(img("footer.svg", "Thanks for stopping by")),
    ]
    (ROOT / "README.md").write_text("\n".join(parts))
    print("  README.md")


# --------------------------------------------------------------------- main
def all_icon_slugs(cfg) -> set[str]:
    s = set(cfg.get("orbit", []))
    for r in cfg.get("stack", []):
        s.update(r["items"])
    for p in cfg.get("projects", []):
        s.update(p.get("tech", []))
    s.update(i["slug"] for i in cfg.get("competitive", []))
    s.update(l["slug"] for l in cfg.get("links", []))
    return s | {"github"}


def main():
    cfg = json.loads((HERE / "profile.json").read_text())
    if "--refresh-icons" in sys.argv:
        refresh_icons(all_icon_slugs(cfg))
        return
    load_icons()
    missing = all_icon_slugs(cfg) - set(ICONS)
    if missing:
        warn(f"icons missing from icons.json: {', '.join(sorted(missing))} (run with --refresh-icons)")
    login = os.environ.get("PROFILE_LOGIN") or cfg["login"]
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    today = dt.datetime.now(dt.timezone.utc).date()
    print(f"rendering cards for {login}{' (STATIC)' if STATIC else ''}")
    gh = None
    if token:
        try:
            gh = fetch_github(login, token, today)
        except (urllib.error.URLError, RuntimeError, KeyError, TypeError) as e:
            warn(f"GitHub API failed ({e}); using labelled sample data")
    else:
        warn("no GITHUB_TOKEN; using labelled sample data")
    if gh is None:
        gh = sample_github(login, today)
    try:
        ach, ach_sample = fetch_achievements(login), False
    except Exception as e:  # noqa: BLE001
        warn(f"achievements scrape failed ({e}); using labelled sample data")
        ach, ach_sample = SAMPLE_ACH, True
    avatar, _ = load_avatar(gh.get("avatar_url") or f"https://avatars.githubusercontent.com/{login}?s=320", login)
    ctx = {
        "cfg": cfg, "gh": gh, "today": today, "ach": ach, "ach_sample": ach_sample, "avatar": avatar,
        "avatar_uri": jpeg_uri(avatar, 272, 80), "avatar_uri_small": jpeg_uri(avatar, 96, 78),
    }
    cards = [card_header(ctx), card_about(ctx), card_stack(ctx), card_stats(ctx), card_languages(ctx),
             card_streak(ctx), card_tetris(ctx), card_activity(ctx), card_trophies(ctx),
             card_achievements(ctx), card_competitive(ctx)]
    ctx["project_cards"] = []
    for i, p in enumerate(cfg.get("projects", [])[:4]):
        cards.append(card_project(ctx, i, p))
        ctx["project_cards"].append((f"project-{i + 1}.svg", p))
    for i, link in enumerate(cfg.get("links", [])[:7]):
        cards.append(card_button(ctx, i, link))
    cards.append(card_footer(ctx))
    for card in cards:
        card.save()
    if not STATIC and OUT == HERE / "cards":
        write_readme(ctx)
    print(f"done: {len(cards)} cards, {ctx.get('tile_count', 0)} avatar tiles"
          + (" — SAMPLE DATA" if gh["sample"] else ""))


if __name__ == "__main__":
    main()
