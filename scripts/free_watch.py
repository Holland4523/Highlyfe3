#!/usr/bin/env python3
"""Free video analyzer — yt-dlp + ffmpeg + Pillow. Zero API calls."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    print(json.dumps({"error": "Pillow not installed. Run: pip install pillow"}), flush=True)
    sys.exit(1)


# ─── Download ─────────────────────────────────────────────────────────────────

def is_url(source: str) -> bool:
    return source.startswith("http://") or source.startswith("https://")


def download_video(url: str, out_dir: Path) -> dict:
    """Download video from URL using yt-dlp. Returns dict with video_path and info."""
    if shutil.which("yt-dlp") is None:
        raise RuntimeError("yt-dlp not installed. Run: pip install yt-dlp")

    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--max-filesize", "500m",
        "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best",
        "--merge-output-format", "mp4",
        "--write-info-json",
        "--no-write-thumbnail",
        "-o", str(out_dir / "video.%(ext)s"),
        url,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)

    video_files = [
        f for f in out_dir.iterdir()
        if f.suffix.lower() in {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
        and not f.name.endswith(".info.json")
    ]
    if not video_files:
        raise RuntimeError(
            f"yt-dlp download failed: {result.stderr[-600:] if result.stderr else 'no video file produced'}"
        )

    video_path = sorted(video_files, key=lambda f: f.stat().st_size, reverse=True)[0]

    info: dict = {}
    info_files = list(out_dir.glob("*.info.json"))
    if info_files:
        try:
            with open(info_files[0], encoding="utf-8") as fh:
                raw = json.load(fh)
            info = {
                "title": raw.get("title", ""),
                "uploader": raw.get("uploader") or raw.get("channel", ""),
                "duration": raw.get("duration", 0),
            }
        except Exception:
            pass

    return {"video_path": str(video_path), "info": info}


# ─── Metadata + frame extraction ──────────────────────────────────────────────

def get_metadata(video_path: str) -> dict:
    if shutil.which("ffprobe") is None:
        raise RuntimeError("ffprobe not installed. Install ffmpeg.")

    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", "-show_streams", video_path],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")

    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    vs = next((s for s in streams if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    duration = float(fmt.get("duration") or vs.get("duration") or 0)
    return {
        "duration_seconds": duration,
        "width": vs.get("width", 0),
        "height": vs.get("height", 0),
        "codec": vs.get("codec_name", "unknown"),
        "has_audio": has_audio,
    }


def extract_frames(video_path: str, out_dir: Path, num_frames: int, max_seconds: float) -> tuple[list[dict], dict]:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not installed. Install ffmpeg.")

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.jpg"):
        old.unlink()

    meta = get_metadata(video_path)
    duration = min(meta["duration_seconds"], max_seconds)
    if duration <= 0:
        raise RuntimeError("Video has zero or invalid duration")

    fps = num_frames / duration

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", video_path,
        "-t", str(duration),
        "-vf", f"fps={fps:.4f},scale=512:-2",
        "-frames:v", str(num_frames),
        "-q:v", "4",
        str(out_dir / "frame_%04d.jpg"),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg frame extraction failed: {result.stderr.strip()}")

    frame_files = sorted(out_dir.glob("frame_*.jpg"))
    frames = [
        {
            "index": i,
            "path": str(p),
            "timestamp_seconds": round(
                (i / max(len(frame_files) - 1, 1)) * duration if len(frame_files) > 1 else 0.0, 2
            ),
        }
        for i, p in enumerate(frame_files)
    ]
    return frames, meta


# ─── Contact sheet ────────────────────────────────────────────────────────────

def make_contact_sheet(frames: list[dict], out_path: Path, cols: int = 4) -> str:
    images = []
    for f in frames:
        try:
            images.append(Image.open(f["path"]).convert("RGB"))
        except Exception:
            continue

    if not images:
        raise RuntimeError("No frame images could be opened for contact sheet")

    thumb_w, thumb_h = 320, 180
    pad = 6
    rows = math.ceil(len(images) / cols)
    sheet_w = cols * thumb_w + (cols + 1) * pad
    sheet_h = rows * thumb_h + (rows + 1) * pad

    sheet = Image.new("RGB", (sheet_w, sheet_h), (14, 14, 14))
    for idx, img in enumerate(images):
        row, col = idx // cols, idx % cols
        thumb = img.copy()
        thumb.thumbnail((thumb_w, thumb_h), Image.LANCZOS)
        x = col * (thumb_w + pad) + pad + (thumb_w - thumb.width) // 2
        y = row * (thumb_h + pad) + pad + (thumb_h - thumb.height) // 2
        sheet.paste(thumb, (x, y))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_path), "JPEG", quality=88)
    return str(out_path)


# ─── Text generation (template-based, no API) ─────────────────────────────────

def generate_analysis(meta: dict, frames: list[dict], product_name: str,
                      video_info: dict | None = None, manual_notes: str = "") -> dict:
    duration = meta.get("duration_seconds", 0)
    width = meta.get("width", 0) or 1
    height = meta.get("height", 0) or 1
    frame_count = len(frames)
    video_info = video_info or {}

    is_portrait = height > width
    format_label = "vertical short-form (9:16)" if is_portrait else "widescreen (16:9)"
    duration_str = f"{int(duration)}s" if duration < 60 else f"{duration / 60:.1f}min"

    title = video_info.get("title", "")
    uploader = video_info.get("uploader", "")

    fidelity_parts: list[str] = []
    if product_name:
        fidelity_parts.append(f"Feature {product_name} prominently.")
    if title:
        fidelity_parts.append(
            f'Reference: "{title}"' + (f" by {uploader}." if uploader else ".")
        )
    fidelity_parts.append(f"Pacing: {duration_str} {format_label}.")
    if is_portrait:
        fidelity_parts.append("Hook in first 2 seconds — TikTok / Reels / Shorts format.")
    if manual_notes:
        fidelity_parts.append(f"Visual notes: {manual_notes}")
    fidelity_parts.append(f"Analyzed {frame_count} frames from reference.")

    sora_parts: list[str] = []
    if product_name:
        sora_parts.append(f"Cinematic product video showcasing {product_name}.")
    sora_parts.append("Vertical 9:16 format." if is_portrait else "Widescreen 16:9 format.")
    sora_parts.append(f"Approximately {duration_str} duration.")
    if manual_notes:
        sora_parts.append(manual_notes)
    sora_parts.append("High production quality, dynamic motion, professional lighting.")

    return {
        "fidelity_notes": " ".join(fidelity_parts),
        "sora_prompt": " ".join(sora_parts),
    }


# ─── Main analyze function ────────────────────────────────────────────────────

def analyze(source: str, output_dir: str, product_name: str = "",
            max_seconds: int = 20, frame_count: int = 8, manual_notes: str = "") -> dict:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    video_info: dict = {}

    if is_url(source):
        dl = download_video(source, out / "download")
        video_path = dl["video_path"]
        video_info = dl.get("info", {})
    else:
        video_path = source
        if not Path(video_path).exists():
            raise RuntimeError(f"File not found: {video_path}")

    frames, meta = extract_frames(video_path, out / "frames", frame_count, max_seconds)

    if len(frames) < 2:
        raise RuntimeError(
            f"Only {len(frames)} frame(s) extracted — need at least 2. "
            "Video may be too short or corrupted."
        )

    contact_sheet_path = out / "contact_sheet.jpg"
    make_contact_sheet(frames, contact_sheet_path)

    generated = generate_analysis(meta, frames, product_name, video_info, manual_notes)

    return {
        "frames_extracted": len(frames),
        "duration_seconds": round(meta["duration_seconds"], 2),
        "resolution": f"{meta['width']}x{meta['height']}",
        "contact_sheet_path": str(contact_sheet_path),
        "frames": frames,
        "generated": generated,
        "video_info": video_info,
        "actual_video_evidence": {
            "total_frames_extracted": len(frames),
            "contact_sheet_path": str(contact_sheet_path),
        },
    }


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="Free video analyzer — yt-dlp + ffmpeg + Pillow")
    ap.add_argument("source", help="Video URL (TikTok/Reels/Shorts/YouTube) or local file path")
    ap.add_argument("output_dir", help="Output directory for frames and contact sheet")
    ap.add_argument("--product-name", default="", help="Product name for prompt generation")
    ap.add_argument("--max-seconds", type=int, default=20, help="Max seconds to analyze (default 20)")
    ap.add_argument("--frames", type=int, default=8, help="Number of frames to extract (default 8)")
    ap.add_argument("--manual-notes", default="", help="Optional manual visual notes")
    args = ap.parse_args()

    try:
        result = analyze(
            args.source,
            args.output_dir,
            product_name=args.product_name,
            max_seconds=args.max_seconds,
            frame_count=args.frames,
            manual_notes=args.manual_notes,
        )
        print(json.dumps(result), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
