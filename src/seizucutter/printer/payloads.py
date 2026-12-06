"""Payloads for the MQTT topic tree of the printer."""
from collections.abc import Sequence
from typing import Literal


def gcode_line(lines: Sequence[str], seq: int) -> dict:
    """Have G-code lines executed directly."""
    return {"print": {"command": "gcode_line", "param": "".join(f"{z}\n" for z in lines), "sequence_id": str(seq)}}


def project_file(file_name: str, url: str, seq: int) -> dict:
    """Job start from an uploaded 3mf file, without any calibration."""
    return {
        "print": {
            "command": "project_file",
            "param": "Metadata/plate_1.gcode",
            "url": url,
            "subtask_name": file_name,
            "bed_leveling": False,
            "flow_cali": False,
            "vibration_cali": False,
            "layer_inspect": False,
            "timelapse": False,
            "use_ams": False,
            "ams_mapping": [],
            "project_id": "0",
            "profile_id": "0",
            "task_id": "0",
            "subtask_id": "0",
            "sequence_id": str(seq),
        }
    }


def simple(command: Literal["pause", "resume", "stop"], seq: int) -> dict:
    return {"print": {"command": command, "sequence_id": str(seq)}}


def pushall(seq: int) -> dict:
    """Request a complete status report."""
    return {"pushing": {"command": "pushall", "sequence_id": str(seq)}}
