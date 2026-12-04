"""Audio formats for final video export and rendered previews."""

from pathlib import Path

DEFAULT_QUALITY = "standard"

FORMATS = {
    "high": (48000, 2, "256k"),
    "standard": (48000, 2, "128k"),
    "economy": (16000, 1, "64k"),
}

def resolve_clean_background(state):
    """Find the separated background before legacy Music Layer aliases."""
    if state is None:
        return ""
    for key in ("no_vocals", "music"):
        value = state.artifacts.get(key)
        if not value:
            continue
        path = Path(value)
        if not path.is_absolute():
            path = Path(state.project_root) / path
        if key == "music" and (path.name.lower() != "no_vocals.wav" or "onnx_separated" not in path.parts):
            continue
        if path.is_file():
            return str(path)
    return ""


def normalize_audio_quality(quality):
    return quality if isinstance(quality, str) and quality in FORMATS else DEFAULT_QUALITY


def audio_encoding_args(quality=None):
    if not isinstance(quality, str) or quality not in FORMATS:
        return ["-c:a", "aac", "-b:a", "192k"]
    rate, channels, bitrate = FORMATS[quality]
    return ["-c:a", "aac", "-ar", str(rate), "-ac", str(channels), "-b:a", bitrate]
