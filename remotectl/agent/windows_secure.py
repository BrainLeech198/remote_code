"""Handle-relative, no-reparse Windows project reads.

Each path component is opened relative to the already-open parent directory
handle with FILE_OPEN_REPARSE_POINT. No child is resolved again by pathname.
The API is deliberately Windows-only and fails closed on any native error.
"""

import ctypes
from ctypes import wintypes


FILE_READ_DATA = 0x0001
FILE_LIST_DIRECTORY = 0x0001
FILE_READ_ATTRIBUTES = 0x0080
SYNCHRONIZE = 0x00100000
FILE_SHARE_READ_WRITE = 0x00000003
FILE_OPEN = 1
FILE_DIRECTORY_FILE = 0x00000001
FILE_NON_DIRECTORY_FILE = 0x00000040
FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
FILE_OPEN_REPARSE_POINT = 0x00200000
OBJ_CASE_INSENSITIVE = 0x00000040
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
STATUS_NO_MORE_FILES = 0x80000006
FileDirectoryInformation = 1
FileStandardInfo = 1
FileAttributeTagInfo = 9


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", wintypes.LPWSTR)]


class OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                ("ObjectName", ctypes.POINTER(UNICODE_STRING)),
                ("Attributes", wintypes.ULONG), ("SecurityDescriptor", wintypes.LPVOID),
                ("SecurityQualityOfService", wintypes.LPVOID)]


class IO_STATUS_BLOCK(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_size_t), ("Information", ctypes.c_size_t)]


class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


class FILE_STANDARD_INFO(ctypes.Structure):
    _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                ("NumberOfLinks", wintypes.DWORD), ("DeletePending", wintypes.BOOLEAN),
                ("Directory", wintypes.BOOLEAN)]


def _api():
    if ctypes.sizeof(ctypes.c_void_p) not in (4, 8):
        raise OSError("unsupported_windows_pointer_size")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                      wintypes.LPVOID, wintypes.DWORD]
    kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                          ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    kernel32.SetFilePointerEx.restype = wintypes.BOOL
    ntdll.NtCreateFile.restype = ctypes.c_long
    ntdll.NtCreateFile.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
                                   ctypes.POINTER(OBJECT_ATTRIBUTES), ctypes.POINTER(IO_STATUS_BLOCK),
                                   wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                                   wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG]
    ntdll.NtQueryDirectoryFile.restype = ctypes.c_long
    ntdll.NtQueryDirectoryFile.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.LPVOID,
                                           wintypes.LPVOID, ctypes.POINTER(IO_STATUS_BLOCK),
                                           wintypes.LPVOID, wintypes.ULONG, ctypes.c_int,
                                           wintypes.BOOLEAN, ctypes.POINTER(UNICODE_STRING),
                                           wintypes.BOOLEAN]
    ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_long]
    return kernel32, ntdll


def _raise_status(ntdll, status, operation):
    error = ntdll.RtlNtStatusToDosError(status)
    raise OSError(int(error), f"{operation} failed (NTSTATUS 0x{status & 0xffffffff:08x})")


def _attrs(kernel32, handle):
    info = FILE_ATTRIBUTE_TAG_INFO()
    if not kernel32.GetFileInformationByHandleEx(handle, FileAttributeTagInfo,
                                                 ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("reparse_point")
    return info.FileAttributes


def open_root(path):
    kernel32, _ = _api()
    handle = kernel32.CreateFileW(str(path), FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                                  FILE_SHARE_READ_WRITE, None, 3, 0x02000000 | 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = _attrs(kernel32, handle)
        if not attrs & FILE_ATTRIBUTE_DIRECTORY:
            raise ValueError("project_root_invalid")
        return handle
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def close(handle):
    if handle:
        _api()[0].CloseHandle(handle)


def validate_root(handle):
    attrs = _attrs(_api()[0], handle)
    if not attrs & FILE_ATTRIBUTE_DIRECTORY:
        raise ValueError("project_root_invalid")


class HandleChain:
    def __init__(self, handles):
        self.handles = handles

    @property
    def handle(self):
        return self.handles[-1]

    def close(self):
        for handle in reversed(self.handles):
            close(handle)
        self.handles.clear()


def _open_relative(parent, name, directory, *, access_extra=0, disposition=FILE_OPEN,
                   share=FILE_SHARE_READ_WRITE):
    kernel32, ntdll = _api()
    if not name or name in (".", "..") or any(c in name for c in "/\\:\x00"):
        raise ValueError("invalid_path")
    name_buffer = ctypes.create_unicode_buffer(name)
    name_bytes = len(name.encode("utf-16-le"))
    unicode_name = UNICODE_STRING(name_bytes, name_bytes + 2, ctypes.cast(name_buffer, wintypes.LPWSTR))
    attributes = OBJECT_ATTRIBUTES(ctypes.sizeof(OBJECT_ATTRIBUTES), parent,
                                   ctypes.pointer(unicode_name), OBJ_CASE_INSENSITIVE, None, None)
    iosb = IO_STATUS_BLOCK()
    output = wintypes.HANDLE()
    access = FILE_READ_ATTRIBUTES | SYNCHRONIZE | (FILE_LIST_DIRECTORY if directory else FILE_READ_DATA)
    access |= access_extra
    options = FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT | (
        FILE_DIRECTORY_FILE if directory else FILE_NON_DIRECTORY_FILE)
    status = ntdll.NtCreateFile(ctypes.byref(output), access, ctypes.byref(attributes),
                                ctypes.byref(iosb), None, 0, share, disposition,
                                options, None, 0)
    if status & 0x80000000:
        _raise_status(ntdll, status, "NtCreateFile")
    try:
        attrs = _attrs(kernel32, output)
        if bool(attrs & FILE_ATTRIBUTE_DIRECTORY) != directory:
            raise ValueError("file_type_changed")
        return output
    except BaseException:
        kernel32.CloseHandle(output)
        raise


def open_components(root_handle, parts, *, directory):
    """Open a validated component list without traversing reparse points."""
    kernel32, _ = _api()
    parent = root_handle
    owned = []
    try:
        for index, part in enumerate(parts):
            final = index == len(parts) - 1
            want_directory = True if not final else directory
            child = _open_relative(parent, part, want_directory)
            owned.append(child)
            parent = child
        if not parts:
            return None
        return HandleChain(owned)
    except BaseException:
        for handle in reversed(owned):
            kernel32.CloseHandle(handle)
        raise


def _standard_info(kernel32, handle):
    info = FILE_STANDARD_INFO()
    if not kernel32.GetFileInformationByHandleEx(handle, FileStandardInfo,
                                                 ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


def read_tail(handle, tail_bytes):
    kernel32, _ = _api()
    info = _standard_info(kernel32, handle)
    size = int(info.EndOfFile)
    position = ctypes.c_longlong()
    if not kernel32.SetFilePointerEx(handle, max(0, size - tail_bytes), ctypes.byref(position), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(tail_bytes)
    read = wintypes.DWORD()
    if not kernel32.ReadFile(handle, buffer, tail_bytes, ctypes.byref(read), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.raw[:read.value], size > tail_bytes


def list_directory(handle, maximum=5000, *, timestamps=False):
    """Enumerate FILE_DIRECTORY_INFORMATION records on the open directory handle."""
    _, ntdll = _api()
    entries = []
    first = True
    while True:
        buffer = ctypes.create_string_buffer(65536)
        iosb = IO_STATUS_BLOCK()
        status = ntdll.NtQueryDirectoryFile(handle, None, None, None, ctypes.byref(iosb),
                                            buffer, len(buffer), FileDirectoryInformation,
                                            False, None, first)
        first = False
        if status & 0xffffffff == STATUS_NO_MORE_FILES:
            break
        if status & 0x80000000:
            _raise_status(ntdll, status, "NtQueryDirectoryFile")
        used = int(iosb.Information)
        offset = 0
        while offset + 64 <= used:
            chunk = buffer.raw[offset:used]
            next_offset = int.from_bytes(chunk[0:4], "little")
            file_size = int.from_bytes(chunk[40:48], "little", signed=True)
            attrs = int.from_bytes(chunk[56:60], "little")
            name_bytes = int.from_bytes(chunk[60:64], "little")
            if name_bytes % 2 or offset + 64 + name_bytes > used:
                raise OSError("invalid_directory_record")
            name = buffer.raw[offset + 64:offset + 64 + name_bytes].decode("utf-16-le", "strict")
            if name not in (".", ".."):
                if len(entries) >= maximum:
                    raise ValueError("directory_too_large")
                if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                    kind, size = "unavailable", None
                elif attrs & FILE_ATTRIBUTE_DIRECTORY:
                    kind, size = "directory", None
                else:
                    kind, size = "file", max(0, file_size)
                modified = (int.from_bytes(chunk[24:32], "little") - 116444736000000000)*100
                entries.append((name, kind, size, modified) if timestamps else (name, kind, size))
            if not next_offset:
                break
            offset += next_offset
        if used == 0:
            break
    return entries
