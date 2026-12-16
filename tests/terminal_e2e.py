"""Real Linux debuggers and PTY, with a Qt stand-in for Binary Ninja's console tabs."""
import importlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTabWidget, QTextEdit, QVBoxLayout, QWidget
from shiboken6 import delete, isValid

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
server = importlib.import_module(root.name + '.core.server')
terminal = importlib.import_module(root.name + '.binja.terminal')
app = QApplication([])


class ScriptingConsoleEdit(QTextEdit):
    pass


class ScriptingConsoleOutput(QPlainTextEdit):
    pass


class ScriptingConsole(QWidget):
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.input = ScriptingConsoleEdit()
        self.output = ScriptingConsoleOutput()
        self.output.setReadOnly(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.output)
        layout.addWidget(self.input)

    def getProviderName(self):
        if getattr(self, 'provider_unavailable', False):
            self.provider_calls += 1
            raise RuntimeError('libshiboken: Internal C++ object (binaryninjaui.ScriptingConsole) already deleted.')
        return self.name

    def title(self):
        return self.name

    def NotifyOutput(self, text):
        if getattr(self, 'drop_on_output', False):
            delete(self)
            self.objectName()
        self.output.insertPlainText(text)


class Host(QTabWidget):
    def __init__(self):
        super().__init__()
        self.file = object()
        for name in ('Python', 'Debugger'):
            self.addTab(ScriptingConsole(name), name)

    def contentActionHandler(self):
        return self

    def executeAction(self, name):
        assert name == 'Create Target Console'
        self.addTab(ScriptingConsole('Target'), 'Target')

    def sidebar(self):
        return self

    def mainWindow(self):
        return self

    def widgetWithTitle(self, kind, title):
        if getattr(self, 'before_launch', False):
            raise AssertionError('accessed Target before debugger launch')
        if getattr(self, 'broken_sidebar', False):
            raise RuntimeError('libshiboken: Internal C++ object (binaryninjaui.ScriptingConsole) already deleted.')
        if hasattr(self, 'stale'):
            return self.stale
        if kind == 'Console':
            return next((self.widget(i) for i in range(self.count()) if self.tabText(i) == title), None)

    def destroy_target(self):
        # The sidebar may briefly return the old Python wrapper after Qt removed the tab.
        self.stale = self.widget(2)
        self.removeTab(2)
        delete(self.stale)
        assert not isValid(self.stale)

    def recreate_target(self):
        del self.stale
        self.executeAction('Create Target Console')
        return self.widget(2)

    def getCurrentViewFrame(self):
        return self

    def getCurrentBinaryView(self):
        return self


def wait_for(predicate):
    deadline = time.monotonic() + 12
    while not predicate():
        if time.monotonic() >= deadline:
            raise TimeoutError('Timed out waiting for debugger/console')
        QTest.qWait(20)


def exercise(backend):
    port = server.free_port()
    exe = '/usr/bin/awk'
    program = 'BEGIN {printf "Ready: "; fflush()} {print "Received: " $0; exit}'
    bridge = terminal.Terminal([])
    host = Host()
    host.show()
    original = host.file
    host.before_launch = True
    notices = []
    route = terminal.TargetConsole(bridge, host, original, notices.append, notices.append)
    bridge.output.put('queued before console recreation\n')
    route.flush()
    host.before_launch = False
    host.executeAction('Create Target Console')
    host.destroy_target()
    route.started.set()
    route.flush()
    view = host.recreate_target()
    view.provider_unavailable = True
    view.provider_calls = 0
    view.drop_on_output = True
    route.flush()
    assert view.provider_calls == 0, 'touched the deleted provider binding'
    assert not isValid(view)
    host.executeAction('Create Target Console')
    view = host.widget(2)
    view.input.setParent(None)
    route.flush()
    assert 'queued before console recreation' in view.output.toPlainText(), 'input discovery blocked stdout'
    view.layout().addWidget(view.input)
    host.setCurrentIndex(2)
    view.input.setReadOnly(True)
    route.flush()
    route.missing_since = time.monotonic() - 4
    route.flush()
    assert route.input is None and any('ScriptingConsoleEdit' in n and 'read-only' in n for n in notices), notices
    view.input.setReadOnly(False)
    host.broken_sidebar = True
    view.provider_unavailable = True
    view.provider_calls = 0
    for _ in range(4):
        route.flush()
        assert route.input is view.input, 'live Target lost while sidebar returned stale data'
    assert notices[-1] == 'Target input connected: ScriptingConsoleEdit', notices
    wait_for(lambda: 'queued before console recreation' in view.output.toPlainText())
    tty = bridge.path
    cmd = server.command('lldb-server' if backend == 'LLDB' else 'gdbserver', backend, port,
                         argv=[exe, program])
    if backend == 'LLDB':
        commands = ['platform select remote-linux', f'platform connect connect://127.0.0.1:{port}',
                    'settings set target.auto-install-main-executable false', f'target create {exe}']
        launch = f"process launch --disable-aslr false -i {tty} -- '{program}'"
        args = ['lldb', '-b', '-x']
        paused = launch.replace('process launch ', 'process launch --stop-at-entry ')
        for c in commands + [paused, 'register read pc', 'process kill', paused, 'register read pc',
                             'continue', launch]:
            args.extend(['-o', c])
    else:
        args = ['gdb', '-nx', '-batch', exe, '-ex', f'target remote 127.0.0.1:{port}', '-ex', 'continue']
    try:
        with server.Server([], cmd, port, '/tmp', {}, tty=tty if backend == 'GDB' else None) as srv:
            with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as client:
                try:
                    log = bytearray()
                    if backend == 'LLDB':
                        os.set_blocking(client.stdout.fileno(), False)

                    def received(text):
                        if backend != 'LLDB':
                            return text in view.output.toPlainText()
                        # Native LLDB stdout must reach the host before any input is sent.
                        log.extend(client.stdout.read() or b'')
                        if text == 'Ready: ':
                            return log.endswith(b'\nReady: ')
                        return text.encode() in log

                    for i in range(2 if backend == 'LLDB' else 1):
                        if i:
                            host.destroy_target()
                            route.flush()
                            assert route.input is None
                            view = host.recreate_target()
                            view.provider_unavailable = True
                            view.provider_calls = 0
                            wait_for(lambda: route.input is view.input)
                        wait_for(lambda: received('Ready: ') or client.poll() is not None)
                        if client.poll() is not None:
                            raise AssertionError((log[-1200:], client.stdout.read(), srv.errors))
                        wait_for(lambda: route.input is view.input)
                        for index in (0, 1):
                            host.setCurrentIndex(index)
                            other = host.widget(index)
                            other.input.setPlainText('unrelated console')
                            QTest.keyClick(other.input, Qt.Key_Return)
                            assert not other.output.toPlainText()
                        host.setCurrentIndex(2)
                        # Simulate a sidebar which returns a valid but obsolete tab while
                        # the live editor is only accessible through keyboard focus.
                        view.output.setFocus()
                        host.broken_sidebar = False
                        host.stale = ScriptingConsole('Target')
                        host.stale.input.setReadOnly(True)
                        view.findChildren = lambda *args: []
                        route.flush()
                        view.input.setFocus()
                        assert app.focusWidget() is view.input
                        assert route.input is view.input, 'focused live Target missed before first Enter'
                        host.file = object()
                        view.input.setPlainText('wrong file')
                        QTest.keyClick(view.input, Qt.Key_Return)
                        assert 'wrong file' in view.input.toPlainText()
                        host.file = original
                        text = f'input {i} with spaces'
                        view.input.setPlainText(text)
                        QTest.keyClick(view.input, Qt.Key_Return)
                        assert not view.input.toPlainText()
                        wait_for(lambda: received('Received: ' + text))
                        del view.findChildren
                        delete(host.stale)
                        del host.stale
                        host.broken_sidebar = True
                        assert view.provider_calls == 0
                        if backend == 'LLDB':
                            assert 'Received: ' not in view.output.toPlainText()
                    assert client.wait(8) == 0
                    if backend == 'LLDB':
                        log.extend(client.stdout.read() or b'')
                        pcs = re.findall(rb'\b(?:rip|eip|pc)\s*=\s*0x[0-9a-f]+', log, re.I)
                        assert len(pcs) == 2 and b'error: ' not in log, log[-1600:]
                finally:
                    if client.poll() is None:
                        client.kill()
        assert srv.process.poll() is not None
    finally:
        if backend == 'GDB':
            host.destroy_target()
        route.close()
        if isValid(view):
            view.input.setPlainText('after closure')
            QTest.keyClick(view.input, Qt.Key_Return)
            assert 'after closure' in view.input.toPlainText()
        host.close()
        bridge.close()
    assert bridge.process.poll() is not None and not os.path.exists(tty)
    print(backend, 'input, output and cleanup OK')


if __name__ == '__main__':
    for name in sys.argv[1:] or ['LLDB', 'GDB']:
        exercise(name)
