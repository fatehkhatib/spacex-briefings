#!/usr/bin/env python3
"""Builds the launch briefings the SpaceX Launch Counter app reads.

For the last N SpaceX launches and the next few, it fetches the full record
from Launch Library 2 once and writes, into ./site/:

  index.json              list of every briefing (the app reads this first)
  <slug>.json             the briefing the app draws natively
  <slug>.pdf              the same briefing as an A4 "executive briefing"

./site/ is what gets published (GitHub Pages). Re-run to refresh; it only
needs to be run by the developer, never by users.

    python3 build.py [--past 10] [--next 3] [--force]

A briefing whose data hasn't changed keeps its files, so nothing is published
again for no reason. After changing the PDF design, run with --force.

Needs only the standard library plus Google Chrome (for the PDFs).
"""
import argparse, html, json, os, re, shutil, subprocess, sys, tempfile, time
from urllib.parse import quote
from datetime import datetime, timezone

API = "https://ll.thespacedevs.com/2.3.0"
CHROME = (os.environ.get("CHROME")
          or ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
              if os.path.exists("/Applications/Google Chrome.app") else None)
          or shutil.which("google-chrome") or shutil.which("chromium") or "chrome")
HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.environ.get("SITE_DIR") or os.path.join(HERE, "site")
SCHEMA = 1
# Same rule as the app (`APILaunch.outcome`): lifted off, whatever the result.
FLOWN = ("Success", "Failure", "Partial Failure", "In Flight", "Deployed", "Payload Deployed")


def get(path, tries=4):
    """One API call. The free API is rate limited, so it waits and retries;
    raises subprocess.CalledProcessError when every try failed."""
    for i in range(tries):
        try:
            # curl, because the python.org build of Python often lacks CA certificates.
            out = subprocess.run(["curl", "-sf", "--max-time", "60", "-A", "launch-briefings/1", API + path],
                                 check=True, capture_output=True).stdout
            return json.loads(out)
        except subprocess.CalledProcessError:
            if i == tries - 1:
                raise
            time.sleep(20 * (i + 1))


_history_cache = {}


def booster_history(serial, this_net):
    """Every flight of one booster (newest first) plus a career summary."""
    if serial not in _history_cache:
        data = get(f"/launches/previous/?serial_number={quote(serial)}&lsp__id=121&mode=detailed&limit=100")
        flights, career = [], None
        for r in data["results"]:
            for st in r["rocket"].get("launcher_stage") or []:
                l = st.get("launcher") or {}
                if l.get("serial_number") != serial:
                    continue
                career = career or l
                land = st.get("landing") or {}
                flights.append({
                    "name": r["name"].split("|")[-1].strip(),
                    "net": r["net"],
                    "flightNumber": st.get("launcher_flight_number"),
                    "landingAttempted": land.get("attempt"),
                    "landingSuccess": land.get("success"),
                    "landingPlace": (land.get("landing_location") or {}).get("name"),
                })
        _history_cache[serial] = {"flights": flights, "career": career}
        time.sleep(6)
    c = _history_cache[serial]
    flights = [f for f in c["flights"] if f["net"] < this_net]   # strictly before this launch
    career = c["career"]
    return {
        "previous": flights[0] if flights else None,
        "history": flights,
        "career": {
            "flights": career.get("flights"),
            "landings": career.get("successful_landings"),
            "landingAttempts": career.get("attempted_landings"),
            "firstFlight": (career.get("first_launch_date") or "")[:10] or None,
        } if career else None,
    }


def timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(name):
    """Same rule as the app (`LaunchItem.briefingSlug`)."""
    base = name.split("|")[-1]
    base = re.sub(r"\(.*?\)", "", base)          # drop "(Starship Flight 15)" etc.
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")


def ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def short(text, n=420):
    text = (text or "").strip()
    return text if len(text) <= n else text[: n].rsplit(" ", 1)[0] + "…"


def briefing(r):
    status = r["status"]["abbrev"]
    flown = status in FLOWN
    cfg = r["rocket"]["configuration"]
    vehicle = cfg.get("name") or "Falcon 9"
    m = r.get("mission") or {}
    pad = r.get("pad") or {}
    loc = (pad.get("location") or {}).get("name", "")

    boosters = []
    for st in r["rocket"].get("launcher_stage") or []:
        l = st.get("launcher") or {}
        land = st.get("landing") or {}
        loc_l = land.get("landing_location") or {}
        boosters.append({
            "serial": l.get("serial_number"),
            "flightNumber": st.get("launcher_flight_number"),
            "reused": st.get("reused"),
            "firstFlight": (l.get("first_launch_date") or "")[:10] or None,
            "landingAttempted": land.get("attempt"),
            "landingSuccess": land.get("success"),
            "landingPlace": loc_l.get("name"),
            "landingType": (land.get("type") or {}).get("name"),
        })

    for bst in boosters:
        if bst["serial"]:
            bst.update(booster_history(bst["serial"], r["net"]))

    craft = []
    for sc in (r["rocket"].get("spacecraft_stage") or []):
        s = (sc.get("spacecraft") or {})
        craft.append({"name": s.get("name"), "destination": sc.get("destination")})

    agencies = [a.get("name") for a in (m.get("agencies") or []) if a.get("name")]
    updates = [{"text": u.get("comment"), "source": u.get("info_url")} for u in (r.get("updates") or [])[:3] if u.get("comment")]

    # Facts drawn only from the record, never invented.
    facts = []
    n_year = r.get("agency_launch_attempt_count_year")
    if n_year:
        facts.append(f"SpaceX launch number {n_year} of {r['net'][:4]}.")
    if r.get("orbital_launch_attempt_count_year"):
        facts.append(f"The world's {ordinal(r['orbital_launch_attempt_count_year'])} orbital launch attempt of the year.")
    if r.get("pad_launch_attempt_count"):
        facts.append(f"The {ordinal(r['pad_launch_attempt_count'])} launch from {pad.get('name')}.")
    for b in boosters:
        if b["serial"] and b["flightNumber"]:
            facts.append(f"Booster {b['serial']} flew for the {ordinal(b['flightNumber'])} time" + (" (new)." if b["flightNumber"] == 1 else "."))

    return {
        "schema": SCHEMA,
        "slug": slugify(r["name"]),
        "name": r["name"].split("|")[-1].strip(),
        "vehicle": vehicle,
        "configuration": vehicle,
        "status": r["status"]["name"],
        "statusAbbrev": status,
        "flown": flown,
        "net": r["net"],
        "netPrecision": (r.get("net_precision") or {}).get("abbrev"),
        "missionType": m.get("type"),
        "orbit": (m.get("orbit") or {}).get("name"),
        "customer": agencies,
        "summary": (m.get("description") or "").strip(),
        "pad": {"name": pad.get("name"), "location": loc},
        "boosters": boosters,
        "spacecraft": craft,
        "weather": {"probability": r.get("probability"), "concerns": r.get("weather_concerns")} if not flown else None,
        "failReason": r.get("failreason") or None,
        "updates": updates,
        "facts": facts,
        "links": [x.get("url") for x in (r.get("info_urls") or [])[:3] if x.get("url")],
        "generated": timestamp(),
        "source": "Launch Library 2 (thespacedevs.com)",
    }


# ---------- PDF ----------

CSS = """
@page { size: A4; margin: 0 }
* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact }
body { margin: 0; font: 12.6pt/1.45 -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1c1c1e }
.page { position: relative; width: 210mm; min-height: 297mm; page-break-after: always }
.page:last-child { page-break-after: auto }
.band { background: %(grad)s; color: #fff; padding: 24px 44px 20px; overflow: hidden; position: relative }
.band:after { content: ""; position: absolute; right: -40px; top: -40px; width: 220px; height: 220px; border-radius: 50%%; background: rgba(255,255,255,.08) }
.eyebrow { font: 600 10.8pt/1 ui-monospace, Menlo, monospace; letter-spacing: .16em; opacity: .85; text-transform: uppercase }
h1 { margin: 10px 0 6px; font-size: 33.6pt; line-height: 1.1 }
.sub { opacity: .9; font-size: 13.2pt }
.pill { display: inline-block; margin-top: 14px; padding: 4px 13px; border-radius: 99px; background: %(pill)s; color: #fff; font-weight: 700; font-size: 12pt }
main { padding: 14px 44px 8px }
h2 { margin: 14px 0 7px; font: 700 10.8pt/1 ui-monospace, Menlo, monospace; letter-spacing: .14em; text-transform: uppercase; color: %(accent)s; padding-left: 9px; border-left: 4px solid %(accent)s }
.grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px }
.cell { border-radius: 10px; padding: 10px 12px; color: #fff }
.cell b { display: block; font: 600 9pt ui-monospace, Menlo, monospace; letter-spacing: .1em; opacity: .85; text-transform: uppercase; margin-bottom: 3px }
.cell span { font-size: 13.8pt; font-weight: 700 }
.c0 { background: linear-gradient(135deg,#2f6fe0,#5aa0ff) } .c1 { background: linear-gradient(135deg,#e8742c,#f5a35a) }
.c2 { background: linear-gradient(135deg,#1a9e73,#4cc9a0) } .c3 { background: linear-gradient(135deg,#7a4fd6,#a98aee) }
.c4 { background: linear-gradient(135deg,#d6457a,#f27fa6) } .c5 { background: linear-gradient(135deg,#0f8aa8,#4fc3dc) }
.c6 { background: linear-gradient(135deg,#6b7a8f,#9aa8ba) }
p { margin: 0 0 6px }
ul { margin: 0; padding-left: 18px } li { margin-bottom: 4px }
.card { background: #f4f6fb; border-radius: 12px; padding: 12px 14px; margin-bottom: 8px; border-left: 5px solid %(accent)s }
.muted { color: #6b6b70 }
.badge { display: inline-block; padding: 1px 8px; border-radius: 99px; font-size: 10.2pt; font-weight: 700; color: #fff }
.ok { background: #1f9d63 } .bad { background: #d64545 } .exp { background: #8a8f98 } .pend { background: #e0902b }
.stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px }
.stat { border-radius: 12px; padding: 10px 12px; color: #fff; text-align: center }
.stat b { display: block; white-space: nowrap; font-size: 18pt; line-height: 1.1 } .stat i { font-style: normal; font-size: 9.6pt; opacity: .9; text-transform: uppercase; letter-spacing: .08em }
table { width: 100%%; border-collapse: collapse; font-size: 11.4pt; margin-bottom: 6px }
th { text-align: left; font: 700 9.6pt ui-monospace, Menlo, monospace; letter-spacing: .08em; text-transform: uppercase; color: #fff; background: %(accent)s; padding: 6px 8px }
th:first-child { border-radius: 8px 0 0 0 } th:last-child { border-radius: 0 8px 0 0 }
td { padding: 4px 8px; white-space: nowrap; border-bottom: 1px solid #e6e8ef } td:nth-child(2) { white-space: normal } tr:nth-child(even) td { background: #f4f6fb }
.foot { margin: 14px 44px 20px; font-size: 9.6pt; color: #8e8e93; border-top: 1px solid #e0e0e4; padding-top: 8px }
"""


def esc(x):
    return html.escape(str(x)) if x is not None else ""


def nice_date(iso):
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return d.strftime("%-d %B %Y, %H:%M UTC")


def landing_badge(attempted, success, place=None):
    if attempted is False:
        return "<span class='badge exp'>Expended</span>"
    if attempted is None:
        return "<span class='muted'>—</span>"
    if success is True:
        cls, txt = "ok", "Landed"
    elif success is False:
        cls, txt = "bad", "Landing failed"
    else:
        cls, txt = "pend", "Landing pending"
    return f"<span class='badge {cls}'>{txt}</span>" + (f" <span class='muted'>{esc(place)}</span>" if place else "")


PALETTE = ["#1d5fd1", "#e8742c", "#1a9e73", "#7a4fd6", "#d6457a"]


def chart_svg(boosters, this_net, accent):
    """X-Y line chart at the end of the briefing: flight number (Y) against date (X) per booster."""
    series = []
    for x in boosters:
        pts = [(f["net"], f["flightNumber"]) for f in (x.get("history") or []) if f.get("flightNumber")]
        if x.get("flightNumber"):
            pts.append((this_net, x["flightNumber"]))
        pts = sorted(set(pts))
        if len(pts) >= 2:
            series.append((x["serial"], pts))
    if not series:
        return ""

    def day(iso):
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() / 86400

    xs = [day(n) for _, pts in series for n, _ in pts]
    ys = [v for _, pts in series for _, v in pts]
    x0, x1 = min(xs), max(xs)
    y1 = max(ys)
    step = 1 if y1 <= 8 else 2 if y1 <= 16 else 5
    ytop = ((y1 + step - 1) // step) * step
    W, H, L, R, T, B = 700, 300, 52, 20, 16, 40
    px = lambda d: L + (d - x0) / max(x1 - x0, 1) * (W - L - R)
    py = lambda v: T + (1 - v / ytop) * (H - T - B)

    g = []
    for v in range(0, ytop + 1, step):
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{py(v):.1f}" y2="{py(v):.1f}" stroke="#e3e6ee"/>'
                 f'<text x="{L - 8}" y="{py(v) + 4:.1f}" text-anchor="end" style="font-size:8pt" fill="#6b6b70">{v}</text>')
    for i in range(5):
        d = x0 + (x1 - x0) * i / 4
        lab = datetime.fromtimestamp(d * 86400, timezone.utc).strftime("%b %Y")
        g.append(f'<line x1="{px(d):.1f}" x2="{px(d):.1f}" y1="{T}" y2="{H - B}" stroke="#eef0f5"/>'
                 f'<text x="{px(d):.1f}" y="{H - B + 18}" text-anchor="{'end' if i == 4 else 'start' if i == 0 else 'middle'}" style="font-size:8pt" fill="#6b6b70">{lab}</text>')
    g.append(f'<line x1="{L}" x2="{L}" y1="{T}" y2="{H - B}" stroke="#9aa0ad"/><line x1="{L}" x2="{W - R}" y1="{H - B}" y2="{H - B}" stroke="#9aa0ad"/>')
    legend = []
    for i, (serial, pts) in enumerate(series):
        c = PALETTE[i % len(PALETTE)]
        path = " ".join(f"{px(day(n)):.1f},{py(v):.1f}" for n, v in pts)
        g.append(f'<polyline points="{path}" fill="none" stroke="{c}" stroke-width="3" stroke-linejoin="round"/>')
        for n, v in pts:
            last = n == this_net
            g.append(f'<circle cx="{px(day(n)):.1f}" cy="{py(v):.1f}" r="{6 if last else 3.5}" fill="{c if last else "#fff"}" stroke="{c}" stroke-width="2"/>')
        legend.append(f"<span class='badge' style='background:{c};margin-right:8px'>{esc(serial)}</span>")
    return (f"<h2>Flight cadence</h2><p class=muted>Each dot is a flight. Y: flight number. X: date. "
            f"The large dot is this launch.</p><div>{''.join(legend)}</div>"
            f"<svg viewBox='0 0 {W} {H}' width='100%' style='margin-top:6px'>{''.join(g)}</svg>")


def pdf_html(b, scale=1.2):
    if b["flown"]:
        grad, pill, accent = "linear-gradient(120deg,#0b1f4d,#1d5fd1 60%,#38b6ff)", "#d64545" if "Failure" in b["statusAbbrev"] else "#1f9d63", "#1d5fd1"
    else:
        grad, pill, accent = "linear-gradient(120deg,#5b2a86,#d6457a 60%,#ff9a5a)", "#e0902b", "#b8399a"
    cells = [
        ("Rocket", b["vehicle"]),
        ("Liftoff", nice_date(b["net"])),
        ("Pad", f"{b['pad']['name'] or '—'}"),
        ("Site", b["pad"]["location"] or "—"),
        ("Orbit", b["orbit"] or "—"),
        ("Type", b["missionType"] or "—"),
    ]
    if b["customer"]:
        cells.append(("Customer", ", ".join(b["customer"])))
    grid = "".join(f"<div class='cell c{i % 7}'><b>{esc(k)}</b><span>{esc(v)}</span></div>" for i, (k, v) in enumerate(cells))

    boosters = [x for x in b["boosters"] if x["serial"]]
    booster = ""
    for x in boosters:
        pv = x.get("previous")
        c = x.get("career") or {}
        line = f"<div class='card'><b style='font-size:14.4pt'>{esc(x['serial'])}</b> · flight {esc(x['flightNumber'])}{' · reused' if x['reused'] else ' · new'} &nbsp;{landing_badge(x['landingAttempted'], x['landingSuccess'], x['landingPlace'])}"
        if pv:
            line += f"<br><span class='muted'>Previous flight:</span> {esc(pv['name'])}, {esc(pv['net'][:10])} &nbsp;{landing_badge(pv['landingAttempted'], pv['landingSuccess'], pv['landingPlace'])}"
        if c.get("flights"):
            line += f"<br><span class='muted'>To date: {esc(c['flights'])} flights" + (f", {esc(c['landings'])} of {esc(c['landingAttempts'])} landings" if c.get("landingAttempts") else "") + (f", first flown {esc(c['firstFlight'])}" if c.get("firstFlight") else "") + "</span>"
        booster += line + "</div>"
    booster = f"<h2>Booster</h2>{booster}" if booster else ""

    wx = ""
    if b["weather"] and (b["weather"]["probability"] is not None):
        wx = f"<h2>Outlook</h2><p>{esc(b['weather']['probability'])}% favourable" + (f" · {esc(b['weather']['concerns'])}" if b["weather"]["concerns"] else "") + "</p>"
    ups = "".join(f"<li>{esc(u['text'])}</li>" for u in b["updates"])
    ups = f"<h2>Latest updates</h2><ul>{ups}</ul>" if ups else ""
    facts = "".join(f"<li>{esc(f)}</li>" for f in b["facts"])
    facts = f"<h2>By the numbers</h2><ul>{facts}</ul>" if facts else ""
    craft = ""
    if b["spacecraft"]:
        craft = "<h2>Spacecraft</h2><ul>" + "".join(f"<li>{esc(c['name'])}{' → ' + esc(c['destination']) if c['destination'] else ''}</li>" for c in b["spacecraft"]) + "</ul>"
    fail = f"<h2>Failure reason</h2><p>{esc(b['failReason'])}</p>" if b["failReason"] else ""

    foot = f"<div class=foot>Source: {esc(b['source'])}. Generated {esc(b['generated'][:10])}. Times are UTC (the app shows your local time). Figures can change until liftoff.</div>"
    css = CSS % {"grad": grad, "pill": pill, "accent": accent}
    page1 = f"""<div class=page><div class=band><div class=eyebrow>SpaceX · Executive briefing</div>
<h1>{esc(b['name'])}</h1><div class=sub>{esc(b['vehicle'])} · {esc(nice_date(b['net']))}</div>
<span class=pill>{esc(b['status'])}</span></div>
<main><h2>Mission at a glance</h2><div class=grid>{grid}</div>
<h2>Summary</h2><p>{esc(b['summary']) or 'No public mission description yet.'}</p>
{booster}{craft}{facts}{wx}{fail}{ups}</main>{foot}</div>"""

    # ---- page 2: full flight history of each booster
    page2 = ""
    if boosters:
        blocks = ""
        for i, x in enumerate(boosters):
            c = x.get("career") or {}
            hist = x.get("history") or []
            stats = [
                (c.get("flights") if c.get("flights") is not None else "—", "Flights"),
                (c.get("landings") if c.get("landings") is not None else "—", "Landings"),
                (f"{c['landings']}/{c['landingAttempts']}" if c.get("landingAttempts") else "—", "Landing record"),
                (c.get("firstFlight") or "—", "First flown"),
            ]
            st = "".join(f"<div class='stat c{j}'><b>{esc(v)}</b><i>{esc(k)}</i></div>" for j, (v, k) in enumerate(stats))
            rows = "".join(
                f"<tr><td>{esc(f['flightNumber'])}</td><td><b>{esc(f['name'])}</b></td><td>{esc(f['net'][:10])}</td><td>{landing_badge(f['landingAttempted'], f['landingSuccess'], f['landingPlace'])}</td></tr>"
                for f in hist)
            if not rows:
                rows = "<tr><td colspan=4 class=muted>No earlier flights: this is the booster's first.</td></tr>"
            blocks += f"<h2>Booster {esc(x['serial'])} — flight history</h2><div class=stats>{st}</div><table><tr><th>#</th><th>Mission</th><th>Date</th><th>Landing</th></tr>{rows}</table>"
        page2 = f"""<div class=page><div class=band style="padding:22px 44px 18px"><div class=eyebrow>Booster history</div>
<h1 style="font-size:24pt;margin:6px 0 0">{esc(b['name'])}</h1></div><main>{blocks}{chart_svg(boosters, b['net'], accent)}</main>{foot}</div>"""
    doc = f"<!doctype html><meta charset=utf-8><style>{css}</style>{page1}{page2}"
    k = scale / 1.2
    if scale >= 1.5:
        doc = doc.replace("td { padding: 4px 8px; white-space: nowrap;", "td { padding: 4px 8px;")
    return re.sub(r"(\d+(?:\.\d+)?)pt", lambda m: f"{float(m.group(1)) * k:.1f}pt", doc) if abs(k - 1) > 1e-9 else doc


def make_pdf(b, path, scale=1.2):
    with tempfile.NamedTemporaryFile("w", suffix=".html", encoding="utf-8", delete=False) as f:
        f.write(pdf_html(b, scale))
        tmp = f.name
    try:
        # GitHub's runners can't use Chrome's sandbox; anywhere else keep it.
        sandbox = ["--no-sandbox"] if os.environ.get("CI") else []
        subprocess.run([CHROME, "--headless=new", *sandbox, "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={path}", "file://" + tmp],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    finally:
        os.unlink(tmp)


EDITIONS = [("pdf", "", 1.0), ("pdfMedium", "-medium", 1.2), ("pdfLarge", "-large", 1.5), ("pdfXLarge", "-xlarge", 1.9)]


def read_json(path):
    """A file from an earlier build, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)


def edition_files(slug):
    """Regular / medium / large executive PDFs, as the index lists them."""
    return {key: f"{slug}{suffix}.pdf" for key, suffix, _ in EDITIONS}


def unchanged(old, new):
    """True when only the time of writing differs."""
    return old is not None and {**old, "generated": None} == {**new, "generated": None}


def publish(b, force=False):
    """Writes one briefing's files if its data changed; returns its index entry."""
    path = os.path.join(SITE, b["slug"] + ".json")
    files = edition_files(b["slug"])
    old = read_json(path)
    complete = all(os.path.exists(os.path.join(SITE, f)) for f in files.values())
    if unchanged(old, b) and complete and not force:
        b = old
        print("unchanged", b["slug"])
    else:
        for key, _, scale in EDITIONS:
            make_pdf(b, os.path.join(SITE, files[key]), scale)
        # Last, so a build that dies on a PDF is not taken for a finished one.
        write_json(path, b)
        print("built", b["slug"])
    return {"slug": b["slug"], "name": b["name"], "vehicle": b["vehicle"], "net": b["net"],
            "status": b["status"], "json": os.path.basename(path), **files, "updated": b["generated"]}


def remove_dropped(old_index, new_index):
    """Deletes the files of briefings the last index listed and this one doesn't."""
    keep = {e["slug"] for e in new_index}
    for e in old_index:
        if e["slug"] not in keep:
            for f in [e["slug"] + ".json", *edition_files(e["slug"]).values()]:
                if os.path.exists(os.path.join(SITE, f)):
                    os.unlink(os.path.join(SITE, f))
            print("removed", e["slug"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--past", type=int, default=10)
    ap.add_argument("--next", type=int, default=3)
    ap.add_argument("--force", action="store_true", help="rebuild every PDF, changed or not")
    a = ap.parse_args()

    past = get(f"/launches/previous/?lsp__id=121&mode=detailed&limit={a.past}")["results"]
    nxt = [r for r in get(f"/launches/upcoming/?lsp__id=121&mode=detailed&limit={a.next + 3}")["results"]
           if r["status"]["abbrev"] in ("Go", "TBC")][: a.next]
    # Fetch everything first: if the API gives up, the published files stay as they were.
    briefings = [briefing(r) for r in past + nxt]

    os.makedirs(SITE, exist_ok=True)
    index_path = os.path.join(SITE, "index.json")
    old = (read_json(index_path) or {}).get("launches", [])
    index = [publish(b, a.force) for b in briefings]
    if index != old:
        write_json(index_path, {"schema": SCHEMA, "generated": timestamp(), "launches": index})
        remove_dropped(old, index)
    open(os.path.join(SITE, ".nojekyll"), "w").close()


if __name__ == "__main__":
    sys.exit(main())
