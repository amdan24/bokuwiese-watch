"""bokuwiese.at Status-Wächter.

python monitor.py check     -> Seite prüfen, Log + status.json schreiben, bei Statuswechsel benachrichtigen
python monitor.py summary   -> Tageszusammenfassung der letzten 24 Stunden senden

Benachrichtigungen (je nachdem, welche Secrets gesetzt sind):
  NTFY_TOPIC                       -> Push aufs Handy über die App "ntfy"
  CALLMEBOT_PHONE + CALLMEBOT_APIKEY -> WhatsApp über CallMeBot
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

URL = os.environ.get("CHECK_URL", "https://bokuwiese.at")
STATE_DIR = os.environ.get("STATE_DIR", "state")
LOG_FILE = os.path.join(STATE_DIR, "log.csv")
STATUS_FILE = os.path.join(STATE_DIR, "status.json")
TZ = ZoneInfo("Europe/Vienna")
KEEP_DAYS = 7


# ---------- Prüfen ----------

def check_site():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (bokuwiese-watch)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            code = resp.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:  # DNS-Fehler, Timeout, SSL usw.
        print(f"Fehler: {e}")
        code = 0
    return 200 <= code < 400, code


# ---------- Dateien ----------

def read_log():
    if not os.path.exists(LOG_FILE):
        return []
    with open(LOG_FILE, newline="") as f:
        return [
            (datetime.fromisoformat(r[0]), r[1] == "1", int(r[2]))
            for r in csv.reader(f) if len(r) == 3
        ]


def write_log(rows):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(LOG_FILE, "w", newline="") as f:
        w = csv.writer(f)
        for ts, ok, code in rows:
            w.writerow([ts.isoformat(timespec="seconds"), "1" if ok else "0", code])


def read_status():
    if not os.path.exists(STATUS_FILE):
        return None
    with open(STATUS_FILE) as f:
        return json.load(f)


def write_status(ok, code, now, last_change):
    local = now.astimezone(TZ)
    data = {
        "online": ok,
        "text": "ONLINE" if ok else "OFFLINE",
        "color": "#2E7D32" if ok else "#C62828",
        "http": code,
        "checked": local.strftime("%d.%m. %H:%M"),
        "checked_iso": now.isoformat(timespec="seconds"),
        "last_change": last_change,
        "url": URL,
    }
    with open(STATUS_FILE, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------- Benachrichtigen ----------

def notify(title, message, tags=None, priority=3):
    sent = False
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic:
        body = json.dumps({
            "topic": topic, "title": title, "message": message,
            "tags": tags or [], "priority": priority, "click": URL,
        }).encode()
        req = urllib.request.Request("https://ntfy.sh", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
            sent = True
            print("ntfy gesendet")
        except Exception as e:
            print(f"::warning::ntfy fehlgeschlagen: {e}")

    phone = os.environ.get("CALLMEBOT_PHONE", "").strip()
    key = os.environ.get("CALLMEBOT_APIKEY", "").strip()
    if phone and key:
        q = urllib.parse.urlencode({"phone": phone, "apikey": key, "text": f"{title}\n{message}"})
        try:
            urllib.request.urlopen(f"https://api.callmebot.com/whatsapp.php?{q}", timeout=30).read()
            sent = True
            print("WhatsApp gesendet")
        except Exception as e:
            print(f"::warning::WhatsApp fehlgeschlagen: {e}")

    if not sent:
        print(f"[keine Benachrichtigung konfiguriert]\n{title}\n{message}")


# ---------- Befehle ----------

def cmd_check():
    now = datetime.now(timezone.utc)
    ok, code = check_site()
    print(f"{URL}: {'ONLINE' if ok else 'OFFLINE'} (HTTP {code})")

    prev = read_status()
    last_change = prev.get("last_change") if prev else None
    if prev is None or prev.get("online") != ok:
        last_change = now.isoformat(timespec="seconds")

    rows = [r for r in read_log() if r[0] > now - timedelta(days=KEEP_DAYS)]
    rows.append((now, ok, code))
    write_log(rows)
    write_status(ok, code, now, last_change)

    # Nur bei echtem Wechsel melden (nicht beim allerersten Lauf)
    if prev is not None and prev.get("online") != ok:
        t = now.astimezone(TZ).strftime("%d.%m. %H:%M")
        if ok:
            notify("bokuwiese.at ist wieder ONLINE", f"Seit {t} erreichbar.\n{URL}",
                   ["green_circle"], 5)
        else:
            notify("bokuwiese.at ist OFFLINE", f"Seit {t} nicht erreichbar (HTTP {code}).",
                   ["red_circle"], 3)


def summary_due():
    """GitHub-Zeitpläne laufen in UTC. Der Workflow startet um 05:30 und 06:30 UTC;
    gesendet wird nur der Lauf, der in Wien 07:30 entspricht (Winter- wie Sommerzeit)."""
    sched = os.environ.get("SCHEDULE", "").split()
    if len(sched) < 2:
        return True  # manueller Start -> immer senden
    minute, hour = int(sched[0]), int(sched[1])
    today = datetime.now(timezone.utc).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today.astimezone(TZ).hour == 7


def cmd_summary():
    if not summary_due():
        print("Dieser Termin entspricht nicht 07:30 Wiener Zeit - kein Bericht.")
        return
    now = datetime.now(timezone.utc)
    rows = [r for r in read_log() if r[0] > now - timedelta(hours=24)]
    fmt = lambda ts: ts.astimezone(TZ).strftime("%d.%m. %H:%M")

    if not rows:
        notify("bokuwiese-Check: keine Daten",
               "In den letzten 24 Std. lief keine Prüfung. Bitte GitHub Actions kontrollieren.",
               ["warning"], 4)
        return

    online = [r for r in rows if r[1]]
    current = "ONLINE" if rows[-1][1] else "OFFLINE"
    if online:
        title = "Tagesbericht: bokuwiese.at war online"
        msg = (f"{len(online)} von {len(rows)} Prüfungen online.\n"
               f"Zuletzt online: {fmt(online[-1][0])}\n"
               f"Aktuell: {current}")
        tags = ["green_circle"]
    else:
        title = "Tagesbericht: bokuwiese.at dauerhaft offline"
        msg = (f"Alle {len(rows)} Prüfungen der letzten 24 Std. offline.\n"
               f"Letzte Prüfung: {fmt(rows[-1][0])} (HTTP {rows[-1][2]})\n"
               f"Der Wächter läuft.")
        tags = ["red_circle"]
    notify(title, msg, tags, 3)


if __name__ == "__main__":
    {"check": cmd_check, "summary": cmd_summary}[sys.argv[1] if len(sys.argv) > 1 else "check"]()
