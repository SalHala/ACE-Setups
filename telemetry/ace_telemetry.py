#!/usr/bin/env python3
"""
APEX // EVO Telemetry: live telemetry, lap recording and setup analysis for Assetto Corsa EVO.

    python ace_telemetry.py            start the dashboard at http://127.0.0.1:8765
    python ace_telemetry.py --probe    console readout, for checking values against the in-game HUD
    python ace_telemetry.py --demo     run with a simulated car (no game needed)

Only the Python standard library is used. Nothing leaves your PC: the server listens on 127.0.0.1 only.
Laps are saved as JSON under ./sessions next to this file.
"""
import argparse
import ctypes
import json
import math
import os
import random
import re
import sys
import threading
import time
import webbrowser
from ctypes import (c_bool as cb, c_char, c_float as f32, c_int8 as i8, c_int16 as i16, c_int32 as i32,
                    c_uint8 as u8, c_uint16 as u16, c_uint32 as u32, c_uint64 as u64)
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lap_coach  # noqa: E402  (corner-by-corner lap reports)

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
SESSIONS_DIR = os.path.join(HERE, "sessions")

# --------------------------------------------------------------------------------------------
# Shared memory layout (AC EVO, #pragma pack(4)). Source: community header used by the
# acevo-shared-memory crate. Verify with --probe; the Raw tab in the dashboard shows every field.
# --------------------------------------------------------------------------------------------

def S(name, fields):
    return type(name, (ctypes.Structure,), {"_pack_": 4, "_fields_": fields})

F4, V3 = f32 * 4, f32 * 3

Physics = S("SPageFilePhysics", [
    ("packetId", i32), ("gas", f32), ("brake", f32), ("fuel", f32), ("gear", i32), ("rpms", i32),
    ("steerAngle", f32), ("speedKmh", f32), ("velocity", V3), ("accG", V3), ("wheelSlip", F4),
    ("wheelLoad", F4), ("wheelsPressure", F4), ("wheelAngularSpeed", F4), ("tyreWear", F4),
    ("tyreDirtyLevel", F4), ("tyreCoreTemperature", F4), ("camberRAD", F4), ("suspensionTravel", F4),
    ("drs", f32), ("tc", f32), ("heading", f32), ("pitch", f32), ("roll", f32), ("cgHeight", f32),
    ("carDamage", f32 * 5), ("numberOfTyresOut", i32), ("pitLimiterOn", i32), ("abs", f32),
    ("kersCharge", f32), ("kersInput", f32), ("autoShifterOn", i32), ("rideHeight", f32 * 2),
    ("turboBoost", f32), ("ballast", f32), ("airDensity", f32), ("airTemp", f32), ("roadTemp", f32),
    ("localAngularVel", V3), ("finalFF", f32), ("performanceMeter", f32), ("engineBrake", i32),
    ("ersRecoveryLevel", i32), ("ersPowerLevel", i32), ("ersHeatCharging", i32), ("ersIsCharging", i32),
    ("kersCurrentKJ", f32), ("drsAvailable", i32), ("drsEnabled", i32), ("brakeTemp", F4), ("clutch", f32),
    ("tyreTempI", F4), ("tyreTempM", F4), ("tyreTempO", F4), ("isAIControlled", i32),
    ("tyreContactPoint", V3 * 4), ("tyreContactNormal", V3 * 4), ("tyreContactHeading", V3 * 4),
    ("brakeBias", f32), ("localVelocity", V3), ("P2PActivations", i32), ("P2PStatus", i32),
    ("currentMaxRpm", i32), ("mz", F4), ("fx", F4), ("fy", F4), ("slipRatio", F4), ("slipAngle", F4),
    ("tcinAction", i32), ("absInAction", i32), ("suspensionDamage", F4), ("tyreTemp", F4),
    ("waterTemp", f32), ("brakeTorque", F4), ("frontBrakeCompound", i32), ("rearBrakeCompound", i32),
    ("padLife", F4), ("discLife", F4), ("ignitionOn", i32), ("starterEngineOn", i32),
    ("isEngineRunning", i32), ("kerbVibration", f32), ("slipVibrations", f32), ("roadVibrations", f32),
    ("absVibrations", f32),
])

TyreState = S("SMEvoTyreState", [
    ("slip", f32), ("lock", cb), ("tyre_pression", f32), ("tyre_temperature_c", f32),
    ("brake_temperature_c", f32), ("brake_pressure", f32), ("tyre_temperature_left", f32),
    ("tyre_temperature_center", f32), ("tyre_temperature_right", f32), ("tyre_compound_front", c_char * 33),
    ("tyre_compound_rear", c_char * 33), ("tyre_normalized_pressure", f32),
    ("tyre_normalized_temperature_left", f32), ("tyre_normalized_temperature_center", f32),
    ("tyre_normalized_temperature_right", f32), ("brake_normalized_temperature", f32),
    ("tyre_normalized_temperature_core", f32), ("place_holder", c_char * 128),
])
DamageState = S("SMEvoDamageState", [
    ("damage_front", f32), ("damage_rear", f32), ("damage_left", f32), ("damage_right", f32),
    ("damage_center", f32), ("damage_suspension_lf", f32), ("damage_suspension_rf", f32),
    ("damage_suspension_lr", f32), ("damage_suspension_rr", f32), ("place_holder", c_char * 92),
])
PitInfo = S("SMEvoPitInfo", [
    ("damage", i8), ("fuel", i8), ("tyres_lf", i8), ("tyres_rf", i8), ("tyres_lr", i8), ("tyres_rr", i8),
    ("place_holder", c_char * 58),
])
Electronics = S("SMEvoElectronics", [
    ("tc_level", i8), ("tc_cut_level", i8), ("abs_level", i8), ("esc_level", i8), ("ebb_level", i8),
    ("brake_bias", f32), ("engine_map_level", i8), ("turbo_level", f32), ("ers_deployment_map", i8),
    ("ers_recharge_map", f32), ("is_ers_heat_charging_on", cb), ("is_ers_overtake_mode_on", cb),
    ("is_drs_open", cb), ("diff_power_level", i8), ("diff_coast_level", i8), ("front_bump_damper_level", i8),
    ("front_rebound_damper_level", i8), ("rear_bump_damper_level", i8), ("rear_rebound_damper_level", i8),
    ("is_ignition_on", cb), ("is_pitlimiter_on", cb), ("active_performance_mode", i8),
    ("place_holder", c_char * 88),
])
Instrumentation = S("SMEvoInstrumentation", [
    ("main_light_stage", i8), ("special_light_stage", i8), ("cockpit_light_stage", i8), ("wiper_level", i8),
    ("rain_lights", cb), ("direction_light_left", cb), ("direction_light_right", cb), ("flashing_lights", cb),
    ("warning_lights", cb), ("selected_display_index", i8), ("display_current_page_index", i8 * 16),
    ("are_headlights_visible", cb), ("place_holder", c_char * 101),
])
SessionState = S("SMEvoSessionState", [
    ("phase_name", c_char * 33), ("time_left", c_char * 15), ("time_left_ms", i32), ("wait_time", c_char * 15),
    ("total_lap", i32), ("current_lap", i32), ("lights_on", i32), ("lights_mode", i32), ("lap_length_km", f32),
    ("end_session_flag", i32), ("time_to_next_session", c_char * 15), ("disconnected_from_server", cb),
    ("restart_season_enabled", cb), ("ui_enable_drive", cb), ("ui_enable_setup", cb),
    ("is_ready_to_next_blinking", cb), ("show_waiting_for_players", cb), ("place_holder", c_char * 140),
])
TimingState = S("SMEvoTimingState", [
    ("current_laptime", c_char * 15), ("delta_current", c_char * 15), ("delta_current_p", i32),
    ("last_laptime", c_char * 15), ("delta_last", c_char * 15), ("delta_last_p", i32),
    ("best_laptime", c_char * 15), ("ideal_laptime", c_char * 15), ("total_time", c_char * 15),
    ("is_invalid", cb), ("place_holder", c_char * 137),
])
AssistsState = S("SMEvoAssistsState", [
    ("auto_gear", u8), ("auto_blip", u8), ("auto_clutch", u8), ("auto_clutch_on_start", u8),
    ("manual_ignition_e_start", u8), ("auto_pit_limiter", u8), ("standing_start_assist", u8),
    ("auto_steer", f32), ("arcade_stability_control", f32), ("place_holder", c_char * 48),
])

Graphics = S("SPageFileGraphicEvo", [
    ("packetId", i32), ("status", i32), ("focused_car_id_a", u64), ("focused_car_id_b", u64),
    ("player_car_id_a", u64), ("player_car_id_b", u64), ("rpm", u16), ("is_rpm_limiter_on", cb),
    ("is_change_up_rpm", cb), ("is_change_down_rpm", cb), ("tc_active", cb), ("abs_active", cb),
    ("esc_active", cb), ("launch_active", cb), ("is_ignition_on", cb), ("is_engine_running", cb),
    ("kers_is_charging", cb), ("is_wrong_way", cb), ("is_drs_available", cb), ("battery_is_charging", cb),
    ("is_max_kj_per_lap_reached", cb), ("is_max_charge_kj_per_lap_reached", cb), ("display_speed_kmh", i16),
    ("display_speed_mph", i16), ("display_speed_ms", i16), ("pitspeeding_delta", f32), ("gear_int", i16),
    ("rpm_percent", f32), ("gas_percent", f32), ("brake_percent", f32), ("handbrake_percent", f32),
    ("clutch_percent", f32), ("steering_percent", f32), ("ffb_strength", f32), ("car_ffb_mupliplier", f32),
    ("water_temperature_percent", f32), ("water_pressure_bar", f32), ("fuel_pressure_bar", f32),
    ("water_temperature_c", i8), ("air_temperature_c", i8), ("oil_temperature_c", f32),
    ("oil_pressure_bar", f32), ("exhaust_temperature_c", f32), ("g_forces_x", f32), ("g_forces_y", f32),
    ("g_forces_z", f32), ("turbo_boost", f32), ("turbo_boost_level", f32), ("turbo_boost_perc", f32),
    ("steer_degrees", i32), ("current_km", f32), ("total_km", u32), ("total_driving_time_s", u32),
    ("time_of_day_hours", i32), ("time_of_day_minutes", i32), ("time_of_day_seconds", i32),
    ("delta_time_ms", i32), ("current_lap_time_ms", i32), ("predicted_lap_time_ms", i32),
    ("fuel_liter_current_quantity", f32), ("fuel_liter_current_quantity_percent", f32),
    ("fuel_liter_per_km", f32), ("km_per_fuel_liter", f32), ("current_torque", f32), ("current_bhp", i32),
    ("tyre_lf", TyreState), ("tyre_rf", TyreState), ("tyre_lr", TyreState), ("tyre_rr", TyreState),
    ("npos", f32), ("kers_charge_perc", f32), ("kers_current_perc", f32), ("control_lock_time", f32),
    ("car_damage", DamageState), ("car_location", i32), ("pit_info", PitInfo), ("fuel_liter_used", f32),
    ("fuel_liter_per_lap", f32), ("laps_possible_with_fuel", f32), ("battery_temperature", f32),
    ("battery_voltage", f32), ("instantaneous_fuel_liter_per_km", f32),
    ("instantaneous_km_per_fuel_liter", f32), ("gear_rpm_window", f32), ("instrumentation", Instrumentation),
    ("instrumentation_min_limit", Instrumentation), ("instrumentation_max_limit", Instrumentation),
    ("electronics", Electronics), ("electronics_min_limit", Electronics),
    ("electronics_max_limit", Electronics), ("electronics_is_modifiable", Electronics),
    ("total_lap_count", i32), ("current_pos", u32), ("total_drivers", u32), ("last_laptime_ms", i32),
    ("best_laptime_ms", i32), ("flag", i32), ("global_flag", i32), ("max_gears", u32), ("engine_type", i32),
    ("has_kers", cb), ("is_last_lap", cb), ("performance_mode_name", c_char * 33),
    ("diff_coast_raw_value", f32), ("diff_power_raw_value", f32), ("race_cut_gained_time_ms", i32),
    ("distance_to_deadline", i32), ("race_cut_current_delta", f32), ("session_state", SessionState),
    ("timing_state", TimingState), ("player_ping", i32), ("player_latency", i32), ("player_cpu_usage", i32),
    ("player_cpu_usage_avg", i32), ("player_qos", i32), ("player_qos_avg", i32), ("player_fps", i32),
    ("player_fps_avg", i32), ("driver_name", c_char * 33), ("driver_surname", c_char * 33),
    ("car_model", c_char * 33), ("is_in_pit_box", cb), ("is_in_pit_lane", cb), ("is_valid_lap", cb),
    ("car_coordinates", V3 * 60), ("gap_ahead", f32), ("gap_behind", f32), ("active_cars", u8),
    ("fuel_per_lap", f32), ("fuel_estimated_laps", f32), ("assists_state", AssistsState), ("max_fuel", f32),
    ("max_turbo_boost", f32), ("use_single_compound", cb), ("car_ids", (u64 * 2) * 60),
])

Static = S("SPageFileStaticEvo", [
    ("sm_version", c_char * 15), ("ac_evo_version", c_char * 15), ("session", i32),
    ("session_name", c_char * 33), ("event_id", u8), ("session_id", u8), ("starting_grip", i32),
    ("starting_ambient_temperature_c", f32), ("starting_ground_temperature_c", f32),
    ("is_static_weather", cb), ("is_timed_race", cb), ("is_online", cb), ("number_of_sessions", i32),
    ("nation", c_char * 33), ("longitude", f32), ("latitude", f32), ("track", c_char * 33),
    ("track_configuration", c_char * 33), ("track_length_m", f32),
])

STATUS = {0: "OFF", 1: "REPLAY", 2: "LIVE", 3: "PAUSE"}
SESSION = {-1: "Unknown", 0: "Time attack", 1: "Race", 2: "Hot stint", 3: "Cruise"}
FLAGS = {0: "", 1: "WHITE", 2: "GREEN", 3: "RED", 4: "BLUE", 5: "YELLOW", 6: "BLACK", 7: "BLACK/WHITE",
         8: "CHEQUERED", 9: "MEATBALL", 10: "SLIPPERY"}
MAPS = {"physics": ("Local\\acevo_pmf_physics", Physics),
        "graphics": ("Local\\acevo_pmf_graphics", Graphics),
        "static": ("Local\\acevo_pmf_static", Static)}


def cstr(b):
    return b.split(b"\0", 1)[0].decode("utf-8", "replace").strip() if isinstance(b, bytes) else str(b)


def to_py(v):
    """ctypes value -> plain JSON-able Python."""
    if isinstance(v, ctypes.Structure):
        return {n: to_py(getattr(v, n)) for n, _ in v._fields_ if n != "place_holder"}
    if isinstance(v, ctypes.Array):
        if v._type_ is c_char:
            return cstr(bytes(v))
        return [to_py(x) for x in v]
    if isinstance(v, bytes):
        return cstr(v)
    if isinstance(v, float):
        return round(v, 4) if math.isfinite(v) else None
    return v


# --------------------------------------------------------------------------------------------
# Data sources
# --------------------------------------------------------------------------------------------

class ShmSource:
    """Reads the game's shared memory. Opens existing maps only (never creates them)."""
    name = "AC EVO"

    def __init__(self):
        if os.name != "nt":
            raise SystemExit("Live mode needs Windows. Use --demo to try the dashboard.")
        from ctypes import wintypes as wt
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenFileMappingW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
        k.OpenFileMappingW.restype = wt.HANDLE
        k.MapViewOfFile.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
        k.MapViewOfFile.restype = ctypes.c_void_p
        k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k.CloseHandle.argtypes = [wt.HANDLE]

        class MBI(ctypes.Structure):
            _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                        ("AllocationProtect", wt.DWORD), ("PartitionId", wt.WORD),
                        ("RegionSize", ctypes.c_size_t), ("State", wt.DWORD), ("Protect", wt.DWORD),
                        ("Type", wt.DWORD)]
        k.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
        k.VirtualQuery.restype = ctypes.c_size_t
        self.k, self.MBI = k, MBI
        self.views = {}          # key -> (handle, ptr, region_size)
        self.next_try = 0.0

    def _open_all(self):
        FILE_MAP_READ = 0x0004
        for key, (nm, cls) in MAPS.items():
            if key in self.views:
                continue
            h = self.k.OpenFileMappingW(FILE_MAP_READ, False, nm)
            if not h:
                continue
            p = self.k.MapViewOfFile(h, FILE_MAP_READ, 0, 0, 0)
            if not p:
                self.k.CloseHandle(h)
                continue
            mbi = self.MBI()
            self.k.VirtualQuery(p, ctypes.byref(mbi), ctypes.sizeof(mbi))
            self.views[key] = (h, p, mbi.RegionSize)

    def close(self):
        for h, p, _ in self.views.values():
            self.k.UnmapViewOfFile(p)
            self.k.CloseHandle(h)
        self.views = {}

    def map_sizes(self):
        return {k: {"mapped": v[2], "struct": ctypes.sizeof(MAPS[k][1])} for k, v in self.views.items()}

    def read(self):
        if len(self.views) < 3 and time.time() >= self.next_try:
            self._open_all()
            self.next_try = time.time() + 1.0
        if "physics" not in self.views or "graphics" not in self.views:
            return None
        out = []
        for key in ("physics", "graphics", "static"):
            cls = MAPS[key][1]
            obj = cls()
            if key in self.views:
                _, p, size = self.views[key]
                ctypes.memmove(ctypes.addressof(obj), p, min(size, ctypes.sizeof(cls)))
            out.append(obj)
        return tuple(out)


class DemoSource:
    """A simulated GT3 car lapping a made-up circuit, so the whole program can be tried without the game."""
    name = "DEMO"

    def __init__(self):
        self.p, self.g, self.s = Physics(), Graphics(), Static()
        self._build_track()
        self.dist, self.t_lap, self.lap_n, self.best, self.last = 0.0, 0.0, 0, 0, 0
        self.lap_factor, self.wall = 1.0, time.time()
        self.fuel, self.brk_t = [60.0], [350.0] * 4
        self.heat = 0.0
        self.invalid = False
        self.lock_ev, self.spin_ev = 0.0, 0.0
        s, g = self.s, self.g
        s.sm_version, s.ac_evo_version = b"demo", b"demo"
        s.session, s.track, s.track_configuration = 2, b"Demo Ring", b"GP"
        s.track_length_m = self.L
        g.car_model, g.status, g.max_fuel = b"Demo GT3", 2, 120.0
        g.tyre_lf.tyre_compound_front = b"Dry"
        self.p.currentMaxRpm = 8500

    def _build_track(self):
        N = 1600
        xs, zs = [], []
        for i in range(N):
            th = 2 * math.pi * i / N
            r = 560 + 230 * math.sin(3 * th) + 90 * math.sin(5 * th + 1.2) + 60 * math.cos(9 * th)
            xs.append(r * math.cos(th)); zs.append(r * math.sin(th))
        ds = [math.hypot(xs[(i + 1) % N] - xs[i], zs[(i + 1) % N] - zs[i]) for i in range(N)]
        hd = [math.atan2(zs[(i + 1) % N] - zs[i], xs[(i + 1) % N] - xs[i]) for i in range(N)]
        k = []
        for i in range(N):
            dh = (hd[(i + 1) % N] - hd[i] + math.pi) % (2 * math.pi) - math.pi
            k.append(dh / ds[i])
        k = [sum(k[(i + j) % N] for j in range(-6, 7)) / 13 for i in range(N)]   # smooth
        vmax = [min(78.0, math.sqrt(1.75 * 9.81 / max(abs(x), 1e-5))) for x in k]
        v = vmax[:]
        for _ in range(2):
            for i in range(N):
                a = 9.0 * max(0.08, 1 - v[i - 1] / 82)
                v[i] = min(v[i], math.sqrt(v[i - 1] ** 2 + 2 * a * ds[i - 1]))
            for i in range(N - 1, -1, -1):
                j = (i + 1) % N
                v[i] = min(v[i], math.sqrt(v[j] ** 2 + 2 * 15.0 * ds[i]))
        self.N, self.xs, self.zs, self.k, self.v = N, xs, zs, k, v
        self.cum = [0.0]
        for d in ds[:-1]:
            self.cum.append(self.cum[-1] + d)
        self.L = self.cum[-1] + ds[-1]
        self.ds = ds

    def _at(self, d):
        d %= self.L
        lo, hi = 0, self.N - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.cum[mid] <= d:
                lo = mid
            else:
                hi = mid - 1
        return lo, (d - self.cum[lo]) / self.ds[lo]

    def read(self):
        now = time.time()
        dt = min(0.05, now - self.wall)
        self.wall = now
        if dt <= 0:
            return self.p, self.g, self.s
        p, g = self.p, self.g
        i, fr = self._at(self.dist)
        j = (i + 1) % self.N
        v = (self.v[i] * (1 - fr) + self.v[j] * fr) * self.lap_factor
        k = self.k[i]
        ia, ib = (i - 6) % self.N, (i + 6) % self.N
        span = sum(self.ds[(i + n) % self.N] for n in range(-6, 6))
        acc = (self.v[ib] ** 2 - self.v[ia] ** 2) * self.lap_factor ** 2 / (2 * span)
        self.dist += v * dt
        self.t_lap += dt
        if self.dist >= self.L:
            self.dist -= self.L
            self.lap_n += 1
            self.last = int(self.t_lap * 1000)
            if not self.invalid and (self.best == 0 or self.last < self.best):
                self.best = self.last
            self.t_lap = 0.0
            self.lap_factor = random.uniform(0.985, 1.01)
            self.invalid = random.random() < 0.12
            self.heat = min(1.0, self.heat + 0.45)
        speed = v * 3.6
        latg = v * v * k / 9.81
        lon = max(-1.6, min(1.0, acc / 9.81))
        braking = lon < -0.15
        gas = 1.0 if lon > 0.05 else (0.0 if braking else 0.35 + 0.3 * random.random())
        brake = min(1.0, -lon / 1.5) if braking else 0.0
        p.packetId += 1
        g.packetId += 1
        p.speedKmh, p.gas, p.brake, p.clutch = speed, gas, brake, 0.0
        gears = [0, 75, 115, 150, 185, 220, 255]
        gi = 1 + sum(1 for x in gears[1:] if speed > x)
        p.gear = gi + 1
        lo_s, hi_s = gears[gi - 1], gears[gi] if gi < len(gears) else 290
        p.rpms = int(4200 + (8400 - 4200) * max(0, min(1, (speed - lo_s) / max(1, hi_s - lo_s))))
        p.steerAngle = max(-1, min(1, k * 2.7 * 13 / 4.2))
        p.accG[0], p.accG[1], p.accG[2] = latg, 1.0, lon
        g.g_forces_x, g.g_forces_y, g.g_forces_z = latg, lon, 1.0
        us = 0.18 if speed < 140 else -0.12          # demo car: slow-corner understeer, fast-corner oversteer
        base = abs(latg) * 0.032
        warm = 0.55 + 0.45 * self.heat
        lock = 0.0
        if braking and brake > 0.6 and random.random() < 0.002:
            self.lock_ev = 0.25
        self.lock_ev = max(0.0, self.lock_ev - dt)
        if gas > 0.9 and speed < 120 and abs(latg) > 0.4 and random.random() < 0.004:
            self.spin_ev = 0.3
        self.spin_ev = max(0.0, self.spin_ev - dt)
        for w in range(4):
            front = w < 2
            outer = (latg > 0) == (w % 2 == 0)
            load = 1.0 + (0.35 if outer else -0.35) * min(1, abs(latg) / 1.8)
            p.slipAngle[w] = base * (1 + us if front else 1 - us) * load * (1 if latg >= 0 else -1)
            sr = 0.0
            if braking:
                sr = -0.04 * brake - (0.22 if (self.lock_ev > 0 and front) else 0)
            elif gas > 0.5 and not front:
                sr = 0.03 + (0.25 if self.spin_ev > 0 else 0)
            p.slipRatio[w] = sr + random.uniform(-0.005, 0.005)
            p.wheelLoad[w] = 4200 * load
            core = 55 + 32 * warm + 6 * abs(latg) * (1.2 if outer else 0.6)
            camb = (9.5 if front else 4.5) * warm
            t_in = core + camb / 2 + random.uniform(-0.3, 0.3)
            t_out = core - camb / 2 + random.uniform(-0.3, 0.3)
            t_mid = core + (1.5 if front else -0.5)
            p.tyreCoreTemperature[w] = core + 4
            p.wheelsPressure[w] = 22.5 + (5.5 if front else 4.4) * warm
            if braking:
                self.brk_t[w] += brake * (190 if front else 120) * dt
            self.brk_t[w] -= (self.brk_t[w] - 200) * 0.12 * dt
            p.brakeTemp[w] = self.brk_t[w]
            p.suspensionTravel[w] = 0.035 + 0.012 * (abs(latg) if outer else 0) + 0.00000004 * v ** 3 * (1 if front else 0.7)
            off = (1.3 if w % 2 == 0 else -1.3, 1.4 if front else -1.4)
            p.tyreContactPoint[w][0] = self.xs[i] + off[0]
            p.tyreContactPoint[w][2] = self.zs[i] + off[1]
            ts = [g.tyre_lf, g.tyre_rf, g.tyre_lr, g.tyre_rr][w]
            left_wheel = w % 2 == 0
            ts.tyre_temperature_left, ts.tyre_temperature_center, ts.tyre_temperature_right = (
                (t_out, t_mid, t_in) if left_wheel else (t_in, t_mid, t_out))
            ts.tyre_pression, ts.brake_temperature_c = p.wheelsPressure[w], p.brakeTemp[w]
        p.rideHeight[0] = max(0.0, 0.058 - 0.0000000045 * v ** 4 / 10 - 0.004 * brake)
        p.rideHeight[1] = 0.071 - 0.0000000025 * v ** 4 / 10
        p.tcinAction = int(self.spin_ev > 0)
        p.absInAction = int(self.lock_ev > 0)
        p.tc, p.abs, p.brakeBias = 0.3, 0.3, 0.552
        p.airTemp, p.roadTemp = 24.0, 33.5
        self.fuel[0] = max(0.0, self.fuel[0] - 0.0000085 * gas * v * dt * 100)
        p.fuel = self.fuel[0]
        g.fuel_liter_current_quantity = self.fuel[0]
        g.fuel_liter_per_lap = g.fuel_per_lap = 2.9
        g.laps_possible_with_fuel = g.fuel_estimated_laps = self.fuel[0] / 2.9
        g.npos = self.dist / self.L
        g.current_lap_time_ms = int(self.t_lap * 1000)
        g.last_laptime_ms, g.best_laptime_ms = self.last, self.best
        g.total_lap_count = self.lap_n
        g.delta_time_ms = int((self.t_lap - (self.best / 1000) * g.npos) * 1000) if self.best else 0
        g.predicted_lap_time_ms = (self.best + g.delta_time_ms) if self.best else 0
        g.is_valid_lap = not self.invalid
        g.tc_active, g.abs_active = bool(p.tcinAction), bool(p.absInAction)
        g.electronics.tc_level, g.electronics.abs_level, g.electronics.engine_map_level = 3, 3, 1
        g.current_pos, g.total_drivers = 1, 1
        g.car_location = 4
        g.steer_degrees = int(p.steerAngle * 270)
        return p, g, self.s

    def map_sizes(self):
        return {k: {"mapped": ctypes.sizeof(v[1]), "struct": ctypes.sizeof(v[1])} for k, v in MAPS.items()}

    def close(self):
        pass


# --------------------------------------------------------------------------------------------
# Lap statistics (what the setup analysis is built from)
# --------------------------------------------------------------------------------------------

def tyre_imo(p, g, w):
    """Inner, middle, outer surface temperature for wheel w (0 FL, 1 FR, 2 RL, 3 RR).
    AC EVO leaves the physics I/M/O fields at 0 (seen 2026-12-10), so fall back to the graphics
    block's left/centre/right temps. Assumed car-relative: on left-side wheels 'left' is the outer
    edge, on right-side wheels 'right' is. Check against the game's tyre display."""
    i, m, o = p.tyreTempI[w], p.tyreTempM[w], p.tyreTempO[w]
    if i or m or o:
        return i, m, o
    t = (g.tyre_lf, g.tyre_rf, g.tyre_lr, g.tyre_rr)[w]
    left, mid, right = t.tyre_temperature_left, t.tyre_temperature_center, t.tyre_temperature_right
    return (right, mid, left) if w % 2 == 0 else (left, mid, right)


PHASES, BANDS = ("entry", "mid", "exit"), ("slow", "fast")
FAST_KMH = 140.0


def mm(x):
    return x * 1000.0 if abs(x) < 1.0 else x


class LapStats:
    def __init__(self):
        self.t = 0.0
        self.ty = [[0.0] * 6 for _ in range(4)]          # I, M, O, core, psi, brake  (time-weighted sums)
        self.bal = {ph: {bd: [0.0, 0.0] for bd in BANDS} for ph in PHASES}  # sum(front-rear slip)*dt, dt
        self.slip_abs, self.slip_t = 0.0, 0.0
        self.lock, self.spin = [0.0] * 4, [0.0] * 4
        self.abs_t = self.tc_t = self.full = self.brk = 0.0
        self.vmax = 0.0
        self.rh_min, self.bottom = [1e9, 1e9], [0.0, 0.0]
        self.susp_max = [0.0] * 4

    def update(self, p, g, dt):
        v = p.speedKmh
        if dt <= 0 or dt > 0.2 or g.is_in_pit_lane or v < 50:
            return
        self.t += dt
        self.vmax = max(self.vmax, v)
        for w in range(4):
            row = self.ty[w]
            for n, val in enumerate((*tyre_imo(p, g, w), p.tyreCoreTemperature[w],
                                     p.wheelsPressure[w], p.brakeTemp[w])):
                row[n] += val * dt
            sr = abs(p.slipRatio[w])
            if p.brake > 0.2 and sr > 0.15:
                self.lock[w] += dt
            if p.gas > 0.5 and sr > 0.15:
                self.spin[w] += dt
            self.susp_max[w] = max(self.susp_max[w], abs(p.suspensionTravel[w]))
        for a in (0, 1):
            h = mm(p.rideHeight[a])
            if h > 0 or p.rideHeight[a] != 0:
                self.rh_min[a] = min(self.rh_min[a], h)
                if h < 3.0:
                    self.bottom[a] += dt
        self.abs_t += dt if p.absInAction else 0
        self.tc_t += dt if p.tcinAction else 0
        self.full += dt if p.gas > 0.95 else 0
        self.brk += dt if p.brake > 0.05 else 0
        lat = abs(p.accG[0])
        if lat > 0.4:
            fa = (abs(p.slipAngle[0]) + abs(p.slipAngle[1])) / 2
            ra = (abs(p.slipAngle[2]) + abs(p.slipAngle[3])) / 2
            ph = "entry" if p.brake > 0.1 else ("exit" if p.gas > 0.5 else "mid")
            bd = "fast" if v >= FAST_KMH else "slow"
            cell = self.bal[ph][bd]
            cell[0] += (fa - ra) * dt
            cell[1] += dt
            self.slip_abs += (fa + ra) / 2 * dt
            self.slip_t += dt

    def summary(self):
        t = self.t or 1e-9
        # Slip angles may be radians or degrees; radians while cornering average well under 0.5.
        rad = self.slip_t > 0 and (self.slip_abs / self.slip_t) < 0.5
        k = 57.2958 if rad else 1.0
        r = lambda x, n=2: round(x, n)
        return {
            "tTrack": r(self.t, 1),
            "tyres": [{"i": r(a[0] / t, 1), "m": r(a[1] / t, 1), "o": r(a[2] / t, 1), "core": r(a[3] / t, 1),
                       "psi": r(a[4] / t), "brake": r(a[5] / t, 0)} for a in self.ty],
            "bal": {ph: {bd: [r(c[0] / c[1] * k, 3) if c[1] else None, r(c[1], 1)]
                         for bd, c in d.items()} for ph, d in self.bal.items()},
            "slipUnit": "rad" if rad else "deg",
            "lock": [r(x) for x in self.lock], "spin": [r(x) for x in self.spin],
            "absT": r(self.abs_t), "tcT": r(self.tc_t),
            "fullGas": r(self.full / t, 3), "braking": r(self.brk / t, 3), "vmax": r(self.vmax, 1),
            "rhMin": [r(x, 1) if x < 1e8 else None for x in self.rh_min], "bottomT": [r(x) for x in self.bottom],
            "suspMax": [r(mm(x), 1) for x in self.susp_max],
        }


# --------------------------------------------------------------------------------------------
# Recorder: splits the stream into laps and writes them to disk
# --------------------------------------------------------------------------------------------

def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:40] or "unknown"


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


class Lap:
    CH = ("t", "d", "spd", "gas", "brk", "steer", "gear", "rpm", "lat", "lon", "x", "z", "tc", "abs", "rhF", "rhR",
          "saF", "saR", "srF", "srR")   # axle slip angle (mean |front|, |rear|) and slip ratio (max |front|, |rear|)

    def __init__(self, complete, now):
        self.complete = complete
        self.start_wall = now
        self.ch = {c: [] for c in self.CH}
        self.stats = LapStats()
        self.invalid = self.pit = False
        self.last_sample = 0.0
        self.npos_off, self.prev_npos = None, None
        self.last_cur_ms = 0


class Recorder:
    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.session = None
        self.lap = None
        self.lap_count = None
        self.pending = None
        self.saved = 0
        self.lock = threading.Lock()

    def _new_session(self, key, p, g, s, now):
        car, track, cfg, stype = key
        sid = f"{datetime.now():%Y-%m-%d_%H%M%S}_{slug(car)}_{slug(track)}"
        path = os.path.join(self.root, sid)
        os.makedirs(path, exist_ok=True)
        self.session = {"id": sid, "key": key, "path": path,
                        "meta": {"id": sid, "car": car, "track": track, "config": cfg,
                                 "session": SESSION.get(stype, str(stype)), "started": datetime.now().isoformat(timespec="seconds"),
                                 "trackLength": round(s.track_length_m, 1), "laps": []}}
        write_json(os.path.join(path, "session.json"), self.session["meta"])
        self.lap, self.lap_count, self.pending, self.saved = None, None, None, 0

    def update(self, p, g, s, now, dt):
        if self.pending and now - self.pending["at"] > 0.6:
            self._finalize(g)
        if g.status != 2:
            return
        key = (cstr(bytes(g.car_model)) or "Unknown car", cstr(bytes(s.track)) or "Unknown track",
               cstr(bytes(s.track_configuration)), s.session)
        lc = g.total_lap_count
        if self.session is None or key != self.session["key"] or (self.lap_count is not None and lc < self.lap_count):
            if self.pending:
                self._finalize(g)
            self._new_session(key, p, g, s, now)
        if self.lap_count is None:
            self.lap_count = lc
            self.lap = Lap(False, now)
        elif lc > self.lap_count:
            self.pending = {"lap": self.lap, "at": now, "measured": self.lap.last_cur_ms, "n": self.lap_count + 1}
            self.lap_count = lc
            self.lap = Lap(True, now)
        lap = self.lap
        lap.stats.update(p, g, dt)
        if g.is_in_pit_lane:
            lap.pit = True
        if not g.is_valid_lap:
            lap.invalid = True
        if g.current_lap_time_ms > 0:
            lap.last_cur_ms = g.current_lap_time_ms
        if now - lap.last_sample >= 1 / 30:
            lap.last_sample = now
            npos = g.npos
            if lap.npos_off is None:
                lap.npos_off = -1.0 if (npos > 0.5 and lap.complete) else 0.0
            elif lap.prev_npos is not None and npos - lap.prev_npos < -0.5:
                lap.npos_off += 1.0
            lap.prev_npos = npos
            L = s.track_length_m
            t = g.current_lap_time_ms / 1000 if g.current_lap_time_ms > 0 else now - lap.start_wall
            if L > 0:
                d = (npos + lap.npos_off) * L
            else:
                d = (lap.ch["d"][-1] + p.speedKmh / 3.6 / 30) if lap.ch["d"] else 0.0
            cp = p.tyreContactPoint
            x = sum(cp[w][0] for w in range(4)) / 4
            z = sum(cp[w][2] for w in range(4)) / 4
            c = lap.ch
            for name, val in (("t", round(t, 3)), ("d", round(d, 1)), ("spd", round(p.speedKmh, 1)),
                              ("gas", round(p.gas, 3)), ("brk", round(p.brake, 3)), ("steer", round(p.steerAngle, 3)),
                              ("gear", p.gear - 1), ("rpm", p.rpms), ("lat", round(p.accG[0], 2)),
                              ("lon", round(p.accG[2], 2)), ("x", round(x, 1)), ("z", round(z, 1)),
                              ("tc", p.tcinAction), ("abs", p.absInAction),
                              ("rhF", round(mm(p.rideHeight[0]), 1)), ("rhR", round(mm(p.rideHeight[1]), 1)),
                              ("saF", round((abs(p.slipAngle[0]) + abs(p.slipAngle[1])) / 2, 4)),
                              ("saR", round((abs(p.slipAngle[2]) + abs(p.slipAngle[3])) / 2, 4)),
                              ("srF", round(max(abs(p.slipRatio[0]), abs(p.slipRatio[1])), 3)),
                              ("srR", round(max(abs(p.slipRatio[2]), abs(p.slipRatio[3])), 3))):
                c[name].append(val)

    def _finalize(self, g):
        pend, self.pending = self.pending, None
        lap = pend["lap"]
        if len(lap.ch["t"]) < 30 or self.session is None:
            return
        measured = pend["measured"]
        game = g.last_laptime_ms
        time_ms = game if game > 0 and (measured == 0 or abs(game - measured) < 1500) else measured
        meta = {"n": pend["n"], "timeMs": time_ms, "valid": not lap.invalid, "complete": lap.complete,
                "pit": lap.pit, "summary": lap.stats.summary(), "file": f"lap_{pend['n']:03d}.json"}
        sm = self.session["meta"]
        full = dict(meta, car=sm["car"], track=sm["track"], session=sm["id"], channels=lap.ch)
        with self.lock:
            write_json(os.path.join(self.session["path"], meta["file"]), full)
            sm["laps"].append(meta)
            write_json(os.path.join(self.session["path"], "session.json"), sm)
            self.saved += 1


def list_sessions(root):
    out = []
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root), reverse=True):
        f = os.path.join(root, name, "session.json")
        if os.path.isfile(f):
            try:
                with open(f, encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                pass
    return out


# --------------------------------------------------------------------------------------------
# Engine: polls the source, builds live frames, feeds the recorder
# --------------------------------------------------------------------------------------------

def r2(x, n=2):
    return round(x, n) if math.isfinite(x) else 0


def build_frame(p, g, s, src, rec):
    tyres = []
    ts = (g.tyre_lf, g.tyre_rf, g.tyre_lr, g.tyre_rr)
    for w in range(4):
        ti, tm, to = tyre_imo(p, g, w)
        tyres.append({"i": r2(ti, 1), "m": r2(tm, 1), "o": r2(to, 1),
                      "core": r2(p.tyreCoreTemperature[w], 1), "psi": r2(p.wheelsPressure[w]),
                      "brake": r2(p.brakeTemp[w], 0), "sr": r2(p.slipRatio[w], 3), "sa": r2(p.slipAngle[w], 3),
                      "load": r2(p.wheelLoad[w], 0), "susp": r2(mm(p.suspensionTravel[w]), 1),
                      "omi": [r2(ts[w].tyre_temperature_left, 1), r2(ts[w].tyre_temperature_center, 1),
                              r2(ts[w].tyre_temperature_right, 1)], "lock": bool(ts[w].lock)})
    cp = p.tyreContactPoint
    e = g.electronics
    sess = rec.session["meta"] if rec.session else None
    return {
        "ok": True, "src": src.name, "status": STATUS.get(g.status, str(g.status)),
        "car": cstr(bytes(g.car_model)), "track": cstr(bytes(s.track)), "cfg": cstr(bytes(s.track_configuration)),
        "session": SESSION.get(s.session, str(s.session)), "trackLen": r2(s.track_length_m, 0),
        "spd": r2(p.speedKmh, 1), "gear": p.gear - 1, "gearG": g.gear_int, "rpm": p.rpms,
        "maxRpm": p.currentMaxRpm, "gas": r2(p.gas, 3), "brk": r2(p.brake, 3), "clu": r2(p.clutch, 3),
        "steer": r2(p.steerAngle, 3), "steerDeg": g.steer_degrees,
        "lat": r2(p.accG[0]), "vert": r2(p.accG[1]), "lon": r2(p.accG[2]),
        "x": r2(sum(cp[w][0] for w in range(4)) / 4, 1), "z": r2(sum(cp[w][2] for w in range(4)) / 4, 1),
        "tyres": tyres, "rh": [r2(mm(p.rideHeight[0]), 1), r2(mm(p.rideHeight[1]), 1)],
        "compound": cstr(bytes(g.tyre_lf.tyre_compound_front)),
        "lap": {"cur": g.current_lap_time_ms, "last": g.last_laptime_ms, "best": g.best_laptime_ms,
                "delta": g.delta_time_ms, "pred": g.predicted_lap_time_ms, "n": g.total_lap_count,
                "valid": bool(g.is_valid_lap), "npos": r2(g.npos, 4), "pos": g.current_pos, "of": g.total_drivers},
        "fuel": {"l": r2(g.fuel_liter_current_quantity, 1), "perLap": r2(g.fuel_liter_per_lap or g.fuel_per_lap),
                 "laps": r2(g.laps_possible_with_fuel or g.fuel_estimated_laps, 1), "max": r2(g.max_fuel, 0)},
        "aids": {"tc": r2(p.tc), "abs": r2(p.abs), "tcA": bool(p.tcinAction or g.tc_active),
                 "absA": bool(p.absInAction or g.abs_active), "tcL": e.tc_level, "absL": e.abs_level,
                 "map": e.engine_map_level, "bias": r2(p.brakeBias * 100 if p.brakeBias < 1.5 else p.brakeBias, 1),
                 "limiter": bool(p.pitLimiterOn)},
        "env": {"air": r2(p.airTemp, 1), "road": r2(p.roadTemp, 1)},
        "water": r2(p.waterTemp, 0), "flag": FLAGS.get(g.flag, ""), "pit": bool(g.is_in_pit_lane),
        "rec": {"session": sess["id"] if sess else None, "saved": len(sess["laps"]) if sess else 0},
    }


class Engine:
    def __init__(self, source, rec):
        self.src, self.rec = source, rec
        self.cond = threading.Condition()
        self.frame = json.dumps({"ok": False, "src": source.name, "status": "WAITING"}).encode()
        self.raw = (None, None, None)
        self.state = "WAITING"
        self.stop = False

    def run(self):
        last_pid, last_gid, last_change, last_wall, last_emit = None, None, time.time(), time.time(), 0.0
        while not self.stop:
            now = time.time()
            data = None
            try:
                data = self.src.read()
            except Exception as ex:  # keep running whatever happens
                print("read error:", ex)
            if data is None:
                self.state = "WAITING"
                if now - last_emit > 1.0:
                    self._emit(json.dumps({"ok": False, "src": self.src.name, "status": "WAITING"}).encode())
                    last_emit = now
                time.sleep(0.5)
                continue
            p, g, s = data
            self.raw = data
            if p.packetId != last_pid or g.packetId != last_gid:
                last_pid, last_gid, last_change = p.packetId, g.packetId, now
            elif now - last_change > 5 and isinstance(self.src, ShmSource):
                # Nothing has changed for 5 s: the game may have closed. Drop the maps and look again.
                self.src.close()
                last_change = now
                continue
            dt = now - last_wall
            last_wall = now
            self.state = STATUS.get(g.status, "?")
            try:
                self.rec.update(p, g, s, now, dt)
            except Exception as ex:
                print("recorder error:", ex)
            if now - last_emit >= 1 / 30:
                last_emit = now
                try:
                    self._emit(json.dumps(build_frame(p, g, s, self.src, self.rec), separators=(",", ":")).encode())
                except Exception as ex:
                    print("frame error:", ex)
            time.sleep(0.008)

    def _emit(self, frame):
        with self.cond:
            self.frame = frame
            self.cond.notify_all()


# --------------------------------------------------------------------------------------------
# HTTP server (dashboard + live stream + lap files)
# --------------------------------------------------------------------------------------------

SAFE = re.compile(r"^[A-Za-z0-9_\-]+$")


def make_handler(engine, rec):
    class H(BaseHTTPRequestHandler):
        server_version = "ApexEvoTelemetry/" + VERSION

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/index.html"):
                    with open(os.path.join(HERE, "dashboard.html"), "rb") as f:
                        return self._send(200, f.read(), "text/html; charset=utf-8")
                if u.path == "/stream":
                    return self._stream()
                if u.path == "/api/status":
                    return self._send(200, json.dumps({"version": VERSION, "source": engine.src.name,
                                                       "state": engine.state, "maps": engine.src.map_sizes(),
                                                       "sessionsDir": SESSIONS_DIR}).encode())
                if u.path == "/api/sessions":
                    with rec.lock:
                        return self._send(200, json.dumps(list_sessions(SESSIONS_DIR)).encode())
                if u.path == "/api/lap":
                    sid, n = q.get("s", ""), q.get("n", "")
                    if not SAFE.match(sid) or not n.isdigit():
                        return self._send(400, b'{"error":"bad request"}')
                    f = os.path.join(SESSIONS_DIR, sid, f"lap_{int(n):03d}.json")
                    if not os.path.isfile(f):
                        return self._send(404, b'{"error":"not found"}')
                    with open(f, "rb") as fh:
                        return self._send(200, fh.read())
                if u.path == "/api/report":
                    sid, n = q.get("s", ""), q.get("n", "")
                    if not SAFE.match(sid) or not n.isdigit():
                        return self._send(400, b'{"error":"bad request"}')
                    if not os.path.isfile(os.path.join(SESSIONS_DIR, sid, f"lap_{int(n):03d}.json")):
                        return self._send(404, b'{"error":"not found"}')
                    st = {}
                    for k in lap_coach.DEFAULTS:
                        try:
                            st[k] = float(q[k])
                        except (KeyError, ValueError):
                            pass
                    ref = None
                    rs, rn = q.get("rs", ""), q.get("rn", "")
                    if rs and rn.isdigit() and SAFE.match(rs):
                        ref = (rs, int(rn))
                    try:
                        with rec.lock:
                            rep = lap_coach.build_report(sid, int(n), ref, st, SESSIONS_DIR)
                    except Exception as ex:  # a damaged lap file should not take the server down
                        rep = {"session": sid, "lap": int(n), "error": f"Could not analyse this lap: {ex}"}
                    return self._send(200, json.dumps(rep).encode())
                if u.path == "/api/raw":
                    p, g, s = engine.raw
                    body = {"physics": to_py(p) if p else None, "graphics": to_py(g) if g else None,
                            "static": to_py(s) if s else None, "maps": engine.src.map_sizes(),
                            "time": datetime.now().isoformat(timespec="seconds")}
                    return self._send(200, json.dumps(body).encode())
                return self._send(404, b'{"error":"not found"}')
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    with engine.cond:
                        engine.cond.wait(timeout=1.0)
                        frame = engine.frame
                    self.wfile.write(b"data: " + frame + b"\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
    return H


def run_server(source, port, open_browser):
    rec = Recorder(SESSIONS_DIR)
    engine = Engine(source, rec)
    threading.Thread(target=engine.run, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(engine, rec))
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"\n  APEX // EVO Telemetry {VERSION}  [{source.name}]")
    print(f"  Dashboard : {url}")
    print(f"  Laps saved: {SESSIONS_DIR}")
    print("  Leave this window open while you drive. Press Ctrl+C to stop.\n")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        engine.stop = True
        srv.server_close()
        source.close()


# --------------------------------------------------------------------------------------------
# Probe: console readout for checking the memory layout against the game
# --------------------------------------------------------------------------------------------

def run_probe(source):
    os.system("")  # enables ANSI escapes in the Windows console
    sys.stdout.write("\x1b[2J")
    snap_dir = HERE
    print("Waiting for AC EVO shared memory... (start the game and drive out of the pits)")
    have_kb = os.name == "nt"
    if have_kb:
        import msvcrt
    try:
        while True:
            data = source.read()
            if data is None:
                time.sleep(0.5)
                continue
            p, g, s = data
            gear = {-1: "R", 0: "N"}.get(p.gear - 1, str(p.gear - 1))
            lines = [
                "APEX // EVO telemetry probe   (S = save snapshot, Q = quit)",
                "",
                "Map sizes (mapped bytes vs expected struct size):",
            ]
            for k, v in source.map_sizes().items():
                ok = "OK" if v["mapped"] >= v["struct"] else "SMALLER THAN EXPECTED: layout may differ"
                lines.append(f"  {k:9s} mapped {v['mapped']:6d}  struct {v['struct']:6d}  {ok}")
            lines += [
                "",
                f"SM version  {cstr(bytes(s.sm_version))!r}   game {cstr(bytes(s.ac_evo_version))!r}",
                f"Status      {STATUS.get(g.status, g.status)}   session {SESSION.get(s.session, s.session)}",
                f"Car         {cstr(bytes(g.car_model))!r}",
                f"Track       {cstr(bytes(s.track))!r} {cstr(bytes(s.track_configuration))!r}  length {s.track_length_m:.0f} m",
                "",
                "Compare these with the HUD:",
                f"  Speed       {p.speedKmh:7.1f} km/h     (graphics display {g.display_speed_kmh})",
                f"  Gear        {gear:>7s}          (physics raw {p.gear}, graphics gear_int {g.gear_int})",
                f"  RPM         {p.rpms:7d}          (graphics {g.rpm}, max {p.currentMaxRpm})",
                f"  Throttle    {p.gas * 100:6.1f} %   Brake {p.brake * 100:5.1f} %   Clutch {p.clutch * 100:5.1f} %",
                f"  Steering    {p.steerAngle:7.3f}          (graphics {g.steer_degrees} deg)",
                f"  G (accG)    [{p.accG[0]:6.2f} {p.accG[1]:6.2f} {p.accG[2]:6.2f}]   graphics x/y/z [{g.g_forces_x:6.2f} {g.g_forces_y:6.2f} {g.g_forces_z:6.2f}]",
                f"  Fuel        {g.fuel_liter_current_quantity:7.1f} L        per lap {g.fuel_liter_per_lap:.2f}",
                f"  Brake bias  {p.brakeBias:7.3f}          TC {p.tc:.2f} (lvl {g.electronics.tc_level})  ABS {p.abs:.2f} (lvl {g.electronics.abs_level})",
                f"  Lap         #{g.total_lap_count}  cur {g.current_lap_time_ms / 1000:7.2f}s  last {g.last_laptime_ms / 1000:7.2f}s  best {g.best_laptime_ms / 1000:7.2f}s  delta {g.delta_time_ms / 1000:+.2f}s",
                f"  Track pos   {g.npos:7.4f}          valid {bool(g.is_valid_lap)}  pit lane {bool(g.is_in_pit_lane)}",
                f"  Ride height F {p.rideHeight[0]:.4f}  R {p.rideHeight[1]:.4f}   air {p.airTemp:.1f} C  road {p.roadTemp:.1f} C",
                "",
                "Tyres           FL        FR        RL        RR",
                "  I/M/O C  " + "  ".join("{:3.0f}/{:3.0f}/{:3.0f}".format(*tyre_imo(p, g, w)) for w in range(4)) + "   (inner/middle/outer)",
                "  L/C/R gfx" + "  ".join(f"{t.tyre_temperature_left:3.0f}/{t.tyre_temperature_center:3.0f}/{t.tyre_temperature_right:3.0f}"
                                         for t in (g.tyre_lf, g.tyre_rf, g.tyre_lr, g.tyre_rr)),
                "  Core C   " + "".join(f"{p.tyreCoreTemperature[w]:10.1f}" for w in range(4)),
                "  Pressure " + "".join(f"{p.wheelsPressure[w]:10.2f}" for w in range(4)),
                "  Brake C  " + "".join(f"{p.brakeTemp[w]:10.0f}" for w in range(4)),
                "  Slip ang " + "".join(f"{p.slipAngle[w]:10.3f}" for w in range(4)),
                "  Slip rat " + "".join(f"{p.slipRatio[w]:10.3f}" for w in range(4)),
                "  Susp     " + "".join(f"{p.suspensionTravel[w]:10.4f}" for w in range(4)),
                "",
                f"packets: physics {p.packetId}  graphics {g.packetId}",
            ]
            # Redraw in place (cursor home, clear each line's tail) so the console doesn't flicker.
            sys.stdout.write("\x1b[H" + "\x1b[K\n".join(lines) + "\x1b[K\n\x1b[J")
            sys.stdout.flush()
            if have_kb and msvcrt.kbhit():
                ch = msvcrt.getwch().lower()
                if ch == "q":
                    break
                if ch == "s":
                    fn = os.path.join(snap_dir, f"probe_snapshot_{datetime.now():%Y%m%d_%H%M%S}.json")
                    with open(fn, "w", encoding="utf-8") as f:
                        json.dump({"physics": to_py(p), "graphics": to_py(g), "static": to_py(s),
                                   "maps": source.map_sizes()}, f, indent=1)
                    print(f"\nSaved {fn}")
                    time.sleep(1.5)
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        source.close()


def self_check():
    expect = {Physics: 800, Static: 208, TyreState: 256, DamageState: 128, PitInfo: 64, Electronics: 128,
              Instrumentation: 128, SessionState: 256, TimingState: 256, AssistsState: 64}
    bad = [f"{c.__name__}={ctypes.sizeof(c)} (want {n})" for c, n in expect.items() if ctypes.sizeof(c) != n]
    if bad:
        raise SystemExit("Struct layout error: " + ", ".join(bad))


def main():
    ap = argparse.ArgumentParser(description="APEX // EVO live telemetry for Assetto Corsa EVO")
    ap.add_argument("--probe", action="store_true", help="console readout for checking values against the HUD")
    ap.add_argument("--demo", action="store_true", help="use a simulated car instead of the game")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open the dashboard automatically")
    ap.add_argument("--data", help="folder for saved laps (default: ./sessions)")
    a = ap.parse_args()
    if a.data:
        global SESSIONS_DIR
        SESSIONS_DIR = os.path.abspath(a.data)
    self_check()
    source = DemoSource() if a.demo else ShmSource()
    if a.probe:
        run_probe(source)
    else:
        run_server(source, a.port, not a.no_browser)


if __name__ == "__main__":
    main()
