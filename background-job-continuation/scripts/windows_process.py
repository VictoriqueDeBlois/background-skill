"""Read-only Win32 process ownership inspection; no App IPC or model dispatch."""
import ctypes
import hashlib
import json
import os
from pathlib import Path

class ProcessBoundary(RuntimeError):
    pass

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

def canonical_path(value):
    resolved = os.path.normcase(str(Path(value).resolve()))
    if resolved.startswith("\\\\?\\unc\\"):
        resolved = "\\\\" + resolved[8:]
    elif resolved.startswith("\\\\?\\") and len(resolved) > 6 and resolved[5:7] == ":\\":
        resolved = resolved[4:]
    return resolved

def token_sid(kernel, process):
    from ctypes import wintypes
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    token, size, sid = wintypes.HANDLE(), wintypes.DWORD(), wintypes.LPWSTR()
    if not api.OpenProcessToken(process, 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        api.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        data = ctypes.create_string_buffer(size.value)
        if not api.GetTokenInformation(token, 1, data, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        pointer = ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]
        if not api.ConvertSidToStringSidW(pointer, ctypes.byref(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return sid.value
        finally:
            kernel.LocalFree(ctypes.cast(sid, ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)


def server_transport(argv):
    """Recognize the actual server command, not a substring in a config value."""
    valued = {'-c', '--config', '--enable', '--disable', '--code-mode-host'}
    flags = {'--strict-config'}
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg in valued:
            if index + 1 >= len(argv):
                raise ProcessBoundary('Truncated Codex command line')
            index += 2
        elif arg in flags or any(arg.startswith(key + '=') for key in valued if key != '-c'):
            index += 1
        else:
            break
    if index == len(argv) or argv[index] != 'app-server':
        return None
    args = argv[index + 1:]
    valued |= {'--listen', '--ws-auth', '--ws-token-file', '--ws-token-sha256',
               '--ws-shared-secret-file', '--ws-issuer', '--ws-audience', '--ws-max-clock-skew-seconds'}
    flags |= {'--analytics-default-enabled', '--stdio'}
    transport, explicit = 'stdio://', False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {'--plugin-mcp-launch-cwd', '--mcp-launch-cwd'}:
            # App 26.1212 may repeat these three-value MCP launch overrides.
            # Never consume a transport flag as a missing override value.
            values = args[index + 1:index + 4]
            if len(values) != 3 or any(not v.strip() or v.startswith('-') for v in values):
                raise ProcessBoundary('Invalid app-server MCP launch override')
            index += 4
        elif arg in valued:
            if index + 1 >= len(args):
                raise ProcessBoundary('Truncated app-server command line')
            if arg == '--listen':
                if explicit:
                    raise ProcessBoundary('Ambiguous app-server transport')
                transport, explicit = args[index + 1], True
            index += 2
        elif arg in flags:
            if arg == '--stdio':
                if explicit:
                    raise ProcessBoundary('Ambiguous app-server transport')
                transport, explicit = 'stdio://', True
            index += 1
        elif any(arg.startswith(key + '=') for key in valued if key != '-c'):
            if arg.startswith('--listen='):
                if explicit:
                    raise ProcessBoundary('Ambiguous app-server transport')
                transport, explicit = arg.split('=', 1)[1], True
            index += 1
        elif arg in {'daemon', 'proxy', 'generate-ts', 'generate-json-schema', 'help', '--help', '-h'}:
            return None
        else:
            raise ProcessBoundary('Unrecognized app-server command option; refusing identity inference')
    return transport


def app_server_identity(app, inspector):
    """Bind the unique same-user server child without attaching to its stdio."""
    candidates = []
    for row in inspector.processes():
        if row['parent_pid'] != app['pid'] or row['name'].lower() != 'codex.exe':
            continue
        identity = inspector.identity(row['pid'])
        argv = inspector.argv(row['pid'])
        if not argv or canonical_path(argv[0]) != identity['executable']:
            raise ProcessBoundary('Child executable and command line differ')
        transport = server_transport(argv)
        if transport is None:
            continue
        if identity['user_sid_digest'] != app['user_sid_digest'] or identity['created_ticks'] < app['created_ticks']:
            raise ProcessBoundary('App-server child user or creation identity differs')
        candidates.append({**identity, 'parent_pid': app['pid'], 'transport': transport})
    if len(candidates) != 1:
        raise ProcessBoundary('Expected one unambiguous app-server child of the bound App')
    server = candidates[0]
    # Detect PID reuse, reparenting and exit during the command-line observation.
    current = inspector.identity(server['pid'])
    if any(server[key] != current[key] for key in current) or not any(
            row['pid'] == server['pid'] and row['parent_pid'] == app['pid'] for row in inspector.processes()):
        raise ProcessBoundary('App-server identity changed during observation')
    if inspector.identity(app['pid']) != app:
        raise ProcessBoundary('Original App identity changed during server observation')
    return server


class NativeProcessInspector:
    """Read-only Win32 process inspection; no WMI, elevation or process launch."""
    def __init__(self):
        from ctypes import wintypes
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.LocalFree.argtypes = [ctypes.c_void_p]
        self.api.LocalFree.restype = ctypes.c_void_p
        self.api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.api.OpenProcess.restype = wintypes.HANDLE
        self.api.GetCurrentProcess.restype = wintypes.HANDLE
        self.api.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        self.api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.api.WaitForSingleObject.restype = wintypes.DWORD
        self.api.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]

    def identity(self, pid):
        from ctypes import wintypes
        process = self.api.OpenProcess(0x1000 | 0x100000, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status = self.api.WaitForSingleObject(process, 0)
            if status == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
            if status != 258:  # WAIT_TIMEOUT means this process handle is live.
                raise ProcessBoundary('Bound process has exited')
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not self.api.GetProcessTimes(process, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel_time), ctypes.byref(user_time)):
                raise ctypes.WinError(ctypes.get_last_error())
            size, name = wintypes.DWORD(32768), ctypes.create_unicode_buffer(32768)
            if not self.api.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            sid = token_sid(self.api, process)
            if sid != token_sid(self.api, self.api.GetCurrentProcess()):
                raise ProcessBoundary('Bound process belongs to another Windows user')
            return {'pid': pid, 'created_ticks': (created.dwHighDateTime << 32) | created.dwLowDateTime,
                    'executable': canonical_path(name.value), 'user_sid_digest': digest(sid)}
        finally:
            self.api.CloseHandle(process)

    def processes(self):
        from ctypes import wintypes
        class Entry(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('pid', wintypes.DWORD),
                ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                ('parent_pid', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                ('name', wintypes.WCHAR * 260)]
        self.api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        self.api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        self.api.Process32FirstW.argtypes = self.api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        handle = self.api.CreateToolhelp32Snapshot(2, 0)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry, rows = Entry(), []
            entry.dwSize = ctypes.sizeof(entry)
            found = self.api.Process32FirstW(handle, ctypes.byref(entry))
            while found:
                rows.append({'pid': entry.pid, 'parent_pid': entry.parent_pid, 'name': entry.name})
                found = self.api.Process32NextW(handle, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(ctypes.get_last_error())
            return rows
        finally:
            self.api.CloseHandle(handle)

    def argv(self, pid):
        from ctypes import wintypes
        class UnicodeString(ctypes.Structure):
            _fields_ = [('Length', wintypes.USHORT), ('MaximumLength', wintypes.USHORT), ('Buffer', ctypes.c_void_p)]
        native = ctypes.WinDLL('ntdll')
        native.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
        native.NtQueryInformationProcess.restype = wintypes.LONG
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        process = self.api.OpenProcess(0x1000, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = wintypes.ULONG()
            native.NtQueryInformationProcess(process, 60, None, 0, ctypes.byref(size))
            if not ctypes.sizeof(UnicodeString) <= size.value <= 131072:
                raise ProcessBoundary('Cannot query bounded child process command line')
            buffer = ctypes.create_string_buffer(size.value)
            status = native.NtQueryInformationProcess(process, 60, buffer, len(buffer), ctypes.byref(size))
            if status != 0:
                raise ProcessBoundary('Cannot query child process command line: NTSTATUS ' + hex(status & 0xffffffff))
            value = UnicodeString.from_buffer(buffer)
            start, end = ctypes.addressof(buffer), ctypes.addressof(buffer) + len(buffer)
            if value.Length % 2 or not value.Buffer or not start <= value.Buffer <= end - value.Length:
                raise ProcessBoundary('Invalid child process command line length')
            count = ctypes.c_int()
            args = shell.CommandLineToArgvW(ctypes.wstring_at(value.Buffer, value.Length // 2), ctypes.byref(count))
            if not args:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                return [args[index] for index in range(count.value)]
            finally:
                self.api.LocalFree(ctypes.cast(args, ctypes.c_void_p))
        finally:
            self.api.CloseHandle(process)
