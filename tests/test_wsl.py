import hashlib
import importlib
import shutil
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
wsl = importlib.import_module(root.name + '.core.wsl')
server = importlib.import_module(root.name + '.core.server')


class Translation(unittest.TestCase):
    def test_list(self):
        data = 'Ubuntu\r\nDebian\r\n'.encode('utf-16-le')
        self.assertEqual(wsl.names(data), ['Ubuntu', 'Debian'])
        self.assertEqual(wsl.names(b''), [])

    def test_paths(self):
        run = Mock(return_value='/mnt/c/a b')
        self.assertEqual(wsl.translate(r'C:\a b', 'U', run), '/mnt/c/a b')
        run.assert_called_once_with('wslpath', '-u', r'C:\a b')
        for path in ('/a b', r'\\wsl$\U\a b', r'\\wsl.localhost\u\a b'):
            self.assertEqual(wsl.translate(path, 'U', run), '/a b')
        for path in ('relative', r'\\wsl$\other\a', r'\\host\share'):
            with self.assertRaises(ValueError):
                wsl.translate(path, 'U', run)

    def test_commands(self):
        self.assertEqual(server.command('lldb-server', 'LLDB', 4444),
                         ['lldb-server', 'platform', '--listen', '127.0.0.1:4444'])
        self.assertEqual(server.command('gdbserver', 'GDB', 4444, pid=42),
                         ['gdbserver', '--once', '--attach', 'stdio', '42'])


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('gdbserver') and shutil.which('gdb'), 'Linux GDB required')
class LocalGuest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('lldb-server'), 'LLDB required')
    def test_platform(self):
        port = server.free_port()
        cmd = server.command('lldb-server', 'LLDB', port)
        with server.Server([], cmd, port, '/tmp', {}) as s:
            with socket.create_connection(('127.0.0.1', port), 3) as client:
                client.sendall(b'+$qHostInfo#9b')
                reply = client.recv(1024)
                if reply == b'+':
                    reply += client.recv(1024)
                self.assertIn(b'triple:', reply)
        self.assertIsNotNone(s.process.poll())

    def test_repeat(self):
        exe = Path('/bin/true')
        before = hashlib.sha256(exe.read_bytes()).digest()
        for _ in range(2):
            port = server.free_port()
            cmd = server.command('gdbserver', 'GDB', port, argv=[str(exe), 'a b', ';'])
            with server.Server([], cmd, port, '/tmp', {}) as s:
                result = subprocess.run(['gdb', '-nx', '-batch', str(exe), '-ex',
                                         f'target remote 127.0.0.1:{port}', '-ex', 'continue'],
                                        capture_output=True, text=True, timeout=15)
                self.assertIn('exited normally', result.stdout, result.stderr)
            self.assertIsNotNone(s.process.poll())
        self.assertEqual(before, hashlib.sha256(exe.read_bytes()).digest())

    def test_collision(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            port = sock.getsockname()[1]
            cmd = server.command('gdbserver', 'GDB', port, argv=['/bin/true'])
            with self.assertRaises(RuntimeError):
                with server.Server([], cmd, port, '/tmp', {}):
                    self.fail('accepted unrelated listener')
