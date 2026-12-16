"""Route the debugger toolbar's Launch button for files already launched in WSL."""
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QToolBar
from shiboken6 import isValid


class PlayButton(QObject):
    key = 'wsldbg.play'

    def __init__(self, context, launch):
        super().__init__()
        self.context = context
        self.launch = launch
        self.pressed = None
        self.retries = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)

    def remember(self, file):
        # FileMetadata survives rebases and view replacement, but not closing the file.
        file.session_data[self.key] = True
        self.schedule()

    def schedule(self):
        # Binary Ninja can notify us before the replacement frame has a toolbar.
        self.retries = 20
        self.timer.start(0)

    def target(self):
        context = self.context()
        frame = context.getCurrentViewFrame() if context and isValid(context) else None
        if frame is None or not isValid(frame):
            return None, None
        view = frame.getCurrentBinaryView()
        if view is None or view.view_type != 'ELF' or not view.file.session_data.get(self.key):
            return None, None
        sidebar = frame.getSidebar() or context.sidebar()
        panel = sidebar.widget('Debugger') if sidebar is not None and isValid(sidebar) else None
        if panel is not None and isValid(panel):
            for toolbar in panel.findChildren(QToolBar):
                if toolbar.inherits('DebugControlsWidget'):
                    for action in toolbar.actions():
                        if action.text() == 'Launch':
                            return view, toolbar.widgetForAction(action)
        return view, None

    def refresh(self):
        try:
            view, button = self.target()
            if view is None:
                return
            if button is not None and isValid(button):
                # Reinstalling the same Qt filter never adds a second copy.
                button.installEventFilter(self)
                return
        except RuntimeError as exc:
            if 'already deleted' not in str(exc):
                raise
        if self.retries:
            self.retries -= 1
            self.timer.start(100)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind in (QEvent.Hide, QEvent.UngrabMouse):
            self.pressed = None
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            return False
        if event.button() != Qt.LeftButton:
            return False
        if kind == QEvent.MouseButtonRelease and self.pressed is None:
            return False
        pressed, self.pressed = self.pressed, None
        try:
            view, current = self.target()
        except RuntimeError as exc:
            if 'already deleted' not in str(exc):
                raise
            self.schedule()
            return True
        if current is not button or not button.isEnabled() or not button.isVisible():
            return pressed is not None
        if kind == QEvent.MouseButtonPress:
            self.pressed = view.file
        elif (kind == QEvent.MouseButtonRelease and pressed == view.file
              and button.rect().contains(event.position().toPoint())):
            self.launch(view)
        return True
