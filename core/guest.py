"""Sent to the WSL Python interpreter. The parent pipe owns the server lifetime."""
import json
import os
import select
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def listening(pid, port):
    # A TCP probe would consume the single debugger connection.
    sockets = {os.readlink(f) for f in Path(f'/proc/{pid}/fd').iterdir() if f.is_socket()}
    for row in Path('/proc/net/tcp').read_text().splitlines()[1:]:
        fields = row.split()
        if fields[1] == f'0100007F:{port:04X}' and fields[3] == '0A' and f'socket:[{fields[9]}]' in sockets:
            return True
    return False


def supervise(cmd, port, cwd, env, tty=None):
    # Some gdbserver builds ignore the hostname. Pass a connected loopback socket instead.
    with socket.socket() as listener, tempfile.TemporaryDirectory() as work:
        if 'stdio' in cmd[:5]:
            listener.bind(('127.0.0.1', port))
            listener.listen(1)
            print('ready', flush=True)
            ready, _, _ = select.select([listener, sys.stdin], [], [], 60)
            if listener not in ready:
                return
            stream, _ = listener.accept()
            listener.close()
            if tty:
                if not re.fullmatch(r'/dev/pts/\d+', tty):
                    raise ValueError('Invalid WSL terminal')
                # gdbserver owns stdio. Only the child should inherit the terminal.
                wrapper = Path(work) / 'redirect'
                wrapper.write_text(f'exec "$@" <{tty} >{tty} 2>&1\n')
                cmd[2] = '--startup-with-shell'
                cmd[4:4] = ['--wrapper', '/bin/sh', str(wrapper), '--']
        else:
            stream = subprocess.DEVNULL
        proc = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **env}, stdin=stream, stdout=stream)
        try:
            if stream == subprocess.DEVNULL:
                while proc.poll() is None:
                    if listening(proc.pid, port):
                        print('ready', flush=True)
                        break
                    time.sleep(.05)
            while proc.poll() is None:
                if select.select([sys.stdin], [], [], .2)[0]:
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == '__main__':
    supervise(*json.loads(sys.stdin.readline()))
