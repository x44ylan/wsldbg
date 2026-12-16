import json
import os
import re
from pathlib import Path

DEFAULTS = dict(distro='', backend='LLDB', executable='', cwd='', arguments='[]',
                environment='{}', port=0, server='', disable_aslr=False, entry=True,
                startup=True, cleanup=True)


def parameters(cfg):
    if cfg.keys() != DEFAULTS.keys() or any(type(cfg[k]) is not type(v) for k, v in DEFAULTS.items()):
        raise ValueError('Invalid WSL settings: check field names and types.')
    args = json.loads(cfg['arguments'])
    env = json.loads(cfg['environment'])
    if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
        raise ValueError('Arguments must be a JSON list of strings.')
    if not isinstance(env, dict) or not all(re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', k)
                                            and isinstance(v, str) for k, v in env.items()):
        raise ValueError('Environment must map variable names to strings.')
    if not (0 if cfg['startup'] else 1) <= cfg['port'] <= 65535:
        raise ValueError('Choose a valid port. Automatic ports require automatic startup.')
    return args, env


class Store:
    def __init__(self, directory, filename, backend):
        self.path = Path(directory) / 'wsldbg.json'
        self.key = os.path.normcase(filename) if filename else None
        self.data = json.loads(self.path.read_text('utf8')) if self.path.exists() else {}
        self.base = {**DEFAULTS, 'backend': backend, **self.data.get('global', {})}
        self.values = {**self.base, **self.data.get(self.key, {})}

    def save(self, key, result):
        if result is None:
            self.data.pop(key, None)
        else:
            parameters(result)
            self.data[key] = {k: v for k, v in result.items() if key == 'global' or self.base[k] != v}
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.data, indent=2), 'utf8')
        tmp.replace(self.path)
