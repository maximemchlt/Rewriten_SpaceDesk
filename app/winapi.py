"""Fonctions Windows communes : DPI, écrans, modes d'affichage, échelle."""
import ctypes
from ctypes import wintypes as W
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def set_dpi_awareness():
    """Coordonnées en pixels physiques sur tous les écrans (indispensable pour la capture et le tactile)."""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()


# --------------------------------------------------------------------------- écrans
class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT),
                ("dwFlags", W.DWORD), ("szDevice", W.WCHAR * 32)]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", W.DWORD), ("DeviceName", W.WCHAR * 32), ("DeviceString", W.WCHAR * 128),
                ("StateFlags", W.DWORD), ("DeviceID", W.WCHAR * 128), ("DeviceKey", W.WCHAR * 128)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, ctypes.POINTER(W.RECT), W.LPARAM)
user32.EnumDisplayMonitors.argtypes = [W.HDC, ctypes.c_void_p, MONITORENUMPROC, W.LPARAM]
user32.GetMonitorInfoW.argtypes = [W.HMONITOR, ctypes.c_void_p]
user32.EnumDisplayDevicesW.argtypes = [W.LPCWSTR, W.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), W.DWORD]

DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x1
DISPLAY_DEVICE_PRIMARY_DEVICE = 0x4
VDD_ADAPTER_NAME = "Parsec Virtual Display Adapter"


@dataclass
class Monitor:
    device: str          # \\.\DISPLAY1
    left: int
    top: int
    right: int
    bottom: int
    primary: bool
    adapter: str         # nom de la carte (ex. "Intel(R) UHD Graphics 620")
    name: str            # nom du moniteur

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def is_virtual(self):
        return self.adapter == VDD_ADAPTER_NAME

    def label(self):
        kind = "écran virtuel" if self.is_virtual else ("principal" if self.primary else self.name or "écran")
        return f"{self.device.split(chr(92))[-1]} — {kind} ({self.width}x{self.height})"


def display_adapters():
    """{\\\\.\\DISPLAYn: (DeviceString, StateFlags)} pour toutes les sorties graphiques."""
    out = {}
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        out[dd.DeviceName] = (dd.DeviceString, dd.StateFlags)
        i += 1
    return out


def list_monitors():
    mons = []
    adapters = display_adapters()

    def cb(hmon, hdc, prc, lp):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
            name = ""
            if user32.EnumDisplayDevicesW(mi.szDevice, 0, ctypes.byref(dd), 0):
                name = dd.DeviceString
            mons.append(Monitor(mi.szDevice, r.left, r.top, r.right, r.bottom, bool(mi.dwFlags & 1),
                                adapters.get(mi.szDevice, ("", 0))[0], name))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    mons.sort(key=lambda m: (not m.primary, m.device))
    return mons


def find_monitor(device):
    for m in list_monitors():
        if m.device == device:
            return m
    return None


def primary_monitor():
    mons = list_monitors()
    for m in mons:
        if m.primary:
            return m
    return mons[0] if mons else None


# --------------------------------------------------------------------------- modes d'affichage
class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", W.WCHAR * 32), ("dmSpecVersion", W.WORD), ("dmDriverVersion", W.WORD),
                ("dmSize", W.WORD), ("dmDriverExtra", W.WORD), ("dmFields", W.DWORD),
                ("dmPositionX", W.LONG), ("dmPositionY", W.LONG),
                ("dmDisplayOrientation", W.DWORD), ("dmDisplayFixedOutput", W.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", W.WCHAR * 32),
                ("dmLogPixels", W.WORD), ("dmBitsPerPel", W.DWORD), ("dmPelsWidth", W.DWORD),
                ("dmPelsHeight", W.DWORD), ("dmDisplayFlags", W.DWORD), ("dmDisplayFrequency", W.DWORD),
                ("dmICMMethod", W.DWORD), ("dmICMIntent", W.DWORD), ("dmMediaType", W.DWORD),
                ("dmDitherType", W.DWORD), ("dmReserved1", W.DWORD), ("dmReserved2", W.DWORD),
                ("dmPanningWidth", W.DWORD), ("dmPanningHeight", W.DWORD)]


assert ctypes.sizeof(DEVMODEW) == 220
user32.EnumDisplaySettingsW.argtypes = [W.LPCWSTR, W.DWORD, ctypes.POINTER(DEVMODEW)]
user32.ChangeDisplaySettingsExW.argtypes = [W.LPCWSTR, ctypes.POINTER(DEVMODEW), W.HWND, W.DWORD, ctypes.c_void_p]
user32.ChangeDisplaySettingsExW.restype = ctypes.c_long

DM_POSITION = 0x20
DM_BITSPERPEL = 0x40000
DM_PELSWIDTH = 0x80000
DM_PELSHEIGHT = 0x100000
DM_DISPLAYFREQUENCY = 0x400000
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
CDS_UPDATEREGISTRY = 0x1
CDS_NORESET = 0x10000000


def list_modes(device):
    modes = set()
    i = 0
    while True:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if not user32.EnumDisplaySettingsW(device, i, ctypes.byref(dm)):
            break
        if dm.dmBitsPerPel >= 24:
            modes.add((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency))
        i += 1
    return modes


def set_mode(device, width, height, position=None, freq=60):
    """Change la résolution (et la position) d'un écran. Renvoie (ok, message)."""
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(dm)
    if not user32.EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
        return False, "mode actuel illisible"
    modes = list_modes(device)
    freqs = sorted({f for (w, h, f) in modes if w == width and h == height})
    if not freqs:
        return False, f"{width}x{height} non proposé par l'écran"
    dm.dmPelsWidth, dm.dmPelsHeight = width, height
    dm.dmDisplayFrequency = freq if freq in freqs else freqs[-1]
    dm.dmBitsPerPel = 32
    dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY | DM_BITSPERPEL
    if position is not None:
        dm.dmPositionX, dm.dmPositionY = position
        dm.dmFields |= DM_POSITION
    r = user32.ChangeDisplaySettingsExW(device, ctypes.byref(dm), None, CDS_UPDATEREGISTRY | CDS_NORESET, None)
    if r != 0:
        return False, f"ChangeDisplaySettingsEx a renvoyé {r}"
    user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
    return True, "ok"


def position_next_to_primary(side, width, height):
    p = primary_monitor()
    if p is None:
        return (0, 0)
    if side == "left":
        return (p.left - width, p.top)
    if side == "top":
        return (p.left, p.top - height)
    if side == "bottom":
        return (p.left, p.bottom)
    return (p.right, p.top)


SDC_TOPOLOGY_EXTEND = 0x4
SDC_APPLY = 0x80


def force_extend_topology():
    """Équivalent de Win+P → « Étendre »."""
    return user32.SetDisplayConfig(0, None, 0, None, SDC_APPLY | SDC_TOPOLOGY_EXTEND) == 0


# --------------------------------------------------------------------------- échelle (DPI) par écran
# API non documentée mais utilisée par de nombreux outils (type -3 / -4 de DisplayConfigGetDeviceInfo).
class LUID(ctypes.Structure):
    _fields_ = [("LowPart", W.DWORD), ("HighPart", W.LONG)]


class DC_HEADER(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int32), ("size", ctypes.c_uint32), ("adapterId", LUID), ("id", ctypes.c_uint32)]


class DC_SOURCE_NAME(ctypes.Structure):
    _fields_ = [("header", DC_HEADER), ("viewGdiDeviceName", W.WCHAR * 32)]


class DC_DPI_GET(ctypes.Structure):
    _fields_ = [("header", DC_HEADER), ("minScaleRel", ctypes.c_int32), ("curScaleRel", ctypes.c_int32),
                ("maxScaleRel", ctypes.c_int32)]


class DC_DPI_SET(ctypes.Structure):
    _fields_ = [("header", DC_HEADER), ("scaleRel", ctypes.c_int32)]


class DC_PATH_SOURCE(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("statusFlags", ctypes.c_uint32)]


class DC_PATH_TARGET(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32), ("rotation", ctypes.c_uint32),
                ("scaling", ctypes.c_uint32), ("refreshNum", ctypes.c_uint32), ("refreshDen", ctypes.c_uint32),
                ("scanLineOrdering", ctypes.c_uint32), ("targetAvailable", W.BOOL), ("statusFlags", ctypes.c_uint32)]


class DC_PATH(ctypes.Structure):
    _fields_ = [("sourceInfo", DC_PATH_SOURCE), ("targetInfo", DC_PATH_TARGET), ("flags", ctypes.c_uint32)]


assert ctypes.sizeof(DC_PATH) == 72
DPI_VALUES = [100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500]
QDC_ONLY_ACTIVE_PATHS = 2


def _source_for_device(device):
    n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
    if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)):
        return None
    paths = (DC_PATH * n_paths.value)()
    modes = (ctypes.c_ubyte * (64 * max(1, n_modes.value)))()
    if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths, ctypes.byref(n_modes), modes, None):
        return None
    for p in paths[:n_paths.value]:
        sn = DC_SOURCE_NAME()
        sn.header.type, sn.header.size = 1, ctypes.sizeof(sn)  # GET_SOURCE_NAME
        sn.header.adapterId, sn.header.id = p.sourceInfo.adapterId, p.sourceInfo.id
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(sn)) == 0 and sn.viewGdiDeviceName == device:
            return p.sourceInfo.adapterId, p.sourceInfo.id
    return None


def get_scale(device):
    src = _source_for_device(device)
    if not src:
        return None
    g = DC_DPI_GET()
    g.header.type, g.header.size = -3, ctypes.sizeof(g)
    g.header.adapterId, g.header.id = src
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(g)) != 0:
        return None
    rec = abs(g.minScaleRel)
    idx = max(0, min(len(DPI_VALUES) - 1, rec + g.curScaleRel))
    return DPI_VALUES[idx]


def set_scale(device, percent):
    src = _source_for_device(device)
    if not src or percent not in DPI_VALUES:
        return False
    g = DC_DPI_GET()
    g.header.type, g.header.size = -3, ctypes.sizeof(g)
    g.header.adapterId, g.header.id = src
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(g)) != 0:
        return False
    rec = abs(g.minScaleRel)
    rel = DPI_VALUES.index(percent) - rec
    rel = max(g.minScaleRel, min(g.maxScaleRel, rel))
    s = DC_DPI_SET()
    s.header.type, s.header.size = -4, ctypes.sizeof(s)
    s.header.adapterId, s.header.id = src
    s.scaleRel = rel
    return user32.DisplayConfigSetDeviceInfo(ctypes.byref(s)) == 0
