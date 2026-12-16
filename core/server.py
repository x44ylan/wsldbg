import json
import socket
import subprocess
import threading
from collections import deque
from pathlib import Path

from .wsl import HIDDEN


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def command(program, backend, port, pid=None, argv=None, disable_aslr=False):
    if backend == 'LLDB':
        return [program, 'platform', '--listen', f'127.0.0.1:{port}']
    if pid:
        return [program, '--once', '--attach', 'stdio', str(pid)]
    flag = '--disable-randomization' if disable_aslr else '--no-disable-randomization'
    return [program, '--once', '--no-startup-with-shell', flag, 'stdio', *argv]


class Server:
    def __init__(self, prefix, cmd, port, cwd, env, tty=None):
        self.port = port
        self.args = [*prefix, 'python3', '-c', Path(__file__).with_name('guest.py').read_text('utf8')]
        self.payload = json.dumps([cmd, port, cwd, env, tty]) + '\n'
        self.errors = deque(maxlen=8)

    def __enter__(self):
        p = self.process = subprocess.Popen(self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, creationflags=HIDDEN)
        ready = threading.Event()

        def reader():
            self.started = p.stdout.readline().strip() == b'ready'
            ready.set()

        def drain():
            for line in iter(p.stderr.readline, b''):
                self.errors.append(line.decode(errors='replace').strip())

        self.started = False
        self.threads = [threading.Thread(target=f, daemon=True) for f in (reader, drain)]
        for thread in self.threads:
            thread.start()
        try:
            p.stdin.write(self.payload.encode())
            p.stdin.flush()
            if not ready.wait(15) or not self.started:
                raise RuntimeError('WSL server failed to start: ' + ' '.join(self.errors))
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        p = self.process
        p.stdin.close()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        for thread in self.threads:
            thread.join(1)
        p.stdout.close()
        p.stderr.close()

    def __exit__(self, *exc):
        self.close()
