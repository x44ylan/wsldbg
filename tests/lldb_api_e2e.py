"""Linux integration check using the asynchronous LLDB API and the real wsldbg transport.

Requires the matching LLDB Python bindings, lldb-server, gcc and PySide6.
The host widget is simulated; tests/windows.md covers the actual Binary Ninja UI.
"""
import hashlib
import importlib
import os
import platform
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import lldb
from terminal_e2e import Host, QTest, Qt, root, terminal, wait_for
from PySide6.QtWidgets import QToolBar
from shiboken6 import delete

session = importlib.import_module(root.name + '.core.session')
settings = importlib.import_module(root.name + '.core.settings')
wsl = importlib.import_module(root.name + '.core.wsl')
play = importlib.import_module(root.name + '.binja.play')


class DebugControlsWidget(QToolBar):
    """Mirror Binary Ninja's separate Launch and Resume actions on a real Qt toolbar."""
    def __init__(self, host, native):
        super().__init__(host)
        self.launch = self.addAction('Launch', lambda: native.append('Launch'))
        self.resume = self.addAction('Resume', lambda: native.append('Resume'))
        self.resume.setVisible(False)
        self.show()
        QTest.qWait(20)

    def click(self, action):
        button = self.widgetForAction(action)
        assert button.isVisible() and button.isEnabled()
        QTest.mouseClick(button, Qt.LeftButton)


class LocalTarget(session.Target):
    def open_terminal(self):
        self.bridge = terminal.Terminal(self.guest.prefix)
        return self.bridge.path


class Listener:
    """Read process stdout/stderr only when LLDB notifies the adapter."""
    def __init__(self, debugger):
        self.listener = debugger.GetListener()
        self.output = ''
        self.states = []

    def pump(self):
        event = lldb.SBEvent()
        while self.listener.GetNextEvent(event):
            if not lldb.SBProcess.EventIsProcessEvent(event):
                continue
            proc = lldb.SBProcess.GetProcessFromEvent(event)
            flags = event.GetType()
            if flags & lldb.SBProcess.eBroadcastBitStateChanged:
                self.states.append(lldb.SBProcess.GetStateFromEvent(event))
            elif flags & (lldb.SBProcess.eBroadcastBitSTDOUT | lldb.SBProcess.eBroadcastBitSTDERR):
                for read in (proc.GetSTDOUT, proc.GetSTDERR):
                    while chunk := read(1024):
                        self.output += chunk

    def until(self, predicate, label):
        deadline = time.monotonic() + 8
        while True:
            self.pump()
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f'{label}: states={self.states}, output={self.output[-400:]!r}')
            QTest.qWait(10)

    def state(self, state):
        self.until(lambda: state in self.states, lldb.SBDebugger.StateAsCString(state))
        del self.states[:self.states.index(state) + 1]

    def expect(self, value):
        self.until(lambda: value in self.output, value)


def checked(error):
    if error.Fail():
        raise RuntimeError(error.GetCString())


def command(debugger, text):
    result = lldb.SBCommandReturnObject()
    debugger.GetCommandInterpreter().HandleCommand(text, result)
    if not result.Succeeded():
        raise RuntimeError(f'{text}: {result.GetError()}')


def enter(view, line):
    view.input.setPlainText(line)
    QTest.keyClick(view.input, Qt.Key_Return)
    assert not view.input.toPlainText(), 'input not accepted by the Target editor'


def exercise(exe):
    guest = wsl.Guest('local')
    guest.prefix = []  # Run guest-side helpers directly on Linux instead of via wsl.exe.
    target = LocalTarget(str(exe), guest, settings.DEFAULTS.copy())
    host = Host()
    host.file = SimpleNamespace(session_data={})
    host.view_type = 'ELF'
    host.show()
    native, requests = [], []
    controls = DebugControlsWidget(host, native)
    host.getSidebar = lambda: SimpleNamespace(widget=lambda name: host if name == 'Debugger' else None)
    router = play.PlayButton(lambda: host, requests.append)
    router.refresh()
    controls.click(controls.launch)
    assert native == ['Launch'] and not requests
    dbg = lldb.SBDebugger.Create(False)
    proc = route = None
    pids = []
    before = hashlib.sha256(exe.read_bytes()).digest()
    try:
        target.prepare(lambda _: False)
        server = target.server
        route = terminal.TargetConsole(target.bridge, host, host.file)
        host.executeAction('Create Target Console')
        route.started.set()
        dbg.SetAsync(True)
        command(dbg, 'platform select remote-linux')
        command(dbg, f'platform connect connect://127.0.0.1:{target.port}')
        command(dbg, 'settings set target.auto-install-main-executable false')
        for cycle in range(5):
            if cycle:
                delete(controls)
                router.schedule()
                QTest.qWait(50)  # The replacement frame exists before its toolbar.
                controls = DebugControlsWidget(host, native)
                QTest.qWait(200)
                original = host.file
                host.file = SimpleNamespace(session_data={})
                controls.click(controls.launch)
                assert native.pop() == 'Launch' and not requests
                host.file = original
                controls.click(controls.launch)
                assert requests == [host] and native == ['Launch'], (requests, native)
                requests.clear()
                host.destroy_target()
                route.flush()
                host.recreate_target()
            host.setCurrentIndex(2)
            view = host.widget(2)
            wait_for(lambda: route.input is view.input)
            events = Listener(dbg)
            obj = dbg.CreateTargetWithFileAndArch(target.exe, platform.machine())
            assert obj.IsValid(), 'target creation failed'
            bp = obj.BreakpointCreateByName('main')
            assert bp.GetNumLocations() > 0, 'main unresolved'
            command(dbg, f'platform settings -w "{target.cwd}"')
            command(dbg, f'process launch --working-dir "{target.cwd}" --disable-aslr false --stdin "{target.tty}"')
            proc = obj.GetProcess()
            events.state(lldb.eStateStopped)
            thread = proc.GetSelectedThread()
            assert thread.GetStopReason() == lldb.eStopReasonBreakpoint
            pc = thread.GetFrameAtIndex(0).GetPC()
            assert pc not in (0, lldb.LLDB_INVALID_ADDRESS)
            thread.StepInstruction(False)
            events.state(lldb.eStateStopped)
            assert proc.GetSelectedThread().GetFrameAtIndex(0).GetPC() != pc
            pid = proc.GetProcessID()
            pids.append(pid)
            router.remember(host.file)
            controls.launch.setVisible(False)
            controls.resume.setVisible(True)
            QTest.qWait(20)
            controls.click(controls.resume)
            assert native.pop() == 'Resume' and not requests
            checked(proc.Continue())
            events.expect(f'started pid={pid}')
            events.expect('Input 1: ')
            checked(proc.Stop())
            events.state(lldb.eStateStopped)
            if cycle == 0:
                enter(view, 'must stay in the old process')
                wait_for(lambda: 'must stay in the old process' in view.output.toPlainText())
                checked(proc.Kill())
                events.state(lldb.eStateExited)
                assert target.bridge.reset(), 'PTY did not acknowledge the restart boundary'
                print('PASS: breakpoint, step, async prompt, pause and kill with input pending')
                continue
            assert 'must stay in the old process' not in events.output, events.output
            checked(proc.Continue())
            for n, line in enumerate((f'run {cycle} with spaces', '', 'café 雪'), 1):
                events.expect(f'Input {n}: ')
                enter(view, line)
                events.expect(f'Accepted {n}: [{line}]')
            events.state(lldb.eStateExited)
            assert proc.GetExitStatus() == 0
            assert events.output.count('Complete') == 1 and events.output.count('Accepted ') == 3, events.output
            print(f'PASS: cycle {cycle} PID {pid}, 3 exact responses and clean exit')
        assert len(set(pids)) == len(pids)
        print('PASS: native Resume, WSL Play after kill and exit, replaced toolbars and other-file isolation')
    finally:
        if proc and proc.IsValid() and proc.GetState() not in (lldb.eStateExited, lldb.eStateDetached):
            proc.Kill()
        lldb.SBDebugger.Destroy(dbg)
        if route:
            route.close()
        host.close()
        target.close()
        if hasattr(target, 'bridge'):
            target.bridge.close()
    assert before == hashlib.sha256(exe.read_bytes()).digest(), 'ELF changed'
    assert server.process.poll() is not None and target.bridge.process.poll() is not None
    assert not any(t.is_alive() for t in server.threads + target.bridge.threads)
    assert not any(Path(f'/proc/{pid}').exists() for pid in pids)
    assert not os.path.exists(target.tty)
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(('127.0.0.1', target.port)) != 0
    print('PASS: stable ELF hash; target PIDs, PTY, processes, listener and helper threads released')


if __name__ == '__main__':
    lldb.SBDebugger.Initialize()
    try:
        with tempfile.TemporaryDirectory(prefix='wsldbg check ') as folder:
            binary = Path(folder) / 'interactive test'
            subprocess.run(['gcc', '-g', '-O0', '-fPIE', '-pie', str(root / 'tests/interactive.c'),
                            '-o', str(binary)], check=True)
            exercise(binary)
    finally:
        lldb.SBDebugger.Terminate()
