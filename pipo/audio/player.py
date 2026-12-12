"""Interruptible audio playback through sounddevice."""

from __future__ import annotations

import logging
import threading

import numpy as np

log = logging.getLogger(__name__)


class AudioDeviceError(RuntimeError):
    pass


def resolve_device(device: int | str | None, kind: str) -> int | None:
    """Map a configured device (index, name substring or None) to a sounddevice index."""
    if device is None or device == "":
        return None
    import sounddevice as sd

    if isinstance(device, int):
        return device
    want = str(device).lower()
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    for idx, info in enumerate(sd.query_devices()):
        if want in info["name"].lower() and info[key] > 0:
            return idx
    raise AudioDeviceError(f"No {kind} device matching '{device}'")


def _paren(name: str) -> str:
    """'Headphones (Smokin' Buds)' -> "smokin' buds". MME truncates names to 31 chars, so ')' may be missing."""
    if "(" not in name:
        return ""
    return name.split("(", 1)[1].split(")", 1)[0].strip().lower()


def headset_input_for(output_index: int | None, devices: list[dict] | None = None,
                      default_output: int | None = None) -> int | None:
    """The microphone that belongs to the headset PIPO is playing through, if any.

    Bluetooth earbuds appear as an output 'Headphones (X)' plus an input 'Headset (X)'. Windows often keeps
    the laptop's built-in mic as the default input, so you hear PIPO in your ears but it listens to the
    laptop. Matching the device name in brackets pairs them up.
    """
    if devices is None:
        import sounddevice as sd

        devices = [dict(d) for d in sd.query_devices()]
        default_output = sd.default.device[1]
    out = output_index if output_index is not None else default_output
    if out is None or out < 0 or out >= len(devices):
        return None
    out_info = devices[out]
    tag = _paren(out_info["name"])
    if len(tag) < 3:
        return None
    for idx, info in enumerate(devices):
        if info.get("max_input_channels", 0) <= 0 or info.get("hostapi") != out_info.get("hostapi"):
            continue
        other = _paren(info["name"])
        if other and (other == tag or (len(other) >= 8 and (tag.startswith(other) or other.startswith(tag)))):
            return idx
    return None


def prefer_wasapi(index: int | None, devices: list[dict] | None = None,
                  hostapi_names: list[str] | None = None, default_input: int | None = None) -> int | None:
    """The WASAPI twin of an input device, if there is one.

    Windows lists every mic once per driver (MME, DirectSound, WASAPI...). Measured on a Bluetooth headset,
    MME and DirectSound delivered near-silence (peaks 6–82) while WASAPI delivered normal speech (peak ~600),
    so PIPO opens microphones through WASAPI. MME truncates names to 31 characters, hence prefix matching.
    """
    if devices is None:
        import sounddevice as sd

        devices = [dict(d) for d in sd.query_devices()]
        hostapi_names = [h["name"] for h in sd.query_hostapis()]
        default_input = sd.default.device[0]
    hostapi_names = hostapi_names or []
    idx = index if index is not None else default_input
    if idx is None or idx < 0 or idx >= len(devices):
        return index
    try:
        wasapi = next(i for i, n in enumerate(hostapi_names) if "WASAPI" in n)
    except StopIteration:
        return index
    if devices[idx].get("hostapi") == wasapi:
        return idx
    name = devices[idx]["name"].strip().lower()
    if not name or "sound mapper" in name or "primary sound" in name:
        return index  # a driver's "default device" alias has no named twin
    for i, d in enumerate(devices):
        if d.get("hostapi") == wasapi and d.get("max_input_channels", 0) > 0:
            other = d["name"].strip().lower()
            if other == name or (len(name) >= 20 and other.startswith(name)):
                return i
    return index


def pick_input_device(configured: int | str | None, output_configured: int | str | None = None) -> int | None:
    """Configured mic if set; otherwise the headset's own mic when output goes to a headset; else system default.

    Whatever is chosen is opened through its WASAPI twin when one exists (see prefer_wasapi).
    """
    if configured not in (None, ""):
        return prefer_wasapi(resolve_device(configured, "input"))
    try:
        return prefer_wasapi(headset_input_for(resolve_device(output_configured, "output")))
    except Exception:  # device enumeration problems: fall back to the system default
        return None


class AudioPlayer:
    def __init__(self, device: int | str | None = None) -> None:
        self.device = device
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._stop.set()

    def play(self, samples: np.ndarray, samplerate: int) -> bool:
        """Play mono float32 samples; blocks until done or stopped. Returns False if interrupted."""
        import sounddevice as sd

        if samples.size == 0:
            return True
        self._stop.clear()
        data = np.ascontiguousarray(samples.astype(np.float32).reshape(-1, 1))
        block = 2048
        with self._lock:
            try:
                dev = resolve_device(self.device, "output")
                with sd.OutputStream(samplerate=samplerate, channels=1, dtype="float32", device=dev) as stream:
                    for start in range(0, len(data), block):
                        if self._stop.is_set():
                            stream.abort()
                            return False
                        stream.write(data[start:start + block])
            except sd.PortAudioError as exc:
                raise AudioDeviceError(f"Audio output failed: {exc}") from exc
        return True
