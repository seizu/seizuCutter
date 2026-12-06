"""Hardware test tool for SeizuCutter (spec 16.3).

Usage: .venv\\Scripts\\python tools\\hardware_test.py <step> [--dry-run] [--printer NAME]
The tool only runs on the real printer when the user says so. Every movement and
every switching on of a fan happens only after the input "y", "n" cancels the step.
Instructions and log: docs/hardware-test.md.
"""
import argparse
import itertools
import json
import queue
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from seizucutter.config.printers import PRINTERS_FILE, load_printers
from seizucutter.config.settings import load_app_config, load_settings
from seizucutter.config.store import ConfigDamagedError, config_dir
from seizucutter.gcode.package3mf import build_3mf, job_file_name
from seizucutter.machine.profile import MODELS, get_profile
from seizucutter.printer import payloads
from seizucutter.printer.ftps import BambuFtp, UploadError
from seizucutter.printer.mqtt_client import BambuMqtt, CertificateChangedError, MqttConnectError
from seizucutter.printer.status import PrinterStatus

# Square 100 x 100 mm around the bed centre, mesh range MESH_MARGIN inside the bed edges.
SQUARE_HALF = 50
MESH_MARGIN = 30


def _whole(v: float) -> float:
    """Whole numbers as int, so that the G-code reads Z200 and not Z200.0."""
    return int(v) if float(v).is_integer() else float(v)


@dataclass(frozen=True)
class Machine:
    """Geometry of a model for the steps, taken from its machine profile (04.12.2026)."""

    model: str
    bed_max: float
    center: float
    maint_z: float
    hard_z: float
    park_xy: tuple
    square: tuple
    mesh: tuple
    report_timeout: float


def machine_for(model: str) -> Machine:
    """Bed size, centre, maintenance height, hard Z limit and park position from the profile of the model."""
    p = get_profile(model)
    bed = p.bed[0]
    c = bed / 2
    return Machine(
        model=model, bed_max=_whole(bed), center=_whole(c), maint_z=_whole(p.maintenance_z_default),
        hard_z=_whole(p.hard.z_max), park_xy=tuple(_whole(v) for v in p.park_xy),
        square=(_whole(c - SQUARE_HALF), _whole(c + SQUARE_HALF)), mesh=(MESH_MARGIN, _whole(bed - MESH_MARGIN)),
        report_timeout=_whole(p.report_timeout),
    )


# Default without a model: the P1 (bed 256 mm, maintenance height 200, hard Z limit 250).
P1_MACHINE = machine_for("P1")
MAINT_Z = P1_MACHINE.maint_z
PRECONDITION = ("Precondition: homing X/Y and Z without the cutter in this power cycle "
                "(home-xy, plus Z by mesh or home-z), cutter mounted afterwards without switching off.")
STEP_MIN, STEP_MAX = 0.1, 20.0
HARD_Z = P1_MACHINE.hard_z
CENTER = P1_MACHINE.center
# Bed size of the P1: no target of the creep steps lies below 0 or above the bed size of the model.
BED_MAX = P1_MACHINE.bed_max
# Park position, as SeizuCutter moves to it after every job and emergency stop (profile of the model).
PARK_XY = P1_MACHINE.park_xy
# From this gap on a decision of the user is needed (final review I5).
REPORT_GAP_WARN_S = 3
# Square of the P1: centred on the bed (256 mm), X and Y from 78 to 178.
SQUARE_MIN, SQUARE_MAX = P1_MACHINE.square
# Lowest allowed bed height Z with the cutter mounted: the knife tip is about 38 mm below the nozzle,
# plus 0 to 10 mm depending on the guide tube. With a reserve Z50 is the lower limit.
MIN_CUT_Z = 50.0
MESH_MIN, MESH_MAX = P1_MACHINE.mesh
JOB_TIMEOUT_S = 15 * 60
# The firmware does not start jobs below 4096 bytes of plate_1.gcode (silently, without an error). Twice that.
MIN_GCODE_BYTES = 8192
STATUS_WAIT_S = 10
PUSHALL_RETRY_S = 5
FANS_OFF = ["M106 P1 S0", "M106 P2 S0", "M106 P3 S0"]
HEATER_OFF = "M104 S0"
FORBIDDEN = {"M104", "M109", "M140", "M190", "M620", "M621"}
MOVES = {"G0", "G1", "G2", "G3"}
ACTIVE_STATES = ("PREPARE", "RUNNING", "PAUSE", "SLICING")
KEEP_FILE_STATES = ("RUNNING", "PAUSE", "PREPARE")
_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
REPORTS_FILE = "hardware_mesh_reports.json"
HOME_WAIT_FILE = "hardware_home_wait_reports.json"
HOME_FLAG_FILE = "hardware_home_flag_reports.json"
# home_flag: bit 0 X, bit 1 Y, bit 2 Z, set during homing (home-wait, 27.11.2026).
HOME_FLAG_AXES = (("X", 0), ("Y", 1), ("Z", 2))
# home-flag-watch: how long do the bits stay set after homing? After about 15 minutes idle they were
# 0 again on the P1S and the head could be pushed (29.11.2026).
HOME_FLAG_WATCH_FILE = "hardware_home_flag_watch.json"
WATCH_INTERVAL_S = 60
WATCH_INTERVAL_RANGE = (5, 600)
WATCH_MAX_S = 3600
WATCH_MAX_MISSES = 5
# motor-hold: does a command keep the motors on beyond the roughly 20 minutes (29.11.2026)?
MOTOR_HOLD_FILE = "hardware_motor_hold.json"
MOTOR_HOLD_MAX_S = 30 * 60
MOTOR_HOLD_M17_EVERY_S = 5 * 60
MOTOR_HOLD_COMMANDS = {"m84": ("M84 S0",), "m17": ("M17",), "jog": ("G91", "G1 X1 F600", "G1 X-1 F600", "G90")}
MOTOR_HOLD_LABELS = {"m84": "M84 S0", "m17": "M17", "jog": "X +1 mm and back"}
# jog: a small movement after 15 minutes, i.e. before the switch-off after about 20 minutes.
MOTOR_HOLD_JOG_AT_S = 15 * 60
# Fields whose change home-wait shows at once (work stage, state, error).
STAGE_KEYS = ("gcode_state", "stg_cur", "mc_print_stage", "mc_print_sub_stage", "print_error")
HOME_WAIT_LIMIT_S = 5 * 60
HOME_WAIT_PUSHALL_S = 10
HOME_WAIT_AFTER_S = 5
PLACEHOLDERS = ("printer.example", "SERIALNUMBER", "ACCESSCODE")


class ForbiddenCommandError(Exception):
    """A command is forbidden for SeizuCutter according to spec 12.2."""


def _is_heater_off(text: str) -> bool:
    """Only M104 with exactly one further word S whose value is 0 is allowed (M104 S0, M104 S0.0).
    Every other M104 (without S, S other than 0, further words such as T1 or N10) stays forbidden."""
    words = _WORD.findall(text)
    if _WORD.sub("", text).strip():
        return False
    m104 = [w for w in words if w[0] == "M" and int(float(w[1])) == 104]
    rest = [w for w in words if w not in m104[:1]]
    return len(m104) == 1 and len(rest) == 1 and rest[0][0] == "S" and float(rest[0][1]) == 0


def check_gcode(lines, allow_g29: bool = False) -> None:
    """Local guard check until the real safety check (task 13) exists."""
    for line in lines:
        for part in str(line).splitlines():
            text = re.sub(r"\([^)]*\)", "", part.split(";")[0]).upper()
            codes = {f"{c}{int(float(n))}" for c, n in _WORD.findall(text) if c in "GM"}
            if "M104" in codes and _is_heater_off(text):
                codes.discard("M104")
            if codes & FORBIDDEN or ("G29" in codes and not allow_g29):
                raise ForbiddenCommandError(f"Forbidden command: {part.strip()}")
            if codes & MOVES and "E" in text:
                raise ForbiddenCommandError(f"Move with E component forbidden: {part.strip()}")


def _job_lines(name: str, body: list[str]) -> list[str]:
    """Header, config and executable block. The config block is padded with comment lines
    until the file is at least MIN_GCODE_BYTES (UTF-8) long."""
    head = ["; HEADER_BLOCK_START", f"; SeizuCutter hardware test {name}", "; HEADER_BLOCK_END", "",
            "; CONFIG_BLOCK_START"]
    tail = ["; CONFIG_BLOCK_END", "", "; EXECUTABLE_BLOCK_START", "M73 P0 R0", HEATER_OFF, *FANS_OFF,
            "G90", "G21", *body, HEATER_OFF, *FANS_OFF, "M73 P100 R0", "; EXECUTABLE_BLOCK_END"]
    size = sum(len(ln.encode("utf-8")) + 1 for ln in (*head, *tail))
    padding = []
    pad = "; seizucutter_padding = 0"
    while size + len(padding) * (len(pad) + 1) < MIN_GCODE_BYTES:
        padding.append(pad)
    return [*head, *padding, *tail]


def _square(hold: bool = False, z: float = MAINT_Z, m: Machine = P1_MACHINE) -> list[str]:
    """Square at a fixed height z (no lowering within the square). At the end the bed returns to maintenance height."""
    a, b = m.square
    first = [f"G1 X{a} Y{a} F3000", f"G1 X{b} Y{a} F1500", f"G1 X{b} Y{b} F1500"]
    second = [f"G1 X{a} Y{b} F1500", f"G1 X{a} Y{a} F1500"]
    return [f"G1 Z{_fmt(z)} F600", *first, *(["M400 U1"] if hold else []), *second, f"G1 Z{m.maint_z} F600"]


def mesh_lines(m: Machine = P1_MACHINE) -> list[str]:
    low, high = m.mesh
    span = _whole(high - low)
    return _job_lines("mesh", ["G28", f"G29 A X{low} Y{low} I{span} J{span}", f"G1 Z{m.maint_z} F600"])


@dataclass
class Tool:
    dry_run: bool
    host: str
    serial: str
    access_code: str
    stored_fp: str | None
    url_template: str
    out_dir: Path
    input_fn: object
    sleep_fn: object
    mqtt_factory: object
    ftp_factory: object
    link: object = None
    seq: itertools.count = field(default_factory=lambda: itertools.count(1))
    status: PrinterStatus = field(default_factory=PrinterStatus)
    reports: list = field(default_factory=list)
    print_type: str | None = None
    job_names: tuple = ()
    job_active: bool = False
    heater_off_sent: bool = False
    cancelled: bool = False
    failed: bool = False
    z: float = MAINT_Z
    m: Machine = P1_MACHINE
    interval: int = WATCH_INTERVAL_S
    hold: str = "m84"
    clock: object = time.monotonic
    started: float = 0.0
    # Largest gap between two reports while the own job reports RUNNING (until the final report).
    max_report_gap: float | None = None
    _last_running_report: float | None = None
    _lines: queue.Queue = field(default_factory=queue.Queue)
    _reader: threading.Thread | None = None
    # home-wait: sequence_id of the observed gcode_line, time of the answer, stage fields seen last.
    trace_seq: str | None = None
    trace_ack_s: float | None = None
    trace_stages: dict | None = None

    def __post_init__(self) -> None:
        self.started = self.clock()

    # ---- Connection, sending, input ----
    def open(self) -> bool:
        if self.dry_run:
            return True
        self.link = self.mqtt_factory(self.host, self.serial, self.access_code, self.stored_fp,
                                      self._on_status, self._on_report)
        try:
            print(f"TLS fingerprint: {self.link.connect()}")
            return True
        except CertificateChangedError as e:
            print(f"The printer certificate has changed ({e.fingerprint}). Aborted.", file=sys.stderr)
        except MqttConnectError as e:
            print(f"Connection failed: {e.reason}", file=sys.stderr)
        except OSError as e:
            print(f"Connection failed: {e}", file=sys.stderr)
        self.close()
        return False

    def close(self) -> None:
        if self.link is not None:
            try:
                self.link.close()
            except Exception:
                pass

    def _on_report(self, report: dict) -> None:
        """Remember the raw report with t_s (seconds since the step began); print_type is only in the raw report."""
        if isinstance(report, dict):
            self.reports.append({**report, "t_s": round(self.clock() - self.started, 3)})
        else:
            self.reports.append(report)
        value = report.get("print", {}).get("print_type") if isinstance(report, dict) else None
        if value is not None:
            self.print_type = value
        if isinstance(report, dict):
            self._trace(report)

    def elapsed(self) -> float:
        return round(self.clock() - self.started, 1)

    def _trace(self, report: dict) -> None:
        """For home-wait: print the answer to the observed gcode_line and changes of the stage fields."""
        p = report.get("print")
        if not isinstance(p, dict):
            return
        if (self.trace_seq is not None and self.trace_ack_s is None and p.get("command") == "gcode_line"
                and str(p.get("sequence_id")) == self.trace_seq):
            self.trace_ack_s = self.elapsed()
            print(f"[{self.trace_ack_s:.1f} s] Answer to homing: result={p.get('result')} "
                  f"reason={p.get('reason', '')}")
        if self.trace_stages is None:
            return
        for key in STAGE_KEYS:
            if key in p and self.trace_stages.get(key) != p[key]:
                self.trace_stages[key] = p[key]
                print(f"[{self.elapsed():.1f} s] {key}: {p[key]}")

    def _on_status(self, st: PrinterStatus) -> None:
        now = self.clock()
        if (st.gcode_state, st.percent) != (self.status.gcode_state, self.status.percent):
            print(f"Status: {st.gcode_state} {st.percent} %")
        if st.subtask_name in self.job_names and st.gcode_state in ACTIVE_STATES:
            self.job_active = True
        self._track_gap(st, now)
        self.status = st

    def _track_gap(self, st: PrinterStatus, now: float) -> None:
        """Gap between reports of the own job from the first RUNNING until the first other state."""
        if not self.is_job(st):
            return
        last = self._last_running_report
        if last is not None:
            gap = now - last
            self.max_report_gap = gap if self.max_report_gap is None else max(self.max_report_gap, gap)
        if st.gcode_state == "RUNNING":
            self._last_running_report = now
        elif last is not None:
            self._last_running_report = None

    def is_job(self, st: PrinterStatus) -> bool:
        return st.subtask_name in self.job_names

    def send(self, payload: dict, allow_g29: bool = False) -> None:
        p = payload.get("print", {})
        if p.get("command") == "gcode_line":
            check_gcode([p["param"]], allow_g29)
        if self.dry_run:
            print("[dry run] " + json.dumps(payload, ensure_ascii=False))
        else:
            self.link.publish(payload)

    def gcode(self, *lines: str) -> None:
        self.send(payloads.gcode_line(list(lines), next(self.seq)))

    def ask(self, text: str) -> str:
        if self.dry_run:
            print(f"[dry run] question skipped: {text}")
            return ""
        try:
            return self.input_fn(text + " ").strip()
        except EOFError:
            return ""

    def confirm(self, text: str, final: bool = False) -> bool:
        """Asks y/n. With final=True n is the normal end of a sequence of steps and not a cancel."""
        if self.dry_run:
            print(f"[dry run] confirmation skipped (would ask): {text}")
            return True
        if self.ask(f"{text} (y/n):").lower() == "y":
            return True
        print("Step cancelled, no further commands sent.")
        self.cancelled = self.cancelled or not final
        return False

    def drain(self) -> None:
        while not self._lines.empty():
            self._lines.get_nowait()

    def next_line(self, timeout: float) -> str | None:
        """Next input line; a background thread reads so that the status can keep running."""
        if self._reader is None:
            def read():
                while True:
                    try:
                        self._lines.put(self.input_fn("").strip())
                    except EOFError:
                        self._lines.put("")
                        return
            self._reader = threading.Thread(target=read, daemon=True)
            self._reader.start()
        try:
            return self._lines.get(timeout=timeout)
        except queue.Empty:
            return None


# ---- Simple steps ----

def step_connect(t: Tool) -> None:
    t.send(payloads.pushall(next(t.seq)))
    if not t.dry_run:
        t.sleep_fn(5)
    t.gcode("M400")
    print("M400 sent. If the printer answers with status reports, developer mode is active.")


def step_fans(t: Tool) -> None:
    for n in (1, 2, 3):
        if not t.confirm(f"Switch on fan P{n} (S255)?"):
            return
        try:
            t.gcode(f"M106 P{n} S255")
            print("Observation P%d: %s" % (n, t.ask("What did you observe (fan, noise)?") or "-"))
        finally:
            t.gcode(f"M106 P{n} S0")


def step_home_xy(t: Tool) -> None:
    print("WARNING: The homing direction in X/Y with the cutter mounted is unknown.")
    print("Better run homing X/Y without the cutter and watch where the head moves.")
    if t.confirm("Start homing X/Y (G28 X Y)? The head moves to the end stops."):
        t.gcode("G28 X Y")


def step_home_z(t: Tool) -> None:
    print("WARNING: Run G28 Z ONLY WITHOUT the cutter mounted!")
    print("The knife tip is up to 10 mm lower than the nozzle tip, the nozzle probes the bed.")
    print("Keep the emergency switch within reach, clear the bed.")
    if t.confirm("Really start homing Z (G28 Z) (the cutter is NOT mounted)?"):
        t.gcode("G28 Z")


def _fmt(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def _parse_step(text: str) -> float | None:
    try:
        v = float(text.replace(",", "."))
    except ValueError:
        return None
    return v if STEP_MIN <= v <= STEP_MAX else None


def _creep(t: Tool, axis: str, side: str, sign: int = -1) -> None:
    """Moves the axis from the bed centre in selectable steps, each step only after a valid input.

    sign -1 moves towards smaller values (left, front), +1 towards larger ones (right, back). A target
    below 0 or above the bed size is not moved to.
    """
    print(PRECONDITION)
    if not t.confirm(f"Move the bed to Z{t.m.maint_z}?"):
        return
    t.gcode("G90", f"G1 Z{t.m.maint_z} F600")
    if not t.confirm(f"Move the head to X{t.m.center} Y{t.m.center}?"):
        return
    t.gcode(f"G1 X{t.m.center} Y{t.m.center} F3000")
    pos, step, moves = float(t.m.center), 1.0, 0
    while not (t.dry_run and moves >= 3):
        text = t.ask(f"Position {axis}={_fmt(pos)}. Step in mm to the {side} (number, y = as before, n = end):")
        if t.dry_run:
            text = "y"
        if text.lower() in ("", "n"):
            break
        if text.lower() != "y":
            v = _parse_step(text)
            if v is None:
                print(f"Invalid step size, allowed are {_fmt(STEP_MIN)} to {_fmt(STEP_MAX)} mm.")
                continue
            step = v
        target = round(pos + sign * step, 1)
        if target < 0:
            print(f"Target {axis}={_fmt(target)} would be below 0, nothing is moved.")
            continue
        if target > t.m.bed_max:
            print(f"Target {axis}={_fmt(target)} would be above {t.m.bed_max}, nothing is moved.")
            continue
        t.gcode(f"G1 {axis}{_fmt(target)} F600")
        pos, moves = target, moves + 1
    print(f"Last confirmed position: {axis}={_fmt(pos)}")


def step_cutter_x(t: Tool) -> None:
    _creep(t, "X", "left")


def step_cutter_y(t: Tool) -> None:
    _creep(t, "Y", "front")


def step_cutter_right(t: Tool) -> None:
    _creep(t, "X", "right", sign=+1)


def step_cutter_back(t: Tool) -> None:
    _creep(t, "Y", "back", sign=+1)


def step_park(t: Tool) -> None:
    """Park position as in SeizuCutter: absolute Z to maintenance height, then XY to the park position."""
    print(PRECONDITION)
    if not t.confirm(f"Move the bed to Z{t.m.maint_z}?"):
        return
    t.gcode("G90", f"G1 Z{t.m.maint_z} F600")
    px, py = (_fmt(v) for v in t.m.park_xy)
    if not t.confirm(f"Move the head to the park position X{px} Y{py}?"):
        return
    t.gcode(f"G1 X{px} Y{py} F3000")
    print("Observation park position: %s" % (
        t.ask("What did you observe (distance to frame and end stops, cutter clear)?") or "-"))


def step_z_max(t: Tool) -> None:
    """Moves to the hard Z limit and then back to the maintenance height (spec 7.3, R18)."""
    print(PRECONDITION)
    if not t.confirm(f"Move the bed to Z{t.m.maint_z}?"):
        return
    t.gcode("G90", f"G1 Z{t.m.maint_z} F600")
    if not t.confirm(f"Move the bed to Z{t.m.hard_z} (hard Z limit)?"):
        return
    t.gcode(f"G1 Z{t.m.hard_z} F600")
    print("Observation Z%d: %s" % (t.m.hard_z, t.ask("What did you observe (end stop, noise, bed clear)?") or "-"))
    if t.confirm(f"Move the bed back to Z{t.m.maint_z}?"):
        t.gcode(f"G1 Z{t.m.maint_z} F600")
        return
    # SeizuCutter assumes that the bed never stands below the maintenance height (free the knife is relative).
    print(f"CAUTION: The bed is still at Z{t.m.hard_z}. Before switching off the printer and "
          f"before starting SeizuCutter it must go back to Z{t.m.maint_z}, for example with this step again.")


# Lowest bed height for jog: only without the cutter, the nozzle stays 1 mm above the bed.
JOG_Z_MIN = 1.0
JOG_PATTERN = re.compile(r"^([xyz])\s*([+-]?\d+(?:[.,]\d+)?)$", re.IGNORECASE)


def _fmt2(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def step_jog(t: Tool) -> None:
    """Free moving without the cutter in any steps, for example for "Measure offset".

    Starts at Z200 and X128 Y128 (bed centre), then relative inputs such as "x -30" or "z -150".
    Targets stay between 0 and the bed size in X and Y, between JOG_Z_MIN and the maintenance height in Z.
    """
    print("WARNING: Use ONLY WITHOUT the cutter mounted! The bed moves up to 1 mm below the nozzle.")
    print("Precondition: homing in this power cycle (SeizuCutter or home-xy and home-z), "
          "SeizuCutter closed, nothing tall on the bed.")
    if not t.confirm(f"The cutter is NOT mounted. Move the bed to Z{t.m.maint_z}?"):
        return
    t.gcode("G90", f"G1 Z{t.m.maint_z} F600")
    if not t.confirm(f"Move the head to X{t.m.center} Y{t.m.center} (bed centre)?"):
        return
    t.gcode(f"G1 X{t.m.center} Y{t.m.center} F3000")
    pos = {"x": float(t.m.center), "y": float(t.m.center), "z": float(t.m.maint_z)}
    limits = {"x": (0.0, float(t.m.bed_max)), "y": (0.0, float(t.m.bed_max)), "z": (JOG_Z_MIN, float(t.m.maint_z))}

    def show() -> None:
        print(f"Position X={_fmt2(pos['x'])} Y={_fmt2(pos['y'])} Z={_fmt2(pos['z'])}, "
              f"offset X {_fmt2(pos['x'] - t.m.center)} Y {_fmt2(pos['y'] - t.m.center)} (nozzle minus bed centre)")

    print("Input: axis and distance in mm, for example 'x -30', 'y 2.5', 'z -150' (smaller z = bed up). "
          "'p' shows the position, 'n' or Enter ends.")
    show()
    while not t.dry_run:
        text = t.ask("Move:")
        if text.lower() in ("", "n"):
            break
        if text.lower() == "p":
            show()
            continue
        m = JOG_PATTERN.match(text)
        if m is None:
            print("Input not understood. Example: 'x -30', 'z -150', 'p' or 'n'.")
            continue
        axis, delta = m.group(1).lower(), float(m.group(2).replace(",", "."))
        if delta == 0:
            continue
        target = round(pos[axis] + delta, 2)
        low, high = limits[axis]
        if not low <= target <= high:
            print(f"Target {axis.upper()}={_fmt2(target)} is outside {_fmt2(low)} to {_fmt2(high)}, "
                  "nothing is moved.")
            continue
        t.gcode(f"G1 {axis.upper()}{_fmt2(target)} F{600 if axis == 'z' else 3000}")
        pos[axis] = target
        show()
    show()
    print("For SeizuCutter: if the cross was cut with the nozzle at the bed centre (offset 0 before) and "
          "the nozzle is now above the cross centre, the offset above is the knife offset.")
    if pos["z"] < t.m.maint_z and t.confirm(f"Move the bed back to Z{t.m.maint_z}?", final=True):
        t.gcode(f"G1 Z{t.m.maint_z} F600")


# ---- Job steps ----

def run_job(t: Tool, name: str, lines: list[str], mode: str = "watch", note: str = "") -> None:
    """Packs, uploads, starts and watches a mini job. Afterwards deletes only this file."""
    check_gcode(lines, allow_g29=(name == "mesh"))
    gcode = "\n".join(lines) + "\n"
    file_name = job_file_name(datetime.now())
    start = payloads.project_file(file_name, t.url_template.format(name=file_name), next(t.seq))
    if t.dry_run:
        print(f"[dry run] G-code of {name}:\n{gcode}")
        t.send(start)
        return
    if name != "mesh":
        print(PRECONDITION)
    if note:
        print(note)
    print(f"G-code of {name}:\n{gcode}")
    if not t.confirm(f"Upload and start job {file_name}? The printer then moves on its own."):
        return
    t.job_names = (file_name, file_name.removesuffix(".gcode.3mf"))
    t.job_active = False
    t.heater_off_sent = False
    if not _wait_for_state(t):
        print("The printer reported no status after 10 seconds (state or print_type unknown). "
              "Nothing was uploaded. Check the connection, LAN mode and developer mode.", file=sys.stderr)
        t.failed = True
        return
    if t.status.gcode_state == "IDLE" and t.print_type == "local":
        print("The printer still has a loaded job that was not started. It must be switched off and on "
              "again, otherwise it accepts no new job. Nothing was uploaded.", file=sys.stderr)
        t.failed = True
        return
    sd = t.ftp_factory(t.host, t.access_code)
    started = False
    try:
        sd.upload(file_name, build_3mf(gcode))
        t.send(start)
        started = True
        watch(t, mode)
    except UploadError as e:
        t.failed = True
        print(f"Upload failed: {e}", file=sys.stderr)
    finally:
        _cleanup(t, sd, file_name, started)


def _wait_for_state(t: Tool) -> bool:
    """Sends pushall and waits up to 10 s until gcode_state and print_type are known (a second pushall after 5 s)."""
    t.send(payloads.pushall(next(t.seq)))
    for i in range(STATUS_WAIT_S):
        if t.status.gcode_state != "UNKNOWN" and t.print_type is not None:
            return True
        if i == PUSHALL_RETRY_S:
            t.send(payloads.pushall(next(t.seq)))
        t.sleep_fn(1)
    return t.status.gcode_state != "UNKNOWN" and t.print_type is not None


def _cleanup(t: Tool, sd, file_name: str, started: bool) -> None:
    """Deletes the own file and the two cache files, but only if the job is no longer active."""
    state = t.status.gcode_state
    if state in KEEP_FILE_STATES:
        print(f"Job still active (state {state}), please end it on the printer display. "
              "The file stays on the SD card.")
        return
    if started and t.job_active and not t.heater_off_sent:
        try:
            t.gcode(HEATER_OFF)
            t.heater_off_sent = True
            print(f"Follow-up {HEATER_OFF} sent (the job was active and has ended).")
        except Exception as e:
            print(f"Warning: follow-up {HEATER_OFF} could not be sent: {e}", file=sys.stderr)
    if started and not t.job_active:
        print("Job was not started. Switch the printer off and on before the next job, "
              "otherwise it accepts no new job.")
    try:
        sd.delete(file_name)
        print(f"{file_name} deleted from the SD card.")
    except Exception as e:
        print(f"Warning: {file_name} could not be deleted: {e}", file=sys.stderr)
    stem = file_name.removesuffix(".gcode.3mf")
    for cache in (f"/cache/{stem}_plate_1.gcode", f"/cache/1_{stem}.gcode.bbl"):
        try:
            sd.delete(cache)
        except Exception:
            pass


def report_gap_text(t: Tool) -> str:
    gap = t.max_report_gap
    if gap is None:
        return "Largest gap between status reports: unknown (fewer than two reports during RUNNING)"
    return f"Largest gap between status reports: {gap:.1f} s"


def _print_report_gap(t: Tool) -> None:
    print(report_gap_text(t))
    gap = t.max_report_gap
    if gap is not None and gap > REPORT_GAP_WARN_S:
        print(f"Note: more than {REPORT_GAP_WARN_S} s. SeizuCutter reports a connection loss after {t.m.report_timeout} s "
              "without a report during a job. Enter the value in the log.")


def watch(t: Tool, mode: str) -> None:
    """Shows state changes until FINISH/FAILED of the own job, Enter or 15 minutes.

    An end only counts if the job was reported active before and the job name matches.
    Otherwise the old final state of the previous job would end the step at once. At the end the
    largest gap between two status reports during RUNNING is shown (final review I5)."""
    try:
        _watch(t, mode)
    finally:
        _print_report_gap(t)


def _watch(t: Tool, mode: str) -> None:
    deadline = time.monotonic() + JOB_TIMEOUT_S
    resumed = False
    print("Enter the command pause, resume or stop, then the observation. " if mode == "pause" else "", end="")
    print("Enter ends the observation.")
    while time.monotonic() < deadline:
        st = t.status
        if st.gcode_state in ("FINISH", "FAILED") and t.job_active and t.is_job(st):
            print(f"Job ended with state {st.gcode_state}.")
            t.gcode(HEATER_OFF)
            t.heater_off_sent = True
            print(f"Follow-up {HEATER_OFF} sent (otherwise the firmware sets the nozzle target to 75 °C).")
            return
        if mode == "hold" and st.gcode_state == "PAUSE" and t.is_job(st) and not resumed:
            print("Printer holds at the hold point (M400 U1).")
            resumed = True
            t.drain()
            if _answer(t) == "y":
                t.send(payloads.simple("resume", next(t.seq)))
            continue
        line = t.next_line(0.2)
        if line is None:
            continue
        if line == "":
            print("Observation ended.")
            return
        if mode == "pause" and line in ("pause", "resume", "stop"):
            t.send(payloads.simple(line, next(t.seq)))
            print(f"Observation for {line}: {t.next_line(600) or '-'}")
    print("Time limit of 15 minutes reached.")


def _answer(t: Tool) -> str:
    print("y sends resume, otherwise Enter:")
    return (t.next_line(JOB_TIMEOUT_S) or "").lower()


def step_mesh(t: Tool) -> None:
    path = t.out_dir / REPORTS_FILE
    if t.dry_run:
        run_job(t, "mesh", mesh_lines(t.m))
        print(f"[dry run] reports would be written to {path}.")
        return
    try:
        run_job(t, "mesh", mesh_lines(t.m))
    finally:
        path.write_text(json.dumps(t.reports, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(t.reports)} MQTT reports written to {path}. Look for the height map there.")


def _square_job(t: Tool, name: str, hold: bool = False, mode: str = "watch") -> None:
    a, b = t.m.square
    note = f"Square 100 x 100 mm (X/Y {a} to {b}) at Z{_fmt(t.z)}."
    run_job(t, name, _job_lines(name, _square(hold=hold, z=t.z, m=t.m)), mode=mode, note=note)


def step_mini_job(t: Tool) -> None:
    _square_job(t, "mini-job")


def step_hold_point(t: Tool) -> None:
    _square_job(t, "hold-point", hold=True, mode="hold")


def step_stop_pause(t: Tool) -> None:
    _square_job(t, "stop-pause", mode="pause")


def home_wait_lines(m: Machine = P1_MACHINE) -> list[str]:
    return ["G28", "G90", "G21", f"G1 X{m.center} Y{m.center} F3000", f"G1 Z{m.maint_z} F600", "M400"]


def step_home_wait(t: Tool) -> None:
    """Measures whether the printer answers homing with an appended M400 only after the end.

    As in SeizuCutter it is sent in one message: G28, head to the bed centre, bed to maintenance height,
    plus M400 (wait until all movements are done). The output shows the time of the answer to this
    gcode_line and every change of the stage fields. The user presses Enter as soon as the printer stands still.
    """
    print("WARNING: Homing ONLY WITHOUT the cutter mounted, the nozzle probes the bed.")
    print("Clear the bed, keep the emergency switch within reach.")
    if not t.confirm("The cutter is removed. Start homing with M400?"):
        return
    t.trace_stages = {}
    t.send(payloads.pushall(next(t.seq)))
    seq = next(t.seq)
    t.trace_seq = str(seq)
    sent_s = t.elapsed()
    print(f"[{sent_s:.1f} s] Homing sent.")
    print("Press Enter as soon as the printer stands still (head in the centre, bed down).")
    t.send(payloads.gcode_line(home_wait_lines(t.m), seq))
    if t.dry_run:
        return
    stop_s = None
    deadline = t.clock() + HOME_WAIT_LIMIT_S
    next_push = t.clock() + HOME_WAIT_PUSHALL_S
    try:
        while t.clock() < deadline:
            if t.next_line(0.2) is not None:
                stop_s = t.elapsed()
                break
            if t.clock() >= next_push:
                t.send(payloads.pushall(next(t.seq)))
                next_push = t.clock() + HOME_WAIT_PUSHALL_S
        else:
            print("Time limit of 5 minutes reached.")
        t.send(payloads.pushall(next(t.seq)))
        t.sleep_fn(HOME_WAIT_AFTER_S)
    finally:
        path = t.out_dir / HOME_WAIT_FILE
        path.write_text(json.dumps(t.reports, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(t.reports)} MQTT reports written to {path}.")
    if stop_s is not None:
        print(f"According to you the printer stood still after {stop_s - sent_s:.1f} s.")
    if t.trace_ack_s is None:
        print("No answer to homing received.")
    else:
        print(f"Answer to homing after {t.trace_ack_s - sent_s:.1f} s.")


def home_flag_bits(value: int) -> dict[str, int]:
    """Bits X, Y, Z from home_flag (0 or 1)."""
    return {axis: (int(value) >> bit) & 1 for axis, bit in HOME_FLAG_AXES}


def _latest_with(t: Tool, key: str) -> dict | None:
    """Last report whose print part contains key."""
    for report in reversed(t.reports):
        p = report.get("print") if isinstance(report, dict) else None
        if isinstance(p, dict) and key in p:
            return p
    return None


def step_home_flag(t: Tool) -> None:
    """Reads home_flag from a complete status report. Sends only pushall, never G-code.

    Checks whether the homing bits X, Y, Z stay set until the printer is switched off.
    Every run appends an entry with time and label to hardware_home_flag_reports.json.
    """
    print("Only reads status reports, sends no G-code and moves nothing. Close SeizuCutter first.")
    t.send(payloads.pushall(next(t.seq)))
    if t.dry_run:
        print(f"[dry run] result would be appended to {t.out_dir / HOME_FLAG_FILE}.")
        return
    for i in range(STATUS_WAIT_S):
        if _latest_with(t, "home_flag") is not None:
            break
        if i == PUSHALL_RETRY_S:
            t.send(payloads.pushall(next(t.seq)))
        t.sleep_fn(1)
    p = _latest_with(t, "home_flag")
    if p is None:
        print("No report with home_flag received.", file=sys.stderr)
        t.failed = True
        return
    value = int(p["home_flag"])
    bits = home_flag_bits(value)
    state = (_latest_with(t, "gcode_state") or {}).get("gcode_state", "unknown")
    job = (_latest_with(t, "subtask_name") or {}).get("subtask_name", "")
    print(f"home_flag: {value} (0x{value & 0xFFFFFFFF:08X})")
    print("Homing bits: " + "  ".join(f"{axis} {bits[axis]}" for axis, _ in HOME_FLAG_AXES))
    print(f"gcode_state: {state}, last job: {job or '(none)'}")
    label = t.ask("Short label for this point in time (for example 1 after switching on):")
    path = t.out_dir / HOME_FLAG_FILE
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            entries = []
    except (OSError, ValueError):
        entries = []
    entries.append({
        "time": datetime.now().isoformat(timespec="seconds"), "label": label, "home_flag": value,
        "bits": bits, "gcode_state": state, "subtask_name": job, "report": p,
    })
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Entry {len(entries)} appended to {path}.")


def _fmt_min(seconds: int) -> str:
    return f"{seconds / 60:g}"


def _read_home_flag(t: Tool) -> dict | None:
    """Sends pushall and waits for a new report with home_flag; None without an answer."""
    start = len(t.reports)
    t.send(payloads.pushall(next(t.seq)))
    for i in range(STATUS_WAIT_S):
        for report in t.reports[start:]:
            p = report.get("print") if isinstance(report, dict) else None
            if isinstance(p, dict) and "home_flag" in p:
                return p
        if i == PUSHALL_RETRY_S:
            t.send(payloads.pushall(next(t.seq)))
        t.sleep_fn(1)
    return None


def _watch_bits(t: Tool, file_name: str, max_s: int, extra: dict | None = None, after_measure=None) -> str | None:
    """Reads home_flag every t.interval seconds until all bits X, Y, Z drop to 0, at most max_s.

    Only sends pushall for this. Every measurement is appended to file_name at once, so cancelling with Ctrl+C
    loses nothing. after_measure(elapsed_s) runs after every measurement with the bits set, as long as
    another measurement follows. Returns "fell" or "held", None on an error.
    """
    path = t.out_dir / file_name
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            entries = []
    except (OSError, ValueError):
        entries = []
    run = {"start": datetime.now().isoformat(timespec="seconds"), "interval_s": t.interval, **(extra or {}),
           "result": "aborted", "fell_between_s": None, "measurements": []}
    entries.append(run)

    def save() -> None:
        entries[-1] = run
        path.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")

    misses = 0
    last_set = None   # elapsed_s of the last measurement with all three bits set
    previous = None
    k = 0
    while True:
        elapsed = k * t.interval
        began = t.clock()
        p = _read_home_flag(t)
        stamp = datetime.now().strftime("%H:%M:%S")
        if p is None:
            misses += 1
            run["measurements"].append({"time": stamp, "elapsed_s": elapsed, "home_flag": None})
            save()
            print(f"{stamp}  +{_fmt_min(elapsed)} min  no answer")
            if misses >= WATCH_MAX_MISSES:
                print("No more answers from the printer, aborted.", file=sys.stderr)
                run["result"] = "no answer"
                save()
                t.failed = True
                return None
        else:
            misses = 0
            value = int(p["home_flag"])
            bits = home_flag_bits(value)
            state = p.get("gcode_state") or (_latest_with(t, "gcode_state") or {}).get("gcode_state", "unknown")
            run["measurements"].append({"time": stamp, "elapsed_s": elapsed, "home_flag": value, "bits": bits,
                                        "gcode_state": state})
            mark = "  changed" if previous is not None and bits != previous else ""
            print(f"{stamp}  +{_fmt_min(elapsed)} min  "
                  + "  ".join(f"{axis} {bits[axis]}" for axis, _ in HOME_FLAG_AXES) + f"  {state}{mark}")
            previous = bits
            if all(bits.values()):
                last_set = elapsed
            elif not any(bits.values()):
                if last_set is None:
                    print("The bits are already 0. Run homing in SeizuCutter first.", file=sys.stderr)
                    run["result"] = "no reference"
                    save()
                    t.failed = True
                    return None
                print(f"The bits dropped to 0 between +{_fmt_min(last_set)} and +{_fmt_min(elapsed)} min.")
                run["result"] = "fell"
                run["fell_between_s"] = [last_set, elapsed]
                save()
                return "fell"
            save()
        if elapsed + t.interval > max_s:
            print(f"The bits are still set after {max_s // 60} min.")
            run["result"] = "held"
            save()
            return "held"
        if after_measure is not None and p is not None and last_set == elapsed:
            after_measure(elapsed)
        k += 1
        # The time waiting for the answer counts towards the interval.
        t.sleep_fn(max(0.0, t.interval - (t.clock() - began)))


def step_home_flag_watch(t: Tool) -> None:
    """Reads home_flag every t.interval seconds until the bits X, Y, Z drop to 0, at most WATCH_MAX_S.

    Only sends pushall, never G-code, and moves nothing. Every measurement is written at once to
    hardware_home_flag_watch.json, so cancelling with Ctrl+C loses nothing.
    """
    print("Only reads status reports, sends no G-code and moves nothing. Close SeizuCutter first.")
    print(f"Measurement every {t.interval} s, ends when the bits drop to 0, at the latest after {WATCH_MAX_S // 60} min. "
          "Cancel with Ctrl+C.")
    if t.dry_run:
        t.send(payloads.pushall(next(t.seq)))
        print(f"[dry run] measurements would be appended to {t.out_dir / HOME_FLAG_WATCH_FILE}.")
        return
    _watch_bits(t, HOME_FLAG_WATCH_FILE, WATCH_MAX_S)


def step_motor_hold(t: Tool) -> None:
    """Checks whether a command prevents the motors from switching off while idle (--hold m84, m17 or jog).

    m84 sends M84 S0 once after the first measurement (switch-off time off), m17 sends M17 every
    MOTOR_HOLD_M17_EVERY_S seconds (motors on). Neither moves anything. jog moves relatively X +1 mm and back
    once after the first measurement from MOTOR_HOLD_JOG_AT_S on, the bed stays where it is.
    Afterwards like home-flag-watch, at most MOTOR_HOLD_MAX_S. If the bits stay set, the command works.
    """
    lines = MOTOR_HOLD_COMMANDS[t.hold]
    label = MOTOR_HOLD_LABELS[t.hold]
    if t.hold == "jog":
        print(f"Moves the head 1 mm to the right and back at +{MOTOR_HOLD_JOG_AT_S // 60} min. "
              "Leave the bed at Z200 as after homing. Close SeizuCutter first.")
    else:
        print(f"Sends {label} and reads status reports. Moves nothing. Close SeizuCutter first.")
    print(f"Measurement every {t.interval} s, ends when the bits drop to 0, at the latest after "
          f"{MOTOR_HOLD_MAX_S // 60} min. Cancel with Ctrl+C.")
    if t.dry_run:
        t.send(payloads.pushall(next(t.seq)))
        t.gcode(*lines)
        print(f"[dry run] measurements would be appended to {t.out_dir / MOTOR_HOLD_FILE}.")
        return

    jogged = False

    def send(elapsed: int) -> None:
        nonlocal jogged
        if t.hold == "jog":
            due = not jogged and elapsed >= MOTOR_HOLD_JOG_AT_S
            jogged = jogged or due
        else:
            due = t.hold == "m84" and elapsed == 0 or t.hold == "m17" and elapsed % MOTOR_HOLD_M17_EVERY_S == 0
        if due:
            t.gcode(*lines)
            print(f"{label} sent.")

    result = _watch_bits(t, MOTOR_HOLD_FILE, MOTOR_HOLD_MAX_S, {"command": label}, send)
    if result == "held":
        note = " Switch the printer off and on again so that it switches off normally again." if t.hold == "m84" else ""
        print(f"{label} keeps the motors on.{note}")
    elif result == "fell":
        print(f"{label} does not prevent the motors from switching off.")


STEPS = {
    "connect": step_connect, "fans": step_fans, "mesh": step_mesh, "home-xy": step_home_xy,
    "home-z": step_home_z, "cutter-x": step_cutter_x, "cutter-y": step_cutter_y,
    "cutter-right": step_cutter_right, "cutter-back": step_cutter_back, "park": step_park,
    "mini-job": step_mini_job, "stop-pause": step_stop_pause, "hold-point": step_hold_point, "z-max": step_z_max,
    "jog": step_jog, "home-wait": step_home_wait, "home-flag": step_home_flag,
    "home-flag-watch": step_home_flag_watch, "motor-hold": step_motor_hold,
}


def _default_mqtt(host, serial, code, fp, on_status, on_report):
    return BambuMqtt(host, serial, code, fp, on_status, on_report=on_report)


class CredentialsError(Exception):
    """Credentials from SeizuCutter not readable, the text goes to the user."""


def stored_credentials(printer_name: str | None) -> tuple[str, str, str, str | None]:
    """host, serial, access_code and fingerprint from the configuration of SeizuCutter.

    Only reads, migrates nothing and writes nothing. With printers.json: the profile named
    printer_name, otherwise the active one (active_printer), otherwise the first one. Without printers.json
    (before the migration by SeizuCutter): the old settings.json.
    """
    if not (config_dir() / PRINTERS_FILE).exists():
        if printer_name is not None:
            raise CredentialsError("--printer needs printer profiles. Start SeizuCutter once, "
                                   "then the settings have been migrated into a printer profile.")
        s = load_settings()
        return s.printer.host, s.printer.serial, s.printer.access_code, s.cert_fingerprint, s.printer.model
    try:
        printers = load_printers()
    except ConfigDamagedError as e:
        raise CredentialsError(f"{e}. Please check in SeizuCutter.") from e
    if printer_name is not None:
        profile = next((p for p in printers if p.name.strip() == printer_name.strip()), None)
        if profile is None:
            names = ", ".join(p.name for p in printers) or "none"
            raise CredentialsError(f"Printer profile {printer_name!r} unknown. Available: {names}.")
    else:
        try:
            active = load_app_config().active_printer
        except ConfigDamagedError:
            active = None
        profile = next((p for p in printers if p.id == active), printers[0] if printers else None)
    if profile is None:
        return "", "", "", None, None
    return profile.host, profile.serial, profile.access_code, profile.cert_fingerprint, profile.model


def main(argv: list[str] | None = None, *, input_fn=input, sleep_fn=time.sleep,
         mqtt_factory=_default_mqtt, ftp_factory=BambuFtp) -> int:
    ap = argparse.ArgumentParser(description="SeizuCutter hardware test (only on the real printer following the instructions)")
    ap.add_argument("step", choices=list(STEPS))
    ap.add_argument("--dry-run", action="store_true", help="only print payloads, no connection")
    ap.add_argument("--host")
    ap.add_argument("--serial")
    ap.add_argument("--access-code")
    ap.add_argument("--printer", metavar="NAME",
                    help="printer profile from SeizuCutter (default: the active profile)")
    ap.add_argument("--model", choices=list(MODELS),
                    help="machine profile for bed size, centre and heights (default: model of the printer profile, "
                         "otherwise P1; A1M is the A1 mini)")
    ap.add_argument("--url-template", default="ftp:///{name}")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--z",
                    help=f"bed height Z for the square of the job steps, {MIN_CUT_Z:g} up to the maintenance height "
                         f"of the model (default: maintenance height, P1 {MAINT_Z})")
    ap.add_argument("--interval", default=str(WATCH_INTERVAL_S),
                    help=f"home-flag-watch: seconds between two measurements, {WATCH_INTERVAL_RANGE[0]} to "
                         f"{WATCH_INTERVAL_RANGE[1]} (default {WATCH_INTERVAL_S})")
    ap.add_argument("--hold", choices=list(MOTOR_HOLD_COMMANDS), default="m84",
                    help="motor-hold: m84 sends M84 S0 once, m17 sends M17 every 5 min, "
                         "jog moves X +1 mm and back at +15 min (default m84)")
    a = ap.parse_args(argv)
    try:
        interval = int(a.interval)
    except ValueError:
        interval = 0
    if not (WATCH_INTERVAL_RANGE[0] <= interval <= WATCH_INTERVAL_RANGE[1]):
        print(f"Invalid value for --interval: {a.interval}. Allowed are {WATCH_INTERVAL_RANGE[0]} to "
              f"{WATCH_INTERVAL_RANGE[1]} seconds.", file=sys.stderr)
        return 2
    host, serial, code = a.host, a.serial, a.access_code
    fp = None
    model = a.model
    if a.dry_run:
        host, serial, code = host or PLACEHOLDERS[0], serial or PLACEHOLDERS[1], code or PLACEHOLDERS[2]
    else:
        try:
            s_host, s_serial, s_code, s_fp, s_model = stored_credentials(a.printer)
        except CredentialsError as e:
            print(str(e), file=sys.stderr)
            return 2
        host, serial, code = host or s_host, serial or s_serial, code or s_code
        model = model or (s_model if s_model in MODELS else None)
        # The saved fingerprint only applies to the printer of the profile (as in SeizuCutter).
        fp = s_fp if (host, serial) == (s_host, s_serial) else None
        if not (host and serial and code):
            print("Credentials missing: store host, serial number and access code in the printer profile in SeizuCutter "
                  "(select it with --printer NAME) or pass --host, --serial and --access-code.",
                  file=sys.stderr)
            return 2
    m = machine_for(model or "P1")
    if a.z is None:
        z = float(m.maint_z)
    else:
        try:
            z = float(a.z.replace(",", "."))
        except ValueError:
            z = float("nan")
    if not (MIN_CUT_Z <= z <= m.maint_z):
        print(f"Invalid value for --z: {a.z}. Allowed are {MIN_CUT_Z:g} to {m.maint_z} (knife below the nozzle).",
              file=sys.stderr)
        return 2
    print(f"Printer model: {m.model} (bed {m.bed_max} mm, maintenance height Z{m.maint_z}, hard Z limit {m.hard_z})")
    t = Tool(a.dry_run, host, serial, code, fp, a.url_template, Path(a.out_dir), input_fn, sleep_fn,
             mqtt_factory, ftp_factory, z=z, m=m, interval=interval, hold=a.hold)
    if not t.open():
        return 2
    try:
        STEPS[a.step](t)
    except KeyboardInterrupt:
        print("Cancelled by the user.", file=sys.stderr)
        t.cancelled = True
    finally:
        t.close()
    return 2 if t.failed else 1 if t.cancelled else 0


if __name__ == "__main__":
    sys.exit(main())
