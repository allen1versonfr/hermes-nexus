"""Reads what is left on each AI service. Read-only: nothing here spends usage or changes a setting."""
import base64, datetime, glob, hashlib, json, os, re, shutil, sqlite3, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request
from dataclasses import dataclass
from zoneinfo import ZoneInfo

HERMES = os.path.join(os.environ["LOCALAPPDATA"], "hermes", "scripts")
sys.path.insert(0, HERMES)
import ai_vault_sync as sync  # logins for Claude, Codex, Grok and Gemini already live there

LOW = 0.20
HERMES_GEMINI_MODEL = "gemini-3.5-flash-lite"


@dataclass
class Limit:
    label: str
    left: float            # 0..1
    text: str = ""         # shown instead of a percentage
    resets: float = None   # epoch seconds
    note: str = ""         # shown instead of the reset time
    gates: bool = True     # False when hitting this one still leaves the service usable


def headline(limits):
    """The limit that decides whether the service is usable right now."""
    gating = [l for l in limits if l.gates]
    return min(gating, key=lambda l: l.left) if gating else max(limits, key=lambda l: l.left)


def left_text(l):
    if l.left <= 0:
        return "Out"
    if l.text:
        return l.text
    return f"{int(l.left * 100)}%" if l.left >= 0.01 else "Under 1%"


def when(ts, now=None):
    d, n = datetime.datetime.fromtimestamp(ts), now or datetime.datetime.now()
    clock = d.strftime("%#I:%M %p")
    if d.date() == n.date():
        return clock
    return d.strftime("%a ") + clock if d - n < datetime.timedelta(days=6) else d.strftime("%b %#d")


def iso(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def request(url, headers, body=None):
    req = urllib.request.Request(url, data=body, headers={"User-Agent": sync.GROK_UA, **headers})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8")


def firefox_cookies(where):
    """[(host, name, value)] from the default-container Firefox cookies matching a fixed SQL filter."""
    rows = []
    for p in glob.glob(os.path.join(os.environ["APPDATA"], "Mozilla", "Firefox", "Profiles", "*", "cookies.sqlite")):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            for ext in ("", "-wal", "-shm"):
                if os.path.exists(p + ext):
                    shutil.copyfile(p + ext, os.path.join(d, "c.db" + ext))
            con = sqlite3.connect(os.path.join(d, "c.db"))
            try:
                rows += con.execute(f"select host, name, value from moz_cookies where originAttributes='' and {where}").fetchall()
            except sqlite3.OperationalError:
                pass  # an unused profile has no cookie table
            finally:
                con.close()
    return rows


# ---- Claude ----
def parse_claude(d):
    names = {"five_hour": "5-hour", "seven_day": "Weekly", "seven_day_opus": "Weekly, Opus", "seven_day_sonnet": "Weekly, Sonnet"}
    return [Limit(label, max(0, 1 - (d[k].get("utilization_precise") or d[k]["utilization"]) / 100),
                  resets=iso(d[k].get("resets_at")), gates=k in ("five_hour", "seven_day"))
            for k, label in names.items() if d.get(k)]


def claude():
    return parse_claude(sync.http_json("https://api.anthropic.com/api/oauth/usage", sync.claude_headers()))


# ---- Codex ----
def parse_codex(d):
    out = []
    for k in ("primary_window", "secondary_window"):
        w = (d.get("rate_limit") or {}).get(k)
        if w:
            hours = w["limit_window_seconds"] / 3600
            label = "Weekly" if hours == 168 else f"{hours:g}-hour"
            out.append(Limit(label, max(0, 1 - w["used_percent"] / 100), resets=w["reset_at"]))
    return out


def codex():
    return parse_codex(sync.http_json("https://chatgpt.com/backend-api/wham/usage", sync.chatgpt_headers()))


# ---- Grok ----
def parse_grok(label, d, now):
    left, total = d["remainingQueries"], d["totalQueries"]
    wait = d.get("waitTimeSeconds")
    return Limit(label, left / total if total else 0, f"{left} of {total}", now + wait if wait else None, gates=False)


def grok():
    H = {**sync.grok_headers(), "Content-Type": "application/json"}
    return [parse_grok(label, json.loads(request("https://grok.com/rest/rate-limits", H, json.dumps(
        {"requestKind": "DEFAULT", "modelName": mode}).encode())), time.time())
        for label, mode in (("Fast", "fast"), ("Expert", "expert"))]


# ---- Gemini app ----
def parse_gemini(d):
    names, out = {1: "Current", 2: "Weekly"}, []
    for row in d[1]:
        if row[2] not in names:
            continue
        total, used, spare = row[0], row[1], row[6]
        if total == spare and used:
            # Only seen with nothing used, so refuse to guess if the fields disagree.
            raise RuntimeError("Gemini changed its usage format")
        out.append(Limit(names[row[2]], min(total, spare) / max(total, spare), resets=row[3][0][0]))
    return sorted(out, key=lambda l: l.label)


def gemini():
    return parse_gemini(sync.gemini_rpc(sync.gemini_session(), "jSf9Qc", []))


# ---- Gemini API (AI Studio) ----
def parse_ai_studio(limits, series, tier, day_start):
    per_day = {r[0]: (int(r[4][0]), r[7]) for r in limits if r[1] == tier and r[2] == 1 and r[3] == 2}
    used = {}
    for s in series or []:
        for stamp, value in s[0]:
            if int(stamp[0]) == day_start:
                used[s[1]] = int(value[0])
    out = []
    for model in {**used, HERMES_GEMINI_MODEL: 0}:
        cap, name = per_day.get(model, (0, model))
        if cap > 0:
            left = max(0, cap - used.get(model, 0))
            out.append(Limit(name.replace("Gemini ", ""), left / cap, f"{left} of {cap}", day_start + 86400, gates=False))
    return sorted(out, key=lambda l: l.left)


def ai_studio():
    origin = "https://aistudio.google.com"
    jar = {n: v for _, n, v in firefox_cookies("host='.google.com'")}
    if "SAPISID" not in jar:
        raise RuntimeError("not signed in to Google in Firefox")
    cookie = "; ".join(f"{k}={v}" for k, v in jar.items())
    keys = dict.fromkeys(re.findall(r"AIza[\w-]{35}", request(origin + "/usage", {"Cookie": cookie})))

    def rpc(method, args, key):
        ts = int(time.time())
        sign = lambda c: f"{ts}_" + hashlib.sha1(f"{ts} {jar[c]} {origin}".encode()).hexdigest()
        return json.loads(request(
            "https://alkalimakersuite-pa.clients6.google.com/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService/" + method,
            {"Cookie": cookie, "Origin": origin, "Referer": origin + "/", "X-Goog-Api-Key": key, "X-Goog-AuthUser": "0",
             "Content-Type": "application/json+protobuf", "X-User-Agent": "grpc-web-javascript/0.1",
             "Authorization": f"SAPISIDHASH {sign('SAPISID')} SAPISID1PHASH {sign('__Secure-1PAPISID')} SAPISID3PHASH {sign('__Secure-3PAPISID')}"},
            json.dumps(args).encode()))

    for key in keys:  # the page carries several public keys and only one is allowed on this API
        try:
            projects = rpc("ListCloudProjects", [], key)
            break
        except urllib.error.HTTPError as e:
            if e.code != 403:
                raise
    else:
        raise RuntimeError("AI Studio refused the login")
    # shortcut: first project only, loop over projects[0] if you make a second one
    project, tier = projects[0][0][0], projects[0][0][5]
    midnight = datetime.datetime.now(ZoneInfo("America/Los_Angeles")).replace(hour=0, minute=0, second=0, microsecond=0)
    offset = int(midnight.utcoffset().total_seconds() // 60)
    series = rpc("FetchMetricTimeSeries", [None, None, None, None, 3, None, 1, project, 2, [tier], [1],
                                           None, None, None, None, None, offset], key)
    return parse_ai_studio(rpc("ListModelRateLimits", [project], key)[0], series[0], tier, int(midnight.timestamp()))


# ---- Oathbreaker ----
def parse_oathbreaker(d):
    balance, plan = d["balanceUsd"], d.get("planCredit")
    note, full = "", max(balance, 20)
    if plan:
        full = max(balance, plan["creditUsd"])
        note = f"plan: ${plan['leftUsd']:.2f} of ${plan['creditUsd']:g}, ends {when(plan['periodEnd'] / 1000)}"
    out = [Limit("Credit", max(0, balance / full), f"${balance:.2f}", note=note)]
    free = d.get("memberPromo")
    if free:
        paused = free["state"] == "paused"
        out.append(Limit("Free DeepSeek", 0 if paused else max(0, 1 - free["usedPercent"] / 100),
                         resets=iso(free["resetsAt"]), gates=False))
    return out


def oathbreaker():
    jar = {n: v for _, n, v in firefox_cookies("host in ('oathbreaker.ai', '.oathbreaker.ai', '.clerk.oathbreaker.ai')")}
    if "__client" not in jar or "__session" not in jar:
        raise RuntimeError("not signed in to Oathbreaker in Firefox")
    part = jar["__session"].split(".")[1]
    sid = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["sid"]
    # Session tokens last about a minute, so ask for a fresh one the way the site does.
    jwt = json.loads(request(f"https://clerk.oathbreaker.ai/v1/client/sessions/{urllib.parse.quote(sid)}/tokens",
                             {"Cookie": "__client=" + jar["__client"], "Origin": "https://oathbreaker.ai",
                              "Content-Type": "application/x-www-form-urlencoded"}, b""))["jwt"]
    return parse_oathbreaker(json.loads(request("https://oathbreaker.ai/api/account", {"Authorization": "Bearer " + jwt})))


# name, color, reader, what to do when the login has expired
SERVICES = [
    ("Claude", "#E8833A", claude, "Use Claude Code once to renew the login"),
    ("Codex", "#3BA55D", codex, "Open Codex once to renew the login"),
    ("Grok", "#4C8BF5", grok, "Open x.com in Firefox and sign in"),
    ("Gemini", "#E8DCC0", gemini, "Open gemini.google.com in Firefox"),
    ("Gemini API", "#E8DCC0", ai_studio, "Open aistudio.google.com in Firefox"),
    ("Oathbreaker", "#D9B23C", oathbreaker, "Open oathbreaker.ai in Firefox and sign in"),
]


def read(service):
    """(limits, error text). Never raises, so one dead login cannot take the others down."""
    _, _, reader, fix = service
    try:
        limits = reader()
        return (limits, "") if limits else (None, "The service reported no limits")
    except urllib.error.HTTPError as e:
        return None, fix if e.code in (401, 403) else f"The service answered with error {e.code}"
    except urllib.error.URLError:
        return None, "No connection"
    except Exception as e:
        text = str(e)
        return None, fix if re.search(r"signed in|login|sessionKey", text) else f"Could not read this: {text[:80]}"


if __name__ == "__main__":
    for s in SERVICES:
        limits, error = read(s)
        print(s[0], "|", error or "; ".join(
            f"{l.label}: {left_text(l)}" + (f" ({l.note or 'resets ' + when(l.resets)})" if l.note or l.resets else "") for l in limits))
