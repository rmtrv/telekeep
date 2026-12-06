from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import AppConfig, sanitize_category_name
from .db import VideoDatabase

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS


def detect_media_type(path_or_ext: Path | str) -> str:
    ext = path_or_ext.suffix.lower() if isinstance(path_or_ext, Path) else str(path_or_ext).lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    return "image" if ext in IMAGE_EXTENSIONS else "video"


@dataclass
class VideoMetadata:
    duration: float | None = None
    width: int | None = None
    height: int | None = None


def slugify_filename(text: str, fallback: str = "video") -> str:
    cleaned = re.sub(r"[^\w\s-]", "", text, flags=re.ASCII).strip().lower()
    cleaned = re.sub(r"[-\s]+", "_", cleaned).strip("_")
    return (cleaned[:56] or fallback)


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{size} B"


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return ""
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def resolve_safe_path(base_dir: Path, rel_path: str) -> Path:
    base_resolved = base_dir.resolve()
    target = (base_resolved / rel_path).resolve()
    if base_resolved not in target.parents and target != base_resolved:
        raise ValueError("Unsafe file path outside media directory.")
    return target


def _probe_media_sync(media_path: Path, media_type: str = "video") -> VideoMetadata:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return VideoMetadata()
    cmd = [
        ffprobe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(media_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        if proc.returncode != 0 or not proc.stdout:
            return VideoMetadata()
        data = json.loads(proc.stdout)
        duration_raw = (data.get("format") or {}).get("duration")
        duration = float(duration_raw) if (duration_raw and media_type == "video") else None
        width = None
        height = None
        for stream in data.get("streams") or []:
            if stream.get("codec_type") == "video":
                width = stream.get("width")
                height = stream.get("height")
                if media_type == "video" and duration is None and stream.get("duration"):
                    duration = float(stream["duration"])
                break
        return VideoMetadata(duration=duration, width=width, height=height)
    except Exception:
        return VideoMetadata()


def _generate_thumbnail_sync(
    media_path: Path,
    thumb_path: Path,
    duration: float | None,
    media_type: str = "video",
) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    if media_type == "image":
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            str(media_path),
            "-frames:v",
            "1",
            "-vf",
            "scale=480:-2",
            "-q:v",
            "4",
            str(thumb_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=25, check=False)
            return proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0
        except Exception:
            return False

    seek = "00:00:01"
    if duration is not None and duration > 0:
        seek_secs = min(max(duration * 0.15, 0.2), 5.0)
        seek = f"{seek_secs:.2f}"
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        seek,
        "-i",
        str(media_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=480:-2",
        "-q:v",
        "4",
        str(thumb_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=25, check=False)
        if proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return True
        # Retry at frame 0 for ultra-short clips
        cmd[3] = "0"
        proc = subprocess.run(cmd, capture_output=True, timeout=25, check=False)
        return proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0
    except Exception:
        return False


def _unique_target_path(category_dir: Path, stem: str, ext: str) -> Path:
    category_dir.mkdir(parents=True, exist_ok=True)
    ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    if ext not in MEDIA_EXTENSIONS:
        ext = ".mp4"
    candidate = category_dir / f"{stem}{ext}"
    counter = 1
    while candidate.exists():
        candidate = category_dir / f"{stem}_{counter}{ext}"
        counter += 1
    return candidate


class MediaManager:
    def __init__(self, config: AppConfig, db: VideoDatabase) -> None:
        self.config = config
        self.db = db

    def ensure_category_folder(self, category: str) -> str:
        clean = sanitize_category_name(category)
        if clean not in self.config.categories:
            self.config.categories.append(clean)
            self.config.save()
        (self.config.media_dir / clean).mkdir(parents=True, exist_ok=True)
        return clean

    async def delete_category(self, category: str) -> dict[str, int]:
        clean = sanitize_category_name(category)
        matched = next(
            (c for c in self.config.categories if c.lower() == clean.lower()), None
        )
        if not matched:
            raise KeyError(f"Folder '{clean}' not found.")
        if matched == "Inbox":
            raise ValueError("The Inbox folder cannot be deleted.")

        self.ensure_category_folder("Inbox")
        videos = await asyncio.to_thread(
            self.db.list_videos, category=matched, limit=10000
        )
        moved = 0
        for video in videos:
            await self.move_video_category(video["id"], "Inbox")
            moved += 1

        self.config.categories = [c for c in self.config.categories if c != matched]
        if self.config.default_category == matched:
            self.config.default_category = "Inbox"
        self.config.save()

        folder_path = resolve_safe_path(self.config.media_dir, matched)
        if folder_path.is_dir():
            try:
                folder_path.rmdir()
            except OSError:
                # Keep directory if unrelated non-TeleKeep files remain inside it
                pass

        return {"moved_to_inbox": moved}

    async def ingest_file(
        self,
        source_file: Path,
        *,
        title: str,
        category: str | None = None,
        media_type: str | None = None,
        source_type: str = "local_upload",
        source_url: str = "",
        source_chat: str = "",
        telegram_file_unique_id: str = "",
        notes: str = "",
        move_source: bool = True,
    ) -> dict:
        cat = self.ensure_category_folder(category or self.config.default_category)
        video_id = uuid.uuid4().hex[:12]
        ext = source_file.suffix.lower() or ".mp4"
        resolved_type = media_type or detect_media_type(ext)
        fallback_prefix = "photo" if resolved_type == "image" else "video"
        stem = slugify_filename(
            title or source_file.stem, fallback=f"{fallback_prefix}_{video_id[:6]}"
        )
        dest_path = _unique_target_path(self.config.media_dir / cat, stem, ext)

        if move_source:
            await asyncio.to_thread(shutil.move, str(source_file), str(dest_path))
        else:
            await asyncio.to_thread(shutil.copy2, str(source_file), str(dest_path))

        meta = await asyncio.to_thread(_probe_media_sync, dest_path, resolved_type)
        thumb_name = f"{video_id}.jpg"
        thumb_path = self.config.thumbnails_dir / thumb_name
        has_thumb = await asyncio.to_thread(
            _generate_thumbnail_sync, dest_path, thumb_path, meta.duration, resolved_type
        )

        rel_path = dest_path.relative_to(self.config.media_dir).as_posix()
        record = {
            "id": video_id,
            "title": (title or dest_path.stem).strip()[:160],
            "category": cat,
            "media_type": resolved_type,
            "rel_path": rel_path,
            "thumb_rel_path": thumb_name if has_thumb else "",
            "source_type": source_type,
            "source_url": source_url,
            "source_chat": source_chat,
            "telegram_file_unique_id": telegram_file_unique_id,
            "file_size": dest_path.stat().st_size,
            "duration": meta.duration,
            "width": meta.width,
            "height": meta.height,
            "notes": notes,
        }
        return await asyncio.to_thread(self.db.insert_video, record)

    async def download_url(
        self,
        url: str,
        *,
        category: str | None = None,
        source_type: str = "web_url",
        source_chat: str = "",
        notes: str = "",
    ) -> dict:
        ytdlp = shutil.which("yt-dlp") or str(Path.home() / ".local" / "bin" / "yt-dlp")
        if not Path(ytdlp).exists() and not shutil.which("yt-dlp"):
            raise RuntimeError("yt-dlp is not installed on this system.")

        tmp_dir = self.config.internal_dir / "tmp" / uuid.uuid4().hex[:10]
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out_template = str(tmp_dir / "%(title).80s.%(ext)s")

        cmd = [
            ytdlp,
            "--no-playlist",
            "--merge-output-format",
            "mp4",
            "-f",
            "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "--write-info-json",
            "-o",
            out_template,
            url,
        ]

        def _run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)

        try:
            proc = await asyncio.to_thread(_run)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "yt-dlp failed").strip().splitlines()
                raise RuntimeError(err[-1] if err else "Failed to download video URL.")

            downloaded = [
                p
                for p in tmp_dir.iterdir()
                if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
            ]
            if not downloaded:
                # Fallback if yt-dlp produced another container
                downloaded = [
                    p
                    for p in tmp_dir.iterdir()
                    if p.is_file() and not p.name.endswith(".json") and not p.name.endswith(".part")
                ]
            if not downloaded:
                raise RuntimeError("Download finished, but no video file was produced.")

            video_file = max(downloaded, key=lambda p: p.stat().st_size)
            title = video_file.stem
            info_files = list(tmp_dir.glob("*.info.json"))
            if info_files:
                try:
                    info = json.loads(info_files[0].read_text(encoding="utf-8"))
                    title = info.get("title") or title
                except Exception:
                    pass

            return await self.ingest_file(
                video_file,
                title=title,
                category=category,
                source_type=source_type,
                source_url=url,
                source_chat=source_chat,
                notes=notes,
                move_source=True,
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def move_video_category(self, video_id: str, new_category: str) -> dict | None:
        video = await asyncio.to_thread(self.db.get_video, video_id)
        if not video:
            return None
        clean_cat = self.ensure_category_folder(new_category)
        if video["category"] == clean_cat:
            return video

        old_abs = resolve_safe_path(self.config.media_dir, video["rel_path"])
        if not old_abs.exists():
            raise FileNotFoundError(f"Video file missing on disk: {old_abs}")

        dest_path = _unique_target_path(
            self.config.media_dir / clean_cat,
            old_abs.stem,
            old_abs.suffix or ".mp4",
        )
        await asyncio.to_thread(shutil.move, str(old_abs), str(dest_path))
        new_rel = dest_path.relative_to(self.config.media_dir).as_posix()
        return await asyncio.to_thread(
            self.db.update_video, video_id, category=clean_cat, rel_path=new_rel
        )

    async def delete_video(self, video_id: str) -> bool:
        video = await asyncio.to_thread(self.db.get_video, video_id)
        if not video:
            return False
        try:
            abs_path = resolve_safe_path(self.config.media_dir, video["rel_path"])
            if abs_path.is_file():
                abs_path.unlink()
        except Exception:
            pass
        if video.get("thumb_rel_path"):
            try:
                thumb_abs = resolve_safe_path(self.config.thumbnails_dir, video["thumb_rel_path"])
                if thumb_abs.is_file():
                    thumb_abs.unlink()
            except Exception:
                pass
        return await asyncio.to_thread(self.db.delete_video, video_id)

    async def sync_folders(self) -> dict[str, int]:
        """Index video files found in media_dir folders and prune missing entries."""
        added = 0
        removed = 0

        existing_videos = await asyncio.to_thread(self.db.list_videos, limit=10000)
        for v in existing_videos:
            try:
                abs_path = resolve_safe_path(self.config.media_dir, v["rel_path"])
                if not abs_path.is_file():
                    await asyncio.to_thread(self.db.delete_video, v["id"])
                    removed += 1
            except Exception:
                continue

        for entry in sorted(self.config.media_dir.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            try:
                cat_name = sanitize_category_name(entry.name)
            except ValueError:
                continue
            if cat_name not in self.config.categories:
                self.config.categories.append(cat_name)
                self.config.save()

            for file_path in sorted(entry.iterdir()):
                if not file_path.is_file() or file_path.suffix.lower() not in MEDIA_EXTENSIONS:
                    continue
                rel_path = file_path.relative_to(self.config.media_dir).as_posix()
                already = await asyncio.to_thread(self.db.get_by_rel_path, rel_path)
                if already:
                    continue
                video_id = uuid.uuid4().hex[:12]
                mtype = detect_media_type(file_path)
                meta = await asyncio.to_thread(_probe_media_sync, file_path, mtype)
                thumb_name = f"{video_id}.jpg"
                thumb_path = self.config.thumbnails_dir / thumb_name
                has_thumb = await asyncio.to_thread(
                    _generate_thumbnail_sync, file_path, thumb_path, meta.duration, mtype
                )
                await asyncio.to_thread(
                    self.db.insert_video,
                    {
                        "id": video_id,
                        "title": file_path.stem.replace("_", " ").strip()[:160],
                        "category": cat_name,
                        "media_type": mtype,
                        "rel_path": rel_path,
                        "thumb_rel_path": thumb_name if has_thumb else "",
                        "source_type": "folder_scan",
                        "file_size": file_path.stat().st_size,
                        "duration": meta.duration,
                        "width": meta.width,
                        "height": meta.height,
                    },
                )
                added += 1

        return {"added": added, "removed": removed}
