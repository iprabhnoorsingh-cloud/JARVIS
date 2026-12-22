#!/usr/bin/env python3
"""
Generate a crisp, high-DPI macOS AppIcon.icns for JARVIS.app using macOS Cocoa
(already installed in .venv via pyobjc-framework-Cocoa) and Apple's native
sips + iconutil tools.

Renders a 1024x1024 deep-space macOS squircle icon with glowing holographic
arc-reactor rings, HUD ticks, orbiting Knowledge-Galaxy constellation nodes,
and a luminous central core.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import Cocoa  # type: ignore[import-not-found]


def _color(r: float, g: float, b: float, a: float = 1.0):
    return Cocoa.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, a)


def _draw_radial_glow(
    cx: float,
    cy: float,
    radius: float,
    stops: list[tuple[float, tuple[float, float, float, float]]],
    clip_path=None,
) -> None:
    """Draw a smooth multi-stop radial glow using layered translucent circles & NSGradient."""
    # Evenly-spaced NSGradient (zero C-array bridging ambiguity in PyObjC)
    # Build 16 sampled stops from `stops` for exact falloff control.
    samples = 16
    colors = []
    for i in range(samples):
        t = i / (samples - 1)
        # Interpolate piecewise-linear between stops
        c = stops[-1][1]
        for idx in range(len(stops) - 1):
            t0, c0 = stops[idx]
            t1, c1 = stops[idx + 1]
            if t0 <= t <= t1:
                u = (t - t0) / max(t1 - t0, 1e-6)
                c = tuple(c0[k] + (c1[k] - c0[k]) * u for k in range(4))
                break
        colors.append(_color(*c))

    grad = Cocoa.NSGradient.alloc().initWithColors_(colors)
    center = Cocoa.NSMakePoint(cx, cy)
    if clip_path is not None:
        Cocoa.NSGraphicsContext.saveGraphicsState()
        clip_path.addClip()
        grad.drawFromCenter_radius_toCenter_radius_options_(
            center,
            0.0,
            center,
            radius,
            Cocoa.NSGradientDrawsAfterEndingLocation,
        )
        Cocoa.NSGraphicsContext.restoreGraphicsState()
    else:
        grad.drawFromCenter_radius_toCenter_radius_options_(
            center,
            0.0,
            center,
            radius,
            0,
        )


def render_master_png(output_png: Path, size: int = 1024) -> Path:
    """Render a 1024x1024 RGBA PNG master icon using Cocoa AppKit drawing."""
    output_png.parent.mkdir(parents=True, exist_ok=True)
    rep = Cocoa.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None,
        size,
        size,
        8,
        4,
        True,
        False,
        Cocoa.NSCalibratedRGBColorSpace,
        0,
        0,
    )
    if rep is None:
        raise RuntimeError("Failed to create NSBitmapImageRep.")
    rep.setSize_(Cocoa.NSMakeSize(size, size))

    ctx = Cocoa.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    if ctx is None:
        raise RuntimeError("Failed to create NSGraphicsContext.")

    Cocoa.NSGraphicsContext.saveGraphicsState()
    Cocoa.NSGraphicsContext.setCurrentContext_(ctx)
    ctx.setShouldAntialias_(True)
    ctx.setImageInterpolation_(Cocoa.NSImageInterpolationHigh)

    s = float(size)
    cx, cy = s * 0.5, s * 0.5

    # Transparent canvas
    Cocoa.NSColor.clearColor().setFill()
    Cocoa.NSRectFill(Cocoa.NSMakeRect(0, 0, s, s))

    # 1. macOS squircle rounded-rect mask (~8.8% outer padding, 22.5% corner radius)
    pad = s * 0.088
    rect_size = s - 2.0 * pad
    corner_r = rect_size * 0.225
    squircle_rect = Cocoa.NSMakeRect(pad, pad, rect_size, rect_size)
    squircle = Cocoa.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        squircle_rect, corner_r, corner_r
    )

    # Subtle outer drop shadow behind squircle
    Cocoa.NSGraphicsContext.saveGraphicsState()
    shadow = Cocoa.NSShadow.alloc().init()
    shadow.setShadowOffset_(Cocoa.NSMakeSize(0, -s * 0.014))
    shadow.setShadowBlurRadius_(s * 0.032)
    shadow.setShadowColor_(_color(0.0, 0.0, 0.0, 0.45))
    shadow.set()
    _color(0.015, 0.03, 0.075, 1.0).setFill()
    squircle.fill()
    Cocoa.NSGraphicsContext.restoreGraphicsState()

    # Clip all inner artwork to squircle
    Cocoa.NSGraphicsContext.saveGraphicsState()
    squircle.addClip()

    # 2. Deep cosmic radial space backdrop
    _draw_radial_glow(
        cx,
        cy + s * 0.04,
        s * 0.56,
        [
            (0.0, (0.065, 0.16, 0.32, 1.0)),
            (0.55, (0.025, 0.065, 0.15, 1.0)),
            (1.0, (0.008, 0.018, 0.05, 1.0)),
        ],
        clip_path=squircle,
    )

    # 3. Ambient central cyan-blue nebula glow
    _draw_radial_glow(
        cx,
        cy,
        s * 0.37,
        [
            (0.0, (0.24, 0.88, 1.0, 0.55)),
            (0.42, (0.08, 0.52, 0.94, 0.22)),
            (1.0, (0.04, 0.20, 0.50, 0.0)),
        ],
    )

    # 4. Subtle starfield dust inside the squircle
    stars = [
        (0.20, 0.78, 3.2, 0.65), (0.82, 0.75, 2.8, 0.55), (0.24, 0.26, 2.5, 0.50),
        (0.76, 0.22, 3.5, 0.60), (0.31, 0.84, 2.0, 0.45), (0.69, 0.82, 2.2, 0.45),
        (0.18, 0.53, 2.2, 0.40), (0.84, 0.49, 2.4, 0.45), (0.52, 0.17, 2.6, 0.50),
        (0.45, 0.85, 2.1, 0.40), (0.79, 0.63, 1.9, 0.35), (0.22, 0.39, 2.0, 0.35),
    ]
    for sx, sy, sr, sa in stars:
        _color(0.72, 0.93, 1.0, sa).setFill()
        dot = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
            Cocoa.NSMakeRect(sx * s - sr, sy * s - sr, sr * 2.0, sr * 2.0)
        )
        dot.fill()

    # 5. Concentric holographic arc-reactor rings
    def stroke_circle(radius: float, width: float, rgba: tuple[float, float, float, float]) -> None:
        _color(*rgba).setStroke()
        p = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
            Cocoa.NSMakeRect(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
        )
        p.setLineWidth_(width)
        p.stroke()

    stroke_circle(s * 0.335, s * 0.0055, (0.22, 0.76, 0.98, 0.35))
    stroke_circle(s * 0.275, s * 0.0115, (0.30, 0.87, 1.0, 0.88))
    stroke_circle(s * 0.215, s * 0.0045, (0.56, 0.92, 1.0, 0.55))
    stroke_circle(s * 0.145, s * 0.0145, (0.42, 0.92, 1.0, 0.96))

    # Segmented glowing arc accents on outer ring
    arc_segments = [(18.0, 78.0), (108.0, 168.0), (198.0, 258.0), (288.0, 348.0)]
    for a0, a1 in arc_segments:
        arc = Cocoa.NSBezierPath.bezierPath()
        arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
            Cocoa.NSMakePoint(cx, cy), s * 0.335, a0, a1, False
        )
        arc.setLineWidth_(s * 0.016)
        arc.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
        _color(0.38, 0.91, 1.0, 0.85).setStroke()
        arc.stroke()

    # Fine HUD radial ticks around the 0.245 radius ring
    for deg in range(0, 360, 15):
        rad = math.radians(deg)
        r_in = s * (0.230 if deg % 45 == 0 else 0.239)
        r_out = s * 0.256
        tick = Cocoa.NSBezierPath.bezierPath()
        tick.moveToPoint_(Cocoa.NSMakePoint(cx + math.cos(rad) * r_in, cy + math.sin(rad) * r_in))
        tick.lineToPoint_(Cocoa.NSMakePoint(cx + math.cos(rad) * r_out, cy + math.sin(rad) * r_out))
        tick.setLineWidth_(s * (0.0052 if deg % 45 == 0 else 0.0028))
        tick.setLineCapStyle_(Cocoa.NSLineCapStyleRound)
        _color(0.65, 0.95, 1.0, 0.72 if deg % 45 == 0 else 0.34).setStroke()
        tick.stroke()

    # 6. Knowledge-Galaxy constellation nodes & edges orbiting the core
    orbit_nodes = [
        (0.275, 35, 13.5, (0.45, 0.96, 1.0, 1.0)),
        (0.275, 125, 12.0, (0.68, 0.72, 1.0, 1.0)),
        (0.275, 215, 13.0, (0.34, 0.95, 0.78, 1.0)),
        (0.275, 305, 11.5, (0.98, 0.80, 0.34, 1.0)),
        (0.215, 80, 9.0, (0.55, 0.94, 1.0, 0.95)),
        (0.215, 260, 9.0, (0.76, 0.64, 1.0, 0.95)),
    ]
    pts: list[tuple[float, float]] = []
    for r_frac, deg, _, _ in orbit_nodes:
        rad = math.radians(deg)
        pts.append((cx + math.cos(rad) * s * r_frac, cy + math.sin(rad) * s * r_frac))

    # Constellation edges connecting nodes
    edges = [(0, 4), (4, 1), (2, 5), (5, 3)]
    _color(0.45, 0.88, 1.0, 0.44).setStroke()
    for i, j in edges:
        edge = Cocoa.NSBezierPath.bezierPath()
        edge.moveToPoint_(Cocoa.NSMakePoint(pts[i][0], pts[i][1]))
        edge.lineToPoint_(Cocoa.NSMakePoint(pts[j][0], pts[j][1]))
        edge.setLineWidth_(s * 0.004)
        edge.stroke()

    for (nx, ny), (_, _, nr, col) in zip(pts, orbit_nodes):
        _color(col[0], col[1], col[2], 0.30).setFill()
        halo = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
            Cocoa.NSMakeRect(nx - nr * 2.1, ny - nr * 2.1, nr * 4.2, nr * 4.2)
        )
        halo.fill()
        _color(*col).setFill()
        node = Cocoa.NSBezierPath.bezierPathWithOvalInRect_(
            Cocoa.NSMakeRect(nx - nr, ny - nr, nr * 2.0, nr * 2.0)
        )
        node.fill()

    # 7. Luminous central JARVIS arc-reactor core
    _draw_radial_glow(
        cx,
        cy,
        s * 0.135,
        [
            (0.0, (0.96, 0.995, 1.0, 1.0)),
            (0.32, (0.38, 0.93, 1.0, 0.96)),
            (0.68, (0.06, 0.56, 0.96, 0.65)),
            (1.0, (0.04, 0.28, 0.66, 0.0)),
        ],
    )

    # Restore clip and stroke crisp subtle glass rim on squircle border
    Cocoa.NSGraphicsContext.restoreGraphicsState()
    _color(0.45, 0.88, 1.0, 0.45).setStroke()
    squircle.setLineWidth_(s * 0.008)
    squircle.stroke()

    Cocoa.NSGraphicsContext.restoreGraphicsState()

    png_data = rep.representationUsingType_properties_(Cocoa.NSBitmapImageFileTypePNG, None)
    if png_data is None:
        raise RuntimeError("Failed to encode PNG icon data.")
    png_data.writeToFile_atomically_(str(output_png), True)
    return output_png


def build_icns(output_icns: Path) -> Path:
    """Build a multi-resolution macOS AppIcon.icns using sips + iconutil."""
    output_icns.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="jarvis_icon_") as td:
        tmp = Path(td)
        master_png = render_master_png(tmp / "master_1024.png", size=1024)
        iconset_dir = tmp / "AppIcon.iconset"
        iconset_dir.mkdir(parents=True, exist_ok=True)

        sizes = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        for fname, px in sizes:
            dest = iconset_dir / fname
            if px == 1024:
                shutil.copy2(master_png, dest)
            else:
                subprocess.run(
                    ["/usr/bin/sips", "-z", str(px), str(px), str(master_png), "--out", str(dest)],
                    check=True,
                    capture_output=True,
                )

        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", str(iconset_dir), "-o", str(output_icns)],
            check=True,
            capture_output=True,
        )
    return output_icns


def build_ico(output_ico: Path) -> Path:
    """Build a multi-resolution Windows JARVIS.ico (16/32/48/64/128/256px PNG frames)."""
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="jarvis_ico_") as td:
        tmp = Path(td)
        master_png = render_master_png(tmp / "master_1024.png", size=1024)
        frames: list[tuple[int, bytes]] = []
        for px in (16, 32, 48, 64, 128, 256):
            dest = tmp / f"ico_{px}.png"
            subprocess.run(
                ["/usr/bin/sips", "-z", str(px), str(px), str(master_png), "--out", str(dest)],
                check=True,
                capture_output=True,
            )
            frames.append((px, dest.read_bytes()))

        header = struct.pack("<HHH", 0, 1, len(frames))
        offset = 6 + 16 * len(frames)
        entries = bytearray()
        payload = bytearray()
        for px, png_bytes in frames:
            dim = 0 if px >= 256 else px
            entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_bytes), offset)
            payload += png_bytes
            offset += len(png_bytes)
        output_ico.write_bytes(header + bytes(entries) + bytes(payload))
    return output_ico


if __name__ == "__main__":
    import sys

    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "AppIcon.icns"
    if dest.suffix.lower() == ".ico":
        out = build_ico(dest)
    else:
        out = build_icns(dest)
    print(f"Generated {out} ({out.stat().st_size} bytes)")
