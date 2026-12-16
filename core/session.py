import posixpath

from .server import Server, command, free_port
from .settings import parameters

ACTIONS = {'launch': 'Debug in WSL', 'attach': 'Attach to WSL Process',
           'restart': 'Restart WSL Debugging', 'stop': 'Stop WSL Debugging',
           'terminal': 'Open WSL Terminal', 'settings': 'WSL Debugger Settings'}


def require(guest, program, package, ask):
    try:
        return guest.run('/bin/sh', '-c', 'command -v "$1"', 'sh', program)
    except RuntimeError:
        if ask(f'{program} missing. Open sudo apt install {package} in {guest.name}?'):
            guest.terminal('sudo', 'apt', 'install', package)
        raise RuntimeError(f'Install {program} in {guest.name}, then retry.')


class Target:
    def __init__(self, filename, guest, cfg, pid=None):
        self.filename, self.guest, self.cfg, self.pid = filename, guest, cfg, pid
        self.server = None
        self.tty = None
        self.port = cfg['port'] or free_port()

    def prepare(self, ask):
        c, g = self.cfg, self.guest
        self.args, self.env = parameters(c)
        self.exe = g.path(c['executable'] or self.filename)
        self.cwd = g.path(c['cwd']) if c['cwd'] else posixpath.dirname(self.exe)
        self.lldb = c['backend'] == 'LLDB'
        if not self.pid:
            g.run('test', '-x', self.exe)
            g.run('test', '-f', self.exe)
        g.run('test', '-d', self.cwd)
        if not self.pid and (self.lldb or c['startup']):
            require(g, 'python3', 'python3', ask)
            self.tty = self.open_terminal()
        if not c['startup']:
            return
        if self.pid:
            require(g, 'python3', 'python3', ask)
        program = c['server'] or ('lldb-server' if self.lldb else 'gdbserver')
        program = require(g, program, 'lldb' if self.lldb else 'gdbserver', ask)
        cmd = command(program, c['backend'], self.port, self.pid, [self.exe, *self.args], c['disable_aslr'])
        self.server = Server(g.prefix, cmd, self.port, self.cwd, {} if self.lldb or self.pid else self.env,
                             tty=None if self.lldb else self.tty).__enter__()

    def open_terminal(self):
        return None

    def close(self):
        if self.server:
            self.server.close()
            self.server = None
