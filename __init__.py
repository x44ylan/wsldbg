import sys

if sys.platform == 'win32' and 'binaryninja' in sys.modules:
    import binaryninja
    if binaryninja.core_ui_enabled():
        from .binja.ui import register
        register()
