"""Client-independent engine selection; receive adapters remain unconnected."""

from phase3.errors import check

MODES = {"receive_only", "send_only", "both"}
DEFAULT_MODE = "send_only"  # Preserve the standalone sender's existing behavior.


def engine_selection(mode):
    check(isinstance(mode, str) and mode in MODES, "OPERATING_MODE_INVALID")
    return {"receive": mode in {"receive_only", "both"},
            "send": mode in {"send_only", "both"}}


def engine_status(mode):
    requested = engine_selection(mode)
    # Configuration intent and implemented capability must never be conflated.
    return {"receive": {"requested": requested["receive"], "available": False, "state": "not_integrated"},
            "send": {"requested": requested["send"], "available": True,
                     "state": "capture_only" if requested["send"] else "disabled"}}
