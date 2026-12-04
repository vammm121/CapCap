"""Client for the local OmniVoice Studio profile synthesis API."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import quote, unquote, urlsplit

import requests

from language_support import LANGUAGES, language_code
from runtime_paths import join_root


BASE_URL = "http://127.0.0.1:8080"
STUDIO_URL_ENV = "CAPCAP_OMNIVOICE_STUDIO_URL"
PROVIDER = "omnivoice_api"
VOICE_PREFIX = PROVIDER + ":"
_synthesis_lock = Lock()


def normalize_studio_url(value):
    url = str(value or "").strip()
    error = "Enter a Studio address such as http://127.0.0.1:8080."
    if not url or any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        raise ValueError(error)
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError(error) from None
    if (parts.scheme not in {"http", "https"} or not host or parts.username is not None
            or parts.path not in {"", "/"} or parts.query or parts.fragment or port == 0):
        raise ValueError(error)
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        authority += f":{port}"
    return f"{parts.scheme}://{authority}"


def studio_url():
    return normalize_studio_url(os.getenv(STUDIO_URL_ENV) or BASE_URL)


def _request(method, path, *, base_url, timeout, **kwargs):
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(method, base_url + path, timeout=timeout,
                                       allow_redirects=False, **kwargs)
    except requests.Timeout:
        raise RuntimeError("OmniVoice Studio API timed out. Check the Studio window before retrying.") from None
    except requests.RequestException:
        raise RuntimeError(f"Could not connect to OmniVoice Studio at {base_url}. Open Studio and try again.") from None
    if 300 <= response.status_code < 400:
        raise RuntimeError("The server redirected the request. Enter the direct OmniVoice Studio API address.")
    if not 200 <= response.status_code < 300:
        detail = " Reload the voice profiles in CapCap." if response.status_code == 404 else " Check the Studio window for details."
        raise RuntimeError(f"OmniVoice Studio API returned HTTP {response.status_code}." + detail)
    return response


def _json_response(response):
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise RuntimeError("OmniVoice Studio API returned an invalid response.")
    return data


def _cache_path(base_url):
    name = "omnivoice_api_profiles"
    if base_url != BASE_URL:
        name += "-" + hashlib.sha256(base_url.encode("utf-8")).hexdigest()[:24]
    return Path(join_root("data", name + ".json"))


def cached_profiles(base_url=None):
    try:
        rows = json.loads(_cache_path(base_url or studio_url()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("provider") == PROVIDER] if isinstance(rows, list) else []


def sync_profiles(base_url=None):
    base_url = normalize_studio_url(base_url) if base_url is not None else studio_url()
    data = _json_response(_request("GET", "/api/profiles", base_url=base_url, timeout=(3, 8)))
    profiles = data.get("profiles")
    if not isinstance(profiles, list):
        raise RuntimeError("OmniVoice Studio API did not return a list of voice profiles.")

    language_names = {name.lower(): code for name, code in (*LANGUAGES, ("Chinese", "zh"), ("Mandarin", "zh"))}
    voices = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        profile_id = str(profile.get("id") or "").strip()
        name = str(profile.get("name") or "").strip()
        if not profile_id or not name:
            continue
        language = str(profile.get("lang") or "auto").partition("/")[0].strip().lower()
        code = "multilingual" if language in {"auto", "any", "multilingual", ""} else language_names.get(language, language_code(language))
        voice = VOICE_PREFIX + profile_id
        fingerprint = hashlib.sha256(json.dumps(profile, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        voices[voice] = dict(id=voice, provider=PROVIDER, provider_voice=profile_id,
                             name=name, language=code, gender="any", fingerprint=fingerprint)

    if profiles and not voices:
        raise RuntimeError("OmniVoice Studio did not return any valid voice profiles.")
    cache = _cache_path(base_url)
    cache.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="studio-catalog-", dir=cache.parent) as temporary:
        pending = Path(temporary, cache.name)
        pending.write_text(json.dumps(list(voices.values()), ensure_ascii=False), encoding="utf-8")
        os.replace(pending, cache)
    return list(voices.values())


def voice_fingerprint(voice):
    base_url = studio_url()
    profile = next((row for row in cached_profiles(base_url) if row.get("id") == voice), {})
    return f"{base_url}|wav-v1|{profile.get('fingerprint', '')}"


def _audio_download_path(data, base_url):
    if data.get("status") != "success":
        raise RuntimeError("OmniVoice Studio did not report successful synthesis.")

    filename_from_url = ""
    audio_url = data.get("audio_url")
    if isinstance(audio_url, str):
        try:
            parts = urlsplit(audio_url)
            origin = normalize_studio_url(f"{parts.scheme}://{parts.netloc}") if parts.scheme else ""
            if (
                (origin == base_url or (not parts.scheme and not parts.netloc))
                and not parts.query and not parts.fragment
                and parts.path.startswith("/api/audio/")
            ):
                filename_from_url = unquote(parts.path.removeprefix("/api/audio/"))
        except ValueError:
            pass
    for filename in (filename_from_url, data.get("filename"), data.get("file_1_original")):
        if (isinstance(filename, str) and filename.lower().endswith(".wav")
                and not any(char in "/\\:" or ord(char) < 32 for char in filename)):
            return f"/api/audio/{quote(filename, safe='')}"
    raise RuntimeError("OmniVoice Studio reported success without a valid WAV download path.")


def synthesize_profile(text, wav_path, voice, *, speed=1.0, on_progress=None):
    from app.utils.voice_preview_utils import is_valid_non_silent_wav
    from tts_processor import convert_audio_data_to_wav

    profile_id = str(voice).removeprefix(VOICE_PREFIX).strip()
    text = str(text or "").strip()
    if not profile_id or not text:
        raise ValueError("Choose an OmniVoice Studio voice profile and enter text to synthesize.")
    base_url = studio_url()
    if base_url != BASE_URL or _cache_path(base_url).is_file():
        if not any(row.get("provider_voice") == profile_id for row in cached_profiles(base_url)):
            raise ValueError(f"This voice profile is unavailable at {base_url}. Load Studio profiles and choose a voice.")
    if on_progress:
        on_progress("Generating audio with OmniVoice Studio…")

    # Request the generated WAV directly. CapCap applies its own timing and
    # silence policy to the clip before building the dubbed track.
    payload = dict(profile=profile_id, text=text, speed=min(1.5, max(0.5, float(speed))),
                   remove_silence=False)
    with _synthesis_lock:
        data = _json_response(_request("POST", "/api/tts/by-profile", base_url=base_url, timeout=(3, 240), json=payload))
        download = _audio_download_path(data, base_url)
        audio = _request("GET", download, base_url=base_url, timeout=(3, 30)).content

    if len(audio) <= 44 or audio[:4] not in (b"RIFF", b"RF64") or audio[8:12] != b"WAVE":
        raise RuntimeError("OmniVoice Studio returned an invalid WAV file.")
    destination = Path(wav_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="studio-audio-", dir=destination.parent) as temporary:
        candidate = Path(temporary, "voice.wav")
        convert_audio_data_to_wav(audio, str(candidate), sample_rate=16000)
        if not is_valid_non_silent_wav(str(candidate)):
            raise RuntimeError("OmniVoice Studio returned empty or silent audio.")
        os.replace(candidate, destination)
    return str(destination)
