"""Phone push when a weekday-evening indoor court opens at Klub Tenisowy Wilga.

Reads the public schedule in a normal headless browser, compares it with the
previous run (state.json) and pushes only newly opened slots through ntfy.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

URL = os.environ.get("COURT_URL", "https://app.tenis4u.pl/court/30")
NTFY = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
STATE = Path(os.environ.get("STATE_FILE", "state.json"))

COURTS = ["kort hala 1", "kort hala 2"]
WEEKDAYS = range(0, 5)     # Monday to Friday
HOURS = range(17, 22)      # start times 17:00 to 21:00
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
TILES = ".slick-slide:not(.slick-cloned) .day"

RESPONSES = []             # every answer from the tenis4u server

SCAN = """() => [...document.querySelectorAll('.calendars > *')].map(card => ({
  day: card.querySelector('.day-name')?.textContent.trim() || '',
  courts: [...card.querySelectorAll('.court-row')].map(row => ({
    name: row.querySelector('.name')?.textContent.trim() || '',
    hours: [...(row.querySelector('.hours-wrapper')?.children || [])].map(h => ({
      time: (h.textContent.match(/\\d{1,2}:\\d{2}/) || [''])[0],
      free: h.classList.contains('hour') && !h.classList.contains('disabled')
    }))
  }))
}))"""


def parse_day(text):
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", text)
    return date(int(m[3]), int(m[2]), int(m[1])) if m else None


def settled_week(page, day_number):
    """Wait until the chosen week is shown and has stopped changing."""
    last, same = None, 0
    for _ in range(30):
        page.wait_for_timeout(1000)
        now = page.evaluate(SCAN)
        first = parse_day(now[0]["day"]) if now else None
        ready = first and first.day == day_number and all(
            any(c["name"] == name and c["hours"] for c in d["courts"])
            for d in now for name in COURTS)
        same = same + 1 if ready and now == last else 0
        last = now
        if same >= 3:
            return now
    raise RuntimeError("Schedule did not load. The site may block cloud "
                       "browsers, or its layout has changed.")


def read_slots(page):
    """Return every matching free slot as 'YYYY-MM-DD HH:MM|court'."""
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    # The date strip fills in gradually; wait for all of it (about 31 days).
    page.wait_for_function("css => document.querySelectorAll(css).length >= 28",
                           arg=TILES, timeout=45000)
    tiles = page.locator(TILES)
    free, seen = set(), 0
    for i in range(0, tiles.count(), 7):
        number = int(re.search(r"\d+", tiles.nth(i).inner_text())[0])
        if i:
            # DOM click: works even while the full-page advert is open.
            tiles.nth(i).evaluate("e => e.click()")
        week = settled_week(page, number)
        count = sum(h["free"] for d in week for c in d["courts"] for h in c["hours"])
        print(f"week from {week[0]['day']}: {count} free slots on all courts")
        seen += count
        for d in week:
            day = parse_day(d["day"])
            if not day or day.weekday() not in WEEKDAYS:
                continue
            for court in d["courts"]:
                if court["name"] not in COURTS:
                    continue
                for h in court["hours"]:
                    if h["free"] and int(h["time"].split(":")[0]) in HOURS:
                        free.add(f"{day} {h['time']}|{court['name']}")
    bad = [r for r in RESPONSES if r.status >= 400 and "whoami" not in r.url]
    for r in bad:
        try:
            text = r.text()[:200]
        except Exception:
            text = "(no body)"
        print("refused:", r.status, r.url.split("?")[0], text)
    # No free slot anywhere, squash included, means the data did not arrive.
    if bad or not seen:
        raise RuntimeError("Availability data did not load, so nothing was "
                           "compared and no alert was sent.")
    return free


def pretty(slot):
    when, court = slot.split("|")
    t = datetime.strptime(when, "%Y-%m-%d %H:%M")
    return f"{DAY_NAMES[t.weekday()]} {t:%d.%m} {t:%H:%M}, {court}"


def push(title, slots):
    lines = [pretty(s) for s in sorted(slots)]
    body = {"topic": TOPIC, "title": title, "click": URL, "priority": 4,
            "message": "\n".join(lines[:25]) or "No matching slots right now."}
    req = urllib.request.Request(NTFY, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).close()


def main():
    if not TOPIC:
        sys.exit("NTFY_TOPIC is not set.")
    first_run = not STATE.exists()
    before = set() if first_run else set(json.loads(STATE.read_text()))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="pl-PL", timezone_id="Europe/Warsaw")
        page.on("response", lambda r: RESPONSES.append(r)
                if "//api.tenis4u.pl/" in r.url else None)
        free = read_slots(page)
        new = free - before
        if new and not first_run:
            # Read again so a half-loaded page can't cause a false alert.
            again = read_slots(page)
            new &= again
            free = (free & before) | new
        browser.close()

    print(f"{datetime.now(ZoneInfo('Europe/Warsaw')):%d.%m %H:%M} "
          f"free: {len(free)}, new: {len(new)}")
    for s in sorted(free):
        print("NEW " if s in new else "    ", pretty(s))

    # Push first, save second: a failed push is retried on the next run.
    if first_run:
        push("Court watch is on. Free now:", free)
    elif new:
        push("Court open at Wilga", new)
    STATE.write_text(json.dumps(sorted(free), indent=1) + "\n")


if __name__ == "__main__":
    main()
