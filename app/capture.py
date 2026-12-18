"""Capture d'un écran.

- DxgiCapture : API Desktop Duplication (rapide, ne renvoie une image que si l'écran a changé).
- GdiCapture  : repli universel (plus lent).
- CursorPainter : dessine le vrai curseur Windows dans l'image (les deux API ne le capturent pas).
"""
import ctypes
import logging
import uuid
from ctypes import wintypes as W

import numpy as np

from winapi import user32, gdi32, find_monitor

log = logging.getLogger("capture")
HR = ctypes.c_long
c_uint = ctypes.c_uint
c_void_p = ctypes.c_void_p
byref = ctypes.byref


class CaptureLost(Exception):
    """La capture doit être recréée (changement de mode, écran retiré, bureau sécurisé UAC...)."""


# =========================================================================== COM minimal
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(s):
    u = uuid.UUID(s)
    return GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))


IID_IDXGIFactory1 = _guid("770aae78-f26f-4dba-a829-253c83d1b387")
IID_IDXGIOutput1 = _guid("00cddea8-939b-4b83-a340-a685226666cc")
IID_ID3D11Texture2D = _guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

_protos = {}


def com(obj, idx, *argtypes, restype=HR):
    """Méthode n° idx de la vtable d'un objet COM, liée à l'objet."""
    key = (idx, argtypes, restype)
    proto = _protos.get(key)
    if proto is None:
        proto = _protos[key] = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
    fn = proto(vtbl[idx])
    return lambda *a: fn(obj, *a)


def release(obj):
    if obj and obj.value:
        com(obj, 2, restype=ctypes.c_ulong)()
        obj.value = None


def u(hr):
    return hr & 0xFFFFFFFF


DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_INVALID_CALL = 0x887A0001


class DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", W.WCHAR * 32), ("DesktopCoordinates", W.RECT), ("AttachedToDesktop", W.BOOL),
                ("Rotation", c_uint), ("Monitor", W.HMONITOR)]


class DXGI_OUTDUPL_DESC(ctypes.Structure):
    _fields_ = [("Width", c_uint), ("Height", c_uint), ("RefreshNum", c_uint), ("RefreshDen", c_uint),
                ("Format", c_uint), ("ScanlineOrdering", c_uint), ("Scaling", c_uint), ("Rotation", c_uint),
                ("DesktopImageInSystemMemory", W.BOOL)]


class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [("LastPresentTime", ctypes.c_int64), ("LastMouseUpdateTime", ctypes.c_int64),
                ("AccumulatedFrames", c_uint), ("RectsCoalesced", W.BOOL), ("ProtectedContentMaskedOut", W.BOOL),
                ("PointerX", W.LONG), ("PointerY", W.LONG), ("PointerVisible", W.BOOL),
                ("TotalMetadataBufferSize", c_uint), ("PointerShapeBufferSize", c_uint)]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [("Width", c_uint), ("Height", c_uint), ("MipLevels", c_uint), ("ArraySize", c_uint),
                ("Format", c_uint), ("SampleCount", c_uint), ("SampleQuality", c_uint), ("Usage", c_uint),
                ("BindFlags", c_uint), ("CPUAccessFlags", c_uint), ("MiscFlags", c_uint)]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [("pData", c_void_p), ("RowPitch", c_uint), ("DepthPitch", c_uint)]


_dxgi = ctypes.WinDLL("dxgi")
_d3d11 = ctypes.WinDLL("d3d11")
_dxgi.CreateDXGIFactory1.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(c_void_p)]
_dxgi.CreateDXGIFactory1.restype = HR
_d3d11.D3D11CreateDevice.argtypes = [c_void_p, c_uint, c_void_p, c_uint, c_void_p, c_uint, c_uint,
                                     ctypes.POINTER(c_void_p), ctypes.POINTER(c_uint), ctypes.POINTER(c_void_p)]
_d3d11.D3D11CreateDevice.restype = HR


# =========================================================================== DXGI
class DxgiCapture:
    kind = "DXGI"

    def __init__(self, device_name):
        self.device_name = device_name
        self.factory = c_void_p()
        self.adapter = c_void_p()
        self.output = c_void_p()
        self.output1 = c_void_p()
        self.dev = c_void_p()
        self.ctx = c_void_p()
        self.dup = c_void_p()
        self.staging = c_void_p()
        self.has_frame = False
        try:
            self._init()
        except Exception:
            self.close()
            raise

    def _init(self):
        hr = _dxgi.CreateDXGIFactory1(byref(IID_IDXGIFactory1), byref(self.factory))
        if hr < 0:
            raise OSError(f"CreateDXGIFactory1 0x{u(hr):08X}")
        desc = DXGI_OUTPUT_DESC()
        found = False
        i = 0
        while not found:
            ad = c_void_p()
            if u(com(self.factory, 12, c_uint, ctypes.POINTER(c_void_p))(i, byref(ad))) == DXGI_ERROR_NOT_FOUND:
                break
            j = 0
            while True:
                out = c_void_p()
                if com(ad, 7, c_uint, ctypes.POINTER(c_void_p))(j, byref(out)) < 0:
                    break
                com(out, 7, ctypes.POINTER(DXGI_OUTPUT_DESC))(byref(desc))
                if desc.DeviceName == self.device_name:
                    self.adapter, self.output, found = ad, out, True
                    break
                release(out)
                j += 1
            if not found:
                release(ad)
            i += 1
        if not found:
            raise OSError(f"sortie DXGI {self.device_name} introuvable")
        r = desc.DesktopCoordinates
        self.left, self.top = r.left, r.top
        self.width, self.height = r.right - r.left, r.bottom - r.top

        fl = c_uint()
        hr = _d3d11.D3D11CreateDevice(self.adapter, 0, None, 0, None, 0, 7, byref(self.dev), byref(fl), byref(self.ctx))
        if hr < 0:
            raise OSError(f"D3D11CreateDevice 0x{u(hr):08X}")
        hr = com(self.output, 0, ctypes.POINTER(GUID), ctypes.POINTER(c_void_p))(byref(IID_IDXGIOutput1), byref(self.output1))
        if hr < 0:
            raise OSError(f"IDXGIOutput1 0x{u(hr):08X}")
        hr = com(self.output1, 22, c_void_p, ctypes.POINTER(c_void_p))(self.dev, byref(self.dup))
        if hr < 0:
            raise OSError(f"DuplicateOutput 0x{u(hr):08X}")
        dd = DXGI_OUTDUPL_DESC()
        com(self.dup, 7, ctypes.POINTER(DXGI_OUTDUPL_DESC), restype=None)(byref(dd))
        if dd.Rotation not in (0, 1):
            raise OSError("écran pivoté : DXGI non géré")
        if (dd.Width, dd.Height) != (self.width, self.height):
            raise OSError("taille DXGI incohérente")
        td = D3D11_TEXTURE2D_DESC(self.width, self.height, 1, 1, 87, 1, 0, 3, 0, 0x20000, 0)  # BGRA, STAGING, CPU_READ
        hr = com(self.dev, 5, ctypes.POINTER(D3D11_TEXTURE2D_DESC), c_void_p, ctypes.POINTER(c_void_p))(
            byref(td), None, byref(self.staging))
        if hr < 0:
            raise OSError(f"CreateTexture2D 0x{u(hr):08X}")
        self._acquire = com(self.dup, 8, c_uint, ctypes.POINTER(DXGI_OUTDUPL_FRAME_INFO), ctypes.POINTER(c_void_p))
        self._release_frame = com(self.dup, 14)
        self._copy = com(self.ctx, 47, c_void_p, c_void_p, restype=None)
        self._map = com(self.ctx, 14, c_void_p, c_uint, c_uint, c_uint, ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE))
        self._unmap = com(self.ctx, 15, c_void_p, c_uint, restype=None)
        self._info = DXGI_OUTDUPL_FRAME_INFO()
        self._mapped = D3D11_MAPPED_SUBRESOURCE()

    def grab(self, out, timeout_ms):
        """Copie l'image dans `out` (H, W, 4 BGRA). Renvoie True si le bureau a changé."""
        res = c_void_p()
        hr = u(self._acquire(int(timeout_ms), byref(self._info), byref(res)))
        if hr == DXGI_ERROR_WAIT_TIMEOUT:
            return False
        if hr in (DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_INVALID_CALL) or hr & 0x80000000:
            raise CaptureLost(f"AcquireNextFrame 0x{hr:08X}")
        try:
            if self._info.LastPresentTime == 0:
                return False  # seul le pointeur a bougé (ou 1re image DXGI, toujours noire)
            tex = c_void_p()
            if com(res, 0, ctypes.POINTER(GUID), ctypes.POINTER(c_void_p))(byref(IID_ID3D11Texture2D), byref(tex)) < 0:
                raise CaptureLost("texture inaccessible")
            self._copy(self.staging, tex)
            release(tex)
            m = self._mapped
            hr = self._map(self.staging, 0, 1, 0, byref(m))
            if hr < 0:
                raise CaptureLost(f"Map 0x{u(hr):08X}")
            try:
                buf = (ctypes.c_ubyte * (m.RowPitch * self.height)).from_address(m.pData)
                view = np.frombuffer(buf, np.uint8).reshape(self.height, m.RowPitch)[:, :self.width * 4]
                np.copyto(out, view.reshape(self.height, self.width, 4))
            finally:
                self._unmap(self.staging, 0)
            self.has_frame = True
            return True
        finally:
            release(res)
            self._release_frame()

    def close(self):
        for o in (self.staging, self.dup, self.output1, self.ctx, self.dev, self.output, self.adapter, self.factory):
            try:
                release(o)
            except OSError:
                pass


# =========================================================================== GDI
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
                ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
                ("biClrImportant", W.DWORD)]


gdi32.CreateCompatibleDC.restype = W.HDC
gdi32.CreateCompatibleDC.argtypes = [W.HDC]
gdi32.CreateDIBSection.restype = W.HBITMAP
gdi32.CreateDIBSection.argtypes = [W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(c_void_p), W.HANDLE, W.DWORD]
gdi32.SelectObject.restype = W.HGDIOBJ
gdi32.SelectObject.argtypes = [W.HDC, W.HGDIOBJ]
gdi32.DeleteObject.argtypes = [W.HGDIOBJ]
gdi32.DeleteDC.argtypes = [W.HDC]
gdi32.BitBlt.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HDC, ctypes.c_int,
                         ctypes.c_int, W.DWORD]
gdi32.PatBlt.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.DWORD]
user32.GetDC.restype = W.HDC
user32.GetDC.argtypes = [W.HWND]
user32.ReleaseDC.argtypes = [W.HWND, W.HDC]


class _Dib:
    """Bitmap 32 bits en mémoire, lisible comme tableau numpy."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.dc = gdi32.CreateCompatibleDC(None)
        bi = BITMAPINFOHEADER(40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = c_void_p()
        self.bmp = gdi32.CreateDIBSection(self.dc, byref(bi), 0, byref(bits), None, 0)
        if not self.bmp:
            gdi32.DeleteDC(self.dc)
            raise OSError("CreateDIBSection")
        self.old = gdi32.SelectObject(self.dc, self.bmp)
        self.array = np.ctypeslib.as_array((ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)).reshape(h, w, 4)

    def close(self):
        if self.dc:
            gdi32.SelectObject(self.dc, self.old)
            gdi32.DeleteObject(self.bmp)
            gdi32.DeleteDC(self.dc)
            self.dc = None


class GdiCapture:
    kind = "GDI"

    def __init__(self, device_name):
        m = find_monitor(device_name)
        if m is None:
            raise OSError(f"écran {device_name} introuvable")
        self.device_name = device_name
        self.left, self.top, self.width, self.height = m.left, m.top, m.width, m.height
        self.dib = _Dib(self.width, self.height)
        self.screen_dc = user32.GetDC(None)

    def grab(self, out, timeout_ms):
        if not gdi32.BitBlt(self.dib.dc, 0, 0, self.width, self.height, self.screen_dc, self.left, self.top,
                            0x00CC0020):
            raise CaptureLost("BitBlt")
        gdi32.GdiFlush()
        np.copyto(out, self.dib.array)
        return True

    def close(self):
        self.dib.close()
        if self.screen_dc:
            user32.ReleaseDC(None, self.screen_dc)
            self.screen_dc = None


def open_capture(device_name, prefer_dxgi=True):
    if prefer_dxgi:
        try:
            return DxgiCapture(device_name)
        except Exception as e:  # noqa: BLE001 — tout échec DXGI → repli GDI
            log.warning("DXGI indisponible pour %s (%s), repli sur GDI", device_name, e)
    return GdiCapture(device_name)


# =========================================================================== curseur
class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("flags", W.DWORD), ("hCursor", W.HANDLE), ("ptScreenPos", W.POINT)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", W.BOOL), ("xHotspot", W.DWORD), ("yHotspot", W.DWORD), ("hbmMask", W.HBITMAP),
                ("hbmColor", W.HBITMAP)]


class BITMAP(ctypes.Structure):
    _fields_ = [("bmType", W.LONG), ("bmWidth", W.LONG), ("bmHeight", W.LONG), ("bmWidthBytes", W.LONG),
                ("bmPlanes", W.WORD), ("bmBitsPixel", W.WORD), ("bmBits", c_void_p)]


user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
user32.GetIconInfo.argtypes = [W.HANDLE, ctypes.POINTER(ICONINFO)]
user32.DrawIconEx.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int, W.HANDLE, ctypes.c_int, ctypes.c_int, W.UINT,
                              W.HBRUSH, W.UINT]
gdi32.GetObjectW.argtypes = [W.HANDLE, ctypes.c_int, c_void_p]


class CursorPainter:
    """Rend le curseur courant (y compris les curseurs « inverseurs » comme le I de texte)."""

    def __init__(self):
        self.cache = {}

    def current(self):
        """(handle, x, y) en coordonnées écran, ou None si le curseur est caché."""
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(ci)
        if not user32.GetCursorInfo(byref(ci)) or not (ci.flags & 1) or not ci.hCursor:
            return None
        return ci.hCursor, ci.ptScreenPos.x, ci.ptScreenPos.y

    def _render(self, handle):
        ii = ICONINFO()
        if not user32.GetIconInfo(handle, byref(ii)):
            return None
        try:
            bm = BITMAP()
            gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(bm), byref(bm))
            w = bm.bmWidth
            h = bm.bmHeight if ii.hbmColor else bm.bmHeight // 2
        finally:
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
        if w <= 0 or h <= 0 or w > 512 or h > 512:
            return None
        dib = _Dib(w, h)
        try:
            gdi32.PatBlt(dib.dc, 0, 0, w, h, 0x00000042)  # BLACKNESS
            user32.DrawIconEx(dib.dc, 0, 0, handle, w, h, 0, None, 3)
            gdi32.GdiFlush()
            black = dib.array[:, :, :3].astype(np.int32)
            gdi32.PatBlt(dib.dc, 0, 0, w, h, 0x00FF0062)  # WHITENESS
            user32.DrawIconEx(dib.dc, 0, 0, handle, w, h, 0, None, 3)
            gdi32.GdiFlush()
            white = dib.array[:, :, :3].astype(np.int32)
        finally:
            dib.close()
        visible = ~((black == 0) & (white == 255)).all(axis=2)
        ys, xs = np.nonzero(visible)
        if len(xs) == 0:
            return None
        x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        return (black[y0:y1, x0:x1].copy(), white[y0:y1, x0:x1].copy(),
                int(ii.xHotspot) - int(x0), int(ii.yHotspot) - int(y0))

    def image(self, handle):
        if handle not in self.cache:
            if len(self.cache) > 64:
                self.cache.clear()
            self.cache[handle] = self._render(handle)
        return self.cache[handle]

    def paint(self, frame, cur, origin):
        """Dessine le curseur `cur` dans `frame` (origine écran = origin). Renvoie le rectangle touché ou None."""
        if cur is None:
            return None
        img = self.image(cur[0])
        if img is None:
            return None
        black, white, hx, hy = img
        x = cur[1] - origin[0] - hx
        y = cur[2] - origin[1] - hy
        H, Wd = frame.shape[:2]
        ch, cw = black.shape[:2]
        x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + cw, Wd), min(y + ch, H)
        if x0 >= x1 or y0 >= y1:
            return None
        b = black[y0 - y:y1 - y, x0 - x:x1 - x]
        w = white[y0 - y:y1 - y, x0 - x:x1 - x]
        bg = frame[y0:y1, x0:x1, :3].astype(np.int32)
        blend = b + (bg * (w - b)) // 255          # pixels opaques / semi-transparents
        xor = (bg & (w ^ b)) ^ b                    # pixels inverseurs (AND/XOR)
        frame[y0:y1, x0:x1, :3] = np.where(w >= b, blend, xor).astype(np.uint8)
        return (x0, y0, x1, y1)
