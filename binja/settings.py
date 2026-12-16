import binaryninja as bn
from binaryninja import interaction as ui

from ..core.settings import Store


class Config(Store):
    def __init__(self, bv):
        super().__init__(bn.user_directory(), bv.file.original_filename if bv else None, 'LLDB')

    def edit(self, names):
        options = ['Global defaults']
        if self.key:
            options += ['This binary', 'Reset this binary to defaults']
        mode = ui.get_choice_input('Apply settings to', 'WSL Debugger', options)
        if mode is None:
            return
        key = self.key if mode else 'global'
        if mode == 2:
            self.save(key, None)
        else:
            c = self.values if mode else self.base
            distros = ['First listed'] + names
            backends = ['LLDB', 'GDB']
            fields = {
                'distro': ui.ChoiceField('Distribution', distros, distros.index(c['distro']) if c['distro'] in names else 0),
                'backend': ui.ChoiceField('Server backend', backends, backends.index(c['backend'])),
                'executable': ui.TextLineField('Executable (blank: current ELF)', c['executable']),
                'cwd': ui.TextLineField('Working directory', c['cwd']),
                'arguments': ui.TextLineField('Arguments (JSON array)', c['arguments']),
                'environment': ui.TextLineField('Environment (JSON object)', c['environment']),
                'port': ui.IntegerField('Port (0: automatic)', c['port']),
                'server': ui.TextLineField('Server executable', c['server']),
                'disable_aslr': ui.CheckboxField('Disable ASLR', c['disable_aslr']),
                'entry': ui.CheckboxField('Stop at entry', c['entry']),
                'startup': ui.CheckboxField('Start server automatically', c['startup']),
                'cleanup': ui.CheckboxField('Clean up on exit', c['cleanup']),
            }
            if not ui.get_form_input(list(fields.values()), 'WSL Debugger Settings'):
                return
            result = {k: f.result for k, f in fields.items()}
            result['distro'] = distros[result['distro']] if result['distro'] else ''
            result['backend'] = backends[result['backend']]
            self.save(key, result)
