"""Show or hide the recorder's dedicated Windows console."""

import os
from ctypes import windll, wintypes


_CONSOLE_MARKER = "PRONOUNCE_DEDICATED_CONSOLE"
_SW_HIDE = 0
_SW_SHOW = 5

_console_window = windll.kernel32.GetConsoleWindow
_console_window.argtypes = []
_console_window.restype = wintypes.HWND
_is_visible = windll.user32.IsWindowVisible
_is_visible.argtypes = [wintypes.HWND]
_is_visible.restype = wintypes.BOOL
_show_window = windll.user32.ShowWindow
_show_window.argtypes = [wintypes.HWND, wintypes.INT]
_show_window.restype = wintypes.BOOL


def can_control_console():
    return os.environ.get(_CONSOLE_MARKER) == "1" and bool(_console_window())


def set_console_hidden(hidden):
    if not can_control_console():
        raise OSError("录音工具没有可独立控制的命令窗口。")
    window = _console_window()
    if bool(_is_visible(window)) == hidden:
        _show_window(window, _SW_HIDE if hidden else _SW_SHOW)
    if bool(_is_visible(window)) == hidden:
        raise OSError("Windows 未能更改录音工具的命令窗口状态。")
