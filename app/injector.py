"""Injection des entrées de la tablette dans Windows.

- tactile multi-points et stylet (pression, inclinaison, bouton) via InjectSyntheticPointerInput
  (Windows 10 1809+) : Windows les traite comme un vrai écran tactile / une vraie tablette graphique ;
- souris (SetCursorPos + SendInput) pour le mode « souris » et en secours.
"""
import ctypes
import logging
import time
from ctypes import wintypes as W

from winapi import user32

log = logging.getLogger("input")

PT_TOUCH, PT_PEN = 2, 3
PF_NEW, PF_INRANGE, PF_INCONTACT = 0x1, 0x2, 0x4
PF_FIRSTBUTTON, PF_SECONDBUTTON = 0x10, 0x20
PF_DOWN, PF_UPDATE, PF_UP, PF_CANCELED = 0x10000, 0x20000, 0x40000, 0x8000
PEN_FLAG_BARREL, PEN_FLAG_INVERTED, PEN_FLAG_ERASER = 0x1, 0x2, 0x4
PEN_MASK_PRESSURE, PEN_MASK_TILT_X, PEN_MASK_TILT_Y = 0x1, 0x4, 0x8
TOUCH_MASK_CONTACTAREA = 0x1
POINTER_FEEDBACK_DEFAULT = 1
MAX_TOUCH = 10


class POINTER_INFO(ctypes.Structure):
    _fields_ = [("pointerType", ctypes.c_uint32), ("pointerId", ctypes.c_uint32), ("frameId", ctypes.c_uint32),
                ("pointerFlags", ctypes.c_uint32), ("sourceDevice", W.HANDLE), ("hwndTarget", W.HWND),
                ("ptPixelLocation", W.POINT), ("ptHimetricLocation", W.POINT),
                ("ptPixelLocationRaw", W.POINT), ("ptHimetricLocationRaw", W.POINT),
                ("dwTime", W.DWORD), ("historyCount", ctypes.c_uint32), ("InputData", ctypes.c_int32),
                ("dwKeyStates", W.DWORD), ("PerformanceCount", ctypes.c_uint64), ("ButtonChangeType", ctypes.c_int)]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("touchFlags", ctypes.c_uint32), ("touchMask", ctypes.c_uint32),
                ("rcContact", W.RECT), ("rcContactRaw", W.RECT), ("orientation", ctypes.c_uint32),
                ("pressure", ctypes.c_uint32)]


class POINTER_PEN_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("penFlags", ctypes.c_uint32), ("penMask", ctypes.c_uint32),
                ("pressure", ctypes.c_uint32), ("rotation", ctypes.c_uint32), ("tiltX", ctypes.c_int32),
                ("tiltY", ctypes.c_int32)]


class _U(ctypes.Union):
    _fields_ = [("touchInfo", POINTER_TOUCH_INFO), ("penInfo", POINTER_PEN_INFO)]


class POINTER_TYPE_INFO(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _U)]


assert ctypes.sizeof(POINTER_INFO) == 96 and ctypes.sizeof(POINTER_TYPE_INFO) == 152

# ---------------------------------------------------------------- souris
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _IU(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", W.DWORD), ("u", _IU)]


MOUSEEVENTF = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x800, 0x1000

user32.SendInput.argtypes = [W.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
try:
    user32.CreateSyntheticPointerDevice.restype = W.HANDLE
    user32.CreateSyntheticPointerDevice.argtypes = [ctypes.c_uint32, ctypes.c_ulong, ctypes.c_uint32]
    user32.InjectSyntheticPointerInput.argtypes = [W.HANDLE, ctypes.POINTER(POINTER_TYPE_INFO), ctypes.c_uint32]
    user32.DestroySyntheticPointerDevice.argtypes = [W.HANDLE]
    _HAS_SYNTH = True
except AttributeError:
    _HAS_SYNTH = False


class Injector:
    def __init__(self):
        self.touch_dev = self.pen_dev = None
        if _HAS_SYNTH:
            self.touch_dev = user32.CreateSyntheticPointerDevice(PT_TOUCH, MAX_TOUCH, POINTER_FEEDBACK_DEFAULT)
            self.pen_dev = user32.CreateSyntheticPointerDevice(PT_PEN, 1, POINTER_FEEDBACK_DEFAULT)
            if not self.touch_dev or not self.pen_dev:
                log.warning("CreateSyntheticPointerDevice a échoué (err %s)", ctypes.get_last_error())
        self.contacts = {}       # id client -> [slot, x, y]
        self.pen = None          # None | {"x","y","contact","flags"}
        self.last_touch = 0.0
        self.rect = (0, 0, 1, 1)  # left, top, width, height de l'écran cible
        self.mouse_buttons = set()

    @property
    def can_touch(self):
        return bool(self.touch_dev)

    @property
    def can_pen(self):
        return bool(self.pen_dev)

    def set_target(self, left, top, width, height):
        if (left, top, width, height) != self.rect:
            self.release_all()
            self.rect = (left, top, width, height)

    def _px(self, nx, ny):
        l, t, w, h = self.rect
        x = l + min(max(nx, 0.0), 1.0) * (w - 1)
        y = t + min(max(ny, 0.0), 1.0) * (h - 1)
        return int(round(x)), int(round(y))

    # ------------------------------------------------------------ tactile
    def _touch_info(self, slot, x, y, flags):
        p = POINTER_TYPE_INFO()
        p.type = PT_TOUCH
        ti = p.touchInfo
        ti.pointerInfo.pointerType = PT_TOUCH
        ti.pointerInfo.pointerId = slot
        ti.pointerInfo.pointerFlags = flags
        ti.pointerInfo.ptPixelLocation.x, ti.pointerInfo.ptPixelLocation.y = x, y
        ti.touchMask = TOUCH_MASK_CONTACTAREA
        ti.rcContact.left, ti.rcContact.right = x - 2, x + 2
        ti.rcContact.top, ti.rcContact.bottom = y - 2, y + 2
        return p

    def _inject_touch(self, changed=None, changed_flags=0):
        """Injecte une « trame » contenant tous les contacts actifs (obligatoire pour le multi-touch)."""
        frame = []
        for cid, (slot, x, y) in self.contacts.items():
            if cid == changed:
                frame.append(self._touch_info(slot, x, y, changed_flags))
            else:
                frame.append(self._touch_info(slot, x, y, PF_INRANGE | PF_INCONTACT | PF_UPDATE))
        if changed is not None and changed not in self.contacts:
            return
        if not frame:
            return
        arr = (POINTER_TYPE_INFO * len(frame))(*frame)
        if not user32.InjectSyntheticPointerInput(self.touch_dev, arr, len(frame)):
            err = ctypes.get_last_error()
            log.debug("injection tactile refusée (err %s)", err)
            return False
        self.last_touch = time.monotonic()
        return True

    def touch(self, kind, cid, nx, ny):
        if not self.touch_dev:
            return
        x, y = self._px(nx, ny)
        if kind == "d":
            if cid in self.contacts:
                return
            used = {c[0] for c in self.contacts.values()}
            free = [s for s in range(MAX_TOUCH) if s not in used]
            if not free:
                return
            self.contacts[cid] = [free[0], x, y]
            if self._inject_touch(cid, PF_DOWN | PF_INRANGE | PF_INCONTACT) is False:
                self.contacts.pop(cid, None)
        elif kind == "m":
            c = self.contacts.get(cid)
            if c is None or (c[1], c[2]) == (x, y):
                return
            c[1], c[2] = x, y
            self._inject_touch()
        elif kind in ("u", "c"):
            c = self.contacts.get(cid)
            if c is None:
                return
            c[1], c[2] = (x, y) if kind == "u" else (c[1], c[2])
            flags = PF_UP if kind == "u" else (PF_UP | PF_CANCELED)
            self._inject_touch(cid, flags)
            self.contacts.pop(cid, None)

    def keepalive(self):
        """Ré-injecte les contacts immobiles pour que Windows ne les annule pas."""
        if self.contacts and time.monotonic() - self.last_touch > 0.25:
            self._inject_touch()

    # ------------------------------------------------------------ stylet
    def _inject_pen(self, x, y, flags, pressure=0.0, tx=0, ty=0, buttons=0):
        p = POINTER_TYPE_INFO()
        p.type = PT_PEN
        pi = p.penInfo
        pi.pointerInfo.pointerType = PT_PEN
        pi.pointerInfo.pointerId = 0
        pi.pointerInfo.pointerFlags = flags
        pi.pointerInfo.ptPixelLocation.x, pi.pointerInfo.ptPixelLocation.y = x, y
        pi.penMask = PEN_MASK_PRESSURE | PEN_MASK_TILT_X | PEN_MASK_TILT_Y
        pi.pressure = int(max(0.0, min(1.0, pressure)) * 1024)
        pi.tiltX = int(max(-90, min(90, tx)))
        pi.tiltY = int(max(-90, min(90, ty)))
        pf = 0
        if buttons & 2:
            pf |= PEN_FLAG_BARREL
        if buttons & 32:
            pf |= PEN_FLAG_ERASER
        pi.penFlags = pf
        arr = (POINTER_TYPE_INFO * 1)(p)
        if not user32.InjectSyntheticPointerInput(self.pen_dev, arr, 1):
            log.debug("injection stylet refusée (err %s) flags=%x", ctypes.get_last_error(), flags)
            return False
        return True

    def pen_event(self, kind, nx, ny, pressure, tx, ty, buttons):
        if not self.pen_dev:
            return
        st = self.pen
        if nx is None and st:
            x, y = st["x"], st["y"]
        else:
            x, y = self._px(nx if nx is not None else 0.5, ny if ny is not None else 0.5)
        btn = PF_SECONDBUTTON if buttons & 2 else PF_FIRSTBUTTON
        if kind in ("h", "d", "m") and st is None:
            # entrée dans la zone de détection
            self._inject_pen(x, y, PF_INRANGE | PF_UPDATE, 0, tx, ty, buttons)
            st = self.pen = {"contact": False}
        if st:
            st["x"], st["y"] = x, y
        if kind == "h":
            if st["contact"]:  # survol reçu alors qu'on pensait toucher → lever
                self._inject_pen(x, y, PF_INRANGE | PF_UP, 0, tx, ty, buttons)
                st["contact"] = False
            self._inject_pen(x, y, PF_INRANGE | PF_UPDATE, 0, tx, ty, buttons)
        elif kind == "d":
            if not st["contact"]:
                self._inject_pen(x, y, PF_INRANGE | PF_INCONTACT | PF_DOWN | btn, pressure, tx, ty, buttons)
                st["contact"] = True
        elif kind == "m":
            if st["contact"]:
                self._inject_pen(x, y, PF_INRANGE | PF_INCONTACT | PF_UPDATE | btn, pressure, tx, ty, buttons)
            else:
                self._inject_pen(x, y, PF_INRANGE | PF_UPDATE, 0, tx, ty, buttons)
        elif kind in ("u", "c"):
            if st and st["contact"]:
                self._inject_pen(x, y, PF_INRANGE | PF_UP, 0, tx, ty, buttons)
                st["contact"] = False
        elif kind == "l":
            if st:
                if st["contact"]:
                    self._inject_pen(x, y, PF_INRANGE | PF_UP, 0, tx, ty, buttons)
                self._inject_pen(x, y, PF_UPDATE, 0, tx, ty, buttons)
                self.pen = None

    # ------------------------------------------------------------ souris
    def _send_mouse(self, flags, data=0):
        inp = INPUT()
        inp.type = 0
        inp.mi.dwFlags = flags
        inp.mi.mouseData = data & 0xFFFFFFFF
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def mouse(self, action, nx=None, ny=None, button="left", dx=0, dy=0):
        if nx is not None:
            user32.SetCursorPos(*self._px(nx, ny))
        if action == "down" and button in MOUSEEVENTF:
            self._send_mouse(MOUSEEVENTF[button][0])
            self.mouse_buttons.add(button)
        elif action == "up" and button in MOUSEEVENTF:
            self._send_mouse(MOUSEEVENTF[button][1])
            self.mouse_buttons.discard(button)
        elif action == "click" and button in MOUSEEVENTF:
            self._send_mouse(MOUSEEVENTF[button][0])
            self._send_mouse(MOUSEEVENTF[button][1])
        elif action == "wheel":
            if dy:
                self._send_mouse(MOUSEEVENTF_WHEEL, int(dy))
            if dx:
                self._send_mouse(MOUSEEVENTF_HWHEEL, int(dx))

    # ------------------------------------------------------------ divers
    def release_all(self):
        for cid in list(self.contacts):
            c = self.contacts[cid]
            self._inject_touch(cid, PF_UP | PF_CANCELED)
            self.contacts.pop(cid, None)
        if self.pen:
            self.pen_event("l", None, None, 0, 0, 0, 0)
        for b in list(self.mouse_buttons):
            self.mouse("up", button=b)

    def close(self):
        try:
            self.release_all()
        except OSError:
            pass
        for d in (self.touch_dev, self.pen_dev):
            if d:
                user32.DestroySyntheticPointerDevice(d)
        self.touch_dev = self.pen_dev = None
