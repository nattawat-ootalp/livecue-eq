"""The main window: wires the audio engine to the panels.

Threading model: the audio callback never touches Qt.  Instead a 30 fps
``QTimer`` polls plain engine attributes (meters, spectrum, remaining time,
device error) and pushes them into the widgets.  Discrete user actions flow the
other way through Qt signals into engine method calls.

Two operating modes:

* **Rehearse** — everything editable (reorder cues, both EQ layers, rename,
  change output device).
* **Show** — cue order, Room EQ, renaming and device selection are locked; only
  Track EQ stays live and GO/Stop work.  A yellow banner makes the mode obvious.
"""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..audio import devices
from ..audio.decoder import probe_duration
from ..audio.engine import AudioEngine
from ..model import appconfig
from ..model.session import Session
from . import theme
from .eq_panel import EqPanel
from .folder_picker import FolderPicker
from .queue_panel import QueuePanel
from .spectrum import spectrum_fft  # noqa: F401  (kept for parity/tools)
from .transport_bar import TransportBar

UI_INTERVAL_MS = 33          # ~30 fps polling
AUTOSAVE_MS = 2000           # debounce window for session autosave
ESC_HOLD_MS = 1000           # Esc must be held this long to stop


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("LiveCue EQ")
        self.setMinimumSize(1280, 720)

        self.engine = AudioEngine()
        self.session: Session | None = None
        self.folder: str | None = None
        self.rehearse = True
        self._shown_track_file: str | None = None
        self._devices: list = []

        self._stack = QStackedWidget()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._stack)

        # Page 0: folder picker.
        self.picker = FolderPicker()
        self.picker.folderSelected.connect(self.open_folder)
        self._stack.addWidget(self.picker)

        # Page 1: the show UI.
        self._stack.addWidget(self._build_show_page())

        # Timers.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(AUTOSAVE_MS)
        self._save_timer.timeout.connect(self._save_now)

        self._esc_timer = QTimer(self)
        self._esc_timer.setSingleShot(True)
        self._esc_timer.setInterval(ESC_HOLD_MS)
        self._esc_timer.timeout.connect(self._do_stop)

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(UI_INTERVAL_MS)
        self._ui_timer.timeout.connect(self._on_tick)

        self._install_shortcuts()

    # ==================================================================== #
    # show-page construction                                               #
    # ==================================================================== #
    def _build_show_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        layout.addWidget(self._build_header())

        self._banner = QLabel()
        self._banner.setVisible(False)
        self._banner.setWordWrap(True)
        self._banner.setContentsMargins(12, 8, 12, 8)
        layout.addWidget(self._banner)

        self.splitter = QSplitter(Qt.Horizontal)
        self.queue = QueuePanel()
        self.queue.orderChanged.connect(self._on_order_changed)
        self.queue.standbyRequested.connect(self._on_standby_requested)
        self.queue.displayNameEdited.connect(self._on_display_name_edited)
        self.eq = EqPanel()
        self.eq.roomGainsChanged.connect(self._on_room_gains)
        self.eq.roomEnabledChanged.connect(self._on_room_enabled)
        self.eq.trackBandsChanged.connect(self._on_track_bands)
        self.eq.spectrumSourceChanged.connect(self.engine.set_spectrum_source)
        self.eq.slotBypassChanged.connect(self.engine.set_slot_bypass)
        self.eq.presetApplied.connect(self._on_preset_applied)
        self.eq.presetSaveRequested.connect(self._on_preset_save)
        self.splitter.addWidget(self.queue)
        self.splitter.addWidget(self.eq)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([320, 960])
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        layout.addWidget(self.splitter, 1)

        self.transport = TransportBar()
        self.transport.goPressed.connect(self._fire_go)
        self.transport.stopPressed.connect(self._do_stop)
        layout.addWidget(self.transport)

        return page

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("Header")
        row = QHBoxLayout(header)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)

        self._folder_label = QLabel("—")
        self._folder_label.setProperty("heading", True)
        row.addWidget(self._folder_label)
        self._count_label = QLabel("")
        self._count_label.setProperty("muted", True)
        row.addWidget(self._count_label)
        row.addStretch(1)

        row.addWidget(QLabel("เอาต์พุต:"))
        self._device_combo = QComboBox()
        self._device_combo.setMinimumWidth(240)
        self._device_combo.activated.connect(self._on_device_changed)
        row.addWidget(self._device_combo)

        self._refresh_btn = QPushButton("⟳")
        self._refresh_btn.setToolTip("รีเฟรชรายการอุปกรณ์")
        self._refresh_btn.clicked.connect(self._refresh_devices)
        row.addWidget(self._refresh_btn)

        self._exclusive_chk = QCheckBox("โหมด exclusive")
        self._exclusive_chk.toggled.connect(self._on_exclusive_toggled)
        row.addWidget(self._exclusive_chk)

        self._mode_btn = QPushButton("🔓 โหมดซ้อม")
        self._mode_btn.setCheckable(True)
        self._mode_btn.clicked.connect(lambda: self._set_mode(not self.rehearse))
        row.addWidget(self._mode_btn)

        return header

    def _install_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_now)
        QShortcut(QKeySequence("Ctrl+L"), self,
                  activated=lambda: self._set_mode(not self.rehearse))

    # ==================================================================== #
    # opening a folder                                                     #
    # ==================================================================== #
    def open_folder(self, path: str) -> None:
        self.folder = path
        self.session = Session.load(path)
        self.session.reconcile()

        self.engine.set_track_bands_provider(self.session.track_bands)
        self.engine.set_room_gains(self.session.room_eq_gains)
        self.engine.set_room_enabled(self.session.room_eq_enabled)
        self.engine.set_master_gain_db(self.session.master_gain_db)
        self.engine.set_fade_ms(self.session.fade_ms)
        self.engine.set_playlist(path, self.session.existing_files())
        self.engine.set_standby_index(0)

        self.queue.set_session(self.session)
        self.queue.set_mode(self.rehearse)
        self.eq.set_room(self.session.room_eq_gains, self.session.room_eq_enabled)
        self.eq.set_presets(list(self.session.presets.keys()))
        self.eq.set_mode(self.rehearse)

        name = os.path.basename(os.path.normpath(path))
        self._folder_label.setText(name)
        n = len(self.session.existing_files())
        missing = len(self.session.missing_files())
        self._count_label.setText(
            f"{n} ไฟล์" + (f"  ·  {missing} หาย" if missing else ""))

        self._populate_devices()
        self._start_stream_from_session()

        self._shown_track_file = None
        self._stack.setCurrentIndex(1)
        self._ui_timer.start()
        self._probe_durations_async()

    def _probe_durations_async(self) -> None:
        if self.session is None:
            return
        folder = self.folder
        files = list(self.session.existing_files())

        def worker():
            durations = {}
            for fname in files:
                durations[fname] = probe_duration(os.path.join(folder, fname))
            QTimer.singleShot(0, lambda: self._apply_durations(durations))

        threading.Thread(target=worker, name="durations", daemon=True).start()

    def _apply_durations(self, durations: dict) -> None:
        self.queue.set_durations(durations)

    # ==================================================================== #
    # devices                                                              #
    # ==================================================================== #
    def _populate_devices(self) -> None:
        self._devices = devices.list_output_devices()
        self._device_combo.blockSignals(True)
        self._device_combo.clear()
        for dev in self._devices:
            self._device_combo.addItem(dev.label, dev.index)
        self._device_combo.blockSignals(False)

    def _selected_device_index(self) -> int | None:
        data = self._device_combo.currentData()
        return int(data) if data is not None else None

    def _start_stream_from_session(self) -> None:
        saved = None
        if self.session and self.session.output_device:
            saved = devices.find_device_index(self.session.output_device)
        if saved is None:
            settings = appconfig.load_settings()
            saved = devices.find_device_index(settings.get("outputDevice"))
        if saved is None:
            saved = devices.default_output_index()

        # Reflect the resolved device in the combo.
        for i in range(self._device_combo.count()):
            if self._device_combo.itemData(i) == saved:
                self._device_combo.setCurrentIndex(i)
                break

        exclusive = bool(self.session.exclusive_mode) if self.session else False
        self._exclusive_chk.blockSignals(True)
        self._exclusive_chk.setChecked(exclusive)
        self._exclusive_chk.blockSignals(False)
        self._open_stream(saved, exclusive)

    def _open_stream(self, index: int | None, exclusive: bool) -> None:
        ok = self.engine.start_stream(index, exclusive)
        if ok:
            self._hide_banner()
        else:
            self._show_banner(self.engine.device_error or "เปิดอุปกรณ์ไม่สำเร็จ",
                              error=True)

    def _on_device_changed(self, _i: int) -> None:
        index = self._selected_device_index()
        exclusive = self._exclusive_chk.isChecked()
        self._open_stream(index, exclusive)
        name = devices.device_name(index)
        if self.session is not None:
            self.session.output_device = name
            self._schedule_save()
        appconfig.update_settings(outputDevice=name, exclusiveMode=exclusive)

    def _on_exclusive_toggled(self, on: bool) -> None:
        if self.session is not None:
            self.session.exclusive_mode = bool(on)
            self._schedule_save()
        self._open_stream(self._selected_device_index(), on)
        appconfig.update_settings(exclusiveMode=bool(on))

    def _refresh_devices(self) -> None:
        devices.refresh()
        self._populate_devices()

    # ==================================================================== #
    # transport / cues                                                     #
    # ==================================================================== #
    def _fire_go(self) -> None:
        if self._focus_in_text():
            return
        self.transport.flash_go()      # visual receipt BEFORE sound starts
        self.engine.go()               # engine debounces repeats within 400 ms

    def _do_stop(self) -> None:
        self._esc_timer.stop()
        self.engine.stop()

    def _move_standby(self, delta: int) -> None:
        _name, idx, _ready = self.engine.standby_info()
        self.engine.set_standby_index(idx + delta)

    def _on_standby_requested(self, filename: str) -> None:
        if self.session is None:
            return
        existing = self.session.existing_files()
        if filename in existing:
            self.engine.set_standby_index(existing.index(filename))

    # ==================================================================== #
    # EQ / session edits                                                   #
    # ==================================================================== #
    def _on_room_gains(self, gains: list) -> None:
        if self.session is None:
            return
        self.session.room_eq_gains = [float(g) for g in gains]
        self.engine.set_room_gains(gains)
        self._schedule_save()

    def _on_room_enabled(self, enabled: bool) -> None:
        if self.session is None:
            return
        self.session.room_eq_enabled = bool(enabled)
        self.engine.set_room_enabled(enabled)
        self._schedule_save()

    def _on_track_bands(self, bands: list) -> None:
        if self.session is None or self._shown_track_file is None:
            return
        preset = self.session.track_preset_name(self._shown_track_file)
        self.session.set_track_bands(self._shown_track_file, bands, preset)
        if self._shown_track_file == self.engine.playing_filename:
            self.engine.update_active_track_bands(bands)
        self._schedule_save()

    def _on_preset_applied(self, name: str) -> None:
        # The EQ panel only knows preset *names*; the actual bands live in the
        # session, so the host applies them and pushes them back into the panel.
        if self.session is None or self._shown_track_file is None:
            return
        preset = self.session.presets.get(name)
        if not preset or not preset.get("bands"):
            return
        bands = [dict(b) for b in preset["bands"]]
        file = self._shown_track_file
        self.session.set_track_bands(file, bands, name)
        self.eq.set_track_file(file, self.session.display_name(file), bands, name)
        if file == self.engine.playing_filename:
            self.engine.update_active_track_bands(bands)
        self.queue.rebuild()
        self._schedule_save()

    def _on_preset_save(self, name: str, bands: list) -> None:
        if self.session is None or not name:
            return
        self.session.presets[name] = {"bands": bands}
        self.eq.set_presets(list(self.session.presets.keys()))
        self._schedule_save()

    def _on_order_changed(self, order: list) -> None:
        if self.session is None:
            return
        standby_name, _idx, _ready = self.engine.standby_info()
        self.session.order = list(order)
        existing = self.session.existing_files()
        self.engine.set_playlist(self.folder, existing)
        if standby_name in existing:
            self.engine.set_standby_index(existing.index(standby_name))
        self._schedule_save()

    def _on_display_name_edited(self, filename: str, name: str) -> None:
        if self.session is None:
            return
        self.session.set_display_name(filename, name)
        self.queue.rebuild()
        self._schedule_save()

    # ==================================================================== #
    # mode                                                                 #
    # ==================================================================== #
    def _set_mode(self, rehearse: bool) -> None:
        self.rehearse = bool(rehearse)
        self.queue.set_mode(self.rehearse)
        self.eq.set_mode(self.rehearse)
        self._mode_btn.setChecked(not self.rehearse)
        self._device_combo.setEnabled(self.rehearse)
        self._refresh_btn.setEnabled(self.rehearse)
        self._exclusive_chk.setEnabled(self.rehearse)
        if self.rehearse:
            self._mode_btn.setText("🔓 โหมดซ้อม")
            self._hide_banner()
        else:
            self._mode_btn.setText("🔒 โหมดแสดง")
            self._show_banner("โหมดแสดง — คิวและ Room EQ ถูกล็อก (Ctrl+L เพื่อปลด)",
                              error=False)

    # ==================================================================== #
    # polling tick                                                         #
    # ==================================================================== #
    def _on_tick(self) -> None:
        if self.session is None:
            return
        info = self.engine.playing_info()
        standby_name, _sidx, ready = self.engine.standby_info()

        if info is not None:
            fname, remaining, duration, _slot = info
            self.transport.update_now_playing(
                self.session.display_name(fname), fname,
                self.session.track_preset_name(fname), remaining, duration)
        else:
            self.transport.update_now_playing(None, None, None, 0.0, 0.0)

        standby_len = 0.0
        standby_disp = None
        if standby_name is not None:
            standby_disp = self.session.display_name(standby_name)
        self.transport.update_standby(standby_disp, standby_len, ready)

        self.transport.update_meters(
            self.engine.meter_l, self.engine.meter_r,
            self.engine.limiter_reduction_db)

        playing_name = self.engine.playing_filename
        remaining = info[1] if info else 0.0
        duration = info[2] if info else 0.0
        self.queue.update_playback(playing_name, remaining, duration, standby_name)

        self.eq.update_spectrum(self.engine.get_spectrum())

        # Switch the Track EQ panel to the sounding cue, but only once the fade
        # has completed, and never while the operator is editing or has pinned.
        target = playing_name or standby_name
        if (target and target != self._shown_track_file
                and not self.engine.fade_active
                and not self.eq.is_pinned()
                and not self.eq.is_user_interacting()):
            self._show_track_file(target)

        if self.engine.device_error:
            self._show_banner(self.engine.device_error, error=True)

    def _show_track_file(self, filename: str) -> None:
        if self.session is None:
            return
        bands = self.session.track_bands(filename)
        preset = self.session.track_preset_name(filename)
        self.eq.set_track_file(
            filename, self.session.display_name(filename), bands, preset)
        self._shown_track_file = filename

    # ==================================================================== #
    # banner / save helpers                                                #
    # ==================================================================== #
    def _show_banner(self, text: str, error: bool) -> None:
        bg = theme.STOP_RED if error else theme.WARNING
        self._banner.setStyleSheet(
            f"background:{bg}; color:#FFFFFF; border-radius:6px;"
            f" font-weight:{theme.W_MEDIUM};")
        self._banner.setText(text)
        self._banner.setVisible(True)

    def _hide_banner(self) -> None:
        self._banner.setVisible(False)

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _save_now(self) -> None:
        self._save_timer.stop()
        if self.session is not None:
            try:
                self.session.save()
            except OSError as exc:
                self._show_banner(f"บันทึกไม่สำเร็จ: {exc}", error=True)

    def _on_splitter_moved(self, *_args) -> None:
        appconfig.update_settings(splitter=self.splitter.sizes())

    # ==================================================================== #
    # keyboard                                                             #
    # ==================================================================== #
    def _focus_in_text(self) -> bool:
        from PySide6.QtWidgets import QApplication
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QAbstractSpinBox)):
            return True
        if isinstance(w, QComboBox) and w.isEditable():
            return True
        return False

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if event.isAutoRepeat():
            if key in (Qt.Key_Space, Qt.Key_Escape, Qt.Key_B):
                return
        if key == Qt.Key_Space:
            self._fire_go()
            return
        if key == Qt.Key_Escape:
            self._esc_timer.start()
            return
        if key == Qt.Key_B:
            self.engine.set_bypass_all(True)
            return
        if key == Qt.Key_Up:
            self._move_standby(-1)
            return
        if key == Qt.Key_Down:
            self._move_standby(1)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.isAutoRepeat():
            return
        key = event.key()
        if key == Qt.Key_Escape:
            self._esc_timer.stop()
            return
        if key == Qt.Key_B:
            self.engine.set_bypass_all(False)
            return
        super().keyReleaseEvent(event)

    # ==================================================================== #
    # shutdown                                                             #
    # ==================================================================== #
    def closeEvent(self, event) -> None:
        self._ui_timer.stop()
        self._save_now()
        self.engine.shutdown()
        super().closeEvent(event)
