import io
import json
from pathlib import Path
import sys
import time
from unittest.mock import Mock
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "app") not in sys.path:
    sys.path.insert(0, str(ROOT / "app"))

from engines import omnivoice_api
from services.engine_runtime import EngineRuntime
from app.utils.voice_preview_utils import segment_cache_key
from workflows.voice_workflow import VoiceWorkflow


@pytest.fixture
def cache(tmp_path, monkeypatch):
    path = tmp_path / "profiles.json"
    monkeypatch.delenv(omnivoice_api.STUDIO_URL_ENV, raising=False)
    monkeypatch.setattr(omnivoice_api, "_cache_path", lambda _url: path)
    return path


def _voice():
    return "omnivoice_api:prof_1"


def _sample():
    data = io.BytesIO()
    with wave.open(data, "wb") as audio:
        audio.setparams((2, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x40\x0f" * 2 * 6000)
    return data.getvalue()


def test_profile_sync_uses_stable_ids_and_invalidates_cache(cache, monkeypatch):
    profile = {"id": "prof_1", "name": "Giọng mẫu", "lang": "Vietnamese", "ref_path": "C:/Studio/voice.wav"}
    request = Mock(return_value=Mock(json=Mock(return_value={"profiles": [profile]})))
    monkeypatch.setattr(omnivoice_api, "_request", request)
    assert omnivoice_api.cached_profiles() == []
    voices = omnivoice_api.sync_profiles()
    request.assert_called_once_with("GET", "/api/profiles", base_url=omnivoice_api.BASE_URL, timeout=(3, 8))
    assert voices[0]["id"] == _voice()
    assert voices[0]["language"] == "vi"
    assert omnivoice_api.cached_profiles() == voices
    assert profile["ref_path"] not in cache.read_text(encoding="utf-8")

    cache_key = segment_cache_key(text="Xin chào", voice_name=_voice(), provider_speed=1)
    profile["steps"] = 32
    omnivoice_api.sync_profiles()
    assert segment_cache_key(text="Xin chào", voice_name=_voice(), provider_speed=1) != cache_key


@pytest.mark.parametrize("url", ["", "file:///tmp", "ftp://localhost", "http://a@localhost",
                                  "http://localhost/api", "https://localhost?token=x", "http://localhost:65536"])
def test_rejects_invalid_studio_addresses(url):
    with pytest.raises(ValueError):
        omnivoice_api.normalize_studio_url(url)


def test_profile_sync_reports_redirect_instead_of_following_it(cache, monkeypatch):
    request = Mock(return_value=Mock(status_code=302, headers={"Location": "/login"}))
    monkeypatch.setattr(omnivoice_api.requests.Session, "request", request)
    with pytest.raises(RuntimeError, match="direct OmniVoice Studio API address"):
        omnivoice_api.sync_profiles()
    assert request.call_args.kwargs["allow_redirects"] is False
    assert not cache.exists()


def test_profile_refresh_and_cache_are_isolated_by_address(tmp_path, monkeypatch):
    original = omnivoice_api.BASE_URL
    other = "http://localhost:8081"
    monkeypatch.setattr(omnivoice_api, "join_root", lambda *parts: str(tmp_path.joinpath(*parts)))
    profiles = {
        original: [{"id": "prof_1", "name": "Original", "lang": "Vietnamese"}],
        other: [{"id": "prof_1", "name": "Separate Studio", "lang": "Vietnamese"}],
    }

    def response(method, path, *, base_url, timeout):
        assert (method, path) == ("GET", "/api/profiles")
        if base_url not in profiles:
            raise RuntimeError("Studio unreachable")
        return Mock(json=Mock(return_value={"profiles": profiles[base_url]}))

    monkeypatch.setattr(omnivoice_api, "_request", response)
    monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, original)
    omnivoice_api.sync_profiles()
    first_key = segment_cache_key(text="Xin chào", voice_name=_voice(), provider_speed=1)
    omnivoice_api.sync_profiles("http://LOCALHOST:8081/")
    assert [row["name"] for row in omnivoice_api.cached_profiles()] == ["Original"]
    monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, other)
    assert first_key != segment_cache_key(text="Xin chào", voice_name=_voice(), provider_speed=1)
    profiles[other].append({"id": "prof_2", "name": "New", "lang": "English"})
    assert [row["name"] for row in omnivoice_api.sync_profiles()] == ["Separate Studio", "New"]
    with pytest.raises(RuntimeError, match="unreachable"):
        omnivoice_api.sync_profiles("https://localhost:8082")
    assert [row["name"] for row in omnivoice_api.cached_profiles()] == ["Separate Studio", "New"]
    profiles[other] = []
    assert omnivoice_api.sync_profiles() == omnivoice_api.cached_profiles() == []
    assert [row["name"] for row in omnivoice_api.cached_profiles(original)] == ["Original"]


@pytest.mark.parametrize("job_url", [None, "http://localhost:8081"])
def test_queue_worker_uses_job_studio_address(tmp_path, monkeypatch, job_url):
    import queue_worker

    config = {"omnivoice_studio_url": job_url} if job_url else {}
    job_path = tmp_path / "job.json"
    result = tmp_path / "result.json"
    job_path.write_text(json.dumps({
        "workspace": str(tmp_path), "video": "video.mp4", "config": config, "result_file": str(result),
    }), encoding="utf-8")
    monkeypatch.setenv("CAPCAP_QUEUE_JOB_FILE", str(job_path))
    monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, "http://localhost:8082")
    monkeypatch.setattr(queue_worker, "run_job", lambda *args, **kwargs: {"studio": omnivoice_api.studio_url()})
    queue_worker.main()
    assert json.loads(result.read_text(encoding="utf-8"))["studio"] == (job_url or omnivoice_api.BASE_URL)


def test_studio_picker_refreshes_and_marks_unavailable_profiles(tmp_path, monkeypatch):
    if str(ROOT / "ui") not in sys.path:
        monkeypatch.syspath_prepend(str(ROOT / "ui"))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, omnivoice_api.BASE_URL)
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from ui import main_window
    from utils.performance_config import capture
    from utils.settings_utils import restore_omnivoice_studio_url

    app = QApplication.instance() or QApplication([])
    app._capcap_test_mode = True
    settings_path = str(tmp_path / "settings.ini")
    settings = QSettings(settings_path, QSettings.Format.IniFormat)
    monkeypatch.setattr(main_window, "QSettings", lambda *_: settings)
    monkeypatch.setattr(main_window, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(omnivoice_api, "join_root", lambda *parts: str(tmp_path.joinpath(*parts)))
    original = {"id": "prof_1", "name": "Existing profile", "lang": "Vietnamese"}
    other_language = {"id": "prof_en", "name": "English profile", "lang": "English"}
    rows = [original]
    studio = "http://localhost:8081"

    def fetch(method, path, *, base_url, timeout):
        assert (method, path) == ("GET", "/api/profiles")
        if base_url != studio:
            raise RuntimeError("Studio unreachable")
        return Mock(json=Mock(return_value={"profiles": rows}))

    monkeypatch.setattr(omnivoice_api, "_request", fetch)
    gui = main_window.VideoTranslatorGUI()

    def load():
        gui.sync_omnivoice_api_profiles()
        deadline = time.monotonic() + 5
        while gui._omnivoice_api_sync_worker is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert gui._omnivoice_api_sync_worker is None
        app.processEvents()

    try:
        engine = gui.voice_engine_combo
        gender = gui.voice_gender_combo.currentIndex()
        engine.setCurrentIndex(engine.findData("omnivoice_api"))
        assert gui.voice_gender_combo.isHidden() and gui.voice_gender_label.isHidden()
        gui.omnivoice_studio_url_edit.setText(studio)
        load()
        assert gui.get_active_voice_name() == _voice()
        assert studio in gui.omnivoice_api_status_label.text()
        settings.sync()
        assert restore_omnivoice_studio_url(QSettings(settings_path, QSettings.Format.IniFormat)) == studio
        rows.extend([{"id": "prof_2", "name": "Another profile", "lang": "Vietnamese"}, other_language])
        load()
        assert gui.get_active_voice_name() == _voice()
        assert gui.free_voice_combo.findData("omnivoice_api:prof_2") >= 0
        disabled = gui.free_voice_combo.findData("omnivoice_api:prof_en")
        assert disabled >= 0 and not gui.free_voice_combo.model().item(disabled).isEnabled()
        gui.set_voice_combo_value(gui.free_voice_combo, "omnivoice_api:prof_en")
        assert gui.get_active_voice_name() == _voice()
        gui.omnivoice_studio_url_edit.setText("http://localhost:8082")
        load()
        assert omnivoice_api.studio_url() == studio
        assert gui.get_active_voice_name() == _voice()
        assert "Studio unreachable" in gui.omnivoice_api_status_label.text()
        profile = capture(gui)
        assert profile["omnivoice_studio_url"] == studio
        assert "omnivoice_studio_url_edit" not in profile["controls"]
        rows[:] = [other_language]
        gui.omnivoice_studio_url_edit.setText(studio)
        load()
        assert gui.free_voice_combo.count() == 1
        assert gui.free_voice_combo.currentIndex() == -1
        assert not gui.get_active_voice_name()
        assert not gui.preview_voice_btn.isEnabled()
        assert not gui._generate_tts_action.isEnabled()
        engine.setCurrentIndex(engine.findData("piper"))
        assert not gui.voice_gender_combo.isHidden()
        assert gui.voice_gender_combo.currentIndex() == gender
    finally:
        gui._terminate_workers(close_media=True)
        gui.hide()
        gui.deleteLater()
        app.processEvents()


def test_engine_downloads_generated_wav_and_reuses_workflow_cache(cache, tmp_path, monkeypatch):
    request = Mock(side_effect=[
        Mock(json=Mock(return_value={
            "status": "success", "filename": "clip sample.wav",
            "file_path": "C:/Studio/outputs/clip.wav", "audio_url": "http://other.example/ignored.wav",
        })),
        Mock(content=_sample()),
    ])
    monkeypatch.setattr(omnivoice_api, "_request", request)
    workflow = VoiceWorkflow(str(tmp_path))
    opts = dict(segments=[{"start": 0, "end": 1, "text": "Xin chào"}],
                tmp_dir=str(tmp_path), voice_name=_voice(), language_code="vi")
    result = workflow._synthesize_segment_wavs(**opts)
    assert workflow._synthesize_segment_wavs(**opts) == result
    assert request.call_count == 2
    assert request.call_args_list[0].args == ("POST", "/api/tts/by-profile")
    assert request.call_args_list[0].kwargs["json"] == {
        "profile": "prof_1", "text": "Xin chào", "speed": 1.0, "remove_silence": False,
    }
    assert request.call_args_list[1].args == ("GET", "/api/audio/clip%20sample.wav")
    with wave.open(result[0], "rb") as audio:
        assert (audio.getnchannels(), audio.getframerate(), audio.getnframes()) == (1, 16000, 4000)


def test_invalid_audio_does_not_replace_existing_output(cache, tmp_path, monkeypatch):
    path = tmp_path / "output.wav"
    path.write_bytes(b"original")
    request = Mock(side_effect=[
        Mock(json=Mock(return_value={"status": "success", "filename": "clip.wav"})),
        Mock(content=b"<html>Studio error</html>"),
    ])
    monkeypatch.setattr(omnivoice_api, "_request", request)
    with pytest.raises(RuntimeError, match="invalid WAV"):
        EngineRuntime().synthesize_segment(text="Xin chào", wav_path=str(path), voice=_voice())
    assert path.read_bytes() == b"original"


@pytest.mark.parametrize("metadata", [
    {"audio_url": "/api/audio/clip%20sample.wav"},
    {"audio_url": "http://127.0.0.1:8080/api/audio/clip%20sample.wav"},
    {"file_1_original": "clip sample.wav"},
    {"audio_url": "http://example.com/api/audio/other.wav", "filename": "clip sample.wav"},
])
def test_synthesis_handles_studio_responses_without_filename(cache, tmp_path, monkeypatch, metadata):
    request = Mock(side_effect=[
        Mock(json=Mock(return_value={"status": "success", **metadata})),
        Mock(content=_sample()),
    ])
    monkeypatch.setattr(omnivoice_api, "_request", request)
    wav = tmp_path / "output.wav"
    omnivoice_api.synthesize_profile("Xin chào", wav, _voice())
    assert request.call_args_list[1].args == ("GET", "/api/audio/clip%20sample.wav")
    with wave.open(str(wav), "rb") as audio:
        assert (audio.getnchannels(), audio.getframerate()) == (1, 16000)


@pytest.mark.parametrize("url", ["//example.com/api/audio/file.wav", "/api/audio/..%2Ffile.wav"])
def test_synthesis_rejects_audio_urls_outside_download_route(cache, tmp_path, monkeypatch, url):
    request = Mock(return_value=Mock(json=Mock(return_value={"status": "success", "audio_url": url})))
    monkeypatch.setattr(omnivoice_api, "_request", request)
    with pytest.raises(RuntimeError, match="valid WAV download path"):
        omnivoice_api.synthesize_profile("Xin chào", tmp_path / "output.wav", _voice())
    request.assert_called_once()


def test_synthesis_keeps_one_address_for_submit_and_download(cache, tmp_path, monkeypatch):
    address = "http://localhost:8081"
    cache.write_text(json.dumps([dict(id=_voice(), provider=omnivoice_api.PROVIDER,
                                      provider_voice="prof_1", language="vi")]), encoding="utf-8")
    monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, address)

    def reply(method, path, *, base_url, **kwargs):
        assert base_url == address
        if method == "POST":
            monkeypatch.setenv(omnivoice_api.STUDIO_URL_ENV, "http://localhost:8082")
            return Mock(json=Mock(return_value={"status": "success", "filename": "clip.wav"}))
        return Mock(content=_sample())

    monkeypatch.setattr(omnivoice_api, "_request", reply)
    path = tmp_path / "output.wav"
    omnivoice_api.synthesize_profile("Xin chào", path, _voice())
    assert path.is_file()


def test_workflow_surfaces_studio_error_instead_of_saving_silence(cache, tmp_path, monkeypatch):
    request = Mock(side_effect=RuntimeError("Could not connect to OmniVoice Studio"))
    monkeypatch.setattr(omnivoice_api, "_request", request)
    workflow = VoiceWorkflow(str(tmp_path))
    with pytest.raises(RuntimeError, match="OmniVoice Studio failed at subtitle segment 1"):
        workflow._synthesize_segment_wavs(
            segments=[{"start": 0, "end": 1, "text": "Xin chào"},
                      {"start": 1, "end": 2, "text": "Tạm biệt"}],
            tmp_dir=str(tmp_path), voice_name=_voice(), language_code="vi",
        )
    request.assert_called_once()
    assert not list(tmp_path.glob("*.wav"))
