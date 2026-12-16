import base64
import codecs
import queue
import re
import subprocess
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QWidget
from shiboken6 import isValid

from ..core.wsl import HIDDEN


class Terminal:
    def __init__(self, prefix):
        source = (Path(__file__).parents[1] / 'core' / 'pty_bridge.py').read_text('utf8')
        self.output = queue.Queue(maxsize=64)
        self.input = queue.Queue(maxsize=32)
        self.closed = threading.Event()
        self.ready = threading.Event()
        self.flushed = threading.Event()
        self.accepting = threading.Event()
        self.accepting.set()
        self.path = ''
        self.process = subprocess.Popen([*prefix, 'python3', '-u', '-c', source], creationflags=HIDDEN,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.threads = [threading.Thread(target=fn, daemon=True) for fn in (self.read, self.write)]
        for thread in self.threads:
            thread.start()
        if not self.ready.wait(10) or not re.fullmatch(r'/dev/pts/\d+', self.path):
            self.close()
            raise RuntimeError(f'WSL terminal unavailable: {self.path or "check python3 in WSL"}')

    def read(self):
        stream = self.process.stdout
        self.path = stream.readline(4096).decode(errors='replace').strip()
        self.ready.set()
        decoder = codecs.getincrementaldecoder('utf8')('replace')
        for frame in stream:
            if frame == b'\n':
                decoder.reset()
                self.flushed.set()
                continue
            text = decoder.decode(base64.b64decode(frame))
            while not self.closed.is_set() and self.accepting.is_set():
                try:
                    self.output.put(text, timeout=.1)
                    break
                except queue.Full:
                    continue

    def write(self):
        try:
            with self.process.stdin as stream:
                while not self.closed.is_set():
                    data = self.input.get()
                    if data is None:
                        break
                    stream.write(base64.b64encode(data) + b'\n')
                    stream.flush()
        except BrokenPipeError:
            pass

    def reset(self):
        # Wait only on the relay, never on Qt or a synchronous debugger command.
        if self.closed.is_set() or not self.accepting.is_set():
            return False
        self.accepting.clear()
        self.flushed.clear()
        for channel in (self.input, self.output):
            while True:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    break
        self.input.put_nowait(b'')
        if not self.flushed.wait(.75):
            return False
        self.accepting.set()
        return True

    def close(self):
        self.closed.set()
        try:
            self.input.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.process.wait(2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        for thread in self.threads:
            thread.join(1)
        self.process.stdout.close()


class TargetConsole(QObject):
    """Bind only the Target editor belonging to the launching Binary Ninja context."""

    def __init__(self, bridge, context, file, diagnostic=None, info=None):
        super().__init__()
        self.bridge = bridge
        self.context = context
        self.file = file
        self.started = threading.Event()
        self.input = None
        self.pending = ''
        self.diagnostic = diagnostic
        self.info = info
        self.connected_reported = False
        self.reported = False
        self.missing_since = None
        self.missing_reported = False
        self.closed = False
        if not self.active():
            raise RuntimeError('Switch back to the ELF before starting WSL debugging.')
        # Binary Ninja owns the console and creates it in response to LaunchEventType.
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.flush)
        self.timer.start(40)
        QApplication.instance().focusChanged.connect(self.focus_changed)

    def active(self):
        if self.context is None or not isValid(self.context):
            return False
        frame = self.context.getCurrentViewFrame()
        view = frame.getCurrentBinaryView() if frame is not None and isValid(frame) else None
        return view is not None and view.file == self.file

    def focus_changed(self, old, new):
        # Bind before the first Enter, even when the tab was just replaced.
        if new is not None and isValid(new) and new.inherits('QTextEdit'):
            self.flush()

    def focused_target(self):
        # A rebased view can have a live editor before the sidebar points at it.
        editor = QApplication.focusWidget()
        if (editor is None or not isValid(editor) or not editor.inherits('ScriptingConsoleEdit')
                or editor.property('readOnly') is not False):
            return None
        parent = editor.parentWidget()
        while parent is not None and isValid(parent):
            if parent.inherits('ScriptingConsole'):
                if (self.context.mainWindow().isAncestorOf(parent)
                        and getattr(parent, 'title', lambda: '')() == 'Target'):
                    return parent, editor
                break
            parent = parent.parentWidget()
        return None

    def find_target(self):
        focused = self.focused_target()
        if focused:
            return focused
        # The sidebar can still point to the previous console while the ELF is rebased.
        # Resolve the editor in the same call, before releasing any Qt parent wrappers.
        try:
            sidebar = getattr(self.context, 'sidebar', lambda: None)()
            lookup = getattr(sidebar, 'widgetWithTitle', None)
            if lookup and isValid(sidebar):
                console = lookup('Console', 'Target')
                if console is not None and isValid(console):
                    return console, self.find_editor(console)
        except RuntimeError as exc:
            if 'already deleted' not in str(exc):
                raise

        matches = []
        for widget in self.context.mainWindow().findChildren(QWidget):
            try:
                if (isValid(widget) and widget.inherits('ScriptingConsole')
                        and getattr(widget, 'title', lambda: '')() == 'Target'):
                    matches.append((widget, self.find_editor(widget)))
            except RuntimeError as exc:
                if 'already deleted' not in str(exc):
                    raise
        return matches[0] if len(matches) == 1 else (None, None)

    @staticmethod
    def find_editor(console):
        # Check the C++ metaobject: PySide may expose a less specific Python wrapper.
        editors = [w for w in console.findChildren(QWidget) if isValid(w) and w.inherits('QTextEdit')]
        inputs = [w for w in editors if w.inherits('ScriptingConsoleEdit')] or editors
        inputs = [w for w in inputs if w.property('readOnly') is False]
        return inputs[0] if len(inputs) == 1 else None

    @staticmethod
    def describe(console):
        if console is None:
            return 'Target tab unavailable'
        editors = []
        for widget in console.findChildren(QWidget):
            if isValid(widget) and (widget.inherits('QTextEdit') or widget.inherits('QPlainTextEdit')):
                state = 'read-only' if widget.property('readOnly') else 'writable'
                editors.append(f'{widget.metaObject().className()} ({state})')
        details = ', '.join(editors) or 'no text widgets'
        return f'Target input unavailable; {console.metaObject().className()}: {details}'

    def unbind(self):
        editor, self.input = self.input, None
        if editor is not None and isValid(editor):
            try:
                editor.removeEventFilter(self)
            except RuntimeError as exc:
                if 'already deleted' not in str(exc):
                    raise

    def recover(self, exc):
        if 'already deleted' not in str(exc):
            raise exc
        self.unbind()
        if self.diagnostic and not self.reported:
            self.reported = True
            self.diagnostic('Target tab replaced; retrying.\n' + traceback.format_exc())

    def refresh(self):
        console, editor = self.find_target()
        if self.input is not editor:
            self.unbind()
            if editor is not None and isValid(editor):
                editor.installEventFilter(self)
                self.input = editor
        return console

    def eventFilter(self, obj, event):
        if (obj is not self.input or not isValid(obj) or event.type() != QEvent.KeyPress
                or event.key() not in (Qt.Key_Return, Qt.Key_Enter)
                or event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
                or self.closed or self.bridge.closed.is_set()):
            return False
        try:
            if not self.active() or self.refresh() is None or obj is not self.input:
                return False
            if not self.bridge.accepting.is_set() or not self.started.is_set():
                return True
            try:
                self.bridge.input.put_nowait((obj.property('plainText') + '\n').encode())
            except queue.Full:
                obj.setToolTip('Waiting for the program to read input')
            else:
                obj.setProperty('plainText', '')
        except RuntimeError as exc:
            self.recover(exc)
        return True

    def flush(self):
        if self.closed or not self.started.is_set():
            return
        try:
            if not self.active():
                self.unbind()
                return
            console = self.refresh()
            if self.input is not None:
                self.missing_since = None
                if self.info and (not self.connected_reported or self.missing_reported):
                    self.info(f'Target input connected: {self.input.metaObject().className()}')
                    self.connected_reported = True
                self.missing_reported = False
            elif self.missing_since is None:
                self.missing_since = time.monotonic()
            elif self.diagnostic and not self.missing_reported and time.monotonic() - self.missing_since > 3:
                self.diagnostic(self.describe(console) + '. Click the Target input field to reconnect.')
                self.missing_reported = True
            if console is not None:
                self.deliver(console)
        except RuntimeError as exc:
            self.recover(exc)

    def deliver(self, console):
        # Keep the batch until the write succeeds, even if the tab dies mid-call.
        if not self.pending:
            chunks = []
            for _ in range(8):
                try:
                    chunks.append(self.bridge.output.get_nowait())
                except queue.Empty:
                    break
            self.pending = ''.join(chunks).replace('\r\n', '\n')
        if not self.pending:
            return
        notify = getattr(console, 'NotifyOutput', None)
        if notify:
            notify(self.pending)
            self.pending = ''
            return
        outputs = [w for w in console.findChildren(QPlainTextEdit) if isValid(w) and w.inherits('ScriptingConsoleOutput')]
        if len(outputs) != 1:
            return
        cursor = QTextCursor(outputs[0].document())
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(self.pending)
        self.pending = ''
        bar = outputs[0].verticalScrollBar()
        bar.setValue(bar.maximum())

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        QApplication.instance().focusChanged.disconnect(self.focus_changed)
        self.unbind()
        self.deleteLater()
