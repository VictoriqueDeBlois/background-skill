"""Read-only native Windows sampling for an explicitly bound Codex App.

No window input, App RPC, chat subscription, or process termination is used.
"""
import ctypes
from pathlib import Path


class WindowBoundary(RuntimeError):
    pass


class Windows:
    def __init__(self):
        from ctypes import wintypes
        self.w = wintypes
        self.api = ctypes.WinDLL('user32', use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.api.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        self.api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.api.GetClassNameW.argtypes = self.api.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.api.IsWindow.argtypes = self.api.IsWindowVisible.argtypes = self.api.IsIconic.argtypes = [wintypes.HWND]
        self.api.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        self.api.GetWindow.restype = wintypes.HWND

    def state(self, hwnd):
        if not self.api.IsWindow(hwnd):
            raise WindowBoundary('Bound main HWND disappeared')
        pid = self.w.DWORD()
        self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(2048)
        self.api.GetClassNameW(hwnd, name, len(name))
        self.api.GetWindowTextW(hwnd, title, len(title))
        return {'hwnd': int(hwnd), 'pid': pid.value, 'window_class': name.value,
                'has_title': bool(title.value), 'owner': int(self.api.GetWindow(hwnd, 4) or 0),
                'visible': bool(self.api.IsWindowVisible(hwnd)), 'minimized': bool(self.api.IsIconic(hwnd))}

    def enumerate(self):
        rows = []
        @self.callback
        def each(hwnd, _):
            try:
                rows.append(self.state(hwnd))
            except WindowBoundary:
                pass  # A non-target transient window can disappear during EnumWindows.
            return True
        if not self.api.EnumWindows(each, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return rows


def discover_main(windows, app_pid):
    candidates = [row for row in windows if row['pid'] == app_pid
                  and row['window_class'] == 'Chrome_WidgetWin_1'
                  and row['has_title'] and not row['owner']]
    if len(candidates) != 1:
        raise WindowBoundary('Expected one same-App main HWND with a nonempty title')
    return candidates[0]


def descendants(rows, root):
    found = {root}
    while True:
        expanded = found | {row['pid'] for row in rows if row['parent_pid'] in found}
        if expanded == found:
            return found
        found = expanded


def observe(config, win, inspector, owner_unchanged):
    owner = config['doctor']['owner']
    owner_unchanged(owner, inspector)
    current = win.state(config['main_window']['hwnd'])
    expected = config['main_window']
    if any(current[key] != expected[key] for key in ('hwnd', 'pid', 'window_class', 'owner')):
        raise WindowBoundary('Bound main HWND identity changed')
    if current['pid'] != owner['app']['pid']:
        raise WindowBoundary('Main HWND was reused by another process')
    tree = descendants(inspector.processes(), owner['app']['pid'])
    app_directory = Path(owner['app']['executable']).parent
    visible = []
    # Inspect every visible top-level window of the App's same-package process tree.
    # Runtime/tool processes outside that package are not App UI windows.
    for row in win.enumerate():
        if row['pid'] not in tree or not row['visible']:
            continue
        identity = inspector.identity(row['pid'])
        if Path(identity['executable']).is_relative_to(app_directory):
            visible.append({'hwnd': row['hwnd'], 'pid': row['pid'], 'minimized': row['minimized']})
    owner_unchanged(owner, inspector)
    hidden = not current['visible'] and not current['minimized'] and not visible
    return {'valid': True, 'hidden': hidden, 'main': current, 'visible_package_windows': visible,
            'identity_verified': True}
