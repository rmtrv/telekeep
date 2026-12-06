from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from aiohttp import web

from .bot import TelegramBotService
from .config import AppConfig, sanitize_category_name
from .db import VideoDatabase
from .media import MEDIA_EXTENSIONS, MediaManager, resolve_safe_path

STATIC_DIR = Path(__file__).parent / "static"

CONFIG_KEY = web.AppKey("config", AppConfig)
DB_KEY = web.AppKey("db", VideoDatabase)
MEDIA_KEY = web.AppKey("media", MediaManager)
BOT_KEY = web.AppKey("bot", TelegramBotService)


def _serialize_video(config: AppConfig, video: dict[str, Any]) -> dict[str, Any]:
    vid = video["id"]
    abs_path = ""
    try:
        abs_path = str(resolve_safe_path(config.media_dir, video["rel_path"]))
    except ValueError:
        pass
    thumb_url = ""
    if video.get("thumb_rel_path"):
        thumb_url = f"/api/videos/{vid}/thumb"
    elif video.get("media_type") == "image":
        thumb_url = f"/api/videos/{vid}/stream"
    return {
        **video,
        "abs_path": abs_path,
        "stream_url": f"/api/videos/{vid}/stream",
        "download_url": f"/api/videos/{vid}/download",
        "thumb_url": thumb_url,
    }


def create_web_app(
    config: AppConfig,
    db: VideoDatabase,
    media: MediaManager,
    bot: TelegramBotService,
) -> web.Application:
    app = web.Application(client_max_size=1024 * 1024 * 1024)
    app[CONFIG_KEY] = config
    app[DB_KEY] = db
    app[MEDIA_KEY] = media
    app[BOT_KEY] = bot

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def get_status(_request: web.Request) -> web.Response:
        stats = await asyncio.to_thread(db.stats, config.categories)
        return web.json_response(
            {
                "bot": bot.status.to_dict(),
                "config": config.to_public_dict(),
                "stats": stats,
                "tools": {
                    "ffmpeg": bool(shutil.which("ffmpeg")),
                    "yt_dlp": bool(
                        shutil.which("yt-dlp")
                        or (Path.home() / ".local" / "bin" / "yt-dlp").is_file()
                    ),
                },
            }
        )

    async def list_videos(request: web.Request) -> web.Response:
        q = request.query.get("q", "")
        category = request.query.get("category", "all")
        media_type = request.query.get("media_type", "all")
        sort = request.query.get("sort", "newest")
        favorite_only = request.query.get("favorite", "").lower() in ("1", "true", "yes")
        rows = await asyncio.to_thread(
            db.list_videos,
            category=category,
            media_type=media_type,
            favorite_only=favorite_only,
            query=q,
            sort=sort,
        )
        return web.json_response(
            {"videos": [_serialize_video(config, v) for v in rows]}
        )

    async def stream_video(request: web.Request) -> web.StreamResponse:
        video = await asyncio.to_thread(db.get_video, request.match_info["id"])
        if not video:
            raise web.HTTPNotFound(text="Video not found")
        abs_path = resolve_safe_path(config.media_dir, video["rel_path"])
        if not abs_path.is_file():
            raise web.HTTPNotFound(text="Video file missing on disk")
        return web.FileResponse(abs_path)

    async def download_video(request: web.Request) -> web.StreamResponse:
        video = await asyncio.to_thread(db.get_video, request.match_info["id"])
        if not video:
            raise web.HTTPNotFound(text="Video not found")
        abs_path = resolve_safe_path(config.media_dir, video["rel_path"])
        if not abs_path.is_file():
            raise web.HTTPNotFound(text="Video file missing on disk")
        return web.FileResponse(
            abs_path,
            headers={
                "Content-Disposition": f'attachment; filename="{abs_path.name}"'
            },
        )

    async def video_thumb(request: web.Request) -> web.StreamResponse:
        video = await asyncio.to_thread(db.get_video, request.match_info["id"])
        if not video or not video.get("thumb_rel_path"):
            raise web.HTTPNotFound(text="Thumbnail not found")
        thumb_path = resolve_safe_path(config.thumbnails_dir, video["thumb_rel_path"])
        if not thumb_path.is_file():
            raise web.HTTPNotFound(text="Thumbnail file missing")
        return web.FileResponse(thumb_path)

    async def update_video(request: web.Request) -> web.Response:
        vid = request.match_info["id"]
        video = await asyncio.to_thread(db.get_video, vid)
        if not video:
            raise web.HTTPNotFound(text="Video not found")

        try:
            payload = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON")

        if "category" in payload and payload["category"]:
            try:
                video = await media.move_video_category(vid, str(payload["category"]))
            except (ValueError, FileNotFoundError) as exc:
                raise web.HTTPBadRequest(text=str(exc))

        updates: dict[str, Any] = {}
        if "title" in payload and isinstance(payload["title"], str):
            clean_title = payload["title"].strip()
            if clean_title:
                updates["title"] = clean_title[:160]
        if "notes" in payload and isinstance(payload["notes"], str):
            updates["notes"] = payload["notes"][:2000]
        if "favorite" in payload:
            updates["favorite"] = bool(payload["favorite"])

        if updates:
            video = await asyncio.to_thread(db.update_video, vid, **updates)

        assert video is not None
        return web.json_response({"video": _serialize_video(config, video)})

    async def delete_video(request: web.Request) -> web.Response:
        vid = request.match_info["id"]
        deleted = await media.delete_video(vid)
        if not deleted:
            raise web.HTTPNotFound(text="Video not found")
        return web.json_response({"ok": True})

    async def add_url(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON")

        url = str(payload.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return web.json_response(
                {"error": "Please provide a valid http:// or https:// video URL."},
                status=400,
            )
        category = str(payload.get("category") or config.default_category)
        notes = str(payload.get("notes") or "")
        try:
            video = await media.download_url(
                url,
                category=category,
                source_type="web_url",
                notes=notes,
            )
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"video": _serialize_video(config, video)}, status=201)

    async def upload_video(request: web.Request) -> web.Response:
        reader = await request.multipart()
        category = config.default_category
        title = ""
        notes = ""
        tmp_dir = config.internal_dir / "tmp" / uuid.uuid4().hex[:10]
        tmp_dir.mkdir(parents=True, exist_ok=True)
        uploaded_path: Path | None = None

        try:
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "category":
                    category = (await part.text()).strip() or config.default_category
                elif part.name == "title":
                    title = (await part.text()).strip()
                elif part.name == "notes":
                    notes = (await part.text()).strip()
                elif part.name == "file":
                    filename = Path(part.filename or "upload.mp4").name
                    ext = Path(filename).suffix.lower()
                    if ext not in MEDIA_EXTENSIONS:
                        return web.json_response(
                            {"error": f"Unsupported media format: {ext or 'unknown'}"},
                            status=400,
                        )
                    uploaded_path = tmp_dir / filename
                    with uploaded_path.open("wb") as out_f:
                        while True:
                            chunk = await part.read_chunk(65536)
                            if not chunk:
                                break
                            out_f.write(chunk)

            if not uploaded_path or not uploaded_path.is_file():
                return web.json_response({"error": "No video file provided."}, status=400)

            video = await media.ingest_file(
                uploaded_path,
                title=title or uploaded_path.stem.replace("_", " "),
                category=category,
                source_type="local_upload",
                notes=notes,
                move_source=True,
            )
            return web.json_response({"video": _serialize_video(config, video)}, status=201)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def create_category(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON")
        name = str(payload.get("name") or "").strip()
        try:
            clean = media.ensure_category_folder(name)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"category": clean, "categories": config.categories}, status=201)

    async def delete_category(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        try:
            result = await media.delete_category(name)
        except KeyError as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({**result, "categories": config.categories})

    async def sync_folders(_request: web.Request) -> web.Response:
        result = await media.sync_folders()
        return web.json_response(result)

    async def save_settings(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="Invalid JSON")

        token_changed = False
        if "bot_token" in payload and payload["bot_token"] is not None:
            new_token = str(payload["bot_token"]).strip()
            # Only overwrite if user provided a non-masked token or explicitly cleared it
            if new_token == "" or "..." not in new_token:
                if new_token != config.bot_token:
                    config.bot_token = new_token
                    token_changed = True

        if "allowed_user_ids" in payload:
            raw = payload["allowed_user_ids"]
            ids: list[int] = []
            if isinstance(raw, list):
                items = raw
            else:
                items = str(raw).split(",")
            for item in items:
                s = str(item).strip()
                if s and s.lstrip("-").isdigit():
                    ids.append(int(s))
            config.allowed_user_ids = sorted(set(ids))

        if "default_category" in payload and payload["default_category"]:
            try:
                cat = sanitize_category_name(str(payload["default_category"]))
                media.ensure_category_folder(cat)
                config.default_category = cat
            except ValueError:
                pass

        if "telegram_api_base_url" in payload:
            base = str(payload["telegram_api_base_url"] or "").strip().rstrip("/")
            new_base = base or "https://api.telegram.org"
            if new_base != config.telegram_api_base_url:
                config.telegram_api_base_url = new_base
                token_changed = True

        if "Inbox" not in config.categories:
            config.categories.insert(0, "Inbox")

        config.ensure_directories()
        config.save()

        if token_changed:
            await bot.restart()
            await asyncio.sleep(0.4)

        return web.json_response(
            {
                "config": config.to_public_dict(),
                "bot": bot.status.to_dict(),
            }
        )

    app.router.add_get("/", index)
    app.router.add_static("/static", STATIC_DIR, show_index=False)
    app.router.add_get("/api/status", get_status)
    app.router.add_get("/api/videos", list_videos)
    app.router.add_get("/api/videos/{id}/stream", stream_video)
    app.router.add_get("/api/videos/{id}/download", download_video)
    app.router.add_get("/api/videos/{id}/thumb", video_thumb)
    app.router.add_patch("/api/videos/{id}", update_video)
    app.router.add_delete("/api/videos/{id}", delete_video)
    app.router.add_post("/api/videos/url", add_url)
    app.router.add_post("/api/videos/upload", upload_video)
    app.router.add_post("/api/categories", create_category)
    app.router.add_delete("/api/categories/{name}", delete_category)
    app.router.add_post("/api/sync", sync_folders)
    app.router.add_post("/api/settings", save_settings)

    return app
