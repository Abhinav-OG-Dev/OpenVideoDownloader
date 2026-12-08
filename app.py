import os
import sys
from dataclasses import dataclass
from typing import List, Optional

import yt_dlp
from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)


def get_app_dir() -> str:
    """Return the folder where bundled files (like ffmpeg.exe) are located."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def format_size(num_bytes: float) -> str:
    """Format raw byte counts into readable KB, MB, or GB strings."""
    if num_bytes < 1024:
        return f"{num_bytes:.0f} B"
    for unit in ("KB", "MB", "GB", "TB"):
        num_bytes /= 1024.0
        if num_bytes < 1024.0:
            return f"{num_bytes:.2f} {unit}"
    return f"{num_bytes:.2f} PB"


class DownloadCancelledError(Exception):
    """Raised inside yt-dlp progress hook when the user closes the app."""


@dataclass
class DownloadTask:
    url: str
    title: str
    mode: str        # "video" or "audio"
    quality: str     # e.g. "1080", "max", "192", "best"
    save_dir: str
    status: str = "Queued"


class FormatFetcherThread(QThread):
    """Fetches video title and all available resolutions in the background."""

    formats_ready = pyqtSignal(str, str, list)  # (url, title, sorted_heights)
    fetch_error = pyqtSignal(str, str)          # (url, error_message)

    def __init__(self, url: str):
        super().__init__()
        self.url = url

    def run(self):
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=False)
                title = info.get("title", "Unknown Video")
                heights = set()
                for fmt in info.get("formats", []):
                    h = fmt.get("height")
                    vcodec = fmt.get("vcodec")
                    if h and vcodec and vcodec != "none" and h >= 144:
                        heights.add(int(h))
                sorted_heights = sorted(heights, reverse=True)
                self.formats_ready.emit(self.url, title, sorted_heights)
        except Exception as exc:
            self.fetch_error.emit(self.url, str(exc))


class DownloadWorker(QThread):
    """Downloads a single queued task and reports live percentage + byte sizes."""

    progress_updated = pyqtSignal(int, str)  # (percent_int, display_text)
    status_changed = pyqtSignal(str)         # (status_message)
    task_finished = pyqtSignal(bool, str)    # (success, final_message)

    def __init__(self, task: DownloadTask):
        super().__init__()
        self.task = task
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _progress_hook(self, data: dict):
        if self._cancelled:
            raise DownloadCancelledError("Download cancelled.")

        status = data.get("status")
        if status == "downloading":
            downloaded = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate")

            if total and total > 0:
                pct = min(100.0, (downloaded / total) * 100.0)
                text = f"{pct:.1f}% ({format_size(downloaded)} / {format_size(total)})"
                self.progress_updated.emit(int(pct), text)
            else:
                text = f"Downloading... ({format_size(downloaded)} / Unknown)"
                self.progress_updated.emit(0, text)

        elif status == "finished":
            if self.task.mode == "video":
                self.status_changed.emit("Merging video and audio with FFmpeg...")
            else:
                self.status_changed.emit("Converting to MP3 with FFmpeg...")
            self.progress_updated.emit(100, "100% (Finalizing file...)")

    def run(self):
        app_dir = get_app_dir()
        ffmpeg_local = os.path.join(app_dir, "ffmpeg.exe")

        ydl_opts = {
            "outtmpl": os.path.join(self.task.save_dir, "%(title)s.%(ext)s"),
            "noplaylist": True,
            "windowsfilenames": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [self._progress_hook],
        }

        if os.path.exists(ffmpeg_local):
            ydl_opts["ffmpeg_location"] = app_dir

        if self.task.mode == "video":
            if self.task.quality == "max":
                ydl_opts["format"] = "bestvideo+bestaudio/best"
            else:
                h = self.task.quality
                ydl_opts["format"] = (
                    f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
                )
            ydl_opts["merge_output_format"] = "mp4"
        else:
            bitrate = "0" if self.task.quality == "best" else self.task.quality
            ydl_opts["format"] = "bestaudio/best"
            ydl_opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": bitrate,
                }
            ]

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([self.task.url])
            self.task_finished.emit(True, "Your download completed")
        except DownloadCancelledError:
            self.task_finished.emit(False, "Cancelled")
        except Exception as exc:
            self.task_finished.emit(False, f"Error: {exc}")


class YouTubeDownloaderApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Open Video Downloader")
        self.resize(1280, 800)

        self.download_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        self.last_detected_url = ""
        self.current_title = ""
        self.available_heights: List[int] = []

        self.tasks: List[DownloadTask] = []
        self.active_task_index: Optional[int] = None
        self.download_worker: Optional[DownloadWorker] = None
        self.fetcher_threads: List[FormatFetcherThread] = []

        self._build_ui()
        self._apply_styles()
        self._setup_animations()

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # Animated toast notification bar (hidden by default)
        self.toast_label = QLabel("")
        self.toast_label.setObjectName("toastBanner")
        self.toast_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.toast_label.setFixedHeight(36)
        self.toast_label.hide()
        main_layout.addWidget(self.toast_label)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        main_layout.addWidget(splitter, stretch=1)

        # --- LEFT PANEL: Embedded YouTube Browser ---
        browser_container = QWidget()
        browser_layout = QVBoxLayout(browser_container)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        browser_layout.setSpacing(6)

        nav_bar = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.forward_btn = QPushButton("Forward")
        self.home_btn = QPushButton("YouTube Home")
        nav_bar.addWidget(self.back_btn)
        nav_bar.addWidget(self.forward_btn)
        nav_bar.addWidget(self.home_btn)
        nav_bar.addStretch()
        browser_layout.addLayout(nav_bar)

        self.browser = QWebEngineView()
        self.browser.setUrl(QUrl("https://www.youtube.com"))
        browser_layout.addWidget(self.browser)

        self.back_btn.clicked.connect(self.browser.back)
        self.forward_btn.clicked.connect(self.browser.forward)
        self.home_btn.clicked.connect(
            lambda: self.browser.setUrl(QUrl("https://www.youtube.com"))
        )
        self.browser.urlChanged.connect(self._on_browser_url_changed)

        # --- RIGHT PANEL: Controls & Download Queue ---
        controls_frame = QFrame()
        controls_frame.setObjectName("controlPanel")
        controls_frame.setMinimumWidth(380)
        controls_layout = QVBoxLayout(controls_frame)
        controls_layout.setContentsMargins(14, 14, 14, 14)
        controls_layout.setSpacing(10)

        controls_layout.addWidget(QLabel("Video URL (Auto-filled or Paste Directly):"))
        url_row = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://www.youtube.com/watch?v=...")
        self.fetch_btn = QPushButton("Load Qualities")
        self.fetch_btn.clicked.connect(self._trigger_format_fetch)
        url_row.addWidget(self.url_input)
        url_row.addWidget(self.fetch_btn)
        controls_layout.addLayout(url_row)

        self.video_title_label = QLabel("Select a video on YouTube or paste a URL.")
        self.video_title_label.setWordWrap(True)
        self.video_title_label.setObjectName("subtitleLabel")
        controls_layout.addWidget(self.video_title_label)

        # Dropdown 1: Format (Video vs Audio Only)
        controls_layout.addWidget(QLabel("1. Format:"))
        self.format_combo = QComboBox()
        self.format_combo.addItem("Video (MP4)", "video")
        self.format_combo.addItem("Audio Only (MP3)", "audio")
        self.format_combo.currentIndexChanged.connect(self._refresh_quality_dropdown)
        controls_layout.addWidget(self.format_combo)

        # Dropdown 2: Quality (144p -> Max)
        controls_layout.addWidget(QLabel("2. Quality:"))
        self.quality_combo = QComboBox()
        self._refresh_quality_dropdown()
        controls_layout.addWidget(self.quality_combo)

        # Save Folder Selector (Native Windows Explorer dialog)
        controls_layout.addWidget(QLabel("3. Save Location:"))
        folder_row = QHBoxLayout()
        self.folder_label = QLineEdit(self.download_dir)
        self.folder_label.setReadOnly(True)
        self.browse_btn = QPushButton("Choose Folder")
        self.browse_btn.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.folder_label)
        folder_row.addWidget(self.browse_btn)
        controls_layout.addLayout(folder_row)

        # Add to Queue Button
        self.add_queue_btn = QPushButton("Add to Download Queue")
        self.add_queue_btn.setObjectName("primaryButton")
        self.add_queue_btn.setFixedHeight(40)
        self.add_queue_btn.clicked.connect(self._add_to_queue)
        controls_layout.addWidget(self.add_queue_btn)

        # Progress Section
        self.status_label = QLabel("Status: Idle")
        controls_layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        controls_layout.addWidget(self.progress_bar)

        self.progress_detail_label = QLabel("0.0% (0 B / 0 B)")
        self.progress_detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        controls_layout.addWidget(self.progress_detail_label)

        # Queue List
        controls_layout.addWidget(QLabel("Download Queue (Sequential):"))
        self.queue_list = QListWidget()
        controls_layout.addWidget(self.queue_list, stretch=1)

        splitter.addWidget(browser_container)
        splitter.addWidget(controls_frame)
        splitter.setSizes([840, 440])

    def _apply_styles(self):
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #121212;
                color: #EAEAEA;
                font-family: "Segoe UI", sans-serif;
                font-size: 13px;
            }
            #controlPanel {
                background-color: #1C1C1E;
                border: 1px solid #2C2C2E;
                border-radius: 10px;
            }
            #subtitleLabel {
                color: #A0A0A8;
                font-size: 12px;
            }
            #toastBanner {
                background-color: #1E7E34;
                color: #FFFFFF;
                font-weight: bold;
                border-radius: 6px;
                padding: 6px;
            }
            QLineEdit, QComboBox, QListWidget {
                background-color: #2A2A2D;
                border: 1px solid #3A3A3D;
                border-radius: 6px;
                padding: 6px 8px;
                color: #FFFFFF;
            }
            QPushButton {
                background-color: #2E2E32;
                border: 1px solid #444448;
                border-radius: 6px;
                padding: 6px 12px;
                color: #FFFFFF;
            }
            QPushButton:hover {
                background-color: #3E3E44;
            }
            #primaryButton {
                background-color: #E53935;
                border: none;
                font-weight: bold;
                font-size: 14px;
            }
            #primaryButton:hover {
                background-color: #F44336;
            }
            QProgressBar {
                background-color: #2A2A2D;
                border: 1px solid #3A3A3D;
                border-radius: 6px;
                height: 18px;
                text-align: center;
            }
            QProgressBar::chunk {
                background-color: #E53935;
                border-radius: 5px;
            }
            """
        )

    def _setup_animations(self):
        # Smooth window fade-in on launch
        self.setWindowOpacity(0.0)
        self.startup_anim = QPropertyAnimation(self, b"windowOpacity")
        self.startup_anim.setDuration(450)
        self.startup_anim.setStartValue(0.0)
        self.startup_anim.setEndValue(1.0)
        self.startup_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.startup_anim.start()

        # Toast banner opacity effect
        self.toast_effect = QGraphicsOpacityEffect(self.toast_label)
        self.toast_label.setGraphicsEffect(self.toast_effect)

        self.toast_fade_in = QPropertyAnimation(self.toast_effect, b"opacity")
        self.toast_fade_in.setDuration(300)
        self.toast_fade_in.setStartValue(0.0)
        self.toast_fade_in.setEndValue(1.0)

        self.toast_fade_out = QPropertyAnimation(self.toast_effect, b"opacity")
        self.toast_fade_out.setDuration(400)
        self.toast_fade_out.setStartValue(1.0)
        self.toast_fade_out.setEndValue(0.0)
        self.toast_fade_out.finished.connect(self.toast_label.hide)

        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast_fade_out.start)

    def _show_toast(self, message: str):
        self.toast_label.setText(message)
        self.toast_label.show()
        self.toast_fade_out.stop()
        self.toast_fade_in.start()
        self.toast_timer.start(4000)

    def _on_browser_url_changed(self, qurl: QUrl):
        url_str = qurl.toString()
        is_video = "/watch?v=" in url_str or "/shorts/" in url_str
        if is_video and url_str != self.last_detected_url:
            self.last_detected_url = url_str
            self.url_input.setText(url_str)
            self._trigger_format_fetch()

    def _trigger_format_fetch(self):
        url = self.url_input.text().strip()
        if not url:
            return
        self.video_title_label.setText("Loading available qualities...")
        self.fetch_btn.setEnabled(False)

        thread = FormatFetcherThread(url)
        thread.formats_ready.connect(self._on_formats_ready)
        thread.fetch_error.connect(self._on_fetch_error)
        thread.finished.connect(lambda: self._cleanup_fetcher(thread))
        self.fetcher_threads.append(thread)
        thread.start()

    def _cleanup_fetcher(self, thread: FormatFetcherThread):
        if thread in self.fetcher_threads:
            self.fetcher_threads.remove(thread)
        self.fetch_btn.setEnabled(True)

    def _on_formats_ready(self, url: str, title: str, heights: List[int]):
        # Ignore stale responses if the user already moved to another video
        if url != self.url_input.text().strip():
            return
        self.current_title = title
        self.available_heights = heights
        self.video_title_label.setText(f"Selected: {title}")
        self._refresh_quality_dropdown()

    def _on_fetch_error(self, url: str, error_msg: str):
        if url != self.url_input.text().strip():
            return
        self.video_title_label.setText(f"Could not read video formats: {error_msg[:120]}")

    def _refresh_quality_dropdown(self):
        self.quality_combo.clear()
        mode = self.format_combo.currentData()

        if mode == "video":
            self.quality_combo.addItem("Best Available (Max)", "max")
            heights = self.available_heights or [2160, 1440, 1080, 720, 480, 360, 240, 144]
            for h in heights:
                label = f"{h}p (4K)" if h == 2160 else f"{h}p"
                self.quality_combo.addItem(label, str(h))
        else:
            self.quality_combo.addItem("Best Available Audio", "best")
            self.quality_combo.addItem("320 kbps", "320")
            self.quality_combo.addItem("192 kbps", "192")
            self.quality_combo.addItem("128 kbps", "128")

    def _choose_folder(self):
        chosen = QFileDialog.getExistingDirectory(
            self, "Select Download Folder", self.download_dir
        )
        if chosen:
            self.download_dir = chosen
            self.folder_label.setText(chosen)

    def _add_to_queue(self):
        url = self.url_input.text().strip()
        if not url:
            self.status_label.setText("Status: Paste a URL or click a video first.")
            return

        # Open folder selector if user hasn't verified a destination yet, or use chosen one
        if not os.path.isdir(self.download_dir):
            self._choose_folder()
            if not os.path.isdir(self.download_dir):
                return

        mode = self.format_combo.currentData()
        quality = self.quality_combo.currentData()
        quality_label = self.quality_combo.currentText()
        title = self.current_title if url == self.last_detected_url else url

        task = DownloadTask(
            url=url,
            title=title,
            mode=mode,
            quality=quality,
            save_dir=self.download_dir,
        )
        self.tasks.append(task)
        self.queue_list.addItem(f"[Queued] {title} ({mode.upper()} - {quality_label})")

        if self.download_worker is None or not self.download_worker.isRunning():
            self._start_next_in_queue()

    def _start_next_in_queue(self):
        next_index = None
        for i, task in enumerate(self.tasks):
            if task.status == "Queued":
                next_index = i
                break

        if next_index is None:
            self.active_task_index = None
            self.status_label.setText("Status: All queued downloads finished")
            return

        self.active_task_index = next_index
        task = self.tasks[next_index]
        task.status = "Downloading"
        self._update_queue_row(next_index, "Downloading")

        self.progress_bar.setValue(0)
        self.progress_detail_label.setText("0.0% (Starting...)")
        self.status_label.setText(f"Downloading: {task.title[:45]}")

        self.download_worker = DownloadWorker(task)
        self.download_worker.progress_updated.connect(self._on_progress_updated)
        self.download_worker.status_changed.connect(
            lambda msg: self.status_label.setText(f"Status: {msg}")
        )
        self.download_worker.task_finished.connect(self._on_task_finished)
        self.download_worker.start()

    def _update_queue_row(self, index: int, status_tag: str):
        task = self.tasks[index]
        item = self.queue_list.item(index)
        if item:
            item.setText(f"[{status_tag}] {task.title} ({task.mode.upper()} - {task.quality})")

    def _on_progress_updated(self, pct: int, detail_text: str):
        self.progress_bar.setValue(pct)
        self.progress_detail_label.setText(detail_text)

    def _on_task_finished(self, success: bool, message: str):
        if self.active_task_index is not None:
            task = self.tasks[self.active_task_index]
            if success:
                task.status = "Completed"
                self._update_queue_row(self.active_task_index, "Completed")
                self.status_label.setText("Your download completed")
                self._show_toast(f"Your download completed: {task.title[:50]}")
            else:
                task.status = "Failed"
                self._update_queue_row(self.active_task_index, "Failed")
                self.status_label.setText(message)

        self._start_next_in_queue()

    def closeEvent(self, event):
        if self.download_worker and self.download_worker.isRunning():
            self.download_worker.cancel()
            self.download_worker.wait(3000)
        self.browser.setUrl(QUrl("about:blank"))
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = YouTubeDownloaderApp()
    window.show()
    sys.exit(app.exec())