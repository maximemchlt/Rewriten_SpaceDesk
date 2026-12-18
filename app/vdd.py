"""Pilotage du pilote d'écran virtuel « Parsec Virtual Display » (parsec-vdd).

Protocole repris de https://github.com/nomi-san/parsec-vdd (core/parsec-vdd.h, licence MIT) :
IOCTL sur l'interface {00b41627-04c4-429e-a26e-0265cf50c8fa}, tampon d'entrée de 32 octets,
et un « ping » (VDD_IOCTL_UPDATE) toutes les < 100 ms, sans quoi le pilote débranche ses écrans
(ce qui garantit qu'un écran fantôme ne reste jamais si l'app plante).
"""
import ctypes
import logging
import os
import struct
import subprocess
import threading
import time
import urllib.request
from ctypes import wintypes as W

from capture import GUID, _guid
from winapi import display_adapters, VDD_ADAPTER_NAME, DISPLAY_DEVICE_ATTACHED_TO_DESKTOP

log = logging.getLogger("vdd")

VDD_ADAPTER_GUID = _guid("00b41627-04c4-429e-a26e-0265cf50c8fa")
IOCTL_ADD = 0x0022E004
IOCTL_REMOVE = 0x0022A008
IOCTL_UPDATE = 0x0022A00C
IOCTL_VERSION = 0x0022E010

DRIVER_URL = "https://builds.parsec.app/vdd/parsec-vdd-0.45.0.0.exe"
DRIVER_FILE = "parsec-vdd-0.45.0.0.exe"

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("InterfaceClassGuid", GUID), ("Flags", W.DWORD), ("Reserved", ctypes.c_size_t)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t), ("Offset", W.DWORD),
                ("OffsetHigh", W.DWORD), ("hEvent", W.HANDLE)]


setupapi.SetupDiGetClassDevsW.restype = W.HANDLE
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID), W.DWORD,
                                                 ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [W.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                      ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [W.HANDLE]
kernel32.CreateFileW.restype = W.HANDLE
kernel32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
kernel32.CreateEventW.restype = W.HANDLE
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
kernel32.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, W.DWORD,
                                     ctypes.POINTER(W.DWORD), ctypes.POINTER(OVERLAPPED)]
kernel32.GetOverlappedResultEx.argtypes = [W.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(W.DWORD), W.DWORD,
                                           W.BOOL]
kernel32.CloseHandle.argtypes = [W.HANDLE]
INVALID_HANDLE = W.HANDLE(-1).value


def _device_path():
    h = setupapi.SetupDiGetClassDevsW(ctypes.byref(VDD_ADAPTER_GUID), None, None, 0x2 | 0x10)  # PRESENT|INTERFACE
    if not h or h == INVALID_HANDLE:
        return None
    try:
        i = 0
        while True:
            did = SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not setupapi.SetupDiEnumDeviceInterfaces(h, None, ctypes.byref(VDD_ADAPTER_GUID), i, ctypes.byref(did)):
                return None
            need = W.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(h, ctypes.byref(did), None, 0, ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(need.value + 8)
            ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if setupapi.SetupDiGetDeviceInterfaceDetailW(h, ctypes.byref(did), buf, need.value, None, None):
                return ctypes.wstring_at(ctypes.addressof(buf) + 4)
            i += 1
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(h)


def driver_installed():
    return _device_path() is not None


class ParsecVdd:
    """Connexion au pilote ; maintient les écrans en vie tant que l'objet est ouvert."""

    def __init__(self):
        path = _device_path()
        if not path:
            raise OSError("pilote Parsec VDD non installé")
        self.h = kernel32.CreateFileW(path, 0xC0000000, 0x3, None, 3, 0x80 | 0x20000000 | 0x40000000 | 0x80000000, None)
        if not self.h or self.h == INVALID_HANDLE:
            raise OSError(f"ouverture du pilote impossible (err {ctypes.get_last_error()})")
        self.lock = threading.Lock()
        self.displays = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._keepalive, name="vdd-keepalive", daemon=True)
        self._thread.start()

    def _ioctl(self, code, data=b""):
        with self.lock:
            inbuf = ctypes.create_string_buffer(32)
            inbuf.raw = data[:32].ljust(32, b"\0")
            out = W.DWORD(0)
            ov = OVERLAPPED()
            ov.hEvent = kernel32.CreateEventW(None, True, False, None)
            try:
                kernel32.DeviceIoControl(self.h, code, inbuf, 32, ctypes.byref(out), 4, None, ctypes.byref(ov))
                n = W.DWORD()
                if not kernel32.GetOverlappedResultEx(self.h, ctypes.byref(ov), ctypes.byref(n), 5000, False):
                    return -1
                return out.value
            finally:
                kernel32.CloseHandle(ov.hEvent)

    def version(self):
        return self._ioctl(IOCTL_VERSION)

    def _keepalive(self):
        while not self._stop.wait(0.08):
            if self.h:
                self._ioctl(IOCTL_UPDATE)

    def add(self):
        idx = self._ioctl(IOCTL_ADD)
        self._ioctl(IOCTL_UPDATE)
        if idx < 0 or idx == 0xFFFFFFFF:
            raise OSError("le pilote a refusé d'ajouter un écran")
        self.displays.append(idx)
        return idx

    def remove(self, idx):
        self._ioctl(IOCTL_REMOVE, struct.pack(">H", idx & 0xFFFF))
        self._ioctl(IOCTL_UPDATE)
        if idx in self.displays:
            self.displays.remove(idx)

    def close(self):
        for idx in reversed(list(self.displays)):
            try:
                self.remove(idx)
            except OSError:
                pass
        self._stop.set()
        self._thread.join(1)
        if self.h:
            kernel32.CloseHandle(self.h)
            self.h = None


def virtual_outputs(attached_only=True):
    """Sorties \\\\.\\DISPLAYn appartenant au pilote virtuel."""
    out = []
    for name, (desc, flags) in display_adapters().items():
        if desc == VDD_ADAPTER_NAME and (not attached_only or flags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
            out.append(name)
    return out


def download_and_install(tools_dir, progress=None):
    """Télécharge l'installeur officiel puis le lance en administrateur (fenêtre UAC)."""
    os.makedirs(tools_dir, exist_ok=True)
    dst = os.path.join(tools_dir, DRIVER_FILE)
    if not os.path.exists(dst) or os.path.getsize(dst) < 100_000:
        if progress:
            progress("Téléchargement du pilote d'écran virtuel…")
        tmp = dst + ".part"
        urllib.request.urlretrieve(DRIVER_URL, tmp)
        os.replace(tmp, dst)
    if progress:
        progress("Installation du pilote (accepte la fenêtre Windows qui s'ouvre)…")
    # ShellExecute "runas" → invite UAC ; /S = installation silencieuse NSIS
    ps = (f"$p = Start-Process -FilePath '{dst}' -ArgumentList '/S' -Verb RunAs -Wait -PassThru; "
          f"exit $p.ExitCode")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=0x08000000,
                       capture_output=True, text=True)
    for _ in range(20):
        if driver_installed():
            return True, "Pilote installé."
        time.sleep(0.5)
    if r.returncode != 0:
        return False, "Installation annulée ou refusée."
    return False, "Le pilote ne répond pas encore : redémarre le PC puis réessaie."
