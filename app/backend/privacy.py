import ctypes
from ctypes import wintypes
from pathlib import Path


class SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("descriptor", ctypes.c_void_p),
        ("inherit", wintypes.BOOL),
    ]


class AclSize(ctypes.Structure):
    _fields_ = [
        ("ace_count", wintypes.DWORD),
        ("bytes_used", wintypes.DWORD),
        ("bytes_free", wintypes.DWORD),
    ]


def ensure_local_path(path: Path) -> Path:
    def check(location: Path) -> None:
        drive_type = ctypes.WinDLL("kernel32").GetDriveTypeW
        drive_type.argtypes = [wintypes.LPCWSTR]
        drive_type.restype = wintypes.UINT
        if location.anchor.startswith("\\\\") or drive_type(location.anchor) not in (2, 3, 6):
            raise PermissionError("Selecciona una ruta de un disco local de Windows.")

    absolute = path.absolute()
    check(absolute)
    resolved = absolute.resolve()
    check(resolved)
    return resolved

def ensure_private_root(root: Path) -> None:
    """Create a Windows directory which only this user and SYSTEM can access."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    pointer = ctypes.c_void_p
    handle = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = handle
    kernel.CloseHandle.argtypes = [handle]
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    security.OpenProcessToken.argtypes = [handle, wintypes.DWORD, ctypes.POINTER(handle)]
    security.GetTokenInformation.argtypes = [handle, ctypes.c_int, pointer, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(wintypes.LPWSTR)]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(pointer), ctypes.POINTER(wintypes.DWORD),
    ]
    security.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(pointer), ctypes.POINTER(pointer), ctypes.POINTER(pointer),
        ctypes.POINTER(pointer), ctypes.POINTER(pointer),
    ]
    security.GetAclInformation.argtypes = [pointer, pointer, wintypes.DWORD, ctypes.c_int]
    security.GetAce.argtypes = [pointer, wintypes.DWORD, ctypes.POINTER(pointer)]

    def sid_string(sid):
        value = wintypes.LPWSTR()
        if not security.ConvertSidToStringSidW(sid, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return value.value
        finally:
            kernel.LocalFree(ctypes.cast(value, pointer))

    token = handle()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        data = ctypes.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, 1, data, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = sid_string(pointer.from_buffer(data).value)
    finally:
        kernel.CloseHandle(token)

    if not root.exists():
        root.parent.mkdir(parents=True, exist_ok=True)
        descriptor = pointer()
        sddl = f"D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)"
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
            if not kernel.CreateDirectoryW(str(root), ctypes.byref(attributes)):
                error = ctypes.get_last_error()
                if error != 183:
                    raise ctypes.WinError(error)
        finally:
            kernel.LocalFree(descriptor)

    acl, descriptor = pointer(), pointer()
    status = security.GetNamedSecurityInfoW(
        str(root), 1, 4, None, None, ctypes.byref(acl), None, ctypes.byref(descriptor),
    )
    if status:
        raise ctypes.WinError(status)
    try:
        size_info = AclSize()
        if not acl or not security.GetAclInformation(acl, ctypes.byref(size_info), ctypes.sizeof(size_info), 2):
            raise PermissionError("La carpeta de datos no tiene permisos verificables.")
        required = set()
        for index in range(size_info.ace_count):
            ace = pointer()
            if not security.GetAce(acl, index, ctypes.byref(ace)):
                raise ctypes.WinError(ctypes.get_last_error())
            header = ctypes.string_at(ace, 8)
            if header[0] != 0 or int.from_bytes(header[2:4], "little") < 16:
                raise PermissionError("La carpeta de datos tiene permisos no reconocidos.")
            identity = sid_string(ace.value + 8)
            if identity not in {sid, "S-1-5-18"}:
                raise PermissionError("La carpeta de datos concede acceso a otras cuentas.")
            if header[1] & 3 == 3 and not header[1] & 8:
                required.add(identity)
        if sid not in required:
            raise PermissionError("Los permisos privados deben heredarse a los archivos y subcarpetas.")
    finally:
        kernel.LocalFree(descriptor)
