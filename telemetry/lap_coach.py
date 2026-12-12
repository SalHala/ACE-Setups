#!/usr/bin/env python3
"""
APEX // EVO lap coach: a corner-by-corner report on one lap against a reference lap.

    python lap_coach.py                      report on the newest lap of the newest session
    python lap_coach.py <session folder>     newest lap of that session
    python lap_coach.py <session> --lap 3    a given lap
    python lap_coach.py <session> --all      every timed lap in the session
    python lap_coach.py ... --json           print the report as JSON instead of text

The dashboard (ace_telemetry.py) serves the same report at /api/report and shows it after each lap.
It finds the corners from the speed trace, splits the lap into one segment per corner (braking point
to the next braking point), and measures each segment against your reference lap: the fastest valid
lap with the same car on the same track, from any session. Then it explains the time lost and turns
patterns in the car's behaviour into setup suggestions.

Only the standard library is used.
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(HERE, "sessions")

STEP = 2.0            # metres between resampled points
HYST = 10.0           # km/h: a speed dip smaller than this is not a corner
SLOW_KMH = 120.0      # corners with a minimum speed below this are "slow" (mechanical grip)
INCIDENT_S = 2.5      # a corner this much slower than the reference was a spin or an off
DEFAULTS = {"psiLo": 26.0, "psiHi": 27.5, "spLo": 3.0, "spHi": 8.0, "tLo": 80.0, "tHi": 95.0}


# --------------------------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------------------------

def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def timed(meta):
    return meta.get("valid") and meta.get("complete") and not meta.get("pit") and meta.get("timeMs", 0) > 0


def all_sessions(root=SESSIONS_DIR):
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            f = os.path.join(root, name, "session.json")
            if os.path.isfile(f):
                try:
                    out.append(read_json(f))
                except (OSError, ValueError):
                    pass
    return out


def lap_path(sid, n, root=SESSIONS_DIR):
    return os.path.join(root, sid, f"lap_{int(n):03d}.json")


def find_reference(car, track, cfg, exclude, root=SESSIONS_DIR):
    """Fastest valid lap of this car on this track, from any session, other than `exclude` (sid, n)."""
    best = None
    for s in all_sessions(root):
        if s.get("car") != car or s.get("track") != track or (s.get("config") or "") != (cfg or ""):
            continue
        for l in s.get("laps", []):
            if not timed(l) or (s["id"], l["n"]) == exclude:
                continue
            if best is None or l["timeMs"] < best[2]:
                best = (s["id"], l["n"], l["timeMs"])
    return best


# --------------------------------------------------------------------------------------------
# Resampling onto a distance grid
# --------------------------------------------------------------------------------------------

class Grid:
    """A lap's channels resampled every STEP metres, 0 .. length."""

    def __init__(self, lap, length):
        ch = lap["channels"]
        d_raw = ch["d"]
        keep, last = [], -1e9
        for i, d in enumerate(d_raw):          # distance must rise strictly for interpolation
            if d > last + 1e-6:
                keep.append(i)
                last = d
        self.length = length
        n = int(length // STEP) + 1
        self.d = [i * STEP for i in range(n)]
        xs = [d_raw[i] for i in keep]
        self.ch = {}
        for name, vals in ch.items():
            if name == "d" or not vals or len(vals) != len(d_raw):
                continue
            ys = [float(vals[i]) for i in keep]
            self.ch[name] = resample(xs, ys, self.d, extrapolate=(name == "t"))
        # Fix the time channel at the ends, where the lap file may start a few metres in.
        if "t" in self.ch and xs:
            t, v = self.ch["t"], self.ch["spd"]
            for i, d in enumerate(self.d):
                if d < xs[0]:
                    t[i] = ch["t"][keep[0]] - (xs[0] - d) / max(v[i] / 3.6, 5)
                elif d > xs[-1]:
                    t[i] = ch["t"][keep[-1]] + (d - xs[-1]) / max(v[i] / 3.6, 5)
        self.n = n

    def __getitem__(self, k):
        return self.ch.get(k)

    def has(self, k):
        return k in self.ch

    def idx(self, d):
        return max(0, min(self.n - 1, int(round(d / STEP))))


def resample(xs, ys, grid, extrapolate=False):
    out, j, n = [], 0, len(xs)
    if n == 0:
        return [0.0] * len(grid)
    for g in grid:
        while j < n - 2 and xs[j + 1] < g:
            j += 1
        if g <= xs[0]:
            out.append(ys[0])
        elif g >= xs[-1]:
            out.append(ys[-1])
        else:
            x0, x1 = xs[j], xs[j + 1]
            k = (g - x0) / (x1 - x0) if x1 > x0 else 0
            out.append(ys[j] + (ys[j + 1] - ys[j]) * k)
    return out


def smooth(a, w):
    n, h, out, s = len(a), w // 2, [], 0.0
    pre = [0.0]
    for x in a:
        s += x
        pre.append(s)
    for i in range(n):
        lo, hi = max(0, i - h), min(n, i + h + 1)
        out.append((pre[hi] - pre[lo]) / (hi - lo))
    return out


# --------------------------------------------------------------------------------------------
# Corner detection (on the reference lap, so every lap is cut at the same places)
# --------------------------------------------------------------------------------------------

def turning_points(v, hyst):
    """Alternating speed minima and maxima, ignoring wiggles smaller than hyst."""
    pts, mode = [], None
    hi_i = lo_i = 0
    for i, x in enumerate(v):
        if mode in (None, "up"):
            if x > v[hi_i]:
                hi_i = i
            if v[hi_i] - x >= hyst:
                if mode == "up" or mode is None:
                    pts.append(("max", hi_i))
                mode, lo_i = "down", i
        if mode == "down":
            if x < v[lo_i]:
                lo_i = i
            if x - v[lo_i] >= hyst:
                pts.append(("min", lo_i))
                mode, hi_i = "up", i
        if mode is None and x < v[lo_i]:
            lo_i = i
    if mode == "down":
        pts.append(("min", lo_i))
    return pts


def detect_corners(g):
    v = smooth(g["spd"], 11)
    pts = turning_points(v, HYST)
    mins = [i for k, i in pts if k == "min"]
    maxs = [i for k, i in pts if k == "max"]
    corners = []
    for m in mins:
        before = [x for x in maxs if x < m]
        after = [x for x in maxs if x > m]
        a = before[-1] if before else 0
        b = after[0] if after else g.n - 1
        corners.append({"a": a, "m": m, "b": b})
    # The lap file starts and ends on the straight: give the stretch before the first braking point
    # and after the last one to the neighbouring corner so the segments cover the whole lap.
    if corners:
        corners[0]["a"] = 0
        corners[-1]["b"] = g.n - 1
    for k, c in enumerate(corners, 1):
        c["id"] = f"T{k}"
    return corners


# --------------------------------------------------------------------------------------------
# Per-corner measurements
# --------------------------------------------------------------------------------------------

def steer_sign(g):
    """+1 if steer and lateral G share a sign in normal cornering, -1 if they are opposite."""
    s = sum(st * la for st, la in zip(g["steer"], g["lat"]) if abs(la) > 0.6)
    return 1 if s >= 0 else -1


def slip_scale(g):
    """Slip-angle channels may be radians or degrees; radians while cornering average well under 0.5."""
    if not g.has("saF"):
        return None
    vals = [(abs(f) + abs(r)) / 2 for f, r, la in zip(g["saF"], g["saR"], g["lat"]) if abs(la) > 0.4]
    if not vals:
        return None
    return 57.2958 if sum(vals) / len(vals) < 0.5 else 1.0


def first(rng, cond):
    for i in rng:
        if cond(i):
            return i
    return None


def measure(g, c, ref_m=None):
    """Driving and car-behaviour numbers for one corner segment [a, b] of grid g."""
    a, b = c["a"], c["b"]
    spd, gas, brk, steer, lat = g["spd"], g["gas"], g["brk"], g["steer"], g["lat"]
    # Apex: the slowest point near the reference apex.
    if ref_m is None:
        m = c["m"]
    else:
        w = int(80 / STEP)
        lo, hi = max(a, ref_m - w), min(b, ref_m + w)
        m = min(range(lo, hi + 1), key=lambda i: spd[i])
    out = {"apex_d": round(g.d[m]), "vmin": round(spd[m], 1), "gear": int(round(g["gear"][m])) if g.has("gear") else None}
    out["vmax_in"] = round(max(spd[a:m + 1]), 1)

    bon = first(range(a, m + 1), lambda i: brk[i] > 0.1)
    if bon is not None:
        out["brake_d"] = round(g.d[bon])
        out["brake_speed"] = round(spd[bon], 1)
        out["brake_peak"] = round(max(brk[bon:m + 1]), 2)
        last_on = max((i for i in range(bon, min(b, m + int(60 / STEP)) + 1) if brk[i] > 0.05), default=bon)
        out["brake_off_d"] = round(g.d[last_on])
        out["trail_m"] = round(g.d[last_on] - g.d[bon] if last_on > bon else 0)
        out["release_to_apex_m"] = round(g.d[m] - g.d[last_on])
    else:
        lift = first(range(a, m + 1), lambda i: gas[i] < 0.5)
        out["lift_d"] = round(g.d[lift]) if lift is not None else None

    ton = first(range(m, b + 1), lambda i: gas[i] > 0.2)
    full = None
    for i in range(m, b + 1):
        if gas[i] > 0.95:
            j = min(b, i + int(30 / STEP))
            if all(gas[k] > 0.9 for k in range(i, j + 1)):
                full = i
                break
    out["throttle_d"] = round(g.d[ton]) if ton is not None else None
    out["full_d"] = round(g.d[full]) if full is not None else None
    # Lifting again after reaching full throttle on the exit.
    re_lift = 0
    if full is not None:
        for i in range(full, b + 1):
            if gas[i] < 0.6 and brk[i] < 0.05:
                re_lift += 1
    out["exit_lift_m"] = round(re_lift * STEP)

    out["coast_m"] = round(sum(1 for i in range(a, b + 1) if gas[i] < 0.1 and brk[i] < 0.05 and spd[i] > 40) * STEP)
    ex = min(b, m + int(150 / STEP))
    out["exit_speed"] = round(spd[ex], 1)
    out["end_speed"] = round(spd[b], 1)
    out["max_lat"] = round(max(abs(x) for x in lat[a:b + 1]), 2)
    mid = [abs(lat[i]) for i in range(max(a, m - int(30 / STEP)), min(b, m + int(30 / STEP)) + 1)]
    out["apex_lat"] = round(sum(mid) / len(mid), 2)
    out["steer_apex"] = round(abs(steer[m]), 3)

    # Car behaviour.
    sgn = c.get("_sgn", 1)
    counter = {"entry": 0, "mid": 0, "exit": 0}
    look, run = int(16 / STEP), []
    for i in range(a, b + 2):
        hit = False
        if i <= b and abs(lat[i]) > 0.8 and abs(steer[i]) > 0.025 and steer[i] * lat[i] * sgn < 0:
            j = min(g.n - 1, i + look)
            # In a direction change the steering leads the G-force; that is not counter-steer.
            hit = lat[j] * lat[i] > 0 and abs(lat[j]) > 0.5
        if hit:
            run.append(i)
            continue
        if len(run) >= 3:
            for k in run:
                ph = "entry" if brk[k] > 0.1 else ("exit" if gas[k] > 0.3 else "mid")
                counter[ph] += 1
        run = []
    out["countersteer_m"] = {k: round(v * STEP) for k, v in counter.items()}
    out["tc_m"] = round(sum(1 for i in range(a, b + 1) if g["tc"][i] > 0.5) * STEP) if g.has("tc") else 0
    out["abs_m"] = round(sum(1 for i in range(a, b + 1) if g["abs"][i] > 0.5) * STEP) if g.has("abs") else 0
    if g.has("srF"):
        out["lockF_m"] = round(sum(1 for i in range(a, b + 1) if brk[i] > 0.2 and g["srF"][i] > 0.15) * STEP)
        out["lockR_m"] = round(sum(1 for i in range(a, b + 1) if brk[i] > 0.2 and g["srR"][i] > 0.15) * STEP)
        out["spin_m"] = round(sum(1 for i in range(m, b + 1) if gas[i] > 0.5 and g["srR"][i] > 0.15) * STEP)
    k = c.get("_slipk")
    if k:
        bal = {}
        for ph in ("entry", "mid", "exit"):
            vals = []
            for i in range(a, b + 1):
                if abs(lat[i]) < 0.6:
                    continue
                p = "entry" if brk[i] > 0.1 else ("exit" if gas[i] > 0.5 else "mid")
                if p == ph:
                    vals.append((abs(g["saF"][i]) - abs(g["saR"][i])) * k)
            bal[ph] = round(sum(vals) / len(vals), 2) if len(vals) >= 5 else None
        out["bal"] = bal
    return m, out


def seg_time(g, a, b):
    return g["t"][b] - g["t"][a]


# --------------------------------------------------------------------------------------------
# Diagnosis
# --------------------------------------------------------------------------------------------

def fmt_lap(ms):
    if not ms or ms <= 0:
        return "-"
    m, s = divmod(ms / 1000.0, 60)
    return f"{int(m)}:{s:06.3f}"


def sgn_s(x, dp=2):
    return ("+" if x >= 0 else "-") + f"{abs(x):.{dp}f}"


def diagnose(L, R, phases):
    """Why a corner was slower than the reference. Returns (driver notes, car notes)."""
    drv, car = [], []
    d_entry, d_exit = phases
    E, X = d_entry > 0.03, d_exit > 0.03      # only explain the phase where time was lost
    if not E:
        pass
    elif "brake_d" in L and "brake_d" in R:
        early = R["brake_d"] - L["brake_d"]
        if early > 8 and L["vmin"] <= R["vmin"] + 5:
            drv.append((d_entry, f"Braked {early:.0f} m earlier than your best ({L['brake_d']} m vs {R['brake_d']} m)."))
        elif early < -8 and L["vmin"] < R["vmin"] - 2:
            drv.append((d_entry, f"Braked {-early:.0f} m later but then carried {R['vmin'] - L['vmin']:.0f} km/h less through the apex: "
                                 "the late braking cost more than it gained. Brake at your reference point and focus on the release."))
        if L["brake_peak"] < R["brake_peak"] - 0.12:
            drv.append((d_entry, f"Peak brake pressure was {L['brake_peak'] * 100:.0f}% against {R['brake_peak'] * 100:.0f}%: "
                                 "squeeze to full pressure sooner, then bleed off."))
        if L.get("trail_m", 0) < R.get("trail_m", 0) - 25 and L["vmin"] < R["vmin"]:
            drv.append((d_entry, f"Released the brake {R['trail_m'] - L['trail_m']:.0f} m sooner than your best: "
                                 "trail the brake further toward the apex to keep the front loaded."))
    elif "brake_d" in L and "brake_d" not in R:
        drv.append((d_entry + max(d_exit, 0) + 0.01, f"Used the brakes here, your best lap only lifted. Try a lift or a dab of brake instead."))
    elif "lift_d" in L and "lift_d" in R and L["lift_d"] is not None and R["lift_d"] is not None:
        early = R["lift_d"] - L["lift_d"]
        if early > 15:
            drv.append((d_entry, f"Lifted {early:.0f} m earlier than your best."))
    dv = L["vmin"] - R["vmin"]
    if E and dv < -2.5:
        # A big minimum-speed deficit is usually the root cause of a slow exit too, so rank it on the whole corner.
        drv.append((d_entry + max(d_exit, 0) if dv < -8 else d_entry, f"Minimum speed {L['vmin']:.0f} km/h against {R['vmin']:.0f} km/h ({dv:.0f}): "
                             "you over-slowed the car for the corner."))
    if (E or X) and L["coast_m"] > R["coast_m"] + 15:
        drv.append((d_entry + d_exit, f"Coasted (no throttle, no brake) for {L['coast_m']} m against {R['coast_m']} m: "
                                      "every metre of coasting is time lost; get back on the throttle sooner."))
    if not X:
        pass
    elif L["full_d"] is not None and R["full_d"] is not None and L["full_d"] - R["full_d"] > 15:
        drv.append((d_exit, f"Full throttle {L['full_d'] - R['full_d']:.0f} m later than your best ({L['full_d']} m vs {R['full_d']} m)."))
    elif L["full_d"] is None and R["full_d"] is not None:
        drv.append((d_exit, "Never reached full throttle on the exit, your best lap did."))
    if X and L["exit_lift_m"] > R["exit_lift_m"] + 10:
        drv.append((d_exit, f"Lifted again on the exit for {L['exit_lift_m']} m after going to full throttle: "
                            "be more patient and squeeze the throttle once."))
    de = L["exit_speed"] - R["exit_speed"]
    if X and de < -3:
        drv.append((d_exit, f"Exit speed 150 m after the apex was {L['exit_speed']:.0f} km/h against {R['exit_speed']:.0f} km/h: "
                            "this is carried all the way down the next straight."))
    cs = L["countersteer_m"]
    if cs["entry"] >= 6:
        car.append(("entry_os", f"The rear stepped out on entry (counter-steer for about {cs['entry']} m)."))
    if cs["exit"] >= 6:
        car.append(("exit_os", f"The rear stepped out on the exit (counter-steer for about {cs['exit']} m)."))
    if cs["mid"] >= 6:
        car.append(("mid_os", f"Mid-corner oversteer (counter-steer for about {cs['mid']} m)."))
    if L.get("lockF_m", 0) >= 6:
        car.append(("lockF", f"Front wheels locked for about {L['lockF_m']} m under braking."))
    if L.get("lockR_m", 0) >= 6:
        car.append(("lockR", f"Rear wheels locked for about {L['lockR_m']} m under braking."))
    if L["abs_m"] >= 20:
        car.append(("abs", f"ABS was working for {L['abs_m']} m."))
    if L["tc_m"] >= 20 or L.get("spin_m", 0) >= 10:
        car.append(("spin", f"Traction limited on the exit (TC {L['tc_m']} m, wheelspin {L.get('spin_m', 0)} m)."))
    bal = L.get("bal") or {}
    if bal.get("mid") is not None and bal["mid"] > 0.6:
        car.append(("mid_us", f"Mid-corner understeer: fronts slipping {bal['mid']:.1f}° more than the rears."))
    if bal.get("entry") is not None and bal["entry"] > 0.8:
        car.append(("entry_us", f"Understeer on turn-in: fronts slipping {bal['entry']:.1f}° more than the rears."))
    if bal.get("exit") is not None and bal["exit"] > 0.8:
        car.append(("exit_us", f"Understeer on throttle: fronts slipping {bal['exit']:.1f}° more than the rears."))
    if bal.get("exit") is not None and bal["exit"] < -0.8 and not any(k == "exit_os" for k, _ in car):
        car.append(("exit_os", f"Loose on throttle: rears slipping {-bal['exit']:.1f}° more than the fronts."))
    drv.sort(key=lambda x: -x[0])
    return [t for _, t in drv], car


SETUP = {
    # (problem, slow corners?) -> suggestion
    ("entry_os", True): "Rear steps out on entry in slow corners: brake bias forward 0.5-1%, or more diff coast lock, or soften the rear anti-roll bar 1 click.",
    ("entry_os", False): "Rear steps out on entry in fast corners: brake bias forward 0.5%, or 1 click more rear wing to calm the rear under braking.",
    ("mid_os", True): "Mid-corner oversteer in slow corners: rear anti-roll bar 1-2 clicks softer, or front anti-roll bar 1 click stiffer.",
    ("mid_os", False): "Mid-corner oversteer in fast corners: rear wing +1, or less rake (rear ride height -2 mm).",
    ("exit_os", True): "Rear steps out on throttle in slow corners: TC +1, softer rear anti-roll bar, or less diff power lock / more preload for a smoother pickup.",
    ("exit_os", False): "Rear steps out on throttle in fast corners: rear wing +1 or softer rear springs/bump.",
    ("spin", True): "Traction-limited out of slow corners: TC +1, rear anti-roll bar 1 click softer, softer rear bump, or diff power lock down.",
    ("spin", False): "Traction-limited out of fast corners: TC +1 or rear wing +1.",
    ("lockF", True): "Front lock-ups: brake bias rearward 0.5-1%, or ABS +1 if your car has it.",
    ("lockF", False): "Front lock-ups: brake bias rearward 0.5-1%, or ABS +1 if your car has it.",
    ("lockR", True): "Rear lock-ups: brake bias forward 1%, or more diff coast lock.",
    ("lockR", False): "Rear lock-ups: brake bias forward 1%, or more diff coast lock.",
    ("abs", True): "Leaning on ABS a lot: brake bias rearward 0.5%, or ABS 1 step lower if the car still stops straight.",
    ("abs", False): "Leaning on ABS a lot: brake bias rearward 0.5%, or ABS 1 step lower if the car still stops straight.",
    ("mid_us", True): "Mid-corner understeer in slow corners: front anti-roll bar 1-2 clicks softer, or rear anti-roll bar 1 click stiffer.",
    ("mid_us", False): "Mid-corner understeer in fast corners: rear wing -1, or more rake (front ride height -2 mm or rear +2 mm).",
    ("entry_us", True): "Understeer on turn-in in slow corners: brake bias rearward 0.5%, less diff coast lock, or softer front anti-roll bar.",
    ("entry_us", False): "Understeer on turn-in in fast corners: more rake or a lower front ride height.",
    ("exit_us", True): "Understeer on throttle in slow corners: diff power lock down, or softer front anti-roll bar.",
    ("exit_us", False): "Understeer on throttle in fast corners: rear wing -1 or more rake.",
}


# --------------------------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------------------------

def tyre_notes(summary, st):
    out = []
    ty = summary.get("tyres") or []
    if len(ty) != 4:
        return out
    names = ["FL", "FR", "RL", "RR"]
    no_temps = all(not t["i"] and not t["m"] and not t["o"] for t in ty)
    flat = not no_temps and all(max(t["i"], t["m"], t["o"]) - min(t["i"], t["m"], t["o"]) < 1.5 for t in ty)
    if flat:
        out.append(("lo", "Camber not judged from tyre temperatures",
                    "Inner, middle and outer temperatures are within 1.5 °C of each other on every tyre. That is too even to be "
                    "real surface temperature, so the game may be sharing a carcass value. Camber advice needs a real spread."))
    if not no_temps:
        for nm, a, b in (("Front", 0, 1), ("Rear", 2, 3)):
            sp = ((ty[a]["i"] - ty[a]["o"]) + (ty[b]["i"] - ty[b]["o"])) / 2
            if flat:
                pass
            elif sp > st["spHi"]:
                out.append(("md", f"{nm} camber: less negative by about 0.2-0.4°", f"Inner edge {sp:.1f} °C hotter than the outer (target {st['spLo']:g}-{st['spHi']:g} °C)."))
            elif sp < st["spLo"]:
                out.append(("md", f"{nm} camber: more negative by about 0.2-0.4°", f"Inner edge only {sp:.1f} °C hotter than the outer (target {st['spLo']:g}-{st['spHi']:g} °C). The outside shoulder does too much of the work."))
            avg = sum(ty[w][k] for w in (a, b) for k in ("i", "m", "o")) / 6
            if avg < st["tLo"]:
                out.append(("lo", f"{nm} tyres cold ({avg:.0f} °C)", f"Under your {st['tLo']:g}-{st['tHi']:g} °C window: less grip until they come in."))
            elif avg > st["tHi"]:
                out.append(("md", f"{nm} tyres hot ({avg:.0f} °C)", f"Over your {st['tLo']:g}-{st['tHi']:g} °C window: lower pressure or less sliding on that axle."))
    mid = (st["psiLo"] + st["psiHi"]) / 2
    off = [(names[w], mid - t["psi"], t["psi"]) for w, t in enumerate(ty)
           if t["psi"] and (t["psi"] < st["psiLo"] or t["psi"] > st["psiHi"])]
    if off:
        worst = max(abs(d) for _, d, _ in off)
        out.append(("md" if worst <= 1 else "hi",
                    "Cold pressures: " + ", ".join(f"{nm} {sgn_s(d, 1)}" for nm, d, _ in off) + " psi",
                    "Hot pressures averaged " + ", ".join(f"{nm} {p:.2f}" for nm, _, p in off) +
                    f" psi, outside your {st['psiLo']:g}-{st['psiHi']:g} window (set it in Setup analysis). Hot moves about 1:1 with cold."))
    return out


def build_report(sid, n, ref=None, settings=None, root=SESSIONS_DIR):
    st = dict(DEFAULTS, **(settings or {}))
    sess = read_json(os.path.join(root, sid, "session.json"))
    lap = read_json(lap_path(sid, n, root))
    meta = next((l for l in sess["laps"] if l["n"] == int(n)), {})
    car, track, cfg = sess.get("car"), sess.get("track"), sess.get("config") or ""
    rep = {"session": sid, "lap": int(n), "car": car, "track": track, "config": cfg,
           "timeMs": lap.get("timeMs"), "valid": lap.get("valid"), "complete": lap.get("complete"), "pit": lap.get("pit")}
    if not lap.get("complete"):
        rep["error"] = "This is an out-lap or a partial lap (it did not start at the line), so it can't be compared."
        return rep
    if ref is None:
        ref = find_reference(car, track, cfg, (sid, int(n)), root)
        if ref is None:
            rep["error"] = "No other valid lap with this car on this track yet. Drive one more clean lap to get a report."
            return rep
        ref = ref[:2]
    rsid, rn = ref
    rlap = read_json(lap_path(rsid, rn, root))
    length = sess.get("trackLength") or max(lap["channels"]["d"][-1], rlap["channels"]["d"][-1])
    G, RG = Grid(lap, length), Grid(rlap, length)
    rep["ref"] = {"session": rsid, "lap": int(rn), "timeMs": rlap.get("timeMs"), "sameSession": rsid == sid}
    rep["deltaMs"] = (lap.get("timeMs") or 0) - (rlap.get("timeMs") or 0)
    rep["isBest"] = rep["deltaMs"] < 0 and bool(lap.get("valid"))

    corners = detect_corners(RG)
    sg, rsg = steer_sign(G), steer_sign(RG)
    sk, rsk = slip_scale(G), slip_scale(RG)
    rep["hasSlip"] = sk is not None
    rows, car_hits = [], {}
    for c in corners:
        rc = dict(c, _sgn=rsg, _slipk=rsk)
        lc = dict(c, _sgn=sg, _slipk=sk)
        _, R = measure(RG, rc)
        m_l, L = measure(G, lc, ref_m=c["m"])
        dt = seg_time(G, c["a"], c["b"]) - seg_time(RG, c["a"], c["b"])
        d_entry = seg_time(G, c["a"], c["m"]) - seg_time(RG, c["a"], c["m"])
        d_exit = dt - d_entry
        slow = R["vmin"] < SLOW_KMH
        incident = dt > INCIDENT_S
        if incident:
            drv, carn = [f"Incident: {dt:.1f} s lost here (spin, off-track or a big moment). Left out of the setup advice."], []
        else:
            drv, carn = diagnose(L, R, (d_entry, d_exit))
        for key, _ in carn:
            car_hits.setdefault((key, slow), []).append(c["id"])
        rows.append({"id": c["id"], "from": round(RG.d[c["a"]]), "to": round(RG.d[c["b"]]), "apex": round(RG.d[c["m"]]),
                     "type": "slow" if slow else "fast", "delta": round(dt, 3), "entry": round(d_entry, 3),
                     "exit": round(d_exit, 3), "incident": incident, "lap": L, "ref": R, "driving": drv, "car": [t for _, t in carn]})
    rep["corners"] = rows
    rep["sumDelta"] = round(sum(r["delta"] for r in rows), 3)

    # Top losses and gains.
    losses = sorted((r for r in rows if r["delta"] > 0.04), key=lambda r: -r["delta"])
    gains = sorted((r for r in rows if r["delta"] < -0.04), key=lambda r: r["delta"])
    rep["topLosses"] = [r["id"] for r in losses[:4]]
    rep["topGains"] = [r["id"] for r in gains[:3]]

    # Driving tips: the biggest-loss corners that have a driving explanation.
    tips = []
    for r in losses:
        if r["driving"]:
            tips.append({"corner": r["id"], "loss": r["delta"], "text": r["driving"][0], "more": r["driving"][1:]})
        if len(tips) >= 4:
            break
    rep["driving"] = tips

    # Setup suggestions from patterns across corners (and the lap's own summary).
    setup = []
    for (key, slow), ids in sorted(car_hits.items(), key=lambda kv: -len(kv[1])):
        if key in ("spin", "abs") and len(ids) < 2:
            continue
        level = "hi" if len(ids) >= 3 else "md" if len(ids) >= 2 else "lo"
        setup.append({"level": level, "text": SETUP[(key, slow)],
                      "why": f"Seen in {len(ids)} {'slow' if slow else 'fast'} corner{'s' if len(ids) > 1 else ''}: {', '.join(ids)}."})
    summ = lap.get("summary") or {}
    for level, what, why in tyre_notes(summ, st):
        setup.append({"level": level, "text": what, "why": why})
    for nm, a in (("Front", 0), ("Rear", 1)):
        bt = (summ.get("bottomT") or [0, 0])[a]
        if bt > 0.2:
            setup.append({"level": "hi" if bt > 1 else "md", "text": f"{nm} is bottoming out: {nm.lower()} ride height +2 mm or stiffer {nm.lower()} bump stops",
                          "why": f"{nm} ride height under 3 mm for {bt:.1f} s this lap."})
    if not rep["hasSlip"]:
        setup.append({"level": "lo", "text": "Understeer can't be measured corner by corner on this lap",
                      "why": "This lap was recorded before slip angles were saved per sample. Laps from now on include them, so under- and oversteer show per corner."})
    order = {"hi": 0, "md": 1, "lo": 2}
    setup.sort(key=lambda s: order[s["level"]])
    rep["setup"] = setup

    # Optimal lap from the best version of each corner over this session's timed laps.
    rep["optimal"], sec_best = optimal_lap(sess, root, RG, corners, length)
    rep["trace"] = make_trace(G, RG)
    rep["sectors"] = sectors(G, RG, sec_best)
    rep["pace"] = round(100.0 * (rlap.get("timeMs") or 1) / max(lap.get("timeMs") or 1, 1), 2)
    rep["verdict"] = verdict(rep, losses, gains)
    return rep


TRACE_STEP = 4.0      # metres between points sent to the dashboard for the map and charts


def make_trace(G, RG):
    """Both laps on a common distance grid, thinned for the dashboard: map, delta graph, replay."""
    k = max(1, int(TRACE_STEP / STEP))
    t0, r0 = G["t"][0], RG["t"][0]
    has_xy = RG.has("x") and any(RG["x"]) and any(RG["z"])
    out = {"d": [], "x": [], "z": [], "tL": [], "tR": [], "vL": [], "vR": [],
           "gL": [], "bL": [], "gR": [], "bR": [], "gear": []}
    for i in range(0, G.n, k):
        out["d"].append(round(G.d[i], 1))
        if has_xy:
            out["x"].append(round(RG["x"][i], 1))
            out["z"].append(round(RG["z"][i], 1))
        out["tL"].append(round(G["t"][i] - t0, 3))
        out["tR"].append(round(RG["t"][i] - r0, 3))
        out["vL"].append(round(G["spd"][i], 1))
        out["vR"].append(round(RG["spd"][i], 1))
        out["gL"].append(round(G["gas"][i], 2))
        out["bL"].append(round(G["brk"][i], 2))
        out["gR"].append(round(RG["gas"][i], 2))
        out["bR"].append(round(RG["brk"][i], 2))
        out["gear"].append(int(round(G["gear"][i])) if G.has("gear") else 0)
    if not has_xy:
        out["x"], out["z"] = [], []
    return out


def sector_bounds(n):
    return [(0, n // 3), (n // 3, 2 * n // 3), (2 * n // 3, n - 1)]


def sectors(G, RG, best):
    out = []
    for k, (a, b) in enumerate(sector_bounds(G.n)):
        lt, rt = seg_time(G, a, b), seg_time(RG, a, b)
        out.append({"n": k + 1, "from": round(G.d[a]), "to": round(G.d[b]), "lap": round(lt, 3), "ref": round(rt, 3),
                    "best": round(best[k], 3) if best and best[k] is not None else None})
    return out


def optimal_lap(sess, root, RG, corners, length):
    laps = [l for l in sess["laps"] if timed(l)]
    if len(laps) < 2:
        return None, None
    best = [None] * len(corners)
    sec = [None, None, None]
    for l in laps:
        try:
            g = Grid(read_json(lap_path(sess["id"], l["n"], root)), length)
        except (OSError, ValueError):
            continue
        for k, c in enumerate(corners):
            t = seg_time(g, c["a"], c["b"])
            if best[k] is None or t < best[k][0]:
                best[k] = (t, l["n"])
        for k, (a, b) in enumerate(sector_bounds(g.n)):
            t = seg_time(g, a, b)
            if sec[k] is None or t < sec[k]:
                sec[k] = t
    if any(b is None for b in best):
        return None, sec
    fastest = min(l["timeMs"] for l in laps)
    ms = round(sum(b[0] for b in best) * 1000)
    return {"timeMs": ms, "gainMs": max(0, fastest - ms), "from": {c["id"]: b[1] for c, b in zip(corners, best)}}, sec


def verdict(rep, losses, gains):
    d = rep["deltaMs"] / 1000
    if rep["isBest"]:
        head = f"New best lap, {abs(d):.3f} s quicker than your previous best."
    elif abs(d) < 0.15:
        head = f"Within {abs(d):.2f} s of your best: a solid lap."
    else:
        head = f"{d:.3f} s off your best."
    if losses:
        top = losses[0]
        head += f" Biggest loss: {top['id']} ({top['delta']:+.2f} s)."
        if top["driving"]:
            head += " " + top["driving"][0]
    return head


# --------------------------------------------------------------------------------------------
# Text output
# --------------------------------------------------------------------------------------------

def to_text(rep):
    o = []
    o.append(f"LAP {rep['lap']}  {rep['car']} @ {rep['track']}{(' ' + rep['config']) if rep.get('config') else ''}")
    o.append("=" * 72)
    if rep.get("error"):
        o.append(rep["error"])
        return "\n".join(o)
    ref = rep["ref"]
    o.append(f"Time {fmt_lap(rep['timeMs'])}{'' if rep['valid'] else ' (INVALID)'}   reference {fmt_lap(ref['timeMs'])} "
             f"(lap {ref['lap']}{'' if ref['sameSession'] else ', earlier session'})   delta {sgn_s(rep['deltaMs'] / 1000, 3)} s")
    if rep.get("optimal"):
        op = rep["optimal"]
        o.append(f"Optimal lap from your best corners this session: {fmt_lap(op['timeMs'])}")
    o.append("")
    o.append(rep["verdict"])
    o.append("")
    o.append("WHERE THE TIME WENT (corner = braking point to the next braking point)")
    o.append(f"{'':4}{'at':>7} {'type':5} {'delta':>7} {'entry':>7} {'exit':>7}  {'min km/h':>12}  {'brake @':>13}  {'full thr @':>13}")
    for r in rep["corners"]:
        L, R = r["lap"], r["ref"]
        bk = f"{L.get('brake_d', '-')}/{R.get('brake_d', '-')}"
        ft = f"{L['full_d'] or '-'}/{R['full_d'] or '-'}"
        flag = " <<" if r["id"] in rep["topLosses"] else (" ++" if r["id"] in rep["topGains"] else "")
        o.append(f"{r['id']:4}{r['apex']:>6}m {r['type']:5} {r['delta']:+7.2f} {r['entry']:+7.2f} {r['exit']:+7.2f}  "
                 f"{L['vmin']:>5.0f}/{R['vmin']:<5.0f}  {bk:>13}  {ft:>13}{flag}")
    o.append(f"    (lap / reference; sum of corners {rep['sumDelta']:+.2f} s)")
    o.append("")
    o.append("DRIVING: where to find time")
    if not rep["driving"]:
        o.append("  No clear driving losses against the reference.")
    for t in rep["driving"]:
        o.append(f"  {t['corner']} ({t['loss']:+.2f} s): {t['text']}")
        for m in t["more"]:
            o.append(f"      also: {m}")
    o.append("")
    o.append("CAR BEHAVIOUR seen per corner")
    any_car = False
    for r in rep["corners"]:
        for t in r["car"]:
            o.append(f"  {r['id']}: {t}")
            any_car = True
    if not any_car:
        o.append("  Nothing unusual.")
    o.append("")
    o.append("SETUP SUGGESTIONS (change one thing at a time)")
    for s in rep["setup"]:
        tag = {"hi": "PRIORITY ", "md": "SUGGESTED", "lo": "INFO     "}[s["level"]]
        o.append(f"  [{tag}] {s['text']}")
        o.append(f"              {s['why']}")
    return "\n".join(o)


def main():
    ap = argparse.ArgumentParser(description="Corner-by-corner lap report.")
    ap.add_argument("session", nargs="?", help="session folder name or path (default: newest)")
    ap.add_argument("--lap", type=int)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ref", help="reference as SESSION:LAP (default: your fastest valid lap)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    sessions = all_sessions()
    if not sessions:
        sys.exit("No sessions recorded yet.")
    if a.session:
        sid = os.path.basename(os.path.normpath(a.session))
        if not any(s["id"] == sid for s in sessions):
            sys.exit(f"Session not found: {sid}")
    else:
        sid = max(sessions, key=lambda s: s.get("started", ""))["id"]
    sess = next(s for s in sessions if s["id"] == sid)
    if not sess["laps"]:
        sys.exit("That session has no laps.")
    if a.all:
        ns = [l["n"] for l in sess["laps"] if l.get("complete")]
    else:
        ns = [a.lap if a.lap else sess["laps"][-1]["n"]]
    ref = None
    if a.ref:
        rs, rn = a.ref.rsplit(":", 1)
        ref = (rs, int(rn))
    reps = [build_report(sid, n, ref) for n in ns]
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    if a.json:
        print(json.dumps(reps if a.all else reps[0], indent=1))
    else:
        print("\n\n".join(to_text(r) for r in reps))


if __name__ == "__main__":
    main()
