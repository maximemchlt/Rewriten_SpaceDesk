"""Découpage en tuiles, détection des zones modifiées et encodage JPEG parallèle.

Format d'un message image (binaire, little-endian) :
    u8 type=1, u8 flags, u32 frame_id, u16 largeur, u16 hauteur, u16 n
    puis n fois : u16 x, u16 y, u16 w, u16 h, u32 taille, <taille octets JPEG>
flags bit0 = affinage (même image en meilleure qualité)
"""
import io
import struct
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

TILE = 64
MAX_MERGE_ROWS = 4        # hauteur max d'un rectangle fusionné (en tuiles) → garde du parallélisme
REFINE_DELAY = 0.35       # s sans changement avant de renvoyer une zone en haute qualité
REFINE_BUDGET = 160       # tuiles max par message d'affinage
MOTION_SHARE = 0.25       # part de l'écran modifiée au-delà de laquelle on considère qu'il y a du mouvement

# subsampling Pillow : 2 = 4:2:0 (léger), 0 = 4:4:4 (texte net)
PRESETS = {
    "rapide": {"q": 55, "ss": 2, "refine": (85, 0)},
    "equilibree": {"q": 72, "ss": 2, "refine": (90, 0)},
    "nette": {"q": 88, "ss": 0, "refine": None},
}


def _encode(frame, x, y, w, h, q, ss):
    region = np.ascontiguousarray(frame[y:y + h, x:x + w])
    im = Image.frombuffer("RGB", (w, h), region, "raw", "BGRX", 0, 1)
    bio = io.BytesIO()
    im.save(bio, "JPEG", quality=q, subsampling=ss)
    return bio.getvalue()


class FrameEncoder:
    def __init__(self, workers=4):
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="jpeg")
        self.preset = "equilibree"
        self.frame_id = 0
        self.last_big = -1.0
        self.reset(0, 0)

    def reset(self, w, h):
        self.w, self.h = w, h
        self.ty, self.tx = -(-h // TILE), -(-w // TILE)
        self.lowq = np.zeros((self.ty, self.tx), bool)
        self.changed_at = np.zeros((self.ty, self.tx), np.float64)
        self.xs = np.arange(0, max(w, 1), TILE)
        self.ys = np.arange(0, max(h, 1), TILE)

    # ------------------------------------------------------------------ masques de tuiles
    def full_mask(self):
        return np.ones((self.ty, self.tx), bool)

    def empty_mask(self):
        return np.zeros((self.ty, self.tx), bool)

    def diff(self, a, b):
        neq = a.view(np.uint32)[..., 0] != b.view(np.uint32)[..., 0]
        m = np.logical_or.reduceat(neq, self.xs, axis=1)
        return np.logical_or.reduceat(m, self.ys, axis=0)

    def mark(self, mask, rect):
        if rect:
            x0, y0, x1, y1 = rect
            mask[y0 // TILE:(y1 - 1) // TILE + 1, x0 // TILE:(x1 - 1) // TILE + 1] = True

    def rects(self, mask):
        """Fusionne les tuiles modifiées en rectangles (horizontalement puis verticalement)."""
        out = []
        opened = {}  # (c0, c1) -> r0
        for r in range(self.ty + 1):
            runs = []
            if r < self.ty and mask[r].any():
                d = np.diff(np.concatenate(([0], mask[r].astype(np.int8), [0])))
                runs = list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))
            nxt = {}
            for key in runs:
                r0 = opened.pop(key, None)
                if r0 is not None and r - r0 < MAX_MERGE_ROWS:
                    nxt[key] = r0
                else:
                    if r0 is not None:
                        out.append((key, r0, r))
                    nxt[key] = r
            for key, r0 in opened.items():
                out.append((key, r0, r))
            opened = nxt
        res = []
        for (c0, c1), r0, r1 in out:
            x, y = c0 * TILE, r0 * TILE
            res.append((x, y, min(c1 * TILE, self.w) - x, min(r1 * TILE, self.h) - y))
        return res

    # ------------------------------------------------------------------ encodage
    def _pack(self, frame, mask, q, ss, flags):
        rects = self.rects(mask)
        datas = list(self.pool.map(lambda r: _encode(frame, *r, q, ss), rects))
        self.frame_id = (self.frame_id + 1) & 0xFFFFFFFF
        parts = [struct.pack("<BBIHHH", 1, flags, self.frame_id, self.w, self.h, len(rects))]
        for (x, y, w, h), data in zip(rects, datas):
            parts.append(struct.pack("<HHHHI", x, y, w, h, len(data)))
            parts.append(data)
        return b"".join(parts)

    def encode(self, frame, mask, now):
        p = PRESETS.get(self.preset, PRESETS["equilibree"])
        q, ss = p["q"], p["ss"]
        # Beaucoup de mouvement (défilement, vidéo) : on allège, l'affinage rendra la netteté à l'arrêt.
        motion = mask.mean() > MOTION_SHARE and (now - self.last_big) < 0.5
        if mask.mean() > MOTION_SHARE:
            self.last_big = now
        if motion:
            q, ss = max(35, q - 22), 2
        self.lowq[mask] = bool(p["refine"]) or motion
        self.changed_at[mask] = now
        return self._pack(frame, mask, q, ss, 0)

    def refine(self, frame, now):
        p = PRESETS.get(self.preset, PRESETS["equilibree"])
        if not self.lowq.any():
            return None
        cand = self.lowq & (now - self.changed_at > REFINE_DELAY)
        idx = np.flatnonzero(cand)
        if len(idx) == 0:
            return None
        mask = self.empty_mask()
        mask.flat[idx[:REFINE_BUDGET]] = True
        self.lowq[mask] = False
        q, ss = p["refine"] or (p["q"], p["ss"])
        return self._pack(frame, mask, q, ss, 1)
