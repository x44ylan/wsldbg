import html
import json
import threading
import traceback
from concurrent.futures import Future
from pathlib import Path

import binaryninja as bn
from binaryninja import interaction as ui
from binaryninjaui import Menu, UIAction, UIActionHandler, UIContext, UIContextNotification

from . import debugger
from ..core import wsl
from ..core.session import ACTIONS
from .settings import Config
from .play import PlayButton

VERSION = json.loads((Path(__file__).parents[1] / 'plugin.json').read_text('utf8'))['version']
busy = threading.Lock()


def prompt(fn, *args):
    result = Future()

    def call():
        try:
            result.set_result(fn(*args))
        except Exception as exc:
            result.set_exception(exc)

    bn.execute_on_main_thread_and_wait(call)
    return result.result()


def perform(action, bv):
    if not busy.acquire(False):
        bn.log_warn('WSL: operation in progress')
        return
    try:
        if action == 'stop':
            return debugger.run(action, bv)
        config = Config(bv)
        names = wsl.distributions()
        if action == 'settings':
            return prompt(config.edit, names)
        name = config.values['distro'] or names[0]
        if name not in names:
            raise ValueError('Choose an installed distribution in WSL Debugger Settings.')
        guest = wsl.Guest(name)
        if action == 'terminal':
            return guest.terminal()
        pid = None
        if action == 'attach':
            pid = prompt(ui.get_int_input, f'Linux PID in {name}', 'Attach to WSL Process')
            if pid is None:
                return
            if pid <= 0:
                raise ValueError('Enter a positive PID.')
        debugger.run(action, bv, guest, config.values, pid,
                     lambda text: prompt(ui.get_checkbox_input, text, 'WSL Debugger'))
    except Exception as exc:
        bn.log_error(f'wsldbg {VERSION} ({action}): {traceback.format_exc()}')
        prompt(ui.show_message_box, f'WSL Debugger {VERSION}', html.escape(str(exc)))
    finally:
        busy.release()


def dispatch(action, view):
    threading.Thread(target=perform, args=(action, view), daemon=True).start()


def relaunch(view):
    bn.log_info(f'wsldbg {VERSION}: Play → Debug in WSL')
    dispatch('launch', view)


class ViewChanges(UIContextNotification):
    def OnViewChange(self, context, frame, view_type):
        play.schedule()

    def OnViewReplaced(self, context, file, old_frame, new_frame):
        play.schedule()


def register():
    global play, changes
    bn.log_info(f'wsldbg {VERSION} loaded on Binary Ninja {bn.core_version()}')
    play = PlayButton(UIContext.activeContext, relaunch)
    changes = ViewChanges()
    UIContext.registerNotification(changes)
    for action, label in ACTIONS.items():
        name = 'WSL Debugger\\' + label
        UIAction.registerAction(name)

        def trigger(ctx, op=action):
            dispatch(op, ctx.binaryView)

        def enabled(ctx, op=action):
            if op in ('settings', 'terminal'):
                return True
            return ctx.binaryView is not None and (op == 'stop' or ctx.binaryView.view_type == 'ELF')

        UIActionHandler.globalActions().bindAction(name, UIAction(trigger, enabled))
        Menu.mainMenu('Plugins').addAction(name, 'WSL Debugger')
