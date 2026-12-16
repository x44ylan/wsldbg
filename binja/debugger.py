import ctypes
import json
import re
import threading
import time
from contextlib import ExitStack, contextmanager

import binaryninja as bn
from binaryninja.enums import SettingsScope
from binaryninja.debugger import DebuggerController, DebuggerEventType as Event, _debuggercore

from ..core.session import Target
from . import terminal


def lldb_settings(dbg):
    dbg.adapter_type = 'LLDB'
    # The controller initializes the adapter lazily and returns an owned settings reference.
    get_settings = getattr(_debuggercore, 'BNDebuggerGetAdapterSettings', None)
    if get_settings is not None:
        handle = get_settings(dbg.handle)
        if not handle:
            raise RuntimeError('Binary Ninja could not initialize its LLDB adapter.')
        return bn.Settings(handle=ctypes.cast(handle, ctypes.POINTER(bn.core.BNSettings)))

    # Older bindings: reading input_file initializes the adapter before schema lookup.
    _ = dbg.input_file
    settings = bn.Settings('LLDBAdapterSettings')
    settings.set_resource_id('lldb_adapter_settings')
    return settings


@contextmanager
def temporary_settings(settings, view, values):
    scope = SettingsScope.SettingsResourceScope if view else SettingsScope.SettingsUserScope
    saved = {}
    try:
        for key, value in values.items():
            if not settings.contains(key):
                raise RuntimeError(f'Binary Ninja {bn.core_version()}: debugger setting unavailable: {key}')
            saved[key] = settings.get_json_with_scope(key, view, scope)
            if not settings.set_json(key, json.dumps(value), view, scope):
                raise RuntimeError(f'Cannot set {key}')
        yield
    finally:
        for key, (old, source) in saved.items():
            if json.loads(settings.get_json(key, view)) != values[key]:
                continue  # Preserve changes made by the user during this session.
            if source == scope:
                settings.set_json(key, old, view, scope)
            else:
                settings.reset(key, view, scope)


def safe_text(text):
    if any(c in text for c in '"`\\\n\r\0'):
        raise ValueError('Unsupported LLDB quoting. Use the GDB backend for these values.')
    return text


class Session(Target):
    def __init__(self, bv, guest, cfg, pid):
        super().__init__(bv.file.original_filename, guest, cfg, pid)
        self.view = bv
        self.dbg = DebuggerController(bv)
        self.original_adapter = self.dbg.adapter_type
        self.platform = False
        self.bridge = None
        self.console_ready = None
        self.resources = ExitStack()
        self.pending = None
        self.event_lock = threading.Lock()
        self.closed = False
        self.starting = False
        self.play_ready = False

    def open_terminal(self):
        from binaryninjaui import UIContext
        from .ui import VERSION, prompt

        self.bridge = terminal.Terminal(self.guest.prefix)
        self.resources.callback(self.bridge.close)
        route = prompt(lambda: terminal.TargetConsole(
            self.bridge, UIContext.activeContext(), self.view.file,
            lambda detail: bn.log_warn(f'wsldbg {VERSION}: {detail}'),
            lambda detail: bn.log_info(f'wsldbg {VERSION}: {detail}')))
        self.console_ready = route.started
        self.resources.callback(prompt, route.close)
        return self.bridge.path

    def on_event(self, event):
        # Never call synchronous debugger APIs from the debugger dispatch thread.
        with self.event_lock:
            if self.closed:
                return
            if not self.pid and (event.type == Event.TargetExitedEventType or
                                 (not self.play_ready and event.type in (Event.TargetStoppedEventType, Event.ResumeEventType))):
                from .ui import play
                self.play_ready = True
                file = self.view.file
                bn.execute_on_main_thread(lambda: play.remember(file))
            if event.type in (Event.LaunchEventType, Event.TargetStoppedEventType,
                              Event.ResumeEventType, Event.RestartEventType):
                if self.console_ready is not None:
                    self.console_ready.set()
                self.starting = False
                if self.pending:
                    self.pending.cancel()
                    self.pending = None
            elif event.type in (Event.TargetExitedEventType, Event.DetachedEventType, Event.LaunchFailureEventType):
                self.starting = False
                if self.bridge and self.lldb and event.type == Event.TargetExitedEventType:
                    self.console_ready.clear()
                    if not self.bridge.reset():
                        bn.log_error('WSL: terminal reset failed. Stop WSL Debugging before launching again.')
                if self.pending:
                    self.pending.cancel()
                # Native Restart emits TargetExited followed by Launch, without a restart notification.
                timer = threading.Timer(1.0, lambda: ended(self, timer, event.type))
                timer.daemon = True
                self.pending = timer
                timer.start()

    def launch(self):
        dbg = self.dbg
        is_remote = getattr(_debuggercore, 'BNDebuggerIsConnectedToDebugServer', None)
        if is_remote and is_remote(dbg.handle):
            raise RuntimeError('Disconnect the existing Binary Ninja debug server first.')
        self.resources.callback(setattr, dbg, 'adapter_type', self.original_adapter)
        settings = lldb_settings(dbg)
        view = dbg.data or self.view
        values = {'common.inputFile': self.exe, 'common.initialLLDBCommand': []}
        if self.lldb:
            values.update({
                'debugServer.disableAutoInstall': True, 'debugServer.platform': 'remote-linux',
                'debugServer.ipAddress': '127.0.0.1', 'debugServer.port': self.port,
                'launch.executablePath': safe_text(self.exe), 'launch.workingDirectory': safe_text(self.cwd),
                'launch.commandLineArguments': ' '.join('"' + safe_text(a) + '"' for a in self.args),
                'launch.environmentVariables': [safe_text(f'{k}={v}') for k, v in self.env.items()],
                'launch.disableAslr': self.cfg['disable_aslr'], 'launch.terminalEmulator': False,
                # Let LLDB publish stdout and stderr to Binary Ninja's native Target console.
                'launch.redirectStdin': self.tty or '', 'launch.redirectStdout': '', 'launch.redirectStderr': '',
            })
            if self.pid:
                values['attach.pid'] = self.pid
        else:
            values.update({'connect.ipAddress': '127.0.0.1', 'connect.port': self.port,
                           'connect.processPlugin': 'gdb-remote'})
        self.resources.enter_context(temporary_settings(settings, view, values))
        stop_at_entry = self.cfg['entry'] and not self.pid
        preferences = {'debugger.stopAtEntryPoint': stop_at_entry}
        if self.lldb and stop_at_entry and view.entry_function is None:
            preferences['debugger.stopAtSystemEntryPoint'] = True
            bn.log_info('WSL: no analyzed entry function; stopping at the system entry point.')
        self.resources.enter_context(temporary_settings(bn.Settings(), None, preferences))
        if self.lldb:
            if not settings.get_bool('debugServer.disableAutoInstall', view):
                raise RuntimeError('LLDB auto-install protection unavailable')
            if not self.pid and (dbg.executable_path != self.exe or dbg.working_directory != self.cwd):
                raise RuntimeError('LLDB did not retain the WSL executable or working directory.')
            if self.tty and any(settings.get_string(key, view) != values[key] for key in
                                ('launch.redirectStdin', 'launch.redirectStdout', 'launch.redirectStderr')):
                raise RuntimeError('LLDB did not retain the WSL terminal settings.')
            for _ in range(8):
                if dbg.connect_to_debug_server():
                    self.platform = True
                    self.resources.callback(dbg.disconnect_from_debug_server)
                    break
                time.sleep(.25)
            if not self.platform:
                raise RuntimeError('LLDB connection failed. Check WSL localhost forwarding or use GDB.')
            check = dbg.execute_backend_command('settings show target.auto-install-main-executable')
            if not re.search(r'=\s*false\b', check, re.I):
                raise RuntimeError('Cannot verify LLDB auto-install is disabled. Use GDB.')
            bn.log_info('WSL: ' + dbg.execute_backend_command('version').strip())
        index = dbg.register_event_callback(self.on_event, 'wsldbg')
        self.resources.callback(dbg.remove_event_callback, index)
        self.start()

    def start(self):
        self.starting = True
        start = (self.dbg.attach if self.pid else self.dbg.launch) if self.lldb else self.dbg.connect
        if not start():
            self.starting = False
            raise RuntimeError('Binary Ninja rejected the debugger start request. Check the debugger log.')

    def stop(self):
        if self.dbg.connected:
            if self.pid:
                self.dbg.detach_and_wait(10000)
            else:
                self.dbg.quit_and_wait(10000)
            if self.dbg.connected:
                raise RuntimeError('Debugger still connected. Stop it in Binary Ninja and retry.')
        self.close()

    def close(self):
        with self.event_lock:
            self.closed = True
            if self.pending:
                self.pending.cancel()
                self.pending = None
        try:
            self.resources.close()
        finally:
            super().close()


lock = threading.Lock()
current = None


def ended(session, timer, kind):
    global current
    with lock:
        if current is not session or session.dbg.connected:
            return
        with session.event_lock:
            if session.pending is not timer or session.closed or session.starting:
                return
            session.pending = None
        if kind == Event.LaunchFailureEventType:
            details = ' '.join(session.server.errors) if session.server else ''
            bn.log_error('WSL: launch failed. Check the Debugger console. ' + details)
        elif not session.cfg['cleanup'] and session.platform:
            return
        current = None
        try:
            session.close()
        except Exception as exc:
            bn.log_error(f'WSL cleanup: {exc}')


def run(action, bv, guest=None, cfg=None, pid=None, ask=None):
    global current
    with lock:
        if current and current.view.file != bv.file:
            raise RuntimeError('Stop the WSL session in the other file first.')
        if action == 'stop':
            if current:
                current.stop()
                current = None
            return
        if action == 'restart' and current:
            guest, cfg, pid = current.guest, current.cfg, current.pid
        if current:
            if current.starting:
                raise RuntimeError('Debugger start is pending.')
            if current.dbg.connected:
                if action != 'restart':
                    raise RuntimeError('Already debugging. Choose Restart WSL Debugging to restart.')
                if current.platform and not current.pid:
                    current.dbg.restart()
                    return
            elif (current.platform and not pid and not current.pid and current.cfg == cfg
                  and current.guest.name == guest.name
                  and current.bridge and current.bridge.accepting.is_set() and current.bridge.process.poll() is None
                  and (not current.server or current.server.process.poll() is None)):
                try:
                    current.start()
                except Exception:
                    current.close()
                    current = None
                    raise
                return
            current.stop()
            current = None
        session = Session(bv, guest, cfg, pid)
        if session.dbg.connected:
            raise RuntimeError('Stop the existing Binary Ninja debugger first.')
        try:
            session.prepare(ask)
            current = session
            session.launch()
        except Exception:
            current = None
            session.close()
            raise
