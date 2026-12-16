"""Finding, trusting and running an agent CLI the user signed in themselves.

Shared by `providers/chatgpt.py` (Codex CLI, ChatGPT plan) and
`providers/gemini_plan.py` (Gemini CLI, Google plan). The rules are the same
on every platform:

- The CLI is looked for in the usual install folders, then in absolute PATH
  folders. Empty, relative and current-folder PATH entries are skipped, and so
  is any folder somebody other than this user (or the system) can write to.
  Skyfall only looks; it never installs or downloads anything.
- A candidate must be an absolute path to an executable file whose file, folder
  and link target are owned by this user, the system or an administrator, and
  writable by nobody else. On POSIX that is the owner and mode bits; on Windows
  it is the file's DACL.
- The child process gets a trimmed environment: no API keys, a PATH built only
  from folders that pass the same trust check, and the folder where the CLI
  lives so its own runtime (node, python) can be found.

Skyfall never reads, copies or forwards the CLI's credentials. The CLI keeps
its own sign-in state.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Iterable

# Groups whose members can already act as root (macOS): a folder they may write
# to is as trusted as a root-owned one. Homebrew's /opt/homebrew/bin is
# admin-writable.
TRUSTED_GIDS = {0, 80}  # wheel, admin
SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]

# What a CLI looks like on Windows. The npm shim is `codex.cmd` next to a
# `codex` shell script that Windows cannot start.
WINDOWS_EXTS = (".exe", ".cmd", ".bat", ".com")
WINDOWS_NAMES = ("{}.exe", "{}.cmd", "{}.bat", "{}.com", "{}")

# Environment the child keeps: what it needs to run and reach the network,
# never the brain's API keys (OPENAI_API_KEY and friends) or anything else.
ENV_KEEP = {
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "LANG",
    "TERM",
    "CODEX_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "all_proxy",
    "__CF_USER_TEXT_ENCODING",
}
# Windows: the profile, the temp folder, and where an npm or pip install keeps
# its runtime and its own sign-in state. Upper case, compared case-insensitively.
WIN_ENV_KEEP = {
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "HOMEDRIVE",
    "HOMEPATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERNAME",
    "USERDOMAIN",
    "COMPUTERNAME",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "OS",
    "SESSIONNAME",
    "CODEX_HOME",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
}


def is_windows() -> bool:
    return sys.platform == "win32"


def env_get(env: dict[str, str], name: str) -> str:
    """One variable from `env`, key matched without case (Windows env blocks are
    upper case, a dict a caller built may not be)."""
    if name in env:
        return env[name]
    low = name.lower()
    for key, value in env.items():
        if key.lower() == low:
            return value
    return ""


# ------------------------------------------------------------------ names
def binary_names(binary: str) -> tuple[str, ...]:
    """File names to try in a folder for `binary` (no folder, no extension)."""
    if is_windows():
        return tuple(t.format(binary) for t in WINDOWS_NAMES)
    return (binary,)


# ------------------------------------------------------------------ folders
def candidate_dirs(home: Path, env: dict[str, str] | None = None) -> list[str]:
    """Where an agent CLI usually lives. Searched before PATH, so an earlier
    PATH folder cannot shadow a normal install."""
    env = os.environ if env is None else env
    if is_windows():
        dirs: list[str] = []
        for var, *rest in (
            ("APPDATA", "npm"),  # npm -g on Windows
            ("LOCALAPPDATA", "Microsoft", "WinGet", "Links"),
            ("LOCALAPPDATA", "Programs"),
        ):
            base = env_get(env, var)
            if base:
                dirs.append(os.path.join(base, *rest))
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = env_get(env, var)
            if base:
                dirs.append(os.path.join(base, "nodejs"))  # runs the npm shims
        return dirs
    dirs = [
        str(home / ".local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".npm-global/bin"),
        str(home / ".bun/bin"),
        str(home / ".volta/bin"),
        str(home / ".cargo/bin"),
    ]
    from glob import glob

    dirs += sorted(glob(str(home / ".nvm/versions/node/*/bin")), reverse=True)
    return dirs


def system_dirs(env: dict[str, str] | None = None) -> list[str]:
    """The operating system's own program folders."""
    env = os.environ if env is None else env
    if is_windows():
        root = env_get(env, "SystemRoot") or env_get(env, "WINDIR") or r"C:\Windows"
        return [os.path.join(root, "System32"), root]
    return list(SYSTEM_PATH)


def path_dirs(env: dict[str, str]) -> list[str]:
    """PATH folders that may be searched: absolute only, never empty, relative
    or the current folder."""
    try:
        cwd = os.path.normcase(os.path.realpath(os.getcwd()))
    except OSError:
        cwd = None
    out: list[str] = []
    for entry in env_get(env, "PATH").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        try:
            real = os.path.normcase(os.path.realpath(entry))
        except OSError:
            continue
        if real == cwd:
            continue
        out.append(entry)
    return out


# ------------------------------------------------------------------ trust (POSIX)
def ownership_issue() -> str | None:
    """POSIX needs getuid to read file owners. Windows reads the file's DACL
    instead, so it never has this gap."""
    if is_windows():
        return None
    if not hasattr(os, "getuid"):
        return "file ownership checks are unavailable on this platform"
    return None


def safe_owner(path: Path) -> bool:
    """True when nobody but root, an administrator or this user can replace `path`."""
    if is_windows():
        return windows_safe_owner(path)
    if ownership_issue():
        return False
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o002:
        return False
    return not (st.st_mode & 0o020) or st.st_gid in TRUSTED_GIDS


def is_executable_file(real: Path) -> bool:
    if is_windows():
        return real.suffix.lower() in WINDOWS_EXTS
    return os.access(real, os.X_OK)


# ------------------------------------------------------------------ trust (Windows)
# A file is trusted when nobody but this user, SYSTEM, Administrators or
# TrustedInstaller holds write, delete or permission-change rights on it.
# Rights that let the holder replace the program.
_WRITE_RIGHTS = (
    0x00000002  # FILE_WRITE_DATA / FILE_ADD_FILE
    | 0x00000004  # FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
    | 0x00000010  # FILE_WRITE_EA
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x02000000  # MAXIMUM_ALLOWED
    | 0x10000000  # GENERIC_ALL
    | 0x40000000  # GENERIC_WRITE
)
_SYSTEM_SIDS = frozenset(
    {
        "S-1-5-18",  # NT AUTHORITY\SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
    }
)
_ALLOWED_ACE_TYPES = {0, 9}  # ACCESS_ALLOWED, ACCESS_ALLOWED_CALLBACK
_INHERIT_ONLY_ACE = 0x08  # applies to children made later, never to this object
_ACL_SIZE_INFORMATION = 2
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_win_api: dict | None = None


def _winapi() -> dict:
    """Win32 functions with their signatures set once (64-bit pointer sizes)."""
    global _win_api
    if _win_api is not None:
        return _win_api
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class ACE_HEADER(ctypes.Structure):
        _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]

    class ACCESS_ALLOWED_ACE(ctypes.Structure):
        _fields_ = [("Header", ACE_HEADER), ("Mask", wintypes.DWORD), ("SidStart", wintypes.DWORD)]

    class ACL_SIZE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        ]

    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
    advapi32.GetAclInformation.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetAce.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    _win_api = {
        "ctypes": ctypes,
        "wintypes": wintypes,
        "advapi32": advapi32,
        "kernel32": kernel32,
        "ACCESS_ALLOWED_ACE": ACCESS_ALLOWED_ACE,
        "ACL_SIZE_INFORMATION": ACL_SIZE_INFORMATION,
    }
    return _win_api


def _sid_string(api: dict, psid: int) -> str | None:
    ctypes = api["ctypes"]
    pstr = api["wintypes"].LPWSTR()
    if not api["advapi32"].ConvertSidToStringSidW(ctypes.c_void_p(psid), ctypes.byref(pstr)):
        return None
    try:
        return str(pstr.value)
    finally:
        api["kernel32"].LocalFree(pstr)


def _user_sid(api: dict) -> str | None:
    """This process's user SID, as a string like "S-1-5-21-...". Never stored."""
    ctypes = api["ctypes"]
    wintypes = api["wintypes"]
    token = wintypes.HANDLE()
    if not api["advapi32"].OpenProcessToken(api["kernel32"].GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        needed = wintypes.DWORD(0)
        api["advapi32"].GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
        if not needed.value:
            return None
        buf = ctypes.create_string_buffer(needed.value)
        if not api["advapi32"].GetTokenInformation(token, _TOKEN_USER, buf, needed, ctypes.byref(needed)):
            return None
        # TOKEN_USER starts with SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; }
        psid = ctypes.c_void_p.from_buffer(buf).value
        return _sid_string(api, psid) if psid else None
    finally:
        api["kernel32"].CloseHandle(token)


def _dacl_only_trusted(api: dict, pacl: int, trusted: frozenset[str]) -> bool:
    ctypes = api["ctypes"]
    if not pacl:
        return False  # a NULL DACL lets everybody in
    info = api["ACL_SIZE_INFORMATION"]()
    if not api["advapi32"].GetAclInformation(
        ctypes.c_void_p(pacl), ctypes.byref(info), ctypes.sizeof(info), _ACL_SIZE_INFORMATION
    ):
        return False
    for index in range(info.AceCount):
        p_ace = ctypes.c_void_p()
        if not api["advapi32"].GetAce(ctypes.c_void_p(pacl), index, ctypes.byref(p_ace)):
            return False
        ace = ctypes.cast(p_ace, ctypes.POINTER(api["ACCESS_ALLOWED_ACE"])).contents
        if ace.Header.AceType not in _ALLOWED_ACE_TYPES:
            continue  # a deny, audit or unknown ACE grants nothing
        if ace.Header.AceFlags & _INHERIT_ONLY_ACE:
            continue  # a rule for children this object creates later (CREATOR OWNER)
        if not ace.Mask & _WRITE_RIGHTS:
            continue
        sid = _sid_string(api, p_ace.value + api["ACCESS_ALLOWED_ACE"].SidStart.offset)
        if sid is None or sid not in trusted:
            return False
    return True


def windows_safe_owner(path: Path) -> bool:
    """True when only this user, SYSTEM, Administrators or TrustedInstaller may
    change `path`: write, delete, take ownership or rewrite its permissions."""
    if not is_windows():
        return False
    try:
        api = _winapi()
    except (OSError, AttributeError):
        return False
    ctypes = api["ctypes"]
    user = _user_sid(api)
    if not user:
        return False
    trusted = frozenset({user, *_SYSTEM_SIDS})
    p_dacl = ctypes.c_void_p()
    p_sd = ctypes.c_void_p()
    rc = api["advapi32"].GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _DACL_SECURITY_INFORMATION,
        None,
        None,
        ctypes.byref(p_dacl),
        None,
        ctypes.byref(p_sd),
    )
    if rc != 0:
        return False
    try:
        return _dacl_only_trusted(api, p_dacl.value, trusted)
    except (OSError, ValueError):
        return False
    finally:
        api["kernel32"].LocalFree(p_sd)


# ------------------------------------------------------------------ search
def trusted_executable(path: str | Path, owner: Callable[[Path], bool] = safe_owner) -> str | None:
    """`path` itself (absolute, unresolved) when it is an executable file that
    nobody but root, admins or this user can replace: the file, its folder, and
    the file and folder a symlink points to. Else None."""
    p = Path(path)
    if not p.is_absolute():
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file() or not is_executable_file(real):
        return None
    if all(owner(x) for x in {p.parent, real, real.parent}):
        return str(p)
    return None


def find(
    binary: str,
    *,
    explicit: str = "",
    env: dict[str, str] | None = None,
    home: Path | None = None,
    names: Iterable[str] | None = None,
    dirs: Callable[[Path, dict[str, str]], list[str]] = candidate_dirs,
    path_folders: Callable[[dict[str, str]], list[str]] = path_dirs,
    owner: Callable[[Path], bool] = safe_owner,
    trusted: Callable[..., str | None] = trusted_executable,
) -> str | None:
    """Absolute path to the user's trusted `binary`, or None. An explicit path
    must be absolute and pass the trust check, and nothing else is tried."""
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    if explicit:
        p = os.path.expanduser(explicit)
        return trusted(p, owner) if os.path.isabs(p) else None
    wanted = tuple(names) if names is not None else binary_names(binary)
    seen: set[str] = set()
    for folder in [*dirs(home or Path.home(), env), *path_folders(env)]:
        if folder in seen or not owner(Path(folder)):
            continue
        seen.add(folder)
        for name in wanted:
            found = trusted(os.path.join(folder, name), owner)
            if found:
                return found
    return None


# ------------------------------------------------------------------ child environment
def child_env(
    exe: str,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    *,
    dirs: Callable[[Path, dict[str, str]], list[str]] = candidate_dirs,
    owner: Callable[[Path], bool] = safe_owner,
) -> dict[str, str]:
    """A trimmed environment for a CLI: what it needs to run and reach the
    network, never the brain's API keys. PATH holds only folders that pass the
    trust check: where the CLI lives, where it really lives (an npm install runs
    `#!/usr/bin/env node`), the usual install folders and the system ones."""
    env = os.environ if env is None else env
    if is_windows():
        out = {k: v for k, v in env.items() if k.upper() in WIN_ENV_KEEP}
    else:
        out = {k: v for k, v in env.items() if k in ENV_KEEP or k.startswith("LC_")}
    folders = [
        os.path.dirname(exe),
        os.path.dirname(os.path.realpath(exe)),
        *dirs(home or Path.home(), env),
        *system_dirs(env),
    ]
    path: list[str] = []
    seen: set[str] = set()
    for folder in folders:
        try:
            real = os.path.normcase(os.path.realpath(folder))
        except OSError:
            continue
        if real in seen or not os.path.isdir(folder) or not owner(Path(folder)):
            continue
        seen.add(real)
        path.append(folder)
    out["PATH"] = os.pathsep.join(path)
    return out
