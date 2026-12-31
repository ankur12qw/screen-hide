"""OverAI for Windows: a private, always-on-top AI chat window.

The window is excluded from screen sharing and recording (Teams, Zoom, Meet,
OBS, Snipping Tool) via SetWindowDisplayAffinity. It also stays out of the
taskbar and Alt+Tab. Toggle it with a global hotkey.

Run:  python overai_win.py
Hotkey: Ctrl+Alt+G (show/hide). Esc hides it, Ctrl+Q quits (when focused).

Limits: this hides the window from *software capture* only. A mirrored
(duplicate) display or a camera pointed at your screen still shows it. Use
"Extend" display mode when projecting and keep the window on your own screen.
"""

import ctypes
import json
import sys
import threading
from ctypes import wintypes
from pathlib import Path

from PyQt6.QtCore import QPoint, Qt, QUrl, pyqtSignal, QObject
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEnginePermission, QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

AI_SERVICES = {
    "ChatGPT": "https://chat.openai.com",
    "Claude": "https://claude.ai/chat",
    "Gemini": "https://gemini.google.com",
    "Grok": "https://grok.com",
    "DeepSeek": "https://chat.deepseek.com",
    "Perplexity": "https://www.perplexity.ai",
}
DEFAULT_SERVICE = "ChatGPT"

DATA_DIR = Path.home() / ".overai"
CONFIG_FILE = DATA_DIR / "config.json"

# Hotkey: Ctrl+Alt+G
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
HOTKEY_MODS = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
HOTKEY_VK = ord("G")
HOTKEY_ID = 1
WM_HOTKEY = 0x0312

WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Windows 10 2004+
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

user32 = ctypes.windll.user32


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {}


def save_config(**updates) -> None:
    cfg = load_config()
    cfg.update(updates)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg))


class HotkeyListener(QObject):
    """Runs a Win32 message loop on a thread and emits a signal on the hotkey."""

    triggered = pyqtSignal()

    def start(self) -> None:
        self._ready = threading.Event()
        self._ok = False
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(2)
        if not self._ok:
            print("Could not register Ctrl+Alt+G (already used by another app).")

    def _run(self) -> None:
        self._ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, HOTKEY_MODS, HOTKEY_VK))
        self._ready.set()
        if not self._ok:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.triggered.emit()


class Overlay(QWidget):
    BAR_STYLE = "background:#202123; color:#ddd;"

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setWindowTitle("Notepad")  # neutral title
        self.resize(480, 640)
        self.setWindowOpacity(0.92)
        self._drag_pos: QPoint | None = None

        # Persistent profile so you stay logged in between runs.
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile("overai", self)
        self.profile.setPersistentStoragePath(str(DATA_DIR / "storage"))
        self.profile.setCachePath(str(DATA_DIR / "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        self.view = QWebEngineView(self)
        page = QWebEnginePage(self.profile, self.view)
        page.permissionRequested.connect(self.on_permission)
        self.view.setPage(page)

        bar = QWidget(self)
        bar.setStyleSheet(self.BAR_STYLE)
        bar.setFixedHeight(30)
        row = QHBoxLayout(bar)
        row.setContentsMargins(6, 2, 6, 2)

        self.selector = QComboBox()
        self.selector.addItems(AI_SERVICES.keys())
        saved = load_config().get("service", DEFAULT_SERVICE)
        self.selector.setCurrentText(saved if saved in AI_SERVICES else DEFAULT_SERVICE)
        self.selector.currentTextChanged.connect(self.change_service)
        row.addWidget(self.selector)
        row.addStretch(1)

        for text, tip, slot in (
            ("◐−", "More transparent", lambda: self.step_opacity(-0.1)),
            ("◐+", "Less transparent", lambda: self.step_opacity(0.1)),
            ("—", "Hide window (Ctrl+Alt+G to show again)", self.hide),
            ("✕", "Quit", QApplication.quit),
        ):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setFixedSize(30, 22)
            b.setFlat(True)
            b.clicked.connect(slot)
            row.addWidget(b)
        self.bar = bar

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addWidget(self.view)

        self.view.load(QUrl(AI_SERVICES[self.selector.currentText()]))

    # --- Windows-specific hardening -------------------------------------
    def apply_stealth(self) -> None:
        hwnd = int(self.winId())
        ok = user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE)
        if not ok:
            print("SetWindowDisplayAffinity failed (needs Windows 10 2004 or newer).")
        # Keep it out of the taskbar and Alt+Tab.
        style = user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, style)

    # --- Behaviour --------------------------------------------------------
    def on_permission(self, permission) -> None:
        """Allow microphone access so the chat sites' voice input works."""
        if permission.permissionType() in (
            QWebEnginePermission.PermissionType.MediaAudioCapture,
            QWebEnginePermission.PermissionType.MediaAudioVideoCapture,
        ):
            permission.grant()

    def change_service(self, name: str) -> None:
        save_config(service=name)
        self.view.load(QUrl(AI_SERVICES[name]))

    def step_opacity(self, delta: float) -> None:
        self.setWindowOpacity(min(1.0, max(0.2, self.windowOpacity() + delta)))

    def toggle(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self.view.setFocus()

    # --- Dragging by the top bar ----------------------------------------
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= self.bar.height():
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag_pos is not None:
            self.move(e.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag_pos = None

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
        elif e.key() == Qt.Key.Key_Q and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            QApplication.quit()
        else:
            super().keyPressEvent(e)


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    overlay = Overlay()
    overlay.show()
    overlay.apply_stealth()  # needs a created native window

    hotkey = HotkeyListener()
    hotkey.triggered.connect(overlay.toggle)
    hotkey.start()

    # No tray icon on purpose (it would be visible). Quit with Ctrl+Q while the
    # window is focused, or end the process.
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
