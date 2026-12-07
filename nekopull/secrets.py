"""OS secret store backends (libsecret on Linux, Credential Manager on Windows)."""

from __future__ import annotations

import ctypes
import logging
import shutil
import subprocess
import sys

LOG = logging.getLogger("nekopull")

SECRET_SERVICE = "nekopull"
SECRET_APIKEY = "apikey"
SECRET_STUB = "keyring"
_SECRET_STUBS = frozenset({SECRET_STUB, "libsecret"})

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_WIN_ERROR_NOT_FOUND = 1168


def _secret_backend_name() -> str:
    return "wincred" if sys.platform == "win32" else "libsecret"


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _wincred_dll():
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "WinDLL", None)
    if windll is None:
        return None
    try:
        advapi32 = windll("advapi32", use_last_error=True)
    except OSError as exc:
        LOG.warning("cannot load advapi32.dll: %s", exc)
        return None
    advapi32.CredReadW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = ctypes.c_int
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), ctypes.c_uint32]
    advapi32.CredWriteW.restype = ctypes.c_int
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32


def _wincred_read(name: str) -> str | None:
    advapi32 = _wincred_dll()
    if advapi32 is None:
        return None
    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    target = f"{SECRET_SERVICE}/{name}"
    if not advapi32.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr)):
        err = ctypes.get_last_error()
        if err != _WIN_ERROR_NOT_FOUND:
            LOG.warning("cannot query wincred (%s): error %d", name, err)
        return None
    try:
        cred = cred_ptr.contents
        size = cred.CredentialBlobSize
        if not size or not cred.CredentialBlob:
            return None
        raw = bytes(cred.CredentialBlob[:size])
    finally:
        advapi32.CredFree(cred_ptr)
    if len(raw) % 2 == 0:
        text = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    else:
        text = raw.decode("utf-8", errors="replace").rstrip("\x00")
    return text or None


def _wincred_store(name: str, value: str) -> bool:
    advapi32 = _wincred_dll()
    if advapi32 is None:
        return False
    raw = value.encode("utf-16-le")
    blob = (ctypes.c_ubyte * len(raw))(*raw)
    cred = _CREDENTIALW(
        Type=_CRED_TYPE_GENERIC,
        TargetName=f"{SECRET_SERVICE}/{name}",
        Comment=f"nekopull {name}",
        CredentialBlobSize=len(raw),
        CredentialBlob=blob,
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
        UserName=name,
    )
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        LOG.warning("wincred refused to store %s: error %d", name, ctypes.get_last_error())
        return False
    return True


def secret_tool_available() -> bool:
    return shutil.which("secret-tool") is not None


def secret_store_available() -> bool:
    if sys.platform == "win32":
        return _wincred_dll() is not None
    return secret_tool_available()


def _secret_command(*args: str) -> list[str]:
    return ["secret-tool", *args, "service", SECRET_SERVICE, "username"]


def read_secret(name: str) -> str | None:
    """Return the stored credential, or None when it is not there."""
    if sys.platform == "win32":
        return _wincred_read(name)
    if not secret_tool_available():
        return None
    try:
        result = subprocess.run(
            [*_secret_command("lookup"), name],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("cannot query libsecret: %s", exc)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.removesuffix("\n").removesuffix("\r") or None


def store_secret(name: str, value: str) -> bool:
    """Write a credential to the OS secret store; True when it was stored."""
    if sys.platform == "win32":
        return _wincred_store(name, value)
    if not secret_tool_available():
        return False
    try:
        result = subprocess.run(
            [
                "secret-tool",
                "store",
                f"--label=nekopull {name}",
                "service",
                SECRET_SERVICE,
                "username",
                name,
            ],
            input=value + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("cannot store %s in libsecret: %s", name, exc)
        return False
    if result.returncode != 0:
        LOG.warning("libsecret refused to store %s: %s", name, result.stderr.strip())
        return False
    return True
