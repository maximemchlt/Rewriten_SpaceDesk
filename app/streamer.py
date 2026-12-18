"""Produit les messages d'image d'un écran : capture → curseur → différences → JPEG."""
import logging
import time

import numpy as np

from capture import open_capture, CaptureLost, CursorPainter, GdiCapture
from encoder import FrameEncoder
from winapi import find_monitor

log = logging.getLogger("streamer")


class Streamer:
    def __init__(self, get_target):
        self.get_target = get_target      # () -> "\\.\DISPLAYn" ou None
        self.cap = None
        self.device = None
        self.clean = self.sent = None
        self.enc = FrameEncoder()
        self.cursor = CursorPainter()
        self.cur_state = None
        self.cur_rect = None
        self.force_full = True
        self.last_check = 0.0
        self.rect = None                  # (left, top, width, height) de l'écran capturé
        self.kind = None
        self.prefer_dxgi = True
        self.dxgi_failures = 0
        self.have_image = False
        self.opened_at = 0.0

    def close(self):
        if self.cap:
            try:
                self.cap.close()
            except OSError:
                pass
        self.cap = None
        self.kind = None

    def _ensure(self):
        dev = self.get_target()
        if dev is None:
            self.close()
            self.rect = None
            return False
        now = time.monotonic()
        if self.cap and dev == self.device and now - self.last_check < 1.0:
            return True
        self.last_check = now
        m = find_monitor(dev)
        if m is None:
            self.close()
            self.rect = None
            return False
        if self.cap and dev == self.device and \
                (m.left, m.top, m.width, m.height) == (self.cap.left, self.cap.top, self.cap.width, self.cap.height):
            return True
        self.close()
        self.cap = open_capture(dev, self.prefer_dxgi and self.dxgi_failures < 5)
        self.device = dev
        self.kind = self.cap.kind
        w, h = self.cap.width, self.cap.height
        self.clean = np.zeros((h, w, 4), np.uint8)
        self.sent = np.zeros((h, w, 4), np.uint8)
        self.enc.reset(w, h)
        self.force_full = True
        self.have_image = False
        self.opened_at = time.monotonic()
        self.cur_state = self.cur_rect = None
        self.rect = (self.cap.left, self.cap.top, w, h)
        log.info("capture %s de %s (%dx%d)", self.kind, dev, w, h)
        return True

    def produce(self, timeout_ms):
        """Renvoie un message binaire à envoyer, ou None s'il n'y a rien de nouveau."""
        if not self._ensure():
            time.sleep(min(timeout_ms, 200) / 1000)
            return None
        try:
            changed = self.cap.grab(self.clean, timeout_ms)
        except CaptureLost as e:
            log.info("capture perdue (%s), réouverture", e)
            if self.kind == "DXGI":
                self.dxgi_failures += 1
            self.close()
            time.sleep(0.1)
            return None
        if changed:
            self.have_image = True
            if self.kind == "DXGI":
                self.dxgi_failures = 0
        if not self.have_image:
            # DXGI ne livre une image qu'au prochain rafraîchissement de l'écran : s'il tarde, une capture GDI ponctuelle.
            if time.monotonic() - self.opened_at < 0.5:
                return None
            try:
                g = GdiCapture(self.device)
                try:
                    g.grab(self.clean, 0)
                finally:
                    g.close()
                self.have_image = True
            except (OSError, CaptureLost):
                return None
        origin = (self.cap.left, self.cap.top)
        cur = self.cursor.current()
        now = time.monotonic()
        mask = None
        if changed or self.force_full:
            comp = self.clean.copy()
            rect = self.cursor.paint(comp, cur, origin)
            mask = self.enc.full_mask() if self.force_full else self.enc.diff(comp, self.sent)
            self.sent = comp
            self.cur_state, self.cur_rect = cur, rect
            self.force_full = False
        elif cur != self.cur_state:
            mask = self.enc.empty_mask()
            if self.cur_rect:
                x0, y0, x1, y1 = self.cur_rect
                self.sent[y0:y1, x0:x1] = self.clean[y0:y1, x0:x1]
                self.enc.mark(mask, self.cur_rect)
            rect = self.cursor.paint(self.sent, cur, origin)
            self.enc.mark(mask, rect)
            self.cur_state, self.cur_rect = cur, rect
        if mask is not None and mask.any():
            return self.enc.encode(self.sent, mask, now)
        return self.enc.refine(self.sent, now)
