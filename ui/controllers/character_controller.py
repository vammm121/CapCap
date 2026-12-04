from copy import deepcopy

from PySide6.QtCore import QObject, QThread, Signal, Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from i18n import t
from services.character_workspace import analyze_characters, cue_key, load_workspace, save_workspace, speaker_of, with_speakers
from services.project_service import ProjectService
from widgets.translation_progress_dialog import TranslationProgressDialog


class CharacterAnalysisWorker(QThread):
    progress = Signal(str, int, int)
    completed = Signal(object, object, str)

    def __init__(self, cues, source_lang, target_lang, provider, parent):
        super().__init__(parent)
        self.cues = deepcopy(cues)
        self.source_lang, self.target_lang, self.provider = source_lang, target_lang, provider

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            data = analyze_characters(
                self.cues, self.source_lang, self.target_lang, self.provider,
                self.progress.emit, self.isInterruptionRequested,
            )
            self.completed.emit(data, self.cues, "")
        except Exception as exc:
            self.completed.emit(None, self.cues, str(exc))


class CharacterController(QObject):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.busy = False
        self.dialog = None
        self.loaded_root = None

    def build_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.gui.speaker_diarization_cb = QCheckBox(t("Speaker detection"))
        self.gui.speaker_diarization_cb.setChecked(False)
        self.gui.character_context_cb = QCheckBox(t("Context & addressing analysis"))
        self.gui.character_context_cb.setChecked(False)
        for control in (self.gui.speaker_diarization_cb, self.gui.character_context_cb):
            control.toggled.connect(self.options_changed)
            layout.addWidget(control)
        self.prerequisite_hint = QLabel(t("Create or import a transcript first."))
        self.prerequisite_hint.setObjectName("helperLabel")
        self.prerequisite_hint.setWordWrap(True)
        layout.addWidget(self.prerequisite_hint)
        self.run_button = QPushButton(t("Analyze"))
        self.run_button.clicked.connect(self.run)
        layout.addWidget(self.run_button)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.open_button = QPushButton(t("Review & edit"))
        self.open_button.clicked.connect(self.open_editor)
        layout.addWidget(self.open_button)
        layout.addStretch()
        self.refresh()
        return panel

    def root(self):
        state = getattr(self.gui, "current_project_state", None)
        return str(getattr(state, "project_root", "") or "")

    def workspace(self):
        return load_workspace(self.root()) if self.root() else {"profiles": {}, "context": "", "stale": False}

    def transcript_ready(self):
        return any(str(cue.get("original_text") or cue.get("text") or "").strip()
                   for cue in getattr(self.gui, "current_segments", None) or [])

    def processing_running(self):
        for name in ("prepare_workflow_thread", "translation_thread", "voice_thread", "_secondary_subtitle_worker"):
            worker = getattr(self.gui, name, None)
            if isinstance(worker, QThread) and worker.isRunning():
                return True
        return False

    def refresh(self, *_):
        if not hasattr(self, "summary"):
            return
        cues = getattr(self.gui, "current_segments", None) or []
        root = self.root()
        if root != self.loaded_root:
            self.loaded_root = root
            state = getattr(self.gui, "current_project_state", None)
            options = state.settings.get("character_analysis_options", {}) if state else {}
            for control, key, default in (
                (self.gui.speaker_diarization_cb, "speakers", False),
                (self.gui.character_context_cb, "context", False),
            ):
                control.blockSignals(True)
                control.setChecked(bool(options.get(key, default)))
                control.blockSignals(False)
        data = with_speakers(self.workspace(), cues)
        profiles = data["profiles"]
        text = t("{count} characters", count=len(profiles))
        if profiles:
            text += "\n" + "\n".join(
                f"● {p.get('name') or s}" + (f" — {p['role']}" if p.get("role") else "")
                for s, p in profiles.items()
            )
        context = data.get("context", "")
        from services.character_workspace import load_context_revisions
        revisions = load_context_revisions(root, cues) if root else {}
        if revisions:
            text += '\n' + t('Context version: {version}; updates to review: {count}; dialogue to check: {affected}',
                             version=revisions.get('version', 0), count=len(revisions.get('review', [])),
                             affected=len(revisions.get('affected_cues', [])))
        text += "\n\n" + (context[:500] if context else t("Context has not been analyzed."))
        if data.get("stale"):
            text += "\n" + t("Context & addressing rules need review after speaker changes.")
        state = getattr(self.gui, "current_project_state", None)
        if state and (state.settings.get("character_translation_dirty_cues") or state.settings.get("character_voice_dirty_cues")):
            text += "\n" + t("Some dialogue needs translation or voice regeneration.")
        if self.summary.text() != text:
            self.summary.setText(text)
        ready = not self.busy and not self.processing_running()
        has_transcript = self.transcript_ready()
        assemblyai = self.gui.get_transcription_engine() == "assemblyai"
        reason = "" if has_transcript else t("Create or import a transcript first.")
        hint = reason
        if not hint and not any(speaker_of(cue) for cue in cues):
            hint = self.speaker_detection_hint(assemblyai)
        self.prerequisite_hint.setText(hint)
        self.prerequisite_hint.setVisible(bool(hint))
        self.run_button.setToolTip(reason)
        self.open_button.setToolTip(reason)
        self.run_button.setEnabled(ready and bool(root) and has_transcript and self.gui.character_context_cb.isChecked())
        self.open_button.setEnabled(ready and bool(root) and has_transcript)
        self.gui.speaker_diarization_cb.setEnabled(not self.busy and assemblyai)
        self.gui.speaker_diarization_cb.setToolTip(self.speaker_detection_hint(assemblyai))
        self.gui.character_context_cb.setEnabled(not self.busy)

    def options_changed(self, *_):
        state = getattr(self.gui, "current_project_state", None)
        if state is not None:
            state.set_setting("character_analysis_options", {
                "speakers": self.gui.speaker_diarization_cb.isChecked(),
                "context": self.gui.character_context_cb.isChecked(),
            })
            self.gui.project_service.save_project(state)
        self.refresh()

    def labels_changed(self):
        if not self.root():
            return
        data = self.workspace()
        data["stale"] = bool(data.get("context"))
        data["edited"] = True
        data["speaker_overrides"] = {cue_key(cue): speaker_of(cue) for cue in self.gui.current_segments or []}
        save_workspace(self.root(), data)
        state = self.gui.current_project_state
        state.set_setting("translation_signature", "")
        state.set_setting("voice_signature", "")
        affected = list(range(len(self.gui.current_segments or [])))
        state.set_setting("character_translation_dirty_cues", affected)
        state.set_setting("character_voice_dirty_cues", affected)
        self.gui.project_service.save_project(state)
        self.refresh()

    @staticmethod
    def speaker_detection_hint(assemblyai):
        if assemblyai:
            return t("Enable speaker detection and create the AssemblyAI transcript again to add speaker labels.")
        return t("Select AssemblyAI as the transcription engine to detect speakers when creating a transcript.")

    def run(self, _checked=False, *, context=None):
        if self.busy:
            return
        state = self.gui.ensure_current_project()
        if state is None:
            return
        cues = self.gui.current_segments or []
        context = self.gui.character_context_cb.isChecked() if context is None else context
        if not context:
            return
        if not self.transcript_ready():
            QMessageBox.information(self.gui, t("Characters & context"), t("Create or import a transcript first."))
            return
        workspace = self.workspace()
        if workspace.get("context"):
            if QMessageBox.question(self.gui, t("Analyze again"), t("Replace existing analysis and manual corrections for the selected tasks?")) != QMessageBox.Yes:
                return
        if self.processing_running():
            QMessageBox.information(self.gui, t("Characters & context"), t("Wait for the current workflow to finish."))
            return
        root = self.root()
        self.busy = True
        self.refresh()
        progress = TranslationProgressDialog(self.gui, video_task="characters")
        progress.canceled.connect(self.cancel)
        progress.show()
        self.dialog = progress
        provider = str(getattr(self.gui, "_last_translation_provider", "") or "")
        if provider in ("google", "bing"):
            provider = ""
        worker = CharacterAnalysisWorker(
            cues, self.gui.get_source_language_code(), self.gui.get_target_language_code(), provider, self.gui,
        )
        self.gui.character_analysis_thread = worker
        worker.progress.connect(self.progress)
        worker.completed.connect(lambda result, rows, error: self.finished(root, worker, result, rows, error))
        worker.finished.connect(lambda: self.worker_stopped(worker))
        worker.start()

    def progress(self, message, done, total):
        if self.dialog:
            self.dialog.set_status(t("Characters & context"), message)
            self.dialog.set_progress(done, total)

    def cancel(self):
        worker = getattr(self.gui, "character_analysis_thread", None)
        if worker:
            worker.requestInterruption()

    def finished(self, root, worker, result, cues, error):
        if self.dialog:
            self.dialog.canceled.disconnect(self.cancel)
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        if root != self.root() or worker.isInterruptionRequested():
            return
        if error and not result:
            QMessageBox.warning(self.gui, t("Characters & context"), error)
            return
        if not result:
            return
        overrides = self.workspace().get("speaker_overrides")
        if overrides:
            result["speaker_overrides"] = overrides
        self.busy = False
        self.save_editor(result, cues, self.gui._speaker_voice_assignments(), manual=False)

    def worker_stopped(self, worker):
        if worker is self.gui.character_analysis_thread:
            self.busy = False
            self.refresh()

    def open_editor(self):
        if not self.root():
            return
        if not self.transcript_ready():
            QMessageBox.information(self.gui, t("Characters & context"), t("Create or import a transcript first."))
            return
        if self.busy or self.processing_running():
            QMessageBox.information(self.gui, t("Characters & context"), t("Wait for the current workflow to finish."))
            return
        if hasattr(self.gui, "_preview_is_playing") and self.gui._preview_is_playing():
            self.gui.media_player.pause()
        from widgets.character_editor import CharacterEditor
        dialog = CharacterEditor(self)
        dialog.exec()
        dialog.player.stop()
        self.gui.highlight_timeline_speaker("")
        dialog.deleteLater()
        self.refresh()

    def save_editor(self, workspace, cues, assignments, *, manual=True):
        if not self.root():
            return False
        state = self.gui.current_project_state
        original = self.gui.current_segments or []
        if len(cues) != len(original):
            QMessageBox.warning(self.gui, t("Characters & context"), t("Transcript changed. Reopen the character editor."))
            return False
        changed = [i for i, cue in enumerate(cues) if speaker_of(cue) != speaker_of(original[i])]
        profile_changed = workspace != self.workspace()
        voice_changed = assignments != self.gui._speaker_voice_assignments()
        if manual and (changed or profile_changed or voice_changed):
            workspace["edited"] = True
            overrides = workspace.setdefault("speaker_overrides", {})
            for index in changed:
                overrides[cue_key(cues[index])] = speaker_of(cues[index])
        try:
            save_workspace(self.root(), workspace)
        except OSError as exc:
            QMessageBox.warning(self.gui, t("Characters & context"), str(exc))
            return False
        for i in changed:
            speaker = speaker_of(cues[i])
            self.gui.current_segments[i]["speaker"] = speaker
            self.gui.current_segments[i].setdefault("metadata", {})["speaker"] = speaker
        translated = self.gui.current_translated_segments or []
        if len(translated) == len(cues):
            for i in changed:
                translated[i]["speaker"] = speaker_of(cues[i])
                translated[i].setdefault("metadata", {})["speaker"] = speaker_of(cues[i])
        elif changed:
            from workflows.prepare_workflow import PrepareWorkflow
            turns = [{"start": cue["start"], "end": cue["end"], "speaker": speaker_of(cue)} for cue in cues]
            self.gui.current_translated_segments = PrepareWorkflow._apply_speaker_labels(translated, turns)
        for speaker, profile in workspace["profiles"].items():
            assignments.setdefault(speaker, {})["name"] = profile.get("name") or speaker
        state.set_setting("speaker_voice_assignments", deepcopy(assignments))
        if changed:
            self.gui._sync_segment_models_from_current_segments()
            self.gui.timeline.set_segments(self.gui.get_active_segments())
            self.gui._refresh_speaker_subtitle_colors_if_needed()
            self.gui.persist_current_timeline_project_data()
        if changed or profile_changed or voice_changed:
            state.set_setting("translation_signature", "")
            state.set_setting("voice_signature", "")
            affected = set(range(len(cues))) if profile_changed or voice_changed else set(changed)
            for key in ("character_translation_dirty_cues", "character_voice_dirty_cues"):
                state.set_setting(key, sorted(set(state.settings.get(key, [])) | affected))
            self.gui._voiceover_force_refresh = True
        self.gui.project_service.save_project(state)
        self.gui.refresh_ui_state()
        return True

    def translate_again(self, indexes=None):
        self.gui.current_project_state.set_setting("translation_signature", "")
        self.gui.project_service.save_project(self.gui.current_project_state)
        self.gui.subtitle_controller.run_translation(selected_indexes=indexes)

    def show_speaker_detection_help(self):
        hint = self.speaker_detection_hint(self.gui.get_transcription_engine() == "assemblyai")
        QMessageBox.information(self.gui, t("Characters & context"), hint)

    def rerun_context(self):
        self.run(context=True)
