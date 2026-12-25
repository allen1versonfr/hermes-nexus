"""Run: .venv\\Scripts\\python test_sources.py  (no network)"""
import datetime
from sources import (Limit, headline, left_text, parse_ai_studio, parse_claude, parse_codex, parse_gemini,
                     parse_grok, parse_oathbreaker, when)

c = parse_claude({"five_hour": {"utilization": 86.0, "utilization_precise": 85.4, "resets_at": "2026-12-25T21:30:00+00:00"},
                  "seven_day": {"utilization": 60.0, "resets_at": None}, "seven_day_opus": None})
assert [left_text(l) for l in c] == ["14%", "40%"] and headline(c).label == "5-hour"

x = parse_codex({"rate_limit": {"primary_window": {"used_percent": 0, "limit_window_seconds": 18000, "reset_at": 1},
                                "secondary_window": {"used_percent": 100, "limit_window_seconds": 604800, "reset_at": 2}}})
assert [l.label for l in x] == ["5-hour", "Weekly"] and left_text(headline(x)) == "Out"

# One empty Grok mode does not make Grok unusable.
g = [parse_grok("Fast", {"remainingQueries": 0, "totalQueries": 30, "waitTimeSeconds": 60}, 100),
     parse_grok("Expert", {"remainingQueries": 7, "totalQueries": 7}, 100)]
assert g[0].resets == 160 and left_text(headline(g)) == "7 of 7"

row = lambda total, used, kind, spare: [total, used, kind, [[5, 0]], None, None, spare]
assert [l.left for l in parse_gemini([1, [row(100, 0, 2, 100), row(600, 150, 1, 450), [15, 0, 6, None, None, None, 15]]])] == [0.75, 1]
try:
    parse_gemini([1, [row(600, 5, 1, 600)]])
    raise SystemExit("disagreeing Gemini fields must not produce a number")
except RuntimeError:
    pass

lim = [["m", 20, 1, 2, ["20"], 5, None, "Gemini M"], ["m", 30, 1, 2, ["999"], 5, None, "Gemini M"], ["m", 20, 1, 1, ["5"], 5, None, "Gemini M"],
       ["gemini-3.5-flash-lite", 20, 1, 2, ["500"], 5, None, "Gemini 3.5 Flash Lite"]]
ser = [[[[["1000"], ["2"]], [["500"], ["9"]]], "m"]]
assert [(l.label, l.text) for l in parse_ai_studio(lim, ser, 20, 1000)] == [("M", "18 of 20"), ("3.5 Flash Lite", "500 of 500")]
assert [l.text for l in parse_ai_studio(lim, None, 20, 1000)] == ["500 of 500"]

promo = {"state": "paused", "usedPercent": 99, "resetsAt": "2026-12-26T08:00:00Z"}
o = parse_oathbreaker({"balanceUsd": 12.03, "planCredit": {"creditUsd": 20, "leftUsd": 10.21, "periodEnd": 1800853985000}, "memberPromo": promo})
assert left_text(headline(o)) == "$12.03" and left_text(o[1]) == "Out"
assert left_text(headline(parse_oathbreaker({"balanceUsd": 0}))) == "Out"

assert left_text(Limit("x", 0.004)) == "Under 1%"
now = datetime.datetime(2026, 12, 25, 16, 0)
at = lambda *a: when(datetime.datetime(*a).timestamp(), now)
assert (at(2026, 12, 25, 16, 30), at(2026, 12, 27, 20, 43), at(2027, 1, 25, 9, 0)) == ("4:30 PM", "Sun 8:43 PM", "Jan 25")
print("ok")
