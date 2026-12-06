"""Narrow state for the phone remote control (spec section 5).

The state is rebuilt from single allowed fields. Whole sub-objects
of the PC state are never copied, so that printer profiles, printer address,
serial number, access code, files and settings never reach the phone.
"""


def _number(value) -> float | None:
    return None if value is None else float(value)


def _step(step) -> dict | None:
    if step is None:
        return None
    warning = step.get("warning")
    remaining = step.get("remaining")
    return {
        "key": str(step["key"]),
        "actions": [str(action) for action in step["actions"]],
        "warning": None if warning is None else str(warning),
        # Countdown of homing and locked cancel as on the PC
        "remaining": None if remaining is None else int(remaining),
        "locked": bool(step.get("locked", False)),
    }


def remote_state(state: dict) -> dict:
    """State for the phone from the full state of the session (Session.get_state)."""
    calibration = state["calibration"]
    guide = state["guide"]
    missing = state["missing"]
    position = state["position"]
    flow = state["calibration_flow"]
    return {
        "connected": bool(state["connected"]),
        "job_active": bool(state["job_active"]),
        "stop_enabled": bool(state["stop_enabled"]),
        "position": None if position is None else [float(v) for v in position],
        "position_state": str(state["position_state"]),
        "homed": bool(state["homed"]),
        "homing": bool(state["homing"]),
        "reference_lost_idle": bool(state["reference_lost_idle"]),
        "cross_cut": bool(state["cross_cut"]),
        "keep_awake_left_s": None if state["keep_awake_left_s"] is None else int(state["keep_awake_left_s"]),
        "cutter_removed": bool(state["cutter_removed"]),
        "lift_available": bool(state["lift_available"]),
        # Remainder for freeing the knife without a reference, for the locks and the hint as on the PC (locks.js)
        "lift_budget": _number(state["lift_budget"]),
        "calibration_flow": None if flow is None else str(flow),
        "calibration_step": _step(state["calibration_step"]),
        "guide": {
            "active": bool(guide["active"]),
            "n": int(guide["n"]),
            "total": int(guide["total"]),
        },
        "missing": {"home": bool(missing["home"]), "z": bool(missing["z"])},
        "z_contact": _number(calibration["z_contact"]),
        "language": str(state["settings"]["language"]),
        "hardware_test_pending": bool(state["profile"]["hardware_test_pending"]),
    }
