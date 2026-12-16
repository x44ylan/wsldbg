import os
import re
import subprocess

WSL = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'wsl.exe')
HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def names(data):
    text = data.decode('utf-16-le' if b'\0' in data else 'utf8', 'replace')
    return [s.strip() for s in text.lstrip('\ufeff').splitlines() if s.strip()]


def distributions():
    result = subprocess.run([WSL, '--list', '--quiet'], capture_output=True, timeout=20, creationflags=HIDDEN)
    found = names(result.stdout)
    if result.returncode or not found:
        raise RuntimeError('No WSL distributions. Check wsl --list --verbose.')
    return found


def translate(path, distro, run):
    if path.startswith('/'):
        return path
    unc = re.fullmatch(r'\\\\wsl(?:\$|\.localhost)\\([^\\]+)\\(.*)', path, re.I)
    if unc:
        if unc[1].casefold() != distro.casefold():
            raise ValueError('Select the distribution that owns this UNC path.')
        return '/' + unc[2].replace('\\', '/')
    if re.match(r'^[A-Za-z]:[\\/]', path):
        return run('wslpath', '-u', path)
    raise ValueError('Use an absolute Windows, WSL UNC or Linux path.')


class Guest:
    def __init__(self, distro):
        self.name = distro
        self.prefix = [WSL, '-d', distro, '--exec']

    def run(self, *args):
        p = subprocess.run([*self.prefix, *args], capture_output=True, timeout=25, creationflags=HIDDEN)
        if p.returncode:
            raise RuntimeError(p.stderr.decode(errors='replace').strip() or f'{args[0]} failed in {self.name}')
        return p.stdout.decode().rstrip('\r\n')

    def path(self, path):
        return translate(path, self.name, self.run)

    def terminal(self, *args):
        cmd = self.prefix + list(args) if args else self.prefix[:-1]
        subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE)
