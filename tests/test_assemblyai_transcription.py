from io import StringIO
import json
from pathlib import Path
import sys
from unittest.mock import Mock, patch
import wave

import pytest
from PySide6.QtCore import QSettings

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "app", ROOT / "ui"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from engines import assemblyai_adapter as assemblyai
from queue_worker import run_job
from services.engine_runtime import EngineRuntime
from services.processing_queue import ProcessingQueue
from services.project_service import ProjectService
from utils.settings_utils import restore_assemblyai_key, save_assemblyai_key
from worker_adapters import processing_workers
from worker_adapters import queue_workers
from workflows.prepare_workflow import PrepareWorkflow


def response(payload, status=200, headers=None):
    return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=payload))


def word(text, start, end):
    return {"text": text, "start": start, "end": end}


def mock_session(monkeypatch, responses, *, key="fake-test-key"):
    monkeypatch.setenv(assemblyai.DESKTOP_KEY_ENV, key)
    pending = iter(responses)

    def reply(*args, **kwargs):
        result = next(pending)
        return result(*args, **kwargs) if callable(result) and not isinstance(result, Mock) else result

    request = Mock(side_effect=reply)
    session = Mock(headers={}, request=request)
    monkeypatch.setattr(assemblyai.requests, "Session", Mock(
        return_value=Mock(__enter__=Mock(return_value=session), __exit__=Mock(return_value=False)),
    ))
    sleep = Mock()
    monkeypatch.setattr(assemblyai.time, "sleep", sleep)
    return session, sleep


@pytest.mark.parametrize("language", ["auto", "vi"])
def test_upload_submit_poll_and_normalize(tmp_path, monkeypatch, language):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    words = [word("Xin", 250, 500), word("chào.", 540, 800)]

    def accept_upload(method, url, *, data, **kwargs):
        assert data.read() == b"audio"
        return response({"upload_url": "https://cdn.assemblyai.com/upload/example"})

    session, sleep = mock_session(monkeypatch, [
        accept_upload,
        response({"id": "job-1", "status": "queued"}),
        response({}, 429, {"Retry-After": "7"}),
        response({"status": "processing"}),
        response({"status": "completed", "text": "Xin chào.", "words": words}),
        response({"sentences": [dict(word("Xin chào.", 250, 800), words=words)]}),
    ])
    progress = Mock()
    rows = assemblyai.AssemblyAIAdapter().transcribe(audio, language=language, on_progress=progress)
    assert session.headers["Authorization"] == "fake-test-key"
    calls = session.request.call_args_list
    assert [call.args for call in calls] == [
        ("POST", assemblyai.API_ROOT + "/upload"),
        ("POST", assemblyai.API_ROOT + "/transcript"),
        *[("GET", assemblyai.API_ROOT + "/transcript/job-1")] * 3,
        ("GET", assemblyai.API_ROOT + "/transcript/job-1/sentences"),
    ]
    options = calls[1].kwargs["json"]
    assert "speaker_labels" not in options
    assert options["speech_models"] == ["assemblyai-stt-3-7", "universal-2"]
    assert options.get("language_detection") == (True if language == "auto" else None)
    assert options.get("language_code") == ("vi" if language == "vi" else None)
    assert sleep.call_args_list[1].args == (7,)
    assert rows == [dict(word("Xin chào.", 0.25, 0.8), words=[
        word("Xin", 0.25, 0.5), word("chào.", 0.54, 0.8),
    ])]
    assert [call.args[0] for call in progress.call_args_list] == [5, 25, 50, 90, 100]


@pytest.mark.parametrize("has_utterances", [True, False])
def test_speaker_labels_use_the_transcription_job(tmp_path, monkeypatch, has_utterances):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    words = [word("Hello.", 250, 500), word("Hi.", 550, 800), word("Thanks.", 900, 1200)]
    utterances = [dict(row, speaker=speaker, words=[row]) for row, speaker in zip(words, ("B", "A", "B"))]
    replies = [
        response({"upload_url": "https://cdn.assemblyai.com/upload/example"}),
        response({"id": "job-1", "status": "queued"}),
        response({"status": "completed", "words": words, "utterances": utterances if has_utterances else []}),
    ]
    if not has_utterances:
        replies.append(response({"sentences": []}))
    session, _ = mock_session(monkeypatch, replies)
    on_turns = Mock()
    cues = assemblyai.AssemblyAIAdapter().transcribe(audio, speaker_labels=True, on_speaker_turns=on_turns)
    calls = session.request.call_args_list
    assert [call.args[1].rsplit("/", 1)[-1] for call in calls if call.args[0] == "POST"] == ["upload", "transcript"]
    assert calls[1].kwargs["json"]["speaker_labels"] is True
    assert [cue["text"] for cue in cues] == [row["text"] for row in words]
    if has_utterances:
        expected_labels = ["SPEAKER_00", "SPEAKER_01", "SPEAKER_00"]
        assert [cue["speaker"] for cue in cues] == expected_labels
        on_turns.assert_called_once_with([
            dict(start=cue["start"], end=cue["end"], speaker=speaker) for cue, speaker in zip(cues, expected_labels)
        ])
    else:
        assert all("speaker" not in cue for cue in cues)
        on_turns.assert_not_called()


def test_incomplete_sentences_fall_back_to_words_with_chinese_spacing():
    words = [word("你好", 0, 350), word("，", 350, 360), word("世界。", 370, 900),
             word("再见！", 1800, 2100)]
    cues = assemblyai.normalize_transcript(
        {"words": words}, [dict(word("你好，世界。", 0, 900), words=words[:3])],
    )
    assert [(cue["text"], cue["start"], cue["end"]) for cue in cues] == [
        ("你好，世界。", 0.0, 0.9), ("再见！", 1.8, 2.1),
    ]


@pytest.mark.parametrize(("status", "message"), [(401, "denied"), (403, "denied"), (429, "rate limit")])
def test_upload_errors_are_sanitized_and_not_retried(tmp_path, monkeypatch, status, message):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    session, _ = mock_session(monkeypatch, [response({"error": "fake-test-key"}, status)])
    with pytest.raises(assemblyai.AssemblyAIError, match=message) as error:
        assemblyai.AssemblyAIAdapter().transcribe(audio)
    assert "fake-test-key" not in str(error.value)
    session.request.assert_called_once()


def test_missing_key_empty_audio_and_poll_deadline(tmp_path, monkeypatch):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    session, _ = mock_session(monkeypatch, [], key="")
    with pytest.raises(assemblyai.AssemblyAIError, match="Settings"):
        assemblyai.AssemblyAIAdapter().transcribe(audio)
    session.request.assert_not_called()

    upload = response({"upload_url": "https://cdn.assemblyai.com/upload/example"})
    mock_session(monkeypatch, [upload, response({"id": "job", "status": "completed"})])
    with pytest.raises(assemblyai.AssemblyAIError, match="did not detect any speech"):
        assemblyai.AssemblyAIAdapter().transcribe(audio)

    session, _ = mock_session(monkeypatch, [upload, response({"id": "job", "status": "queued"})])
    monkeypatch.setattr(assemblyai, "POLL_TIMEOUT", 0)
    with pytest.raises(assemblyai.AssemblyAIError, match="timed out"):
        assemblyai.AssemblyAIAdapter().transcribe(audio)
    assert session.request.call_count == 2


def test_saved_key_overrides_environment_and_can_be_cleared(tmp_path, monkeypatch):
    monkeypatch.setenv(assemblyai.API_KEY_ENV, "env-key")
    monkeypatch.delenv(assemblyai.DESKTOP_KEY_ENV, raising=False)
    path = str(tmp_path / "settings.ini")
    settings = QSettings(path, QSettings.Format.IniFormat)
    restore_assemblyai_key(settings)
    assert assemblyai.api_key() == "env-key"
    save_assemblyai_key(settings, " user-key ")
    settings.sync()
    restore_assemblyai_key(QSettings(path, QSettings.Format.IniFormat))
    assert assemblyai.api_key() == "user-key"
    save_assemblyai_key(settings, "")
    settings.sync()
    restore_assemblyai_key(QSettings(path, QSettings.Format.IniFormat))
    assert assemblyai.api_key() == ""


def test_queue_passes_key_in_process_environment_only(tmp_path, monkeypatch):
    video = tmp_path / "sample.mp4"
    video.touch()
    projects = ProjectService(str(tmp_path))
    state = projects.ensure_project(str(video))
    state.set_setting("ui_work_mode", "performance")
    state.set_setting("processing_profile", {"prepare": {"transcription_engine": "assemblyai"}})
    projects.save_project(state)
    store = ProcessingQueue(str(tmp_path))
    store.add([str(video)])
    key = "test-assemblyai-credential"
    monkeypatch.setenv(assemblyai.DESKTOP_KEY_ENV, key)
    child = Mock(stdout=StringIO("Stub worker exited.\n"), poll=Mock(return_value=1), wait=Mock(return_value=1))
    popen = Mock(return_value=child)
    monkeypatch.setattr(queue_workers.subprocess, "Popen", popen)
    queue_workers.QueueRunner(tmp_path, store).run()
    child_env = popen.call_args.kwargs["env"]
    assert child_env[assemblyai.DESKTOP_KEY_ENV] == key
    spec = Path(child_env["CAPCAP_QUEUE_JOB_FILE"])
    assert json.loads(spec.read_text(encoding="utf-8"))["config"]["prepare"]["transcription_engine"] == "assemblyai"
    assert key not in spec.read_text(encoding="utf-8")
    assert key not in spec.with_suffix(".log").read_text(encoding="utf-8")


def test_local_worker_env_reload_preserves_saved_key(tmp_path, monkeypatch):
    import remote_api_server

    (tmp_path / ".env").write_text("ASSEMBLYAI_API_KEY=env-key\n", encoding="utf-8")
    monkeypatch.setattr(remote_api_server, "WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv(assemblyai.API_KEY_ENV, "old-env-key")
    monkeypatch.setenv(assemblyai.DESKTOP_KEY_ENV, "user-key")
    remote_api_server._reload_env()
    assert assemblyai.api_key() == "user-key"
    monkeypatch.setenv(assemblyai.DESKTOP_KEY_ENV, "")
    remote_api_server._reload_env()
    assert assemblyai.api_key() == ""


def test_settings_dialog_saves_masked_key_only_on_accept(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QMessageBox, QWidget
    from ui.views.model_settings_dialog import show_model_settings_dialog
    from widgets import VideoView

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(QMessageBox, "information", Mock())
    monkeypatch.delenv(assemblyai.API_KEY_ENV, raising=False)
    monkeypatch.delenv(assemblyai.DESKTOP_KEY_ENV, raising=False)
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.video_view = VideoView(host)
    host.settings = QSettings(str(tmp_path / "assemblyai.ini"), QSettings.Format.IniFormat)
    host.get_transcription_engine = lambda: "sensevoice"
    host.get_whisper_model_name = lambda: "base"
    host.selected_voice_engine = "piper"
    host.selected_whisper_model_name = "base"
    for method in ("log", "open_resource_manager_dialog", "load_voice_preview_catalog",
                   "set_project_transcription_engine", "save_user_settings", "_update_ocr_overlay"):
        setattr(host, method, Mock())

    def edit_key(dialog, value, result):
        engine = dialog.findChild(QComboBox, "transcription_engine_combo")
        engine.setCurrentIndex(engine.findData("assemblyai"))
        key = dialog.findChild(QLineEdit, "assemblyai_api_key_edit")
        assert key.echoMode() == QLineEdit.EchoMode.Password
        assert not key.parentWidget().isHidden()
        key.setText(value)
        return result

    monkeypatch.setattr(QDialog, "exec", lambda dialog: edit_key(dialog, "unsaved-key", QDialog.Rejected))
    show_model_settings_dialog(host, remote_mode=False)
    assert assemblyai.api_key() == ""
    monkeypatch.setattr(QDialog, "exec", lambda dialog: edit_key(dialog, "test-saved-key", QDialog.Accepted))
    show_model_settings_dialog(host, remote_mode=False)
    assert assemblyai.api_key() == "test-saved-key"
    host.set_project_transcription_engine.assert_called_once_with("assemblyai")
    assert "test-saved-key" not in (tmp_path / ".env").read_text(encoding="utf-8")
    host.deleteLater()
    app.processEvents()


def test_transcript_cache_and_queue_export_reuse(tmp_path, monkeypatch):
    video = tmp_path / "sample.mp4"
    video.touch()
    source_words = [word("Xin", 0.25, 0.5), word("chào.", 0.54, 0.8)]
    transcribe = Mock(return_value=[dict(word("Xin chào.", 0.25, 0.8), words=source_words)])

    def extract(_source, output):
        with wave.open(output, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\0" * 64000)
        return True

    def export(_workflow, *, output_path, **kwargs):
        Path(output_path).touch()
        return output_path

    monkeypatch.setenv(assemblyai.DESKTOP_KEY_ENV, "fake-test-key")
    monkeypatch.setattr(EngineRuntime, "extract_audio", staticmethod(extract))
    monkeypatch.setattr(EngineRuntime, "get_video_duration", lambda *_: 2.0)
    monkeypatch.setattr(EngineRuntime, "transcribe_audio_assemblyai", transcribe)
    monkeypatch.setattr(EngineRuntime, "translate_segments", Mock(side_effect=AssertionError("unexpected translation")))
    monkeypatch.setattr(PrepareWorkflow, "_prepare_asr_working_audio", lambda self, audio, state: audio)
    from services.resource_download_service import ResourceDownloadService
    from workflows.export_workflow import ExportWorkflow

    monkeypatch.setattr(ResourceDownloadService, "validate_pipeline_runtime", lambda self: [])
    monkeypatch.setattr(ExportWorkflow, "run", export)
    profile = {"prepare": dict(mode="subtitle", skip_translation=True, transcription_engine="assemblyai",
                               source_language="vi"), "export": {}}
    job = run_job(str(tmp_path), str(video), profile, task="process")
    service = ProjectService(str(tmp_path))
    state = service.load_project(job["project"])
    assert state.settings["transcription_engine"] == "assemblyai"
    assert state.steps["translate_raw"] == "skipped"
    original = Path(state.artifacts["subtitle_original_srt"])
    assert "Xin chào." in original.read_text(encoding="utf-8")
    assert service.load_segment_artifact(state, "transcript_segments")[0].metadata["words"] == source_words
    assert "fake-test-key" not in json.dumps(state.to_dict())
    assert run_job(str(tmp_path), str(video), profile, task="export")["status"] == "completed"
    run_job(str(tmp_path), str(video), profile, task="process")
    transcribe.assert_called_once()
    workflow = PrepareWorkflow(str(tmp_path))
    progress = Mock()
    prepare_options = dict(
        profile["prepare"], force_transcription=True, transcript_only=True, speaker_diarization=True,
        step_callback=progress,
        subtitle_presentation={"mode": "bilingual", "source": "translate", "language": "en"},
    )
    state = workflow.run(str(video), **prepare_options)
    assert transcribe.call_count == 2
    assert state.steps["transcribe"] == "done"
    assert state.steps["diarize"] == "failed"
    assert state.settings["speaker_diarization_enabled"] is True
    progress.assert_any_call(
        "diarization", "AssemblyAI returned a transcript without speaker labels.", 100,
    )
    unlabeled_signature = state.settings["transcription_signature"]
    turns = [{"start": 0.25, "end": 0.8, "speaker": "SPEAKER_00"}]

    def transcribe_with_labels(*args, speaker_labels, on_speaker_turns, **kwargs):
        assert speaker_labels
        on_speaker_turns(turns)
        return [dict(transcribe.return_value[0], speaker="SPEAKER_00")]

    transcribe.side_effect = transcribe_with_labels
    state = workflow.run(str(video), **prepare_options)
    assert state.steps["diarize"] == "done"
    assert state.settings["transcription_signature"] == unlabeled_signature
    queue_profile = {**profile, "prepare": dict(profile["prepare"], speaker_diarization=True)}
    run_job(str(tmp_path), str(video), queue_profile, task="process")
    assert transcribe.call_count == 3
    reopened = service.load_project(job["project"])
    assert service.load_json_artifact(reopened, "speaker_diarization") == turns
    assert service.load_segment_artifact(reopened, "transcript_segments")[0].metadata["speaker"] == "SPEAKER_00"
    assert service.build_assemblyai_transcription_signature(
        reopened.artifacts["extracted_audio"], source_language="vi", audio_handling_mode="fast",
    ) != unlabeled_signature
    previous_srt = original.read_bytes()
    transcribe.side_effect = assemblyai.AssemblyAIError("test cloud failure")
    with pytest.raises(assemblyai.AssemblyAIError, match="test cloud failure"):
        workflow.run(str(video), **prepare_options)
    assert service.load_project(job["project"]).steps["transcribe"] == "failed"
    assert original.read_bytes() == previous_srt


def test_direct_and_range_workers_return_word_timing(monkeypatch):
    def transcribe(*args, **kwargs):
        cue = dict(word("Xin", 0.25, 0.8), words=[word("Xin", 0.25, 0.8)])
        if kwargs.get("speaker_labels"):
            cue["speaker"] = "SPEAKER_00"
            kwargs["on_speaker_turns"]([dict(start=0.25, end=0.8, speaker="SPEAKER_00")])
        return [cue]

    engine = Mock(transcribe_audio_assemblyai=Mock(side_effect=transcribe))
    monkeypatch.setattr(processing_workers, "EngineRuntime", lambda: engine)
    with patch.object(processing_workers.subprocess, "run") as extract:
        direct = processing_workers.TranscriptionWorker(
            "audio.wav", "", "vi", engine_name="assemblyai", speaker_labels=True,
        )
        direct_result = Mock()
        direct.finished.connect(direct_result)
        direct.run()
        assert direct_result.call_args.args[0][0]["start"] == 0.25
        assert direct_result.call_args.args[0][0]["speaker"] == "SPEAKER_00"
        assert direct.speaker_turns == [dict(start=0.25, end=0.8, speaker="SPEAKER_00")]

        selected = processing_workers.AlternateRangeTranscriptionWorker(
            "video.mp4", 12, 14, "assemblyai", language="vi",
        )
        range_result = Mock()
        selected.completed.connect(range_result)
        selected.run()
        assert range_result.call_args.args == ([
            dict(word("Xin", 12.25, 12.8), words=[word("Xin", 12.25, 12.8)]),
        ], "")
    extraction_args = extract.call_args.args[0]
    assert extraction_args[extraction_args.index("-ss") + 1] == "12.0"
    assert extraction_args[extraction_args.index("-t") + 1] == "2.0"
    assert not Path(extraction_args[-1]).exists()
