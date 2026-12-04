"""AssemblyAI pre-recorded speech recognition."""

from email.utils import parsedate_to_datetime
import os
from pathlib import Path
import re
import time

import requests


API_ROOT = "https://api.assemblyai.com/v2"
API_KEY_ENV = "ASSEMBLYAI_API_KEY"
# Desktop settings take precedence over .env reloaded by the local HTTP worker.
DESKTOP_KEY_ENV = "CAPCAP_ASSEMBLYAI_API_KEY"
SPEECH_MODELS = ("assemblyai-stt-3-7", "universal-2")
CACHE_VERSION = 1
MISSING_KEY = "Enter your AssemblyAI API key in Settings → Transcription."
UPLOAD_LIMIT_BYTES = 2_200_000_000
MAX_AUDIO_SECONDS = 10 * 60 * 60
MAX_CUE_SECONDS = 7
MAX_CUE_CHARS = 84
POLL_TIMEOUT = 50 * 60
POLL_INTERVAL = 3
REQUEST_TIMEOUT = (10, 120)
_END_PUNCTUATION = re.compile(r"""[.!?。！？…]+["'”’」』）)]*$""")
_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff]")


class AssemblyAIError(RuntimeError):
    pass


def api_key():
    return os.environ.get(DESKTOP_KEY_ENV, os.environ.get(API_KEY_ENV, "")).strip()


def _timestamps(row):
    if isinstance(row, dict):
        start, end = row.get("start"), row.get("end")
        if type(start) is int and type(end) is int and 0 <= start < end:
            return start / 1000, end / 1000
    return None


def _words(payload):
    words = []
    for row in payload if isinstance(payload, list) else []:
        timing = _timestamps(row)
        value = str(row.get("text") or "").strip() if timing else ""
        if value:
            words.append(dict(start=timing[0], end=timing[1], text=value))
    return sorted(words, key=lambda row: row["start"])


def _join_words(words):
    text = ""
    for word in words:
        token = word["text"]
        joins_cjk = text and _CJK.fullmatch(token[0]) and (
            _CJK.fullmatch(text[-1]) or text[-1] in "。，、！？；：「」『』（）"
        )
        if not text or token[0] in ".,!?;:%)]}。，、！？；：」』）”’" or joins_cjk:
            text += token
        else:
            text += " " + token
    return text


def _group_words(words):
    cues = []
    group = []
    for word in words:
        if group and (
            word["start"] - group[-1]["end"] >= 0.65
            or word["end"] - group[0]["start"] > MAX_CUE_SECONDS
            or len(_join_words([*group, word])) > MAX_CUE_CHARS
            or _END_PUNCTUATION.search(group[-1]["text"])
        ):
            cues.append(dict(start=group[0]["start"], end=max(item["end"] for item in group),
                             text=_join_words(group), words=group))
            group = []
        group.append(word)
    if group:
        cues.append(dict(start=group[0]["start"], end=max(item["end"] for item in group),
                         text=_join_words(group), words=group))
    return cues


def normalize_transcript(transcript, sentences=None):
    words = _words(transcript.get("words"))
    cues = []
    for row in sentences if isinstance(sentences, list) else []:
        timing = _timestamps(row)
        value = str(row.get("text") or "").strip() if timing else ""
        if not value:
            return _group_words(words)
        sentence_words = _words(row.get("words"))
        if not sentence_words:
            return _group_words(words)
        cues.append(dict(start=timing[0], end=timing[1], text=value, words=sentence_words))
    # A partial sentences response must not silently omit spoken words.
    if cues and (not words or sorted(
        (word["start"], word["end"])
        for cue in cues for word in cue["words"]
    ) == sorted((word["start"], word["end"]) for word in words)):
        normalized = []
        for cue in sorted(cues, key=lambda row: row["start"]):
            if cue["end"] - cue["start"] > MAX_CUE_SECONDS or len(cue["text"]) > MAX_CUE_CHARS:
                normalized.extend(_group_words(cue["words"]))
            else:
                normalized.append(cue)
        return normalized
    return _group_words(words)


def _normalize_utterances(transcript):
    rows = transcript.get("utterances")
    if not isinstance(rows, list) or not rows:
        return [], []
    utterances = []
    for row in rows:
        timing = _timestamps(row)
        if not timing:
            return [], []
        speaker, text = row.get("speaker"), row.get("text")
        if not isinstance(speaker, str) or not speaker.strip() or not isinstance(text, str) or not text.strip():
            return [], []
        utterances.append((timing, speaker.strip(), text.strip(), _words(row.get("words"))))

    all_words = _words(transcript.get("words"))
    if all_words and all(words for _, _, _, words in utterances):
        expected = [(word["start"], word["end"]) for word in all_words]
        actual = sorted((word["start"], word["end"]) for _, _, _, words in utterances for word in words)
        if sorted(expected) != actual:
            return [], []

    labels, cues, turns = {}, [], []
    for (start, end), label, text, words in sorted(utterances, key=lambda row: row[0]):
        speaker = labels.setdefault(label, f"SPEAKER_{len(labels):02d}")
        turns.append(dict(start=start, end=end, speaker=speaker))
        if words and (end - start > MAX_CUE_SECONDS or len(text) > MAX_CUE_CHARS):
            cues.extend(dict(cue, speaker=speaker) for cue in _group_words(words))
        else:
            cues.append(dict(start=start, end=end, text=text, words=words, speaker=speaker))
    return cues, turns


class AssemblyAIAdapter:
    def _request(self, session, method, path, *, timeout=REQUEST_TIMEOUT, read_deadline=None, **kwargs):
        for attempt in range(4):
            remaining = read_deadline - time.monotonic() if read_deadline is not None else None
            if remaining is not None:
                if remaining <= 0:
                    raise AssemblyAIError("AssemblyAI timed out while waiting for the transcript.")
                timeout = (min(10, remaining), min(30, remaining))
            status = None
            retry_after = None
            try:
                response = session.request(method, API_ROOT + path, timeout=timeout,
                                           allow_redirects=False, **kwargs)
                status = response.status_code
                retry_after = response.headers.get("Retry-After")
            except (requests.ConnectionError, requests.Timeout):
                pass
            except requests.RequestException:
                raise AssemblyAIError("AssemblyAI could not complete the network request.") from None
            if status is not None and 200 <= status < 300:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    return payload
                raise AssemblyAIError("AssemblyAI returned an invalid response.")
            transient = status is None or status == 429 or 500 <= status < 600
            if read_deadline is None or not transient or attempt == 3:
                break
            try:
                delay = int(retry_after)
            except (ValueError, TypeError):
                try:
                    delay = parsedate_to_datetime(retry_after).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    delay = 0
            time.sleep(min(max(2 ** attempt, delay), max(0, read_deadline - time.monotonic())))

        if status in (401, 403):
            raise AssemblyAIError("AssemblyAI denied access. Check the API key and your account access or balance.")
        if status == 429:
            raise AssemblyAIError("AssemblyAI rate limit reached. Try again later.")
        if status in (413, 422) and path == "/upload":
            raise AssemblyAIError("AssemblyAI rejected the audio upload. Check the audio format and size.")
        if status is None:
            raise AssemblyAIError("AssemblyAI network request failed or timed out.")
        raise AssemblyAIError(f"AssemblyAI could not complete the request (HTTP {status}).")

    def transcribe(self, audio_path, *, language="auto", on_progress=None, audio_duration=None,
                   speaker_labels=False, on_speaker_turns=None):
        key = api_key()
        if not key:
            raise AssemblyAIError(MISSING_KEY)
        if any(not 33 <= ord(character) <= 126 for character in key):
            raise AssemblyAIError("The AssemblyAI API key contains invalid characters. Copy it again from the AssemblyAI dashboard.")
        path = Path(audio_path)
        size = path.stat().st_size if path.is_file() else 0
        if not size:
            raise AssemblyAIError("Choose an audio file with content before running AssemblyAI.")
        if size > UPLOAD_LIMIT_BYTES or (audio_duration or 0) > MAX_AUDIO_SECONDS:
            raise AssemblyAIError("AssemblyAI supports uploads up to 2.2 GB and 10 hours. Select a shorter range.")

        def report(percent, message):
            if on_progress:
                on_progress(percent, message)

        with requests.Session() as session:
            session.headers["Authorization"] = key
            report(5, "Uploading audio to AssemblyAI")
            with path.open("rb") as source:
                upload = self._request(session, "POST", "/upload", data=source,
                                       headers={"Content-Type": "application/octet-stream"})
            url = upload.get("upload_url")
            if not isinstance(url, str) or not url.startswith("https://"):
                raise AssemblyAIError("AssemblyAI did not return a valid audio upload URL.")
            language = str(language or "auto").strip().lower()
            options = dict(audio_url=url, speech_models=list(SPEECH_MODELS), punctuate=True,
                           format_text=True, disfluencies=False)
            if speaker_labels:
                options["speaker_labels"] = True
            if language == "auto":
                options["language_detection"] = True
            else:
                options["language_code"] = language
            transcript = self._request(session, "POST", "/transcript", json=options)
            transcript_id = transcript.get("id")
            if not isinstance(transcript_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", transcript_id):
                raise AssemblyAIError("AssemblyAI did not return a valid transcript ID.")
            endpoint = f"/transcript/{transcript_id}"
            deadline = time.monotonic() + POLL_TIMEOUT
            last_status = None
            while transcript.get("status") in ("queued", "processing"):
                status = transcript["status"]
                if status != last_status:
                    if status == "queued":
                        report(25, "Waiting for AssemblyAI")
                    else:
                        report(50, "AssemblyAI is transcribing audio")
                    last_status = status
                time.sleep(min(POLL_INTERVAL, max(0, deadline - time.monotonic())))
                transcript = self._request(session, "GET", endpoint, read_deadline=deadline)
            if transcript.get("status") == "error":
                error = str(transcript.get("error") or "").casefold()
                if any(phrase in error for phrase in ("no speech", "no spoken", "no audio")):
                    raise AssemblyAIError("AssemblyAI did not detect any speech in the audio.")
                if "language" in error:
                    raise AssemblyAIError("AssemblyAI could not identify or transcribe the language. Check the source language setting.")
                raise AssemblyAIError("AssemblyAI could not transcribe this audio. Check the source file and try again.")
            if transcript.get("status") != "completed":
                raise AssemblyAIError("AssemblyAI returned an unknown transcript status.")
            if not str(transcript.get("text") or "").strip() and not transcript.get("words"):
                raise AssemblyAIError("AssemblyAI did not detect any speech in the audio.")
            report(90, "Preparing AssemblyAI subtitles")
            if speaker_labels:
                cues, turns = _normalize_utterances(transcript)
                if cues:
                    if on_speaker_turns:
                        on_speaker_turns(turns)
                    report(100, "AssemblyAI transcript complete")
                    return cues
            try:
                sentences = self._request(session, "GET", endpoint + "/sentences",
                                          read_deadline=deadline).get("sentences")
            except AssemblyAIError:
                sentences = None
            cues = normalize_transcript(transcript, sentences)
            if not cues:
                raise AssemblyAIError("AssemblyAI returned no usable speech timestamps.")
            report(100, "AssemblyAI transcript complete")
            return cues
