"""Hand-animated GIF engine.

Nothing is redrawn or generated: every frame is the original picture, moved by smooth
displacement fields (the way 2D animators and After Effects rigs do it), plus particles drawn
as simple hand-made shapes. Every motion is periodic over the loop, so the last frame flows
into the first with no seam, at any frame rate.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

# name -> UI info and defaults. amount: strength (0..3). speed: how fast (0.3..3).
EFFECTS: dict[str, dict] = {
    "parallax":  {"label": "Depth (parallax)", "group": "Motion", "hint": "character and background move apart, like a 3D camera"},
    "breathing": {"label": "Breathing", "group": "Motion", "hint": "the character gently rises and settles"},
    "sway":      {"label": "Hair / cloth sway", "group": "Motion", "hint": "paint the hair or cloth that should move", "region": True},
    "ripple":    {"label": "Water ripple", "group": "Motion", "hint": "paint the water", "region": True},
    "zoom":      {"label": "Slow zoom", "group": "Camera", "hint": "eases in and back out"},
    "pan":       {"label": "Camera drift", "group": "Camera", "hint": "slow sideways drift"},
    "snow":      {"label": "Snow", "group": "Particles"},
    "rain":      {"label": "Rain", "group": "Particles"},
    "petals":    {"label": "Cherry petals", "group": "Particles"},
    "leaves":    {"label": "Autumn leaves", "group": "Particles"},
    "sparkles":  {"label": "Sparkles", "group": "Particles"},
    "fireflies": {"label": "Fireflies", "group": "Particles"},
    "dust":      {"label": "Floating light dust", "group": "Particles"},
    "glow":      {"label": "Glow pulse", "group": "Light", "hint": "bright areas softly pulse"},
    "flicker":   {"label": "Candle / fire flicker", "group": "Light"},
    "tint":      {"label": "Colour mood", "group": "Light", "modes": ["night", "sunset", "warm", "cool", "dream"]},
}
PARTICLES = ("snow", "rain", "petals", "leaves", "sparkles", "fireflies", "dust")
GIF_FPS = (50, 33, 25, 20)      # GIF frame times are whole 1/100 s: 2, 3, 4, 5 -> exact and smooth


def default_params() -> dict:
    eff = {k: {"on": False, "amount": 1.0, "speed": 1.0} for k in EFFECTS}
    for k in PARTICLES:
        eff[k]["size"] = 1.0
    eff["tint"]["mode"] = "night"
    eff["parallax"]["on"] = eff["breathing"]["on"] = True
    return {"duration": 4.0, "effects": eff}


def clean_params(p: dict) -> dict:
    """Clamp everything to safe ranges (params come from the UI, rules or the local model)."""
    out = default_params()
    try:
        out["duration"] = float(min(10.0, max(1.5, float(p.get("duration", 4.0)))))
    except (TypeError, ValueError):
        pass
    for k, v in (p.get("effects") or {}).items():
        if k not in out["effects"] or not isinstance(v, dict):
            continue
        e = out["effects"][k]
        e["on"] = bool(v.get("on", e["on"]))
        for f, lo, hi in (("amount", 0.0, 3.0), ("speed", 0.25, 3.0), ("size", 0.5, 2.5)):
            if f not in e:
                continue
            try:
                e[f] = round(float(min(hi, max(lo, float(v.get(f, e[f]))))), 3)
            except (TypeError, ValueError):
                pass
        if k == "tint" and v.get("mode") in EFFECTS["tint"]["modes"]:
            e["mode"] = v["mode"]
    return out


def _cycles(per_second: float, speed: float, T: float) -> int:
    """Whole number of cycles per loop (that's what makes the loop seamless)."""
    return max(1, round(per_second * speed * T))


# ----------------------------------------------------------------- scene setup

@dataclass
class Scene:
    base: np.ndarray            # float32 HxWx3, 0..1 (colour mood applied)
    mask: np.ndarray            # float32 HxW, character = 1
    region: np.ndarray          # float32 HxW, painted area = 1
    W: int
    H: int
    extra: dict = field(default_factory=dict)


def fit_size(w: int, h: int, long_edge: int) -> tuple[int, int]:
    s = long_edge / max(w, h)
    W, H = max(2, round(w * s)), max(2, round(h * s))
    return W - W % 2, H - H % 2          # even sizes for video encoders


def build_scene(img: np.ndarray, mask: np.ndarray | None, region: np.ndarray | None,
                long_edge: int, params: dict) -> Scene:
    """img: uint8 RGB at any size. mask/region: float 0..1 at any size (or None)."""
    h0, w0 = img.shape[:2]
    W, H = fit_size(w0, h0, long_edge)
    interp = cv2.INTER_AREA if W < w0 else cv2.INTER_CUBIC
    base = cv2.resize(img, (W, H), interpolation=interp).astype(np.float32) / 255.0
    def fit(m):
        if m is None:
            return np.zeros((H, W), np.float32)
        return np.clip(cv2.resize(m.astype(np.float32), (W, H), interpolation=cv2.INTER_LINEAR), 0, 1)
    sc = Scene(base=base, mask=fit(mask), region=fit(region), W=W, H=H)
    tint = params["effects"]["tint"]
    if tint["on"]:
        sc.base = _tint(sc.base, tint.get("mode", "night"), tint["amount"])
    _prepare(sc, params)
    return sc


def _tint(img: np.ndarray, mode: str, amount: float) -> np.ndarray:
    a = min(1.0, 0.55 * amount)
    H, W = img.shape[:2]
    if mode == "night":
        g = img @ np.array([[0.30, 0.30, 0.40], [0.45, 0.50, 0.55], [0.12, 0.15, 0.30]], np.float32)
        out = g * np.array([0.62, 0.72, 1.0], np.float32)
    elif mode == "sunset":
        grad = np.linspace(1.0, 0.0, H, dtype=np.float32)[:, None, None]
        warm = np.array([1.0, 0.62, 0.38], np.float32)
        out = img * (1 - 0.35 * grad) + (1 - (1 - img) * (1 - warm * 0.55)) * 0.35 * grad
        out = out * np.array([1.05, 0.95, 0.85], np.float32)
    elif mode == "warm":
        out = img * np.array([1.07, 1.0, 0.88], np.float32)
    elif mode == "cool":
        out = img * np.array([0.9, 0.98, 1.08], np.float32)
    else:   # dream: soft bloom and pastel
        blur = cv2.GaussianBlur(img, (0, 0), max(2.0, W / 120))
        out = 1 - (1 - img) * (1 - blur * 0.45)
        out = out * 0.92 + 0.08
    return np.clip(img * (1 - a) + out * a, 0, 1).astype(np.float32)


def _prepare(sc: Scene, params: dict) -> None:
    W, H = sc.W, sc.H
    ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
    sc.extra["xs"], sc.extra["ys"] = xs, ys
    m = sc.mask
    has_char = float(m.mean()) > 0.01
    sc.extra["has_char"] = has_char
    # depth for parallax: the character is near, the background far; soft edges so nothing tears
    depth = cv2.GaussianBlur(m, (0, 0), max(1.5, min(W, H) * 0.012)) if has_char else np.zeros_like(m)
    sc.extra["depth"] = depth - 0.4
    if has_char:
        ys_m, xs_m = np.nonzero(m > 0.5)
        y0, y1 = (int(ys_m.min()), int(ys_m.max())) if len(ys_m) else (0, H - 1)
        sc.extra["focus"] = (float(xs_m.mean()), float(ys_m.mean())) if len(xs_m) else (W / 2, H / 2)
        sc.extra["anchor"] = float(y1)
        sc.extra["char_h"] = float(max(1, y1 - y0))
        sc.extra["msoft"] = cv2.GaussianBlur(m, (0, 0), max(1.0, min(W, H) * 0.006))
    else:
        sc.extra["focus"] = (W / 2, H / 2)
    # painted region: per painted stroke, weight grows from its top (the root of the hair) down
    r = sc.region
    if float(r.max()) > 0.5:
        rs = cv2.GaussianBlur(r, (0, 0), max(1.0, min(W, H) * 0.01))
        n, lab, stats, _ = cv2.connectedComponentsWithStats((r > 0.5).astype(np.uint8), 8)
        top = np.zeros((H, W), np.float32)
        length = np.ones((H, W), np.float32)
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if area < 20:
                continue
            # spread each stroke's top/length a little beyond it, so the soft edges move too
            grow = cv2.dilate((lab == i).astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
            top[grow] = y
            length[grow] = max(8, h)
        rel = np.clip((ys - top) / length, 0, 1)
        sc.extra["sway_w"] = (rel ** 1.35) * rs
        sc.extra["sway_phase"] = rel * 2.2 * math.pi
        sc.extra["rsoft"] = rs
    # glow layer: bright parts, blurred
    if params["effects"]["glow"]["on"]:
        luma = sc.base @ np.array([0.299, 0.587, 0.114], np.float32)
        hi = np.clip((luma - 0.62) / 0.38, 0, 1)[..., None] * sc.base
        sc.extra["glow"] = cv2.GaussianBlur(hi, (0, 0), max(2.0, min(W, H) * 0.02))
    # particles
    T = params["duration"]
    sc.extra["particles"] = [
        Particles(kind, W, H, T, params["effects"][kind]["amount"], params["effects"][kind]["speed"], seed=i * 7919 + 13,
                  bright=sc.base, size=params["effects"][kind].get("size", 1.0))
        for i, kind in enumerate(PARTICLES) if params["effects"][kind]["on"] and params["effects"][kind]["amount"] > 0]


# ----------------------------------------------------------------- rendering

def _margin(sc: Scene, params: dict) -> float:
    """How far the camera must zoom in so moved edges never show past the picture."""
    e, W, H = params["effects"], sc.W, sc.H
    d = 0.0
    if e["parallax"]["on"] and sc.extra.get("has_char"):
        d += 0.012 * W * e["parallax"]["amount"] * 0.7
    if e["pan"]["on"]:
        d += 0.02 * W * e["pan"]["amount"]
    return 1.0 + 2.2 * d / min(W, H)


def frames(sc: Scene, params: dict, fps: int):
    """Yield uint8 RGB frames for one seamless loop."""
    T = params["duration"]
    n = max(2, round(T * fps))
    for i in range(n):
        yield render_frame(sc, params, i / n)


def render_frame(sc: Scene, params: dict, ph: float) -> np.ndarray:
    e, W, H, x = params["effects"], sc.W, sc.H, sc.extra
    T = params["duration"]
    xs, ys = x["xs"], x["ys"]
    tau = 2 * math.pi
    # 1. camera: overscan + zoom + drift, around the character
    z = _margin(sc, params)
    px = py = 0.0
    if e["zoom"]["on"]:
        c = _cycles(0.12, e["zoom"]["speed"], T)
        z *= 1 + 0.05 * e["zoom"]["amount"] * (1 - math.cos(tau * c * ph)) / 2
    if e["pan"]["on"]:
        c = _cycles(0.15, e["pan"]["speed"], T)
        a = 0.02 * W * e["pan"]["amount"]
        px, py = a * math.sin(tau * c * ph), 0.25 * a * math.sin(2 * tau * c * ph)
    camera = z != 1.0 or px or py
    if camera:
        fx, fy = x["focus"]
        fx = min(max(fx, W * 0.3), W * 0.7)
        fy = min(max(fy, H * 0.3), H * 0.7)
        cx = (fx + (xs - fx) / z - px).astype(np.float32)
        cy = (fy + (ys - fy) / z - py).astype(np.float32)
        def at(field_map):    # a field, looked up where the camera now looks
            return cv2.remap(field_map, cx, cy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    else:
        cx, cy = xs, ys
        def at(field_map):
            return field_map
    dx = np.zeros((H, W), np.float32)
    dy = np.zeros((H, W), np.float32)
    # 2. parallax: an elliptical orbit; near things move one way, far things the other
    if e["parallax"]["on"] and x.get("has_char") and e["parallax"]["amount"] > 0:
        c = _cycles(0.2, e["parallax"]["speed"], T)
        a = 0.012 * W * e["parallax"]["amount"]
        ox, oy = a * math.sin(tau * c * ph), 0.35 * a * math.cos(tau * c * ph)
        d = at(x["depth"])
        dx -= ox * d
        dy -= oy * d
    # 3. breathing: the figure stretches up a touch from its lowest point, and settles
    if e["breathing"]["on"] and x.get("has_char") and e["breathing"]["amount"] > 0:
        c = _cycles(0.27, e["breathing"]["speed"], T)
        s = (1 - math.cos(tau * c * ph)) / 2
        s = s * s * (3 - 2 * s)                      # ease in/out, like a real breath
        a = 0.006 * e["breathing"]["amount"] * s
        rise = np.clip(x["anchor"] - cy, 0, None)
        dy += a * rise * at(x["msoft"])
    # 4. sway on painted strokes: a wave travelling from the root to the tips
    if e["sway"]["on"] and "sway_w" in x and e["sway"]["amount"] > 0:
        c = _cycles(0.45, e["sway"]["speed"], T)
        a = 0.011 * W * e["sway"]["amount"]
        w, phs = at(x["sway_w"]), at(x["sway_phase"])
        th = tau * c * ph - phs
        dx += a * w * (np.sin(th) + 0.3 * np.sin(2 * th + 1.1)) / 1.3
        dy += 0.18 * a * w * np.sin(th + math.pi / 2)
    # 5. ripple on painted water
    if e["ripple"]["on"] and "rsoft" in x and e["ripple"]["amount"] > 0:
        c = _cycles(0.6, e["ripple"]["speed"], T)
        a = 0.0035 * H * e["ripple"]["amount"]
        lam = max(6.0, 0.035 * H)
        r = at(x["rsoft"])
        dy += a * r * np.sin(tau * cy / lam - tau * c * ph)
        dx += 0.5 * a * r * np.sin(tau * cx / (1.7 * lam) + tau * c * ph + 0.7)
    out = cv2.remap(sc.base, cx + dx, cy + dy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
    # 6. light
    if e["glow"]["on"] and "glow" in x:
        c = _cycles(0.3, e["glow"]["speed"], T)
        k = 0.3 * e["glow"]["amount"] * (0.6 + 0.4 * math.sin(tau * c * ph))
        g = cv2.remap(x["glow"], cx + dx, cy + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT101)
        out = 1 - (1 - out) * (1 - np.clip(g * k, 0, 1))
    if e["flicker"]["on"] and e["flicker"]["amount"] > 0:
        s = e["flicker"]["speed"]
        f = (math.sin(tau * _cycles(0.9, s, T) * ph) + 0.6 * math.sin(tau * _cycles(2.3, s, T) * ph + 1.3)
             + 0.35 * math.sin(tau * _cycles(4.1, s, T) * ph + 2.1)) / 1.95
        k = 0.07 * e["flicker"]["amount"] * f
        out = out * np.array([1 + k, 1 + 0.75 * k, 1 + 0.45 * k], np.float32)
    # 7. particles on top
    for p in x["particles"]:
        p.draw(out, ph)
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


# ----------------------------------------------------------------- particles

def _sprite(kind: str, size: int, rng) -> np.ndarray:
    """Premultiplied RGBA float32 sprite, drawn at 4x and shrunk (clean anti-aliased edges)."""
    S = max(4, size) * 4
    a = np.zeros((S, S), np.float32)
    col = np.ones(3, np.float32)
    c = S / 2
    if kind in ("snow", "dust", "fireflies"):
        yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
        r2 = ((xx - c) ** 2 + (yy - c) ** 2) / (S * 0.25) ** 2
        a = np.exp(-r2 * (1.6 if kind == "snow" else 2.2)).astype(np.float32)
        col = {"snow": np.array([1.0, 1.0, 1.0]), "dust": np.array([1.0, 0.93, 0.78]),
               "fireflies": np.array([0.85, 1.0, 0.45])}[kind].astype(np.float32)
    elif kind == "rain":
        cv2.line(a, (int(c), int(S * 0.05)), (int(c), int(S * 0.95)), 1.0, max(1, S // 14), cv2.LINE_AA)
        a = cv2.GaussianBlur(a, (0, 0), S / 40)
        col = np.array([0.82, 0.88, 1.0], np.float32)
    elif kind == "petals":
        # sakura petal: narrow at the base, broad rounded top with the little notch
        right = []
        for v in np.linspace(0, 1, 28):                       # v: base (0) -> top (1)
            w = 0.40 * math.sin(math.pi * (0.08 + 0.62 * v)) ** 0.9 * (0.55 + 0.45 * v)
            right.append((w, v))
        top = [(0.40 * 0.8 * math.cos(t), 1 + 0.10 * math.sin(t)) for t in np.linspace(0.15, math.pi / 2 - 0.25, 8)]
        notch = [(0.05, 1.07), (0.0, 0.90)]
        half = right + top + notch
        outline = half + [(-x, y) for x, y in reversed(half)]
        pts = [(c + x * S * 0.98, S * 0.95 - y * S * 0.80) for x, y in outline]
        cv2.fillPoly(a, [np.int32(pts)], 1.0, cv2.LINE_AA)
        a = cv2.GaussianBlur(a, (0, 0), S / 90)
        yy = np.linspace(1, 0, S, dtype=np.float32)[:, None]            # paler towards the tip
        tone = rng.uniform(0, 1)
        base = np.array([0.98, 0.70 + 0.08 * tone, 0.80 + 0.06 * tone], np.float32)
        tip = np.array([1.0, 0.93, 0.95], np.float32)
        colmap = base * (1 - yy[..., None] * 0.7) + tip * (yy[..., None] * 0.7)
        small = cv2.resize(a, (max(2, size), max(2, size)), interpolation=cv2.INTER_AREA)
        cm = cv2.resize(np.broadcast_to(colmap, (S, S, 3)).copy(), (max(2, size), max(2, size)),
                        interpolation=cv2.INTER_AREA)
        return np.dstack([small[..., None] * cm, small]).astype(np.float32)
    elif kind == "leaves":
        # pointed leaf with a darker midrib and a short stem
        half = [(0.30 * (1 - v * v) ** 0.62 * (1 - 0.2 * v), v) for v in np.linspace(-1, 1, 36)]
        outline = half + [(-x, y) for x, y in reversed(half)]
        pts = [(c + x * S * 0.95, c - y * S * 0.42) for x, y in outline]
        cv2.fillPoly(a, [np.int32(pts)], 1.0, cv2.LINE_AA)
        cv2.line(a, (int(c), int(c + S * 0.42)), (int(c), int(c + S * 0.49)), 1.0, max(1, S // 40), cv2.LINE_AA)
        a = cv2.GaussianBlur(a, (0, 0), S / 90)
        rib = np.zeros((S, S), np.float32)
        cv2.line(rib, (int(c), int(c + S * 0.40)), (int(c), int(c - S * 0.38)), 1.0, max(1, S // 45), cv2.LINE_AA)
        col0 = np.array([(0.93, 0.45, 0.16), (0.85, 0.25, 0.12), (0.95, 0.72, 0.2), (0.6, 0.62, 0.2)][rng.integers(4)],
                        np.float32)
        colmap = np.broadcast_to(col0, (S, S, 3)) * (1 - 0.35 * rib[..., None])
        small = cv2.resize(a, (max(2, size), max(2, size)), interpolation=cv2.INTER_AREA)
        cm = cv2.resize(colmap.astype(np.float32), (max(2, size), max(2, size)), interpolation=cv2.INTER_AREA)
        return np.dstack([small[..., None] * cm, small]).astype(np.float32)
    elif kind == "sparkles":
        for ang in (0, math.pi / 2):
            d = np.array([math.cos(ang), math.sin(ang)])
            n = np.array([-d[1], d[0]])
            pts = [c + d * S * 0.48, c + n * S * 0.06, c - d * S * 0.48, c - n * S * 0.06]
            cv2.fillPoly(a, [np.int32(pts)], 1.0, cv2.LINE_AA)
        yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
        a = np.maximum(a, np.exp(-((xx - c) ** 2 + (yy - c) ** 2) / (S * 0.12) ** 2))
        a = cv2.GaussianBlur(a, (0, 0), S / 80)
        col = np.array([1.0, 0.97, 0.88], np.float32)
    small = cv2.resize(a, (max(2, size), max(2, size)), interpolation=cv2.INTER_AREA)
    pm = np.dstack([small[..., None] * col, small])
    return pm.astype(np.float32)


class Particles:
    """A loop-perfect particle layer: every position, turn and twinkle repeats exactly
    once per loop (whole numbers of wrap-arounds and cycles)."""

    COUNTS = {"snow": 90, "rain": 120, "petals": 22, "leaves": 16, "sparkles": 22, "fireflies": 18, "dust": 45}

    def __init__(self, kind, W, H, T, amount, speed, seed=0, bright=None, size=1.0):
        self.kind, self.W, self.H, self.T = kind, W, H, T
        rng = np.random.default_rng(seed)
        scale = min(W, H) / 480 * size
        n = max(1, int(self.COUNTS[kind] * amount * (W * H) / (720 * 405)))
        self.p = []
        for _ in range(n):
            depth = rng.uniform(0.0, 1.0) ** 1.6           # most far away and small
            q = {"depth": depth, "x0": rng.uniform(0, 1), "y0": rng.uniform(0, 1), "ph": rng.uniform(0, 2 * math.pi)}
            if kind == "snow":
                size = int((2 + 7 * depth) * scale) | 1
                fall = (70 + 150 * depth) * scale * speed
                q.update(alpha=0.55 + 0.4 * depth, drift=(6 + 20 * depth) * scale, blur=depth > 0.8)
            elif kind == "rain":
                size = int((10 + 24 * depth) * scale)
                fall = (700 + 900 * depth) * scale * speed
                q.update(alpha=0.18 + 0.3 * depth, drift=0.0, blur=False)
            elif kind in ("petals", "leaves"):
                size = int((9 + 13 * depth) * scale)
                fall = (55 + 90 * depth) * scale * speed
                q.update(alpha=0.92, drift=(18 + 30 * depth) * scale, blur=False,
                         spin=int(rng.choice([-2, -1, 1, 2])), flip=int(rng.choice([1, 2, 3])))
            elif kind == "sparkles":
                size = int((8 + 14 * depth) * scale) | 1
                fall = 0.0
                q.update(alpha=0.95, blur=False, tw=int(rng.choice([1, 2, 3])))
                if bright is not None:          # sparkle where the picture is already bright
                    yx = self._bright_spot(bright, rng)
                    if yx:
                        q["y0"], q["x0"] = yx
            else:   # fireflies, dust: wander on closed paths
                size = int(((5 + 7 * depth) if kind == "fireflies" else (2 + 4 * depth)) * scale) | 1
                fall = 0.0
                q.update(alpha=0.9 if kind == "fireflies" else 0.45 + 0.3 * depth, blur=False,
                         fx=int(rng.integers(1, 3)), fy=int(rng.integers(1, 3)),
                         ax=(20 + 40 * depth) * scale, ay=(14 + 30 * depth) * scale, tw=int(rng.integers(1, 4)))
            q["size"] = max(2, size)
            margin = q["size"] * 2 + 4
            q["margin"] = margin
            if fall > 0:
                span = H + 2 * margin
                q["wraps"] = max(1, round(fall * T / span))        # whole wrap-arounds per loop
                q["sway_c"] = max(1, round(0.25 * T * speed * rng.uniform(0.6, 1.4)))
            q["sprite"] = _sprite(kind, q["size"], rng)
            if q.get("blur"):
                q["sprite"] = cv2.GaussianBlur(q["sprite"], (0, 0), 0.8)
            self.p.append(q)
        self.p.sort(key=lambda q: q["depth"])                      # far ones drawn first
        self.wind = 0.18 if kind == "rain" else 0.0

    @staticmethod
    def _bright_spot(img, rng):
        luma = img @ np.array([0.299, 0.587, 0.114], np.float32)
        ys, xs = np.nonzero(luma > np.quantile(luma, 0.93))
        if not len(ys):
            return None
        i = rng.integers(len(ys))
        return ys[i] / img.shape[0], xs[i] / img.shape[1]

    def draw(self, out: np.ndarray, ph: float) -> None:
        tau = 2 * math.pi
        H, W = out.shape[:2]
        for q in self.p:
            k, m = self.kind, q["margin"]
            ang, sx, sy, alpha = 0.0, 1.0, 1.0, q["alpha"]
            if "wraps" in q:
                span = H + 2 * m
                y = (q["y0"] * span + q["wraps"] * span * ph) % span - m
                x = q["x0"] * W + q.get("drift", 0) * math.sin(tau * q["sway_c"] * ph + q["ph"]) + self.wind * (y + m)
                x = (x + m) % (W + 2 * m) - m
                if k in ("petals", "leaves"):
                    ang = tau * q["spin"] * ph + q["ph"]
                    sx = 0.25 + 0.75 * abs(math.cos(tau * q["flip"] * ph + q["ph"]))   # turning over
                if k == "rain":
                    ang = -math.atan(self.wind)
            elif k == "sparkles":
                x, y = q["x0"] * W, q["y0"] * H
                s = max(0.0, math.sin(tau * q["tw"] * ph + q["ph"]))
                sx = sy = s ** 2.2
                ang = 0.6 * math.sin(tau * ph + q["ph"])
                if sx < 0.03:
                    continue
            else:
                x = q["x0"] * W + q["ax"] * math.sin(tau * q["fx"] * ph + q["ph"])
                y = q["y0"] * H + q["ay"] * math.sin(tau * q["fy"] * ph + q["ph"] * 1.7)
                alpha *= 0.55 + 0.45 * math.sin(tau * q["tw"] * ph + q["ph"] * 2.3)
            self._blit(out, q["sprite"], x, y, ang, sx, sy, alpha, additive=k in ("sparkles", "fireflies", "dust"))

    @staticmethod
    def _blit(out, spr, x, y, ang, sx, sy, alpha, additive=False):
        h, w = spr.shape[:2]
        r = int(max(h, w) * max(sx, sy, 1.0) / 1.4) + 2
        x0, y0 = int(math.floor(x)) - r, int(math.floor(y)) - r
        x1, y1 = x0 + 2 * r + 1, y0 + 2 * r + 1
        H, W = out.shape[:2]
        if x1 <= 0 or y1 <= 0 or x0 >= W or y0 >= H:
            return
        ca, sa = math.cos(ang), math.sin(ang)
        # sprite centre -> (x, y) in the ROI, with rotation and scale (sub-pixel accurate)
        M = np.array([[ca * sx, -sa * sy, 0.0], [sa * sx, ca * sy, 0.0]], np.float32)
        M[:, 2] = np.array([x - x0, y - y0], np.float32) - M[:, :2] @ np.array([w / 2, h / 2], np.float32)
        patch = cv2.warpAffine(spr, M, (2 * r + 1, 2 * r + 1), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0, 0))
        ox0, oy0 = max(0, x0), max(0, y0)
        ox1, oy1 = min(W, x1), min(H, y1)
        pp = patch[oy0 - y0:oy1 - y0, ox0 - x0:ox1 - x0] * alpha
        roi = out[oy0:oy1, ox0:ox1]
        if additive:
            roi += pp[..., :3]
        else:
            roi *= 1 - pp[..., 3:4]
            roi += pp[..., :3]


# ----------------------------------------------------------------- encoding

def ffmpeg_exe() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def encode(sc: Scene, params: dict, path, fmt: str = "gif", fps: int = 50, quality: str = "high",
           progress=None) -> dict:
    """Render and encode one loop. fmt: gif / mp4 / webp. Returns {frames, fps, bytes}."""
    import subprocess
    if fmt == "gif":
        fps = min(GIF_FPS, key=lambda f: abs(f - fps))
    T = params["duration"]
    n = max(2, round(T * fps))
    W, H = sc.W, sc.H
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(fps), "-i", "-"]
    if fmt == "gif":
        # one palette for the whole loop (no colour flicker between frames); ordered dithering
        # stays put from frame to frame instead of crawling like error diffusion does
        cmd += ["-vf", "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
                       "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", "-loop", "0", str(path)]
    elif fmt == "webp":
        cmd += ["-c:v", "libwebp_anim", "-lossless", "0", "-q:v", "90", "-loop", "0", str(path)]
    else:
        crf = "14" if quality == "high" else "22"
        preset = "slow" if quality == "high" else "veryfast"
        cmd += ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for i in range(n):
            proc.stdin.write(render_frame(sc, params, i / n).tobytes())
            if progress:
                progress(i + 1, n)
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"encoder failed: {err[-300:]}")
    except BaseException:
        proc.kill()
        raise
    import os
    return {"frames": n, "fps": fps, "bytes": os.path.getsize(path), "width": W, "height": H}
