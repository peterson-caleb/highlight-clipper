#!/usr/bin/env python3
"""Highlight Clipper

Mark moments in a long video at high playback speed, adjust each clip's
before/after window, then export one highlight reel with transitions and an
optional music track. Runs a local web UI on 127.0.0.1. Needs ffmpeg + ffprobe.

Usage:  python highlight_clipper.py [optional\\path\\to\\video.mp4]
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)  # running as the packaged HighlightClipper.exe
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # bundled files (index.html, ffmpeg) in the exe
HOST = "127.0.0.1"
PORT0 = 8765
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console popups on Windows


def find_tool(name):
    for cand in (RES_DIR / f"{name}.exe", APP_DIR / f"{name}.exe", APP_DIR / name):
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")

ALLOWED = set()  # files the UI is allowed to stream


def pkey(p):
    return os.path.normcase(os.path.abspath(p))


def clean_path(p):
    p = (p or "").strip().strip('"').strip("'")
    return os.path.normpath(os.path.expanduser(p)) if p else ""


def parse_rate(s):
    try:
        n, d = str(s).split("/")
        n, d = float(n), float(d)
        return n / d if d else 0.0
    except Exception:
        return 0.0


def probe(path):
    r = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,duration,sample_rate,channels",
         "-of", "json", path],
        capture_output=True, text=True, creationflags=NOWIN)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "ffprobe could not read the file")
    j = json.loads(r.stdout or "{}")
    streams = j.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v:
        raise RuntimeError("No video stream in that file")
    dur = float(j.get("format", {}).get("duration") or v.get("duration") or 0)
    fps_s = v.get("r_frame_rate") or "30/1"
    fps = parse_rate(fps_s)
    if not 1 <= fps <= 120:
        fps_s = v.get("avg_frame_rate") or "30/1"
        fps = parse_rate(fps_s)
    if not 1 <= fps <= 120:
        fps_s, fps = "30/1", 30.0
    return {"duration": dur, "has_audio": a is not None, "width": v.get("width"),
            "height": v.get("height"), "vcodec": v.get("codec_name"), "fps": fps, "fps_str": fps_s,
            "pix_fmt": v.get("pix_fmt"), "acodec": a.get("codec_name") if a else None,
            "sample_rate": a.get("sample_rate") if a else None, "channels": a.get("channels") if a else None,
            "size": os.path.getsize(path)}


def video_stream_duration(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=duration:format=duration", "-of", "json", path],
                       capture_output=True, text=True, creationflags=NOWIN)
    j = json.loads(r.stdout or "{}")
    for s in j.get("streams", []):
        if s.get("duration"):
            return float(s["duration"])
    return float(j.get("format", {}).get("duration") or 0)


def sidecar(video):
    return video + ".highlights.json"


# ----------------------------------------------------------------------------- export job

class Cancelled(Exception):
    pass


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = "idle"
        self.kind = "export"
        self.message = ""
        self.progress = 0.0
        self.output = None
        self.error = None
        self.proc = None
        self.cancel = False
        self.started = None

    def snapshot(self):
        with self.lock:
            return {"state": self.state, "kind": self.kind, "message": self.message, "progress": round(self.progress, 4),
                    "output": self.output, "error": self.error, "started": self.started,
                    "elapsed": round(time.time() - self.started, 1) if self.started else 0}


JOB = Job()


def log_tail(path, n=12):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    lines = [ln for ln in lines if ln.strip() and not ln.startswith("$ ")]
    return "\n".join(lines[-n:])


def run_ff(args, total, base, span, label, cwd, logpath):
    """Run ffmpeg; map its progress (out_time vs total seconds) into JOB.progress."""
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-progress", "pipe:1", "-nostats"] + args
    with open(logpath, "a", encoding="utf-8", errors="replace") as log:
        log.write("\n$ " + subprocess.list2cmdline(cmd) + "\n")
        log.flush()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True, cwd=cwd,
                             creationflags=NOWIN)
        with JOB.lock:
            JOB.proc = p
            JOB.message = label
        for line in p.stdout:
            if JOB.cancel:
                p.kill()
                break
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    t = int(line.split("=", 1)[1]) / 1e6
                except ValueError:
                    continue
                frac = min(1.0, max(0.0, t / total)) if total > 0 else 0.0
                with JOB.lock:
                    JOB.progress = base + span * frac
        p.wait()
    with JOB.lock:
        JOB.proc = None
    if JOB.cancel:
        raise Cancelled()
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg failed while {label.lower()}:\n{log_tail(logpath)}")


def output_path_for(src):
    folder = Path(src).parent
    if not os.access(folder, os.W_OK):
        folder = Path.home() / "Videos"
        folder.mkdir(exist_ok=True)
    return folder / f"{Path(src).stem}_highlights_{datetime.now():%Y%m%d_%H%M%S}.mp4"


def crop_box(c, info):
    """Crop box (w, h, x, y) in source pixels for a box given as fractions of the frame {x, y, w, h},
    or None for no crop. Width and height round down to even numbers, which H.264 with yuv420p requires."""
    if not isinstance(c, dict):
        return None
    W, H = int(info.get("width") or 0), int(info.get("height") or 0)
    try:
        fx, fy, fw, fh = (float(c[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    if not (W and H) or not (0 < fw <= 1 and 0 < fh <= 1) or (fw > 0.999 and fh > 0.999):
        return None
    cw = max(16, int(W * fw) // 2 * 2)
    ch = max(16, int(H * fh) // 2 * 2)
    x = min(max(0, round(W * fx)), W - cw)
    y = min(max(0, round(H * fy)), H - ch)
    return cw, ch, x, y


# ----------------------------------------------------------------------------- text on video

FONT_DIRS = ([Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"] if os.name == "nt" else
             [Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts"),
              Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")])
FONT_NAMES = {True: ["segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"],
              False: ["segoeui.ttf", "arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"]}
TITLE_SIZE, SUB_SIZE, LINE_H = 0.10, 0.055, 1.25  # sizes are fractions of the frame height; index.html uses the same


def find_font(bold):
    for d in FONT_DIRS:
        for n in FONT_NAMES[bold]:
            if (d / n).is_file():
                return d / n
    return None


_CAPS = None


def drawtext_caps():
    """Whether this ffmpeg has the drawtext filter, and whether it knows y_align (ffmpeg 6.1 and later)."""
    global _CAPS
    if _CAPS is None:
        out = ""
        if FFMPEG:
            try:
                r = subprocess.run([FFMPEG, "-hide_banner", "-h", "filter=drawtext"], capture_output=True,
                                   text=True, creationflags=NOWIN, timeout=20)
                out = r.stdout + r.stderr
            except (OSError, subprocess.SubprocessError):
                pass
        _CAPS = {"ok": "textfile" in out, "yalign": "y_align" in out}
    return _CAPS


def text_lines(s):
    return str(s or "").replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")


def title_items(t):
    """Title card text as overlay items, stacked and centered. index.html lays it out the same way."""
    color = t.get("color", "#ffffff")
    text, sub = str(t.get("text") or "").strip(), str(t.get("sub") or "").strip()
    nt = len(text_lines(text)) if text else 0
    ns = len(text_lines(sub)) if sub else 0
    bt, bs = nt * LINE_H * TITLE_SIZE, ns * LINE_H * SUB_SIZE
    gap = 0.5 * SUB_SIZE if nt and ns else 0.0
    top = 0.5 - (bt + gap + bs) / 2
    items = []
    if nt:
        items.append({"text": text, "x": 0.5, "y": top + bt / 2, "size": TITLE_SIZE, "color": color, "bold": True})
    if ns:
        items.append({"text": sub, "x": 0.5, "y": top + bt + gap + bs / 2, "size": SUB_SIZE, "color": color,
                      "bold": False})
    return items


class TextDrawer:
    """Builds drawtext filters. Each line goes in its own text file inside the job folder, and the
    fonts are copied there too, so nothing in the filter needs path or quote escaping."""

    def __init__(self, tmp, out_h):
        caps = drawtext_caps()
        if not caps["ok"]:
            raise RuntimeError("This ffmpeg has no drawtext filter, so it cannot put text on the video. "
                               "Install a full build (winget install Gyan.FFmpeg) or clear the text and title.")
        self.tmp, self.h, self.yalign, self.n = tmp, out_h, caps["yalign"], 0
        self.fonts = {}
        for bold in (True, False):
            f = find_font(bold) or find_font(not bold)
            if f:
                name = f"font_{'b' if bold else 'r'}{f.suffix.lower()}"
                shutil.copyfile(f, os.path.join(tmp, name))
                self.fonts[bold] = name

    def filters(self, item, a=None, b=None, length=None):
        """drawtext filters for one item, shown from a to b seconds (None: always)."""
        lines = text_lines(item.get("text"))
        if not any(ln.strip() for ln in lines):
            return []
        h = self.h
        size = min(0.3, max(0.02, float(item.get("size") or 0.065)))
        fx = min(1.0, max(0.0, float(item.get("x", 0.5))))
        fy = min(1.0, max(0.0, float(item.get("y", 0.85))))
        color = str(item.get("color") or "#ffffff")
        color = color[1:].upper() if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "FFFFFF"
        fs = max(8, round(size * h))
        lh = round(fs * LINE_H)
        m = round(0.02 * h)  # keep text this far from the frame edges
        top = min(max(m, round(fy * h - len(lines) * lh / 2)), max(m, h - m - len(lines) * lh))
        # With y_align=font, y is the font's ascent line; center the font's height (about 1.2 em) in the line.
        off = round((lh - 1.2 * fs) / 2) if self.yalign else round((lh - fs) / 2)
        common = []
        font = self.fonts.get(bool(item.get("bold", True)))
        if font:
            common.append(f"fontfile={font}")
        common += ["expansion=none", f"fontsize={fs}", f"fontcolor=0x{color}"]
        if item.get("style") == "box":
            common += ["box=1", "boxcolor=black@0.55", f"boxborderw={max(1, round(fs * 0.18))}"]
        else:
            common += [f"borderw={max(1, round(fs * 0.07))}", "bordercolor=black@0.85"]
        if self.yalign:
            common.append("y_align=font")
        if a is not None and b is not None:
            common.append(f"enable='between(t,{a:.3f},{b:.3f})'")
            fades = []
            if a > 0.05:
                fades.append(f"(t-{a:.3f})/0.25")
            if length is None or b < length - 0.05:
                fades.append(f"({b:.3f}-t)/0.25")
            if fades:
                expr = fades[0] if len(fades) == 1 else f"min({fades[0]},{fades[1]})"
                common.append(f"alpha='min(1,{expr})'")
        out = []
        for k, line in enumerate(lines):
            if not line.strip():
                continue
            fn = f"text_{self.n:04d}.txt"
            self.n += 1
            Path(self.tmp, fn).write_text(line, encoding="utf-8")
            out.append("drawtext=" + ":".join([f"textfile={fn}"] + common + [
                f"x='max({m},min(w-text_w-{m},w*{fx:.4f}-text_w/2))'", f"y={top + k * lh + off}"]))
        return out


def export_worker(req):
    tmp = tempfile.mkdtemp(prefix="hlclip_")
    log = os.path.join(tmp, "ffmpeg_log.txt")
    part = None
    try:
        src = req["video"]
        info = probe(src)
        src_dur = info["duration"]
        clips = []
        for c in req.get("clips", []):
            s = max(0.0, float(c["start"]))
            e = float(c["end"])
            if src_dur:
                e = min(src_dur, e)
            if e - s >= 0.2:
                texts = [x for x in (c.get("texts") or []) if isinstance(x, dict) and str(x.get("text") or "").strip()]
                clips.append((s, e, texts))
        if not clips:
            raise RuntimeError("No usable clips. Each clip must be at least 0.2 s long.")

        transition = req.get("transition", "fade")
        if transition not in ("fade", "fadeblack", "cut"):
            transition = "fade"
        F = 0.0 if transition == "cut" else max(0.0, float(req.get("fade", 0.5)))
        music = clean_path(req.get("music") or "")
        if music and not os.path.isfile(music):
            raise RuntimeError(f"Music file not found: {music}")
        mvol = max(0.0, float(req.get("music_vol", 0.9)))
        gvol = max(0.0, float(req.get("game_vol", 1.0)))
        end_fades = bool(req.get("end_fades", True))
        preview = bool(req.get("preview"))  # fast low res render with the real transitions and music
        scale = "scale=-2:540" if preview else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        out_h = 540 if preview else int(info.get("height") or 0) // 2 * 2
        cb = crop_box(req.get("crop"), info)
        if cb:
            # One crop for the whole reel, kept at its native pixel size (no upscale). Preview
            # only shrinks to 540 high; it never enlarges a small crop.
            scale = f"crop={cb[0]}:{cb[1]}:{cb[2]}:{cb[3]}," + ("scale=-2:'trunc(min(540,ih)/2)*2'" if preview else "null")
            out_h = min(540, cb[1]) // 2 * 2 if preview else cb[1]
        title = req.get("title") if isinstance(req.get("title"), dict) else None
        titems = title_items(title) if title else []
        tdur = min(30.0, max(1.0, float(title.get("dur") or 4))) if titems else 0.0
        drawer = TextDrawer(tmp, out_h) if titems or any(c[2] for c in clips) else None
        enc1 = ["-preset", "ultrafast", "-crf", "26"] if preview else ["-preset", "veryfast", "-crf", "16"]
        enc2 = ["-preset", "ultrafast", "-crf", "26"] if preview else ["-preset", "medium", "-crf", "20"]

        nclips = len(clips)
        s1 = sum(e - s for s, e, _ in clips) + tdur
        l_est = max(1.0, s1 - F * (nclips - (0 if titems else 1)))
        weight = s1 + 2.0 * l_est  # stage 2 uses a slower preset, so weight it heavier

        done = 0.0
        parts = []
        fps_str = info["fps_str"]
        tag = "Preview: " if preview else ""

        # Title card: black or a blurred, darkened still from the video, run through the same
        # crop and scale as the clips so the sizes match for the transitions.
        if titems:
            if title.get("bg") == "frame":
                bt = min(max(0.0, float(title.get("t") or 0)), max(0.0, src_dur - 0.2))
                run_ff(["-ss", f"{bt:.3f}", "-i", src, "-frames:v", "1", "title_bg.png"], 1, 0, 0,
                       f"{tag}Making the title", tmp, log)
                bg_in = ["-loop", "1", "-framerate", fps_str, "-i", "title_bg.png"]
                look = f",gblur=sigma={max(1.0, out_h / 60):.1f},drawbox=c=black@0.45:t=fill"
            else:
                bg_in = ["-f", "lavfi", "-i", f"color=c=black:s={info['width']}x{info['height']}:r={fps_str}"]
                look = ""
            tf = [f for it in titems for f in drawer.filters(it)]
            args = bg_in + ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{tdur:.3f}",
                            "-map", "0:v:0", "-map", "1:a:0",
                            "-vf", f"fps={fps_str},{scale},setsar=1{look}," + ",".join(tf + ["format=yuv420p"]),
                            "-c:v", "libx264"] + enc1 + ["-c:a", "aac", "-b:a", "192k", "title.mp4"]
            run_ff(args, tdur, 0, tdur / weight, f"{tag}Making the title", tmp, log)
            done += tdur
            parts.append("title.mp4")

        # Stage 1: frame accurate cut of each clip to a normalized intermediate, with its text drawn on.
        for i, (s, e, texts) in enumerate(clips):
            d = e - s
            out = f"clip_{i:03d}.mp4"
            tf = []
            for x in texts:
                try:
                    a, b = max(0.0, float(x.get("a") or 0)), min(d, float(x.get("b", d)))
                except (TypeError, ValueError):
                    continue
                if b - a >= 0.1:
                    tf += drawer.filters(x, a, b, d)
            args = ["-ss", f"{s:.3f}", "-i", src]
            if not info["has_audio"]:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            args += ["-t", f"{d:.3f}",
                     "-map", "0:v:0", "-map", "0:a:0" if info["has_audio"] else "1:a:0",
                     "-vf", f"fps={fps_str},{scale},setsar=1," + ",".join(tf + ["format=yuv420p"]),
                     "-af", "aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo,apad",
                     "-c:v", "libx264"] + enc1 + ["-c:a", "aac", "-b:a", "192k", out]
            run_ff(args, d, done / weight, d / weight,
                   f"{'Preview: cutting' if preview else 'Cutting'} clip {i + 1} of {nclips}", tmp, log)
            done += d
            parts.append(out)

        # Stage 2: join with transitions, mix music, final encode.
        n = len(parts)
        ds = [video_stream_duration(os.path.join(tmp, p)) for p in parts]
        if n > 1 and F > 0:
            F = min(F, 0.45 * min(ds))
        if F < 0.04:
            F = 0.0

        fl = []
        for i in range(n):
            fl.append(f"[{i}:v:0]settb=AVTB,setpts=PTS-STARTPTS[v{i}]")
            fl.append(f"[{i}:a:0]atrim=0:{ds[i]:.6f},asetpts=PTS-STARTPTS[a{i}]")
        if n == 1:
            vl, al, L = "v0", "a0", ds[0]
        elif F == 0:
            fl.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
            vl, al, L = "vc", "ac", sum(ds)
        else:
            vl, al, L = "v0", "a0", ds[0]
            for k in range(1, n):
                off = L - F
                fl.append(f"[{vl}][v{k}]xfade=transition={transition}:duration={F:.3f}:offset={off:.6f}[vx{k}]")
                fl.append(f"[{al}][a{k}]acrossfade=d={F:.3f}:c1=tri:c2=tri[ax{k}]")
                vl, al = f"vx{k}", f"ax{k}"
                L = L + ds[k] - F

        ef = min(0.75, L / 4) if end_fades else 0.0
        vf = []
        if ef > 0:
            vf += [f"fade=t=in:st=0:d={ef:.3f}", f"fade=t=out:st={L - ef:.3f}:d={ef:.3f}"]
        vf.append("format=yuv420p")
        fl.append(f"[{vl}]{','.join(vf)}[vout]")

        inputs = []
        for p in parts:
            inputs += ["-i", p]
        if music:
            inputs += ["-stream_loop", "-1", "-i", music]
            mfo = min(2.0, L / 3)
            fl.append(f"[{al}]volume={gvol:.3f}[g]")
            fl.append(f"[{n}:a:0]aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo,"
                      f"atrim=0:{L:.6f},asetpts=PTS-STARTPTS,volume={mvol:.3f},"
                      f"afade=t=in:d=0.5,afade=t=out:st={max(0.0, L - mfo):.3f}:d={mfo:.3f}[m]")
            fl.append("[g][m]amix=inputs=2:duration=first:normalize=0[amx]")
        else:
            fl.append(f"[{al}]volume={gvol:.3f}[amx]")
        af = [f"afade=t=in:d={ef:.3f}", f"afade=t=out:st={L - ef:.3f}:d={ef:.3f}"] if ef > 0 else ["anull"]
        fl.append(f"[amx]{','.join(af)},apad[aout]")  # pad so audio runs the full reel; -t trims
        graph = ";".join(fl)

        if len(graph) > 20000:  # stay well under the Windows command line limit
            gpath = os.path.join(tmp, "graph.txt")
            Path(gpath).write_text(graph, encoding="utf-8")
            graph_args = ["-/filter_complex", gpath]  # ffmpeg 7.0+ syntax for reading from a file
        else:
            graph_args = ["-filter_complex", graph]

        # Write the reel straight into its destination folder. A file made inside the mkdtemp
        # folder and then moved keeps that folder's owner only access list on Windows
        # (Python 3.12.4+), so Explorer and VLC could not open it.
        if preview:
            pdir = Path(tempfile.gettempdir()) / "highlight_clipper_preview"
            pdir.mkdir(exist_ok=True)
            for old in pdir.glob("preview_*.mp4"):
                try:
                    old.unlink()
                except OSError:
                    pass  # still open in the browser; it gets cleaned up next time
            final = pdir / f"preview_{datetime.now():%Y%m%d_%H%M%S}.mp4"
        else:
            final = output_path_for(src)
        part = str(final) + ".part"
        args = inputs + graph_args + [
            "-map", "[vout]", "-map", "[aout]", "-t", f"{L:.3f}",
            "-c:v", "libx264"] + enc2 + ["-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-f", "mp4", part]
        run_ff(args, L, s1 / weight, 1 - s1 / weight, "Preview: joining clips" if preview else "Joining clips",
               tmp, log)

        os.replace(part, final)
        part = None
        ALLOWED.add(pkey(str(final)))
        with JOB.lock:
            JOB.state, JOB.progress, JOB.output = "done", 1.0, str(final)
            JOB.message = (f"{'Preview ready' if preview else 'Done'}: {nclips} clips"
                           f"{' and a title' if titems else ''}, {L:.1f} s")
    except Cancelled:
        with JOB.lock:
            JOB.state, JOB.message = "cancelled", "Export cancelled"
    except Exception as e:  # report anything to the UI
        with JOB.lock:
            JOB.state, JOB.error, JOB.message = "error", str(e), "Export failed"
    finally:
        if part and os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


JOIN_KEYS = ("vcodec", "width", "height", "pix_fmt", "acodec", "sample_rate", "channels")


def unique_path(folder, stem, suffix=".mp4"):
    out, k = folder / f"{stem}{suffix}", 2
    while out.exists():
        out, k = folder / f"{stem}_{k}{suffix}", k + 1
    return out


def old_segments(project):
    """Segment names and start times of an earlier join, from its sidecar."""
    seams = project.get("seams") or []
    segs = project.get("segments") or []
    if len(segs) != len(seams) + 1:
        segs = [seams[0]["from"]] + [s["to"] for s in seams] if seams else []
    starts = [0.0] + [float(s["t"]) for s in seams]
    return [os.path.normcase(os.path.basename(x)) for x in segs], starts


def carry_clips(project, paths, infos):
    """Move highlights from an earlier join onto the new segment order.

    Each clip keeps its offset inside the segment it was marked in. Clips in a
    segment that is no longer in the join are dropped."""
    names, starts = old_segments(project)
    new_start, acc = {}, 0.0
    for p, inf in zip(paths, infos):
        new_start.setdefault(os.path.normcase(os.path.basename(p)), acc)
        acc += inf["duration"]
    kept, dropped = [], 0
    for c in project.get("clips") or []:
        t = float(c.get("t") or 0)
        i = max([k for k, s in enumerate(starts) if s <= t] or [0])
        if i >= len(names) or names[i] not in new_start:
            dropped += 1
            continue
        kept.append({**c, "t": round(new_start[names[i]] + t - starts[i], 3)})
    return kept, dropped


def join_worker(job):
    """Losslessly join segments (e.g. LiveBarn 30 minute downloads) in the given order.

    With job["replace"], the new file replaces an earlier join of the same game:
    its highlights move to the new order, then the old file is deleted."""
    paths, replace = job["paths"], job.get("replace")
    tmp = tempfile.mkdtemp(prefix="hlclip_")
    part = None
    try:
        infos = [probe(p) for p in paths]
        ref = infos[0]
        for p, inf in zip(paths[1:], infos[1:]):
            diff = [k for k in JOIN_KEYS if inf.get(k) != ref.get(k)]
            if diff:
                raise RuntimeError(f"{os.path.basename(p)} does not match {os.path.basename(paths[0])} "
                                   f"({', '.join(diff)}). A lossless join needs identical formats.")
        total = sum(i["duration"] for i in infos)
        first = Path(paths[0])
        folder = first.parent
        need = sum(i["size"] for i in infos)
        free = shutil.disk_usage(folder).free
        if free < need * 1.05 + 200e6:
            raise RuntimeError(f"Not enough disk space in {folder}: need about {need / 1e9:.1f} GB, "
                               f"{free / 1e9:.1f} GB free.")
        out = unique_path(folder, f"{first.stem}_joined")
        part = str(out) + ".part"
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for p in paths:
                f.write("file '" + Path(p).resolve().as_posix().replace("'", "'\\''") + "'\n")
        args = ["-f", "concat", "-safe", "0", "-i", lst, "-map", "0:v:0"]
        if ref["has_audio"]:
            args += ["-map", "0:a:0"]
        args += ["-c", "copy", "-f", "mp4", part]
        run_ff(args, total, 0.0, 1.0, f"Joining {len(paths)} segments", tmp, os.path.join(tmp, "log.txt"))
        project, notes = {"version": 1, "clips": []}, []
        if replace:
            try:
                old = json.loads(Path(sidecar(replace)).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = {}
            project["clips"], dropped = carry_clips(old, paths, infos)
            for k in ("music", "export", "view", "crop", "title"):
                if k in old:
                    project[k] = old[k]
            if project["clips"]:
                notes.append(f"moved {len(project['clips'])} highlights")
            if dropped:
                notes.append(f"dropped {dropped} highlights from removed segments")
            try:
                os.remove(replace)
                ALLOWED.discard(pkey(replace))
                try:
                    os.remove(sidecar(replace))
                except OSError:
                    pass
                # Keep the old name when it was this game's join name.
                rp = Path(replace)
                if rp.parent == folder and re.fullmatch(re.escape(first.stem) + r"_joined(_\d+)?\.mp4", rp.name, re.I):
                    out = rp
                notes.append("old joined file replaced")
            except OSError as e:
                notes.append(f"could not delete the old joined file ({e.strerror or e})")
        os.replace(part, out)
        part = None
        ALLOWED.add(pkey(str(out)))
        # Record where each seam lands so the UI can play them back for review.
        seams, acc = [], 0.0
        for i in range(len(paths) - 1):
            acc += infos[i]["duration"]
            seams.append({"t": round(acc, 3), "from": os.path.basename(paths[i]),
                          "to": os.path.basename(paths[i + 1])})
        project.update(seams=seams, segments=paths)
        try:
            Path(sidecar(str(out))).write_text(json.dumps(project, indent=1), encoding="utf-8")
        except OSError:
            pass
        with JOB.lock:
            JOB.state, JOB.progress, JOB.output = "done", 1.0, str(out)
            JOB.message = f"Joined {len(paths)} segments, {total / 60:.1f} min" + "".join(f", {n}" for n in notes)
    except Cancelled:
        with JOB.lock:
            JOB.state, JOB.message = "cancelled", "Join cancelled"
    except Exception as e:
        with JOB.lock:
            JOB.state, JOB.error, JOB.message = "error", str(e), "Join failed"
    finally:
        if part and os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


def start_job(kind, target, arg):
    with JOB.lock:
        if JOB.state == "running":
            return False
        JOB.state, JOB.kind, JOB.message, JOB.progress = "running", kind, "Starting", 0.0
        JOB.output = JOB.error = None
        JOB.cancel = False
        JOB.started = time.time()
    threading.Thread(target=target, args=(arg,), daemon=True).start()
    return True


# ----------------------------------------------------------------------------- file picker

PICK_TYPES = {
    "video": [("Video", "*.mp4 *.mov *.m4v *.mkv *.webm"), ("All files", "*.*")],
    "audio": [("Audio", "*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus"), ("All files", "*.*")],
    "videos": [("Video", "*.mp4 *.mov *.m4v *.mkv"), ("All files", "*.*")],
}


PICK_LOCK = threading.Lock()


def pick_in_process(kind):
    import tkinter as tk
    from tkinter import filedialog
    multi = kind == "videos"
    title = "Choose the video segments to join" if multi else f"Choose {kind} file"
    with PICK_LOCK:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        try:
            if multi:
                p = list(filedialog.askopenfilenames(parent=root, title=title, filetypes=PICK_TYPES[kind]))
            else:
                p = filedialog.askopenfilename(parent=root, title=title, filetypes=PICK_TYPES[kind])
                p = [p] if p else []
        finally:
            root.destroy()
    return [clean_path(x) for x in p if x]


def pick_files(kind):
    if FROZEN:
        try:
            return pick_in_process(kind)
        except Exception as e:
            raise RuntimeError(f"File dialog unavailable ({e}). Paste the path instead.")
    multi = kind == "videos"
    fn = "askopenfilenames" if multi else "askopenfilename"
    title = "Choose the video segments to join" if multi else f"Choose {kind} file"
    code = (
        "import sys, json, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); r.update()\n"
        f"p = filedialog.{fn}(title={json.dumps(title)}, filetypes={PICK_TYPES[kind]!r})\n"
        "p = list(p) if isinstance(p, (list, tuple)) else ([p] if p else [])\n"
        "sys.stdout.write(json.dumps(p))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, creationflags=NOWIN)
    if r.returncode != 0:
        raise RuntimeError("File dialog unavailable. Paste the path instead.")
    return [clean_path(p) for p in json.loads(r.stdout or "[]") if p]


def reveal(path):
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{path}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


# ----------------------------------------------------------------------------- HTTP

MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".mkv": "video/x-matroska",
        ".webm": "video/webm", ".html": "text/html; charset=utf-8"}


class Handler(BaseHTTPRequestHandler):
    server_version = "HighlightClipper"

    def log_message(self, *args):
        pass

    def parse_request(self):
        ok = super().parse_request()
        if ok:
            self.server.last_seen = time.time()
        return ok

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def origin_ok(self):
        o = self.headers.get("Origin")
        if not o:
            return True
        u = urllib.parse.urlparse(o)
        return u.hostname in ("127.0.0.1", "localhost") and u.port == self.server.server_port

    def send_file(self, path, ranges):
        size = os.path.getsize(path)
        ctype = MIME.get(Path(path).suffix.lower(), "application/octet-stream")
        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range") if ranges else None
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                a, b = m.groups()
                if a == "":
                    start = max(0, size - int(b or 0))
                else:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        remaining = end - start + 1
        with open(path, "rb") as f:
            f.seek(start)
            while remaining > 0:
                chunk = f.read(min(1 << 20, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                return self.send_file(str(RES_DIR / "index.html"), ranges=False)
            if u.path == "/api/ping":
                return self.send_json({"ok": True})
            if u.path == "/api/state":
                return self.send_json({"app": "highlight-clipper", "ffmpeg": bool(FFMPEG and FFPROBE),
                                       "drawtext": drawtext_caps()["ok"],
                                       "initial": getattr(self.server, "initial", None)})
            if u.path == "/api/export":
                return self.send_json(JOB.snapshot())
            if u.path == "/media":
                p = q.get("path", [""])[0]
                if pkey(p) not in ALLOWED or not os.path.isfile(p):
                    return self.send_error(404)
                return self.send_file(p, ranges=True)
            self.send_error(404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # browser cancelled a range request while seeking

    def do_POST(self):
        if not self.origin_ok():
            return self.send_json({"error": "Forbidden origin"}, 403)
        u = urllib.parse.urlparse(self.path)
        try:
            body = self.read_json()
            if u.path == "/api/pick":
                kind = body.get("kind")
                if kind not in PICK_TYPES:
                    return self.send_json({"error": "Bad kind"}, 400)
                paths = pick_files(kind)
                return self.send_json({"paths": paths, "path": paths[0] if paths else ""})

            if u.path == "/api/probe_many":
                files = []
                for p in body.get("paths", []):
                    p = clean_path(p)
                    if not os.path.isfile(p):
                        return self.send_json({"error": f"File not found: {p}"}, 404)
                    files.append({**probe(p), "path": p, "name": os.path.basename(p)})
                return self.send_json({"files": files})

            if u.path == "/api/join":
                if not (FFMPEG and FFPROBE):
                    return self.send_json({"error": "ffmpeg not found"}, 500)
                paths = [clean_path(p) for p in body.get("paths", [])]
                if len(paths) < 2:
                    return self.send_json({"error": "Pick at least two segments"}, 400)
                missing = [p for p in paths if not os.path.isfile(p)]
                if missing:
                    return self.send_json({"error": f"File not found: {missing[0]}"}, 404)
                replace = clean_path(body.get("replace")) or None
                if replace:
                    if pkey(replace) not in ALLOWED or not os.path.isfile(replace):
                        return self.send_json({"error": "Open the joined video first"}, 400)
                    if pkey(replace) in {pkey(p) for p in paths}:
                        return self.send_json({"error": "The joined video cannot be one of its own segments"}, 400)
                    try:
                        old = json.loads(Path(sidecar(replace)).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        old = {}
                    if not old.get("seams"):
                        return self.send_json({"error": "That video was not joined here, so it will not be replaced"}, 400)
                if not start_job("join", join_worker, {"paths": paths, "replace": replace}):
                    return self.send_json({"error": "Another job is already running"}, 409)
                return self.send_json({"ok": True})

            if u.path == "/api/open":
                p = clean_path(body.get("path"))
                if not p or not os.path.isfile(p):
                    return self.send_json({"error": f"File not found: {p}"}, 404)
                info = probe(p)
                ALLOWED.add(pkey(p))
                project = {}
                if os.path.isfile(sidecar(p)):
                    try:
                        project = json.loads(Path(sidecar(p)).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        project = {}
                return self.send_json({**info, "path": p, "name": os.path.basename(p), "project": project})

            if u.path == "/api/project":
                p = body.get("path", "")
                if pkey(p) not in ALLOWED:
                    return self.send_json({"error": "Unknown video"}, 400)
                target = sidecar(p)
                tmp = target + ".tmp"
                Path(tmp).write_text(json.dumps(body.get("data", {}), indent=1), encoding="utf-8")
                os.replace(tmp, target)
                return self.send_json({"ok": True})

            if u.path == "/api/export":
                if not (FFMPEG and FFPROBE):
                    return self.send_json({"error": "ffmpeg not found"}, 500)
                if pkey(body.get("video", "")) not in ALLOWED:
                    return self.send_json({"error": "Open the video first"}, 400)
                if not start_job("preview" if body.get("preview") else "export", export_worker, body):
                    return self.send_json({"error": "Another job is already running"}, 409)
                return self.send_json({"ok": True})

            if u.path == "/api/export/cancel":
                with JOB.lock:
                    JOB.cancel = True
                    if JOB.proc:
                        JOB.proc.kill()
                return self.send_json({"ok": True})

            if u.path == "/api/quit":
                with JOB.lock:
                    JOB.cancel = True
                    if JOB.proc:
                        JOB.proc.kill()
                self.send_json({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if u.path == "/api/reveal":
                p = body.get("path", "")
                if os.path.exists(p):
                    reveal(p)
                return self.send_json({"ok": True})

            self.send_json({"error": "Not found"}, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            self.send_json({"error": str(e)}, 500)


def existing_instance():
    """URL of a Highlight Clipper already running on this PC, or None."""
    for port in range(PORT0, PORT0 + 5):
        try:
            with urllib.request.urlopen(f"http://{HOST}:{port}/api/state", timeout=0.4) as r:
                if json.loads(r.read() or b"{}").get("app") == "highlight-clipper":
                    return f"http://{HOST}:{port}/"
        except Exception:
            continue
    return None


def idle_exit(srv, minutes=3):
    """The exe has no console window, so stop the server once no browser tab has talked to it for a while."""
    while True:
        time.sleep(15)
        with JOB.lock:
            busy = JOB.state == "running"
        if not busy and time.time() - srv.last_seen > minutes * 60:
            srv.shutdown()
            return


def main():
    if not (FFMPEG and FFPROBE):
        print("WARNING: ffmpeg/ffprobe not found. Install with:  winget install Gyan.FFmpeg")
        print("Then close this window and start again (new windows pick up the PATH change).")
    pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    initial = clean_path(pos[0]) if pos else ""
    url = existing_instance()
    if url:  # already running: just bring up the page
        print(f"Highlight Clipper is already running at {url}")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        return
    srv = None
    for port in range(PORT0, PORT0 + 35):
        try:
            srv = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("No free port between 8765 and 8799")
    srv.daemon_threads = True
    srv.last_seen = time.time()
    srv.initial = initial if initial and os.path.isfile(initial) else None
    url = f"http://{HOST}:{srv.server_port}/"
    print(f"Highlight Clipper running at {url}")
    print("Leave this window open while you work. Close it to stop.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    if FROZEN or "--idle-exit" in sys.argv:
        threading.Thread(target=idle_exit, args=(srv,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
