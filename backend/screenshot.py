"""Picture of the app's own window, for the bridge's screenshot tool (Windows only).

Finds the window by its title, asks Windows to paint it into a bitmap (PrintWindow with the "render full content" flag,
which works for the Edge WebView2 page inside the app even when something is on top of it), and falls back to copying
the pixels off the screen if that comes back black. Nothing is saved; the picture goes straight back as a PNG."""
import ctypes
import sys
from ctypes import wintypes

import numpy as np

from pngutil import png_rgb

TITLES = {"main": "All-in-One Seestar", "live": "Seestar live view"}
MAX_W = 1800


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def _find(title):
    u = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, _l):
        if u.IsWindowVisible(h):
            n = u.GetWindowTextLengthW(h)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, buf, n + 1)
                if buf.value == title:
                    found.append(h)
        return True

    u.EnumWindows(proc(cb), 0)
    return found[0] if found else None


def _bits(g, mem, bmp, w, h):
    bi = _BMIH(ctypes.sizeof(_BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)    # negative height = top-down rows
    buf = (ctypes.c_ubyte * (w * h * 4))()
    g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    return np.frombuffer(buf, np.uint8).reshape(h, w, 4)


def capture(which="main"):
    """PNG bytes of the app window ("main" or "live"). Raises RuntimeError with a plain message when it cannot."""
    if sys.platform != "win32":
        raise RuntimeError("Screenshots only work on Windows.")
    title = TITLES.get(which)
    if not title:
        raise RuntimeError(f"Unknown window '{which}'. Use one of: {', '.join(TITLES)}.")
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    try:
        u.SetProcessDPIAware()      # real pixels, not scaled ones (a no-op if the app already did it)
    except Exception:
        pass
    hwnd = _find(title)
    if not hwnd:
        raise RuntimeError(f"The '{title}' window is not open.")
    if u.IsIconic(hwnd):
        raise RuntimeError(f"The '{title}' window is minimized. Restore it and ask again.")
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w < 50 or h < 50:
        raise RuntimeError("The window is too small to capture.")
    hdc = u.GetWindowDC(hwnd)
    mem = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    old = g.SelectObject(mem, bmp)
    try:
        u.PrintWindow(hwnd, mem, 2)                                       # PW_RENDERFULLCONTENT
        px = _bits(g, mem, bmp, w, h)
        if px[..., :3].mean() < 2.0:                                      # came back black: copy from the screen instead
            sdc = u.GetDC(0)
            try:
                g.BitBlt(mem, 0, 0, w, h, sdc, r.left, r.top, 0x00CC0020 | 0x40000000)   # SRCCOPY | CAPTUREBLT
            finally:
                u.ReleaseDC(0, sdc)
            px = _bits(g, mem, bmp, w, h)
        rgb = np.ascontiguousarray(px[..., 2::-1])                        # BGRA -> RGB
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(hwnd, hdc)
    while rgb.shape[1] > MAX_W:                                           # keep the picture a sensible size
        hh, ww = (rgb.shape[0] // 2) * 2, (rgb.shape[1] // 2) * 2
        rgb = rgb[:hh, :ww].reshape(hh // 2, 2, ww // 2, 2, 3).mean(axis=(1, 3)).astype(np.uint8)
    return png_rgb(rgb)
