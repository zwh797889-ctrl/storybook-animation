"""Offline picture-book renderer. Inputs are a local JSON timeline and finished RGB plates."""

import argparse
import json
import os
import math
import hashlib
import secrets
import wave
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
import subprocess as sp
import tempfile
import zipfile
from PIL import Image, ImageOps, ImageSequence, ImageDraw

MAX_IMAGE = 24_000_000
MAX_KEYS = 50_000_000
MAX_PREVIEW = 32_000_000
MAX_SHOTS = 200


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ffmpeg(explicit):
    candidate = explicit or os.environ.get("FFMPEG")
    if candidate:
        path = Path(candidate)
        require(path.is_absolute(), "Use an absolute trusted FFmpeg executable path")
    else:
        # Search absolute PATH entries only. Never auto-run an executable from the project.
        exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        dirs = [Path(d) for d in os.get_exec_path() if d and Path(d).is_absolute()]
        path = next(
            (
                d / exe
                for d in dirs
                if d.resolve() != Path.cwd()
                and (d / exe).is_file()
                and os.access(d / exe, os.X_OK)
            ),
            None,
        )
        require(path is not None, "Provide --ffmpeg or use --gif-only")
    path = path.resolve(strict=True)
    require(path.is_file() and os.access(path, os.X_OK), "Invalid FFmpeg executable")
    if os.name == "nt":
        require(path.suffix.lower() == ".exe", "FFmpeg must be an executable")
    return str(path)


def asset(base, name, audio=False):
    require(
        isinstance(name, str) and name and ":" not in name and chr(0) not in name,
        "Expected a local relative asset path",
    )
    parts = name.replace(chr(92), "/").split("/")
    path = base
    for part in parts:
        require(
            part not in ("", ".", "..")
            and not part.endswith((" ", "."))
            and not (
                os.path.isreserved(part)
                if hasattr(os.path, "isreserved")
                else PureWindowsPath(part).is_reserved()
            ),
            "Unsafe asset path",
        )
        path = path / part
        # Check each component before following any path into a linked directory.
        require(
            not path.is_symlink() and not path.is_junction(), "Links are not allowed"
        )
    require(
        path.resolve(strict=True).is_relative_to(base) and path.is_file(),
        "Invalid asset",
    )
    require(
        path.suffix.lower()
        in ((".wav",) if audio else (".png", ".jpg", ".jpeg", ".webp")),
        "Unsupported asset extension",
    )
    require(
        path.stat().st_size <= (256 if audio else 64) * 1024**2, "Input file too large"
    )
    return path


def fields(obj, allowed):
    require(
        isinstance(obj, dict) and set(obj) <= set(allowed.split()),
        "Unknown manifest field",
    )


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate manifest key")
    return obj


def sequence(value, count, low, label):
    items = value if isinstance(value, list) else [value] * count
    require(
        len(items) == count and all(type(v) is int and v >= low for v in items),
        f"{label} needs {count} integers >= {low} or a single integer",
    )
    return items


def rgb(path, budget=MAX_IMAGE):
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as im:
        require(
            im.width * im.height <= min(budget, MAX_IMAGE) and max(im.size) <= 16384,
            "Input pixel limit exceeded",
        )
        require(getattr(im, "n_frames", 1) == 1, f"Expected one finished frame: {path}")
        im = ImageOps.exif_transpose(im)
        if "A" in im.getbands() or "transparency" in im.info:
            require(
                im.convert("RGBA").getchannel("A").getextrema() == (255, 255),
                f"Composite transparent layers before rendering: {path}",
            )
        out = im.convert("RGB")
        out.info.clear()
        return out


def poses(s, base):
    fields(s, "sheet frames grid inset order ticks fade wrap")
    require(type(s.get("wrap", False)) is bool, "wrap must be boolean")
    require(("sheet" in s) != ("frames" in s), "Choose sheet or frames in each shot")
    if "frames" in s:
        require(isinstance(s["frames"], list) and s["frames"], "Empty frame list")
        require(
            not set(s).intersection({"grid", "inset", "order"}),
            "Grid options require sheet",
        )
        require(len(s["frames"]) <= 300, "Too many poses")
        keys = []
        budget = MAX_KEYS
        for name in s["frames"]:
            im = rgb(asset(base, name), budget)
            budget -= im.width * im.height
            keys.append(im)
        return keys
    sheet = rgb(asset(base, s["sheet"]))
    cols, rows = sequence(s["grid"], 2, 1, "grid")
    require(cols * rows <= 300, "Too many grid cells")
    width, height = sheet.size
    border = sequence(s.get("inset", 0), 2, 0, "inset")
    w, h = width // cols, height // rows
    xpad, ypad = border
    require(w > 2 * xpad and h > 2 * ypad, "Grid or inset too large")
    order = s.get("order", list(range(cols * rows)))
    require(
        isinstance(order, list)
        and 0 < len(order) <= 300
        and all(type(i) is int and 0 <= i < cols * rows for i in order),
        "Invalid zero-based sheet order",
    )
    require(
        (w - 2 * xpad) * (h - 2 * ypad) * len(order) <= MAX_KEYS,
        "Shot pixel limit exceeded",
    )
    keys = []
    for k in order:
        x = round((k % cols + 0.5) * width / cols - w / 2)
        y = round((k // cols + 0.5) * height / rows - h / 2)
        keys.append(sheet.crop((x + xpad, y + ypad, x + w - xpad, y + h - ypad)))
    return keys


def timeline(s, count):
    ticks = sequence(s.get("ticks", 5), count, 1, "ticks")
    fade = sequence(s.get("fade", 2), count, 0, "fade")
    require(
        sum(ticks) <= 3000 and sum(fade) <= 600, "Shot duration or fade limit exceeded"
    )
    if not s.get("wrap", False):
        fade[-1] = 0
    require(
        all(d < n for d, n in zip(fade, ticks)),
        "Each pose needs at least one solid tick",
    )
    for a, (n, d) in enumerate(zip(ticks, fade)):
        yield a, a, 0.0, n - d
        for j in range(1, d + 1):
            # Match the 34% / 67% browser crossfade for two intermediate images.
            weight = (0.34, 0.67)[j - 1] if d == 2 else j / (d + 1)
            yield a, (a + 1) % count, weight, 1


def stills(keys, folder, make_zip):
    folder.mkdir()
    for i, key in enumerate(keys):
        key.save(folder / f"{i:04}.png", compress_level=2)
    if make_zip:
        with zipfile.ZipFile(folder.with_suffix(".zip"), "x") as z:
            for item in sorted(folder.glob("*.png")):
                z.write(item, item.name)
    cols = min(4, len(keys))
    tw = 280
    th = max(1, round(tw * keys[0].height / keys[0].width))
    require(
        (th + 20) * ((len(keys) + cols - 1) // cols) <= 65000, "Contact sheet too tall"
    )
    board = Image.new(
        "RGB", (cols * tw, ((len(keys) + cols - 1) // cols) * (th + 20)), "#f5eddb"
    )
    draw = ImageDraw.Draw(board)
    for i, im in enumerate(keys):
        x, y = i % cols * tw, i // cols * (th + 20)
        board.paste(im.resize((tw, th), Image.Resampling.LANCZOS), (x, y))
        draw.text((x + 6, y + th + 2), str(i), fill="#352217")
    board.save(folder.with_suffix(".jpg"), quality=93)


def verify(tool, path, expected, audio=False):
    cmd = [
        tool,
        "-v",
        "error",
        "-nostdin",
        "-xerror",
        "-nostats",
        "-progress",
        "pipe:1",
        "-i",
        str(path),
        "-map",
        "0:v:0",
    ]
    if audio:
        cmd += ["-map", "0:a:0"]
    result = sp.check_output(
        cmd + ["-fps_mode", "passthrough", "-f", "null", "-"], text=True
    )
    meta = dict(line.split("=", 1) for line in result.splitlines() if "=" in line)
    require(
        meta.get("progress") == "end" and int(meta["frame"]) == expected,
        f"Unexpected video length: {path}",
    )


def render(s, base, folder, index, canvas, fps, gif_width, tool, make_zip):
    keys = poses(s, base)
    name = f"S{index:03}"
    require(len(set(k.size for k in keys)) == 1, f"{name}: unequal sizes within shot")
    w, h = keys[0].size
    if canvas is None:
        canvas = (w + w % 2, h + h % 2)
    require(
        tuple(canvas) == (w + w % 2, h + h % 2)
        or abs(w * canvas[1] / (h * canvas[0]) - 1) < 0.012,
        f"{name}: aspect ratio mismatch, prepare a matching crop or background first",
    )
    require(
        0.25 <= w / h <= 4 and max(canvas) <= 8192 and math.prod(canvas) <= 9_000_000,
        "Unsupported aspect ratio or output resolution",
    )
    plan = list(timeline(s, len(keys)))
    stills(keys, folder / name, make_zip)
    gw = min(w, gif_width)
    gh = max(1, round(h * gw / w))
    require(gw * gh * len(plan) <= MAX_PREVIEW, "Reduce gif_width or split shot")
    require(
        sum(row[3] for row in plan) <= 60 * fps, "Split shots longer than 60 seconds"
    )
    thumbs, delays = [], []
    length = 0
    movie = folder / (name + ".mp4")
    if tool:
        cmd = [
            tool,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{w}x{h}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-vf",
            f"scale={canvas[0]}:{canvas[1]}:flags=lanczos:out_color_matrix=bt709,setsar=1,format=yuv420p",
            "-c:v",
            "libx264",
            "-crf",
            "16",
            "-threads",
            "4",
            "-preset",
            "veryfast",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            str(movie),
        ]
        proc = sp.Popen(cmd, stdin=sp.PIPE)
    try:
        for a, b, weight, n in plan:
            im = Image.blend(keys[a], keys[b], weight) if weight else keys[a]
            if tool:
                buf = im.tobytes()
                for _ in range(n):
                    proc.stdin.write(buf)
            thumbs.append(im.resize((gw, gh), Image.Resampling.LANCZOS))
            delays.append(
                10 * (round((length + n) * 100 / fps) - round(length * 100 / fps))
            )
            length += n
    finally:
        if tool:
            try:
                proc.stdin.close()
            finally:
                code = proc.wait()
    if tool:
        require(code == 0, f"{name}: video encoder failed")
        verify(tool, movie, length)
    # One palette per shot. Limit preview samples so long holds don't dominate colors.
    samples = thumbs[:: max(1, len(thumbs) // 80)]
    atlas = Image.new("RGB", (128, len(samples) * 72))
    for j, im in enumerate(samples):
        atlas.paste(im.resize((128, 72)), (0, j * 72))
    pal = atlas.quantize(256)
    imgs = [im.quantize(palette=pal, dither=Image.Dither.NONE) for im in thumbs]
    gif = folder / (name + ".gif")
    imgs[0].save(
        gif,
        save_all=True,
        append_images=imgs[1:],
        duration=delays if len(delays) > 1 else delays[0],
        loop=0,
        disposal=1,
        optimize=False,
    )
    with Image.open(gif) as g:
        actual = sum(x.info.get("duration", 0) for x in ImageSequence.Iterator(g))
        require(
            actual == sum(delays) and g.info.get("loop") == 0,
            f"{name}: GIF timing mismatch",
        )
    return canvas, dict(
        id=name, keys=len(keys), frames=length, gif_ms=actual, plan=plan
    )


def board_zip(folder, shots):
    """Export the first, middle and last pose per shot. Only emit generated PNGs."""
    pid = secrets.token_hex(10)
    now = datetime.now(timezone.utc).isoformat()
    nodes, files, seen = [], [], set()
    project = dict(
        id=pid,
        title="Storyboard",
        createdAt=now,
        updatedAt=now,
        nodes=nodes,
        connections=[],
        chatSessions=[],
        activeChatId=None,
        backgroundMode="grid",
        showImageInfo=False,
        viewport=dict(x=60, y=60, k=0.35),
    )
    manifest = dict(
        app="infinite-canvas",
        version=3,
        exportedAt=now,
        projects=[dict(project=project, files=files)],
    )
    y = 0
    with zipfile.ZipFile(folder / "canvas.zip", "x") as z:
        for shot in shots:
            name, n = shot["id"], shot["keys"]
            for col, i in enumerate(sorted({0, n // 2, n - 1})):
                src = folder / name / f"{i:04}.png"
                raw = src.read_bytes()
                key = "image:" + hashlib.sha256(raw).hexdigest()[:28]
                ref = f"projects/{pid}/files/{name}-{i:04}.png"
                if key not in seen:
                    seen.add(key)
                    z.writestr(ref, raw)
                    files.append(
                        dict(
                            storageKey=key,
                            path=ref,
                            mimeType="image/png",
                            bytes=len(raw),
                        )
                    )
                with Image.open(src) as im:
                    h = round(512 * im.height / im.width)
                nodes.append(
                    dict(
                        id=f"{pid}-{name}-{i}",
                        title=f"{name} / {i+1}",
                        type="image",
                        width=512,
                        height=h,
                        position=dict(x=col * 550, y=y),
                        metadata=dict(content=key, storageKey=key, status="success"),
                    )
                )
            y += h + 80
        z.writestr("projects.json", json.dumps(manifest))
    with zipfile.ZipFile(folder / "canvas.zip") as z:
        require(z.testzip() is None, "Canvas archive verification failed")


def build(args):
    path = args.project.resolve(strict=True)
    require(
        path.is_file() and path.stat().st_size <= 1024**2,
        "Invalid or oversized manifest",
    )
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    fields(data, "fps size gif_width audio audio_start shots")
    fps = data.get("fps", 25)
    require(type(fps) is int and 5 <= fps <= 50, "Choose 5 to 50 fps for GIF playback")
    require(
        isinstance(data["shots"], list) and 0 < len(data["shots"]) <= MAX_SHOTS,
        "Invalid shot count",
    )
    canvas = sequence(data["size"], 2, 2, "size") if "size" in data else None
    require(
        canvas is None or all(x % 2 == 0 for x in canvas),
        "MP4 size needs even dimensions",
    )
    base = path.parent
    require(
        not args.output.is_symlink() and not args.output.is_junction(),
        "Unsafe output path",
    )
    target = args.output.resolve()
    require(not target.exists(), f"Output exists, choose a new version: {target}")
    tool = None if args.gif_only else ffmpeg(args.ffmpeg)
    audio = asset(base, data["audio"], audio=True) if "audio" in data else None
    offset = data.get("audio_start", 0)
    require(
        type(offset) in (int, float) and math.isfinite(offset), "Invalid audio start"
    )
    if audio:
        with wave.open(str(audio), "rb") as track:
            require(
                track.getnchannels() in (1, 2)
                and 8000 <= track.getframerate() <= 192000
                and track.getnframes() > offset * track.getframerate(),
                "Invalid PCM WAV or offset",
            )
    require(offset >= 0 and (not offset or audio), "Invalid audio_start")
    gf = data.get("gif_width", 512)
    require(type(gf) is int and 0 < gf <= 2048, "Invalid gif_width")
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="story-") as scratch:
        folder = Path(scratch) / "render"
        folder.mkdir()
        shots = []
        used = 0
        for i, s in enumerate(data["shots"], 1):
            require(isinstance(s, dict), "Each shot must be an object")
            canvas, info = render(s, base, folder, i, canvas, fps, gf, tool, args.zip)
            used += info["frames"]
            require(used <= fps * 1200, "Split films longer than 20 minutes")
            shots.append(info)
        total = sum(x["frames"] for x in shots)
        seconds = total / fps
        if tool:
            (folder / "parts.txt").write_text(
                "".join(f"file '{x['id']}.mp4'\n" for x in shots), encoding="ascii"
            )
            cmd = [
                tool,
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                "parts.txt",
            ]
            if audio:
                cmd += [
                    "-ss",
                    str(offset),
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "wav",
                    "-i",
                    str(audio),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-af",
                    f"apad,atrim=duration={seconds}",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                ]
            cmd += ["-c:v", "copy", "-movflags", "+faststart", "film.mp4"]
            sp.run(cmd, cwd=folder, check=True)
            verify(tool, folder / "film.mp4", total, bool(audio))
        if args.canvas:
            board_zip(folder, shots)
        report = dict(
            fps=fps,
            video_size=canvas if tool else None,
            frames=total,
            seconds=seconds,
            shots=shots,
            audio=bool(audio and tool),
        )
        (folder / "timing.json").write_text(
            json.dumps(report, indent=2), encoding="utf8"
        )
        require(not target.exists(), "Destination appeared during render")
        folder.rename(target)
    print(f"{len(shots)} shots, {total} frames, {seconds:.3f} s, {target}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--ffmpeg", help="Existing local FFmpeg executable")
    p.add_argument(
        "--gif-only", action="store_true", help="Skip audio and video encoding"
    )
    p.add_argument(
        "--canvas", action="store_true", help="Write a local Infinite Canvas v3 ZIP"
    )
    p.add_argument(
        "--zip", action="store_true", help="Package the unblended key poses for Ezgif"
    )
    try:
        build(p.parse_args())
    except (
        ValueError,
        KeyError,
        OSError,
        sp.SubprocessError,
        TypeError,
        OverflowError,
        RecursionError,
        EOFError,
        wave.Error,
        Image.DecompressionBombError,
    ) as e:
        p.exit(1, f"Render failed: {e}\n")
