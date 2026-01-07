from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QFileDialog, QSlider
from PyQt6.QtGui import QPixmap, QImage, QGuiApplication, QResizeEvent, QIcon
from PyQt6.QtCore import Qt, QTimer, QUrl, QThread, pyqtSignal, QSize
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget
import sys
import cv2
from moviepy import VideoFileClip   # keep your working import style
import pyqtgraph as pg
import numpy as np
import mediapipe as mp
from pydub import AudioSegment
import tempfile
import time
import os
import asyncio
from bleak import BleakClient, BleakScanner
from openai_window import PopupDialog, ScrimOverlay, PerformanceTracker

# Nordic UART UUIDs (Adafruit UART Service)
UART_SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
UART_RX_CHAR_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # write to device
UART_TX_CHAR_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # notify from device

# If you want to force a specific device, put its address here; else leave blank to scan:
TARGET_ADDRESS = ""  # e.g. "17F2C2F1-2AD2-FF20-3813-B9761BA24E1B"

mp_pose = mp.solutions.pose
pose = mp_pose.Pose()
landmarks_included = [0, 7, 8, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32]

THRESHOLD = 0.3  # tolerance on normalized landmark distance

wrong_move_color = "red"
right_move_color = "#121212"


class AudioApp(QWidget):
    def __init__(self):
        super().__init__()
        self.current_border_color = right_move_color
        self.initUI()
        self.setStyleSheet("background-color: #121212;")
        self.live_coords = None
        self.video_coords = None

        self.analyze = None  # set in choose_file
        self._analyze_signal_connected = False

        # Initialize performance tracker
        self.performance_tracker = PerformanceTracker()

        # Compare timer (for red border UI only; no device vibration here)
        self.compare_active = True
        self.compare_timer = QTimer()
        self.compare_timer.timeout.connect(self.compare_coordinates)
        self.compare_timer.start(100)  # every 100ms

        # --- Music envelope streaming state ---
        self.audio_samples = None
        self.sample_rate = 44100
        self.envelope_vals = None         # np.ndarray uint8 (0..127)
        self.envelope_hop_ms = 10         # 10 ms envelope points
        self._last_env_index_sent = -1

        # Envelope tick (send amplitude to device)
        self._env_timer = QTimer()
        self._env_timer.timeout.connect(self._envelope_tick)
        self._env_timer.start(self.envelope_hop_ms)

    def apply_camera_border(self, color: str):
        self.camera_label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.camera_label.setStyleSheet(f"""
            QLabel {{
                background-color: black;
                border-radius: 0px;
                border-width: 3px;
                border-style: solid;
                border-color: {color};
            }}
        """)

    def initUI(self):
        self.center()
        self.resize(960, 540)

        layout = QVBoxLayout()

        # Waveform area
        self.player = QMediaPlayer()
        self.waveform_plot = pg.PlotWidget()
        self.waveform_curve = self.waveform_plot.plot(pen="#729EBA")
        self.waveform_plot.setBackground("#121212")
        self.waveform_plot.showAxis('left', False)
        self.waveform_plot.showAxis('bottom', False)
        self.waveform_plot.setMenuEnabled(False)
        self.waveform_plot.setMouseEnabled(x=False, y=False)
        self.waveform_plot.setClipToView(True)
        self.waveform_plot.hideButtons()
        self.waveform_plot.getPlotItem().setClipToView(True)
        self.waveform_plot.getPlotItem().setMouseEnabled(x=False, y=False)
        layout.addWidget(self.waveform_plot)

        # 30ms UI waveform refresh
        self.timer = QTimer()
        self.timer.timeout.connect(self.update_waveform)
        self.timer.start(30)

        # Video + Camera
        video_layout = QHBoxLayout()

        self.camera_label = QLabel(self)
        self.camera_label.setScaledContents(True)
        self.apply_camera_border(self.current_border_color)

        self.thread = VideoThread()
        self.thread.change_pixmap_signal.connect(self.update_image)
        self.thread.landmark_signal.connect(self.update_live_coords)
        self.thread.start()

        self.video_widget = QVideoWidget(self)
        self.video_widget.setStyleSheet("""background-color: black;""")
        
        # Create a placeholder for video widget during countdown
        self.video_placeholder = QLabel(self)
        self.video_placeholder.setStyleSheet("""background-color: black;""")
        self.video_placeholder.hide()

        video_layout.addWidget(self.camera_label)
        video_layout.addWidget(self.video_widget)
        video_layout.addWidget(self.video_placeholder)
        layout.addLayout(video_layout)

        self.media_player = QMediaPlayer(self)
        self.audio_output = QAudioOutput()
        self.media_player.setAudioOutput(self.audio_output)
        self.media_player.setVideoOutput(self.video_widget)

        # Connect duration changed signal (do this once, not per file)
        self.media_player.durationChanged.connect(self.on_duration_changed)

        # Controls
        self.play_icon = QIcon("assets/play-button.png")
        self.pause_icon = QIcon("assets/pause-button.png")

        control_layout = QHBoxLayout()
        self.file_button = QPushButton("Choose File")
        self.file_button.clicked.connect(self.choose_file)

        self.play_button = QPushButton()
        self.play_button.setIcon(self.play_icon)
        self.play_button.clicked.connect(self.toggle_play)

        self.file_button.setStyleSheet("""
            QPushButton{ background-color: #36434F; border-radius: 8px; height: 30px; width: 80px; }
        """)
        self.play_button.setIconSize(QSize(30, 30))
        self.play_button.setStyleSheet("""
            QPushButton{ background-color: #121212; border-radius: 12px; height: 30px; width: 30px; }
        """)

        self.current_speed = 1.0
        self.speed_button = QPushButton("0.5x")
        self.speed_button.clicked.connect(self.toggle_speed)
        self.speed_button.setStyleSheet("""
            QPushButton{ background-color: #36434F; border-radius: 8px; height: 30px; width: 40px; }
        """)

        self.feedback_button = QPushButton("Feedback")
        self.feedback_button.clicked.connect(self.open_popup)
        self.feedback_button.setStyleSheet("""
            QPushButton{ background-color: #36434F; border-radius: 8px; height: 30px; width: 70px; }
        """)

        self.progress_bar = QSlider(self)
        self.progress_bar.setOrientation(Qt.Orientation.Horizontal)
        self.progress_bar.setStyleSheet("""
            QSlider::groove:horizontal { height: 8px; background: #121212; border-radius: 4px; }
            QSlider::sub-page:horizontal { background: #729EBA; height: 8px; border-radius: 4px; border: 1px solid #202020; }
            QSlider::add-page:horizontal { background: #36434F; height: 8px; border-radius: 4px; border: 1px solid #202020; }
            QSlider::handle:horizontal { background: white; width: 18px; margin: -5px 0; border-radius: 9px; }
        """)

        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self.toggle_ble_connection)
        self.connect_button.setStyleSheet("""
            QPushButton{ background-color: #36434F; border-radius: 8px; height: 30px; width: 80px; }
        """)

        self.media_player.positionChanged.connect(self.update_progress)
        self.media_player.durationChanged.connect(self.update_duration)
        self.progress_bar.sliderMoved.connect(self.set_position)
        self.current_progress_text = QLabel(self)

        control_layout.addWidget(self.file_button)
        control_layout.addWidget(self.current_progress_text)
        control_layout.addWidget(self.progress_bar)
        control_layout.addWidget(self.play_button)
        control_layout.addWidget(self.speed_button)
        control_layout.addWidget(self.feedback_button)
        control_layout.addWidget(self.connect_button)

        # BLE worker
        self.ble_worker = BLEWorker()
        self.ble_worker.connected.connect(self.on_connected)
        self.ble_worker.disconnected.connect(self.on_disconnected)
        self.ble_worker.error.connect(self.on_error)

        layout.addLayout(control_layout)
        self.setLayout(layout)
        
        # Create full-window countdown overlay
        self.countdown_overlay = QWidget(self)
        self.countdown_overlay.setStyleSheet("background-color: rgba(18, 18, 18, 200);")
        self.countdown_overlay.hide()
        
        overlay_layout = QVBoxLayout(self.countdown_overlay)
        self.countdown_label = QLabel()
        self.countdown_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.countdown_label.setStyleSheet("""
            QLabel {
                background-color: transparent;
                color: white;
                font-size: 120px;
                font-weight: bold;
            }
        """)
        overlay_layout.addWidget(self.countdown_label)
        
        # Initialize countdown timer
        self.countdown_timer = QTimer()
        self.countdown_timer.timeout.connect(self.update_countdown)
        self.countdown_value = 0

    def start_countdown(self):
        """Start the 5-second countdown"""
        self.countdown_value = 5
        self.countdown_label.setText(str(self.countdown_value))
        
        # Swap video widget with placeholder during countdown (prevents layout shift)
        self.video_widget.hide()
        self.video_placeholder.show()
        
        # Show the full overlay
        self.countdown_overlay.setGeometry(0, 0, self.width(), self.height())
        self.countdown_overlay.raise_()
        self.countdown_overlay.show()
        
        self.countdown_timer.start(1000)  # Update every second
        
        # Disable play button during countdown
        self.play_button.setEnabled(False)

    def update_countdown(self):
        """Update countdown display"""
        self.countdown_value -= 1
        
        if self.countdown_value > 0:
            self.countdown_label.setText(str(self.countdown_value))
        else:
            # Countdown finished
            self.countdown_timer.stop()
            self.countdown_overlay.hide()
            self.play_button.setEnabled(True)
            
            # Actually start playback
            self.start_playback()

    def start_playback(self):
        """Actually start the media playback after countdown"""
        # Swap placeholder back to video widget
        self.video_placeholder.hide()
        self.video_widget.show()
        
        self.media_player.play()
        self.player.play()
        if self.analyze and not self._analyze_signal_connected:
            self.analyze.landmark_signal.connect(self.update_video_coords)
            self._analyze_signal_connected = True
        if self.analyze and not self.analyze.isRunning():
            self.analyze.start()
        self.progress_bar.setRange(0, self.media_player.duration())
        self.play_button.setIcon(self.pause_icon)
        self.compare_active = True
        if self.analyze:
            self.analyze._is_paused = False
        # reset envelope pointer on resume
        self._last_env_index_sent = -1

    def open_popup(self):
        """Open feedback window with performance tracker"""
        dialog = PopupDialog(self, performance_tracker=self.performance_tracker) 
        ScrimOverlay(self, dialog)

    def on_duration_changed(self, duration):
        """Called when video duration is available"""
        if duration > 0:
            self.performance_tracker.start_session(duration)
            print(f"Performance tracking started for {duration}ms video")

    def set_position(self, position):
        """Handle seeking/rewinding"""
        old_pos = self.media_player.position()
        self.performance_tracker.record_seek(old_pos, position)
        
        self.media_player.setPosition(position)
        self.player.setPosition(position)
        if self.analyze is not None:
            self.analyze.seek(position)
        # reset envelope pointer after seek
        self._last_env_index_sent = -1
        # send a zero to avoid stale buzz
        self.ble_worker.send_amplitude(0)

    def format_time(self, ms):
        seconds = ms // 1000
        minutes = seconds // 60
        seconds = seconds % 60
        return f"{minutes:02}:{seconds:02}"

    def update_progress(self, position):
        self.progress_bar.setValue(position)
        self.update_time()

    def update_duration(self, duration):
        self.progress_bar.setMaximum(duration)

    def update_time(self):
        current_ms = self.media_player.position()
        total_ms = self.media_player.duration()
        current_time = self.format_time(current_ms)
        total_time = self.format_time(total_ms)
        self.current_progress_text.setText(f"{current_time} / {total_time}")

    def toggle_play(self):
        if self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            # Pausing
            self.performance_tracker.record_pause()
            
            self.media_player.pause()
            self.player.pause()
            self.play_button.setIcon(self.play_icon)
            if self.analyze:
                self.analyze._is_paused = True
            self.compare_active = False
            # mute haptics on pause
            self.ble_worker.send_amplitude(0)
        else:
            # Starting to play - show countdown first
            self.start_countdown()

    def toggle_speed(self):
        if round(self.current_speed, 2) == 0.5:
            self.compare_active = True
            self.current_speed = 1.0
            label_speed = 0.5
        else:
            self.compare_active = False
            self.current_speed = 0.5
            label_speed = 1.0
            # Track slow motion usage
            self.performance_tracker.record_slow_motion()
            
        print("I CHANGE SPEED", self.current_speed)
        self.media_player.setPlaybackRate(self.current_speed)
        self.speed_button.setText(f"{float(label_speed)}x")
        self.speed_button.repaint()
        if self.analyze:
            self.analyze.frame_delay = max(0, (1 / self.current_speed) - 1)

    def resizeEvent(self, event: QResizeEvent):
        width = event.size().width()
        height = int(width * (9 / 16))
        if height > event.size().height():
            height = event.size().height()
            width = int(height * 16 / 9)
        self.resize(width, height)

        video_height = int(height * 0.48)
        video_width = int(width * 0.48)
        wave_width = int(width)
        wave_height = 100
        self.waveform_plot.setFixedSize(wave_width, wave_height)
        self.camera_label.setFixedSize(video_width, video_height)
        self.video_widget.setFixedSize(video_width, video_height)
        self.video_placeholder.setFixedSize(video_width, video_height)
        
        # Update countdown overlay to cover entire window
        self.countdown_overlay.setGeometry(0, 0, width, height)
        if self.countdown_overlay.isVisible():
            self.countdown_overlay.raise_()
        
        QWidget.resizeEvent(self, event)

    def center(self):
        qr = self.frameGeometry()
        cp = QGuiApplication.primaryScreen().availableGeometry().center()
        qr.moveCenter(cp)
        self.move(qr.topLeft())

    def choose_file(self):
        file_dialog = QFileDialog()
        file_path, _ = file_dialog.getOpenFileName(self, "Open File", "", "Video Files (*.mp4 *.avi *.mov)")
        if file_path:
            self.media_player.setSource(QUrl.fromLocalFile(file_path))
            self.player.setSource(QUrl.fromLocalFile(file_path))
            self.media_player.mediaStatusChanged.connect(self.on_media_status_changed)

            # stop previous analyze thread if any
            if self.analyze is not None:
                self.analyze.stop()
                self.analyze.quit()
                self.analyze = None
                self._analyze_signal_connected = False

            self.analyze = CameraAnalyzeThread(file_path)

            # load audio for waveform + envelope
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp_wav:
                VideoFileClip(file_path).audio.write_audiofile(tmp_wav.name, fps=self.sample_rate)
                sound = AudioSegment.from_file(tmp_wav.name)
                samples = np.array(sound.get_array_of_samples()).astype(np.float32)
                if sound.channels == 2:
                    samples = samples.reshape((-1, 2)).mean(axis=1)
                # normalize to [-1, 1]
                samples = samples / (np.max(np.abs(samples)) + 1e-8)
                self.audio_samples = samples
                os.unlink(tmp_wav.name)

            # --- build 10ms RMS envelope mapped to 0..127 ---
            try:
                win_ms = 10
                hop_ms = self.envelope_hop_ms
                win = int(self.sample_rate * (win_ms / 1000.0))
                hop = int(self.sample_rate * (hop_ms / 1000.0))
                win = max(1, win)
                hop = max(1, hop)

                s = self.audio_samples.astype(np.float32)
                if not np.isfinite(s).all():
                    s = np.nan_to_num(s)

                frames = []
                for start in range(0, len(s) - win + 1, hop):
                    window = s[start:start+win]
                    rms = float(np.sqrt(np.mean(window * window)) + 1e-12)
                    frames.append(rms)
                env = np.array(frames, dtype=np.float32)

                # gentle smoothing
                if len(env) >= 3:
                    kernel = np.ones(3, dtype=np.float32) / 3.0
                    env = np.convolve(env, kernel, mode='same')

                # perceptual boost (gamma)
                env = env ** 0.6

                # normalize 0..127
                if env.max() > 0:
                    env = env / env.max()
                env_q = np.clip(np.round(env * 127.0), 0, 127).astype(np.uint8)

                self.envelope_vals = env_q
                self._last_env_index_sent = -1
            except Exception as e:
                print("Envelope build failed:", e)
                self.envelope_vals = None
                self._last_env_index_sent = -1

    def update_waveform(self):
        if self.audio_samples is None or self.player.duration() == 0:
            return
        position_ms = self.player.position()
        start = int((position_ms / 1000.0) * self.sample_rate)
        window_size = 2000
        end = start + window_size
        if end > len(self.audio_samples):
            end = len(self.audio_samples)
            start = end - window_size if end > window_size else 0
        window = self.audio_samples[start:end]
        x = np.linspace(0, 1, len(window))
        self.waveform_curve.setData(x, window)

    def on_media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.LoadingMedia:
            self.play_button.setEnabled(False)
            self.speed_button.setEnabled(False)
            print("Loading video...")
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            self.play_button.setEnabled(True)
            self.speed_button.setEnabled(True)
            self.update_time()
            print("Video loaded!")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.play_button.setEnabled(False)
            self.speed_button.setEnabled(False)
            print("Failed to load video.")
        elif status == QMediaPlayer.MediaStatus.NoMedia:
            self.play_button.setEnabled(False)
            self.speed_button.setEnabled(False)
            print("No video loaded.")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.play_button.setEnabled(True)
            self.speed_button.setEnabled(True)
            self.play_button.setIcon(self.play_icon)
            self.compare_active = False
            self.media_player.setPosition(0)
            self.player.setPosition(0)
            self.player.stop()
            if self.audio_samples is not None:
                window = self.audio_samples[0:2000]
                x = np.linspace(0, 1, len(window))
                self.waveform_curve.setData(x, window)
            # stop haptics at end
            self._last_env_index_sent = -1
            self.ble_worker.send_amplitude(0)

    def closeCameraEvent(self, event):
        if hasattr(self, 'cap') and self.cap.isOpened():
            self.cap.release()
        event.accept()

    def update_image(self, qt_image):
        self.camera_label.setPixmap(QPixmap.fromImage(qt_image))

    def closeEvent(self, event):
        self.thread.stop()
        # mute on app close
        try:
            self.ble_worker.send_amplitude(0)
        except Exception:
            pass
        event.accept()

    def update_live_coords(self, coords):
        self.live_coords = coords

    def update_video_coords(self, coords):
        self.video_coords = coords

    def compare_coordinates(self):
        if not self.compare_active:
            return
        if self.live_coords is not None and self.video_coords is not None:
            diffs = []
            for i in landmarks_included:
                live_lm = self.live_coords[i]
                video_lm = self.video_coords[i]
                dx = live_lm.x - video_lm.x
                dy = live_lm.y - video_lm.y
                dz = live_lm.z - video_lm.z
                diffs.append((dx*dx + dy*dy + dz*dz) ** 0.5)
            mean_diff = float(np.mean(diffs))
            
            # Record the comparison result
            current_pos = self.media_player.position()
            is_correct = mean_diff <= THRESHOLD
            self.performance_tracker.record_comparison(current_pos, is_correct, mean_diff)
            
            if mean_diff > THRESHOLD:
                print(f"You moved wrong (mean_diff={mean_diff:.4f} > {THRESHOLD}) → UI RED ONLY")
                self.current_border_color = wrong_move_color
                self.apply_camera_border(self.current_border_color)
            else:
                print(f"You moved right (mean_diff={mean_diff:.4f} ≤ {THRESHOLD})")
                self.current_border_color = right_move_color
                self.apply_camera_border(self.current_border_color)

    def toggle_ble_connection(self):
        if self.ble_worker._connected:
            # Disconnect
            self.connect_button.setText("Disconnecting...")
            self.connect_button.setEnabled(False)
            self.ble_worker.disconnect()
        else:
            # Connect
            self.connect_button.setText("Connecting...")
            self.connect_button.setEnabled(False)
            self.ble_worker._user_wants_connection = True  # Set intent before starting
            if not self.ble_worker.isRunning():
                self.ble_worker.start()
            else:
                # Worker is running but not connected, trigger reconnect
                self.ble_worker.reconnect()

    def on_connected(self, address):
        self.connect_button.setText("Disconnect")
        self.connect_button.setEnabled(True)

    def on_disconnected(self):
        self.connect_button.setText("Connect")
        self.connect_button.setEnabled(True)

    def on_error(self, message):
        self.connect_button.setText("Connect")
        print("BLE Error:", message)
        self.connect_button.setEnabled(True)

    # ---------- Music envelope helpers ----------
    def _env_index_for_position_ms(self, pos_ms: int) -> int:
        if self.envelope_vals is None:
            return -1
        idx = int(pos_ms // self.envelope_hop_ms)
        if idx < 0:
            return -1
        if idx >= len(self.envelope_vals):
            return len(self.envelope_vals) - 1
        return idx

    def _envelope_tick(self):
        # send amplitude only while playing
        if self.media_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.ble_worker.send_amplitude(0)
            return
        if self.envelope_vals is None:
            return
        pos_ms = self.media_player.position()
        idx = self._env_index_for_position_ms(pos_ms)
        if idx < 0:
            self.ble_worker.send_amplitude(0)
            return
        if idx == self._last_env_index_sent:
            return
        val = int(self.envelope_vals[idx])
        self._last_env_index_sent = idx
        self.ble_worker.send_amplitude(val)


class VideoThread(QThread):
    change_pixmap_signal = pyqtSignal(QImage)
    landmark_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._run_flag = True

    def run(self):
        cap = cv2.VideoCapture(0)
        while self._run_flag:
            ret, frame = cap.read()
            if ret:
                frame = cv2.flip(frame, 1)
                rgb_image = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                results = pose.process(rgb_image)
                if results.pose_landmarks:
                    current_landmarks = results.pose_landmarks.landmark
                    self.landmark_signal.emit(current_landmarks)
                h, w, ch = rgb_image.shape
                bytes_per_line = ch * w
                qt_image = QImage(rgb_image.data, w, h, bytes_per_line, QImage.Format.Format_RGB888)
                self.change_pixmap_signal.emit(qt_image)
        cap.release()

    def stop(self):
        self._run_flag = False
        self.wait()


class CameraAnalyzeThread(QThread):
    landmark_signal = pyqtSignal(object)

    def __init__(self, video_path):
        super().__init__()
        self._is_running = True
        self._is_paused = False
        self.video_path = video_path
        self.frame_delay = 0
        self.seek_position_ms = None

    def seek(self, position_ms):
        self.seek_position_ms = position_ms

    def stop(self):
        self._is_running = False

    def pause(self):
        self._is_paused = True

    def run(self):
        while self._is_running:
            cap = cv2.VideoCapture(self.video_path)
            while cap.isOpened():
                if self._is_paused:
                    time.sleep(0.02)
                    continue
                if self.seek_position_ms is not None:
                    cap.set(cv2.CAP_PROP_POS_MSEC, self.seek_position_ms)
                    self.seek_position_ms = None
                ret, frame = cap.read()
                if not ret or not self._is_running:
                    break
                rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                results = pose.process(rgb_frame)
                if results.pose_landmarks:
                    current_landmarks = results.pose_landmarks.landmark
                    self.landmark_signal.emit(current_landmarks)
                time.sleep(self.frame_delay)
            cap.release()


class BLEWorker(QThread):
    connected = pyqtSignal(str)
    disconnected = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.client = None
        self._write_lock = asyncio.Lock()
        self._last_vibe_ts = 0.0
        self._min_interval = 0.8
        self._connected = False
        self._user_wants_connection = False  # NEW: Track if user wants to be connected
        self._stop = False
        self._rx_char = None
        self._debug = True

    def run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self._lifecycle())
        self.loop.run_forever()

    def quit(self):
        self._stop = True
        if self.client and self.client.is_connected:
            asyncio.run_coroutine_threadsafe(self.client.disconnect(), self.loop)
        self.loop.call_soon_threadsafe(self.loop.stop)
        super().quit()

    def disconnect(self):
        """Disconnect from the BLE device and don't auto-reconnect"""
        self._user_wants_connection = False  # User explicitly wants to disconnect
        if self.client and self.client.is_connected:
            asyncio.run_coroutine_threadsafe(self._disconnect_async(), self.loop)

    async def _disconnect_async(self):
        """Async disconnect helper"""
        try:
            if self.client and self.client.is_connected:
                await self.client.disconnect()
        except Exception as e:
            print("[BLE] Disconnect error:", e)

    def reconnect(self):
        """Trigger a reconnection attempt"""
        self._user_wants_connection = True  # User explicitly wants to connect
        asyncio.run_coroutine_threadsafe(self._reconnect_async(), self.loop)

    async def _reconnect_async(self):
        """Async reconnect helper"""
        try:
            await self._connect_ble()
        except Exception as e:
            self.error.emit(str(e))

    def send_amplitude(self, value: int):
        if not self._connected:
            return
        v = max(0, min(127, int(value)))
        cmd = f"A:{v}"
        fut = asyncio.run_coroutine_threadsafe(self._send_vibrate_command_safe(cmd), self.loop)
        def _done(f):
            try:
                f.result()
            except Exception as e:
                print("[BLE] send_amplitude error:", e)
        fut.add_done_callback(_done)

    def trigger_vibration(self, text: str = "WRONG"):
        # not used anymore
        pass

    async def _lifecycle(self):
        while not self._stop:
            # Only try to connect if user wants connection
            if self._user_wants_connection and not self._connected:
                try:
                    await self._connect_ble()
                except Exception as e:
                    self.error.emit(str(e))
                    if self._debug:
                        print("[BLE] lifecycle error:", e)
                await asyncio.sleep(2.0)  # Wait before retry
            else:
                # Not trying to connect, just sleep
                await asyncio.sleep(0.5)

    async def _connect_ble(self):
        if TARGET_ADDRESS:
            try:
                await self._connect_to_address(TARGET_ADDRESS)
                return
            except Exception as e:
                if self._debug:
                    print("[BLE] Direct address failed:", e, "→ will scan")

        if self._debug:
            print("[BLE] Performing full discovery (8s)…")
        devices = await BleakScanner.discover(timeout=8.0)

        if self._debug:
            print("[BLE] Found devices:")
            for d in devices:
                meta = getattr(d, "metadata", {}) or {}
                ln = meta.get("local_name")
                print(f"  - {d.name} @ {d.address} local_name: {ln} uuids: {meta.get('uuids', [])} rssi: {meta.get('rssi')}")

        candidate = None
        for d in devices:
            meta = getattr(d, "metadata", {}) or {}
            names = [d.name or "", meta.get("local_name") or ""]
            if any("HapticDevice" in n for n in names):
                candidate = d
                break

        if candidate is None:
            for d in devices:
                meta = getattr(d, "metadata", {}) or {}
                names = [d.name or "", meta.get("local_name") or ""]
                if any(n.startswith("CIRCUITPY") for n in names):
                    candidate = d
                    break

        if candidate is None:
            if self._debug:
                print("[BLE] Probing devices to find UART service …")
            uart_uuid = UART_SERVICE_UUID.lower()
            for d in devices[:150]:
                try:
                    probe = BleakClient(d.address)
                    await probe.connect(timeout=3.0)
                    try:
                        svcs = await probe.get_services()
                    except AttributeError:
                        await asyncio.sleep(0.4)
                        svcs = probe.services
                    has_uart = any(str(getattr(s, "uuid", "")).lower() == uart_uuid for s in svcs)
                    await probe.disconnect()
                    if has_uart:
                        candidate = d
                        break
                except Exception as e:
                    if self._debug:
                        print(f"[BLE] Probe connect failed for {d.address}:", e)

        if candidate is None:
            raise RuntimeError("BLE device with name 'HapticDevice'/CIRCUITPY or UART service not found.")

        if self._debug:
            print(f"[BLE] Connecting to {candidate.name} @ {candidate.address}")
        await self._connect_to_address(candidate.address)

    async def _connect_to_address(self, address):
        if self._debug:
            print(f"[BLE] Connecting to {address} ...")
        self.client = BleakClient(address, disconnected_callback=self._on_disconnect)
        await self.client.connect(timeout=10.0)
        if not self.client.is_connected:
            raise RuntimeError("Failed to connect BLE client")

        try:
            svcs = await self.client.get_services()
        except AttributeError:
            await asyncio.sleep(0.6)
            svcs = self.client.services

        if self._debug:
            try:
                svc_list = [str(s.uuid).lower() for s in svcs]
            except TypeError:
                svc_list = [str(s.uuid).lower() for s in svcs if hasattr(s, "uuid")]
            print("[BLE] Services discovered:", svc_list)

        target_svc = None
        uart_uuid = UART_SERVICE_UUID.lower()
        get_service = getattr(svcs, "get_service", None)
        if callable(get_service):
            target_svc = get_service(uart_uuid)
        if target_svc is None:
            for s in svcs:
                if str(getattr(s, "uuid", "")).lower() == uart_uuid:
                    target_svc = s
                    break
        if target_svc is None:
            raise RuntimeError("UART service not found on device")

        rx_uuid = UART_RX_CHAR_UUID.lower()
        rx_char = None
        for c in getattr(target_svc, "characteristics", []):
            if str(getattr(c, "uuid", "")).lower() == rx_uuid:
                rx_char = c
                break
        if rx_char is None:
            raise RuntimeError("UART RX characteristic not found")

        if self._debug:
            print("[BLE] RX properties:", getattr(rx_char, "properties", None))
        self._rx_char = rx_char

        # Subscribe to TX notifications (echo)
        tx_uuid = UART_TX_CHAR_UUID.lower()
        tx_char = None
        for s in svcs:
            for c in getattr(s, "characteristics", []):
                if str(getattr(c, "uuid", "")).lower() == tx_uuid:
                    tx_char = c
                    break
            if tx_char:
                break
        if tx_char:
            def _notify(_char, data: bytearray):
                try:
                    msg = data.decode("utf-8", errors="replace").strip()
                except Exception:
                    msg = repr(data)
            try:
                await self.client.start_notify(tx_uuid, _notify)
                if self._debug:
                    print("[BLE] Subscribed to TX notifications")
            except Exception as e:
                print("[BLE] start_notify failed:", e)
        else:
            print("[BLE] TX characteristic not found (no echo)")

        self._connected = True
        self.connected.emit(address)
        print("[BLE] Connected:", address)

    def _on_disconnect(self, _client):
        print("[BLE] Disconnected")
        self._connected = False
        self._rx_char = None
        self.disconnected.emit()

    async def _send_vibrate_command_safe(self, text: str = "WRONG"):
        if not (self.client and self.client.is_connected):
            print("[BLE] Not connected or no client")
            return
        payload = (text.rstrip("\r\n") + "\n").encode("utf-8")
        try:
            await self.client.write_gatt_char(UART_RX_CHAR_UUID, payload, response=False)
        except Exception as e1:
            await self.client.write_gatt_char(UART_RX_CHAR_UUID, payload, response=True)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = AudioApp()
    window.setWindowTitle("Chorify")
    window.show()
    sys.exit(app.exec())