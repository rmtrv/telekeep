from __future__ import annotations

import asyncio
import logging
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from .config import AppConfig, sanitize_category_name
from .db import VideoDatabase
from .media import (
    IMAGE_EXTENSIONS,
    MEDIA_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MediaManager,
    format_bytes,
    format_duration,
)

logger = logging.getLogger("telekeep.bot")

URL_RE = re.compile(r"https?://[^\s<>\]\)\"']+")
HASHTAG_RE = re.compile(r"#([A-Za-z0-9_-]{2,40})")
MAX_STANDARD_BOT_FILE_BYTES = 20 * 1024 * 1024

CATEGORY_ICONS = {
    "nature": "🌿",
    "health": "💚",
    "inbox": "📥",
    "fitness": "💪",
    "cooking": "🍳",
    "travel": "✈️",
    "science": "🔬",
}


def category_label(name: str) -> str:
    icon = CATEGORY_ICONS.get(name.lower(), "📁")
    return f"{icon} {name}"


@dataclass
class BotStatus:
    state: str = "unconfigured"  # unconfigured | starting | running | stopped | error
    bot_username: str = ""
    bot_first_name: str = ""
    last_error: str = ""
    processed_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "bot_username": self.bot_username,
            "bot_first_name": self.bot_first_name,
            "last_error": self.last_error,
            "processed_count": self.processed_count,
        }


class TelegramApiError(RuntimeError):
    def __init__(self, description: str, error_code: int | None = None) -> None:
        super().__init__(description)
        self.description = description
        self.error_code = error_code


class TelegramBotService:
    def __init__(
        self,
        config: AppConfig,
        db: VideoDatabase,
        media: MediaManager,
    ) -> None:
        self.config = config
        self.db = db
        self.media = media
        self.status = BotStatus()
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._offset = 0
        self._chat_modes: dict[int, str] = {}

    @property
    def is_standard_api(self) -> bool:
        return self.config.telegram_api_base_url.rstrip("/") == "https://api.telegram.org"

    def _api_url(self, method: str) -> str:
        base = self.config.telegram_api_base_url.rstrip("/")
        return f"{base}/bot{self.config.bot_token}/{method}"

    def _file_url(self, file_path: str) -> str:
        base = self.config.telegram_api_base_url.rstrip("/")
        return f"{base}/file/bot{self.config.bot_token}/{file_path.lstrip('/')}"

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        if not self.config.bot_token:
            self.status = BotStatus(state="unconfigured")
            return
        self.status = BotStatus(state="starting")
        self._task = asyncio.create_task(self._run_loop(), name="telekeep-bot")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        if self.config.bot_token:
            self.status.state = "stopped"
        else:
            self.status.state = "unconfigured"

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    async def _api_call(
        self,
        session: aiohttp.ClientSession,
        method: str,
        payload: dict[str, Any] | None = None,
        timeout_seconds: int = 40,
    ) -> Any:
        url = self._api_url(method)
        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with session.post(url, json=payload or {}, timeout=timeout) as resp:
            data = await resp.json(content_type=None)
        if not data.get("ok"):
            raise TelegramApiError(
                data.get("description", f"Telegram API error on {method}"),
                data.get("error_code"),
            )
        return data.get("result")

    async def _run_loop(self) -> None:
        timeout = aiohttp.ClientTimeout(total=60)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                me = await self._api_call(session, "getMe", timeout_seconds=15)
                self.status.bot_username = me.get("username", "")
                self.status.bot_first_name = me.get("first_name", "TeleKeep")
                self.status.state = "running"
                self.status.last_error = ""
                logger.info("Connected Telegram bot @%s", self.status.bot_username)

                while not self._stop_event.is_set():
                    try:
                        updates = await self._api_call(
                            session,
                            "getUpdates",
                            {
                                "offset": self._offset,
                                "timeout": 25,
                                "allowed_updates": ["message", "callback_query"],
                            },
                            timeout_seconds=35,
                        )
                        if self.status.state != "running":
                            self.status.state = "running"
                            self.status.last_error = ""
                        for upd in updates or []:
                            self._offset = max(self._offset, int(upd["update_id"]) + 1)
                            asyncio.create_task(self._safe_handle_update(session, upd))
                    except asyncio.CancelledError:
                        raise
                    except TelegramApiError as exc:
                        self.status.last_error = exc.description
                        if exc.error_code in (401, 404):
                            self.status.state = "error"
                            logger.error("Invalid bot token: %s", exc.description)
                            return
                        logger.warning("Telegram polling error: %s", exc.description)
                        await asyncio.sleep(3)
                    except Exception as exc:
                        self.status.last_error = str(exc)
                        logger.warning("Polling connection error: %s", exc)
                        await asyncio.sleep(4)
        except asyncio.CancelledError:
            pass
        except TelegramApiError as exc:
            self.status.state = "error"
            self.status.last_error = exc.description
            logger.error("Failed to start Telegram bot: %s", exc.description)
        except Exception as exc:
            self.status.state = "error"
            self.status.last_error = str(exc)
            logger.exception("Unexpected Telegram bot error")

    async def _safe_handle_update(
        self, session: aiohttp.ClientSession, update: dict[str, Any]
    ) -> None:
        try:
            await self.handle_update(session, update)
        except Exception:
            logger.exception("Error handling Telegram update")

    def _is_authorized(self, user_id: int | None) -> bool:
        if not self.config.allowed_user_ids:
            return True
        return user_id in self.config.allowed_user_ids

    def build_video_keyboard(self, video: dict[str, Any]) -> dict[str, Any]:
        rows: list[list[dict[str, str]]] = []
        current_row: list[dict[str, str]] = []
        for cat in self.config.categories:
            prefix = "✓ " if video["category"] == cat else ""
            current_row.append(
                {
                    "text": f"{prefix}{category_label(cat)}",
                    "callback_data": f"cat:{video['id']}:{cat}",
                }
            )
            if len(current_row) == 3:
                rows.append(current_row)
                current_row = []
        if current_row:
            rows.append(current_row)

        fav_text = "★ Favorited" if video.get("favorite") else "☆ Favorite"
        rows.append(
            [
                {"text": fav_text, "callback_data": f"fav:{video['id']}"},
                {"text": "🗑️ Delete", "callback_data": f"del:{video['id']}"},
            ]
        )
        return {"inline_keyboard": rows}

    def format_video_caption(self, video: dict[str, Any], prefix: str = "Saved!") -> str:
        is_image = video.get("media_type") == "image"
        kind_badge = "🖼️ Picture" if is_image else "🎬 Video"
        parts = [f"<b>{prefix}</b> ({kind_badge})"]
        parts.append(f"Title: <code>{_html_escape(video['title'])}</code>")
        meta_bits = [f"Folder: <b>{_html_escape(video['category'])}</b>"]
        if video.get("file_size"):
            meta_bits.append(format_bytes(video["file_size"]))
        if is_image and video.get("width") and video.get("height"):
            meta_bits.append(f"{video['width']}×{video['height']}")
        else:
            dur = format_duration(video.get("duration"))
            if dur:
                meta_bits.append(dur)
        parts.append(" · ".join(meta_bits))
        parts.append("Tap a folder below to organize:")
        return "\n".join(parts)

    async def handle_update(
        self, session: aiohttp.ClientSession, update: dict[str, Any]
    ) -> None:
        if "callback_query" in update:
            await self._handle_callback(session, update["callback_query"])
            return
        message = update.get("message")
        if message:
            await self._handle_message(session, message)

    async def _handle_callback(
        self, session: aiohttp.ClientSession, cq: dict[str, Any]
    ) -> None:
        user = cq.get("from") or {}
        user_id = user.get("id")
        cq_id = cq["id"]
        if not self._is_authorized(user_id):
            await self._api_call(
                session,
                "answerCallbackQuery",
                {"callback_query_id": cq_id, "text": "Not authorized.", "show_alert": True},
            )
            return

        data = cq.get("data", "")
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        message_id = msg.get("message_id")

        if data.startswith("cat:"):
            _, video_id, target_cat = data.split(":", 2)
            updated = await self.media.move_video_category(video_id, target_cat)
            if not updated:
                await self._api_call(
                    session,
                    "answerCallbackQuery",
                    {"callback_query_id": cq_id, "text": "Video no longer exists."},
                )
                return
            await self._api_call(
                session,
                "answerCallbackQuery",
                {"callback_query_id": cq_id, "text": f"Moved to {updated['category']}"},
            )
            if chat_id and message_id:
                await self._api_call(
                    session,
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "text": self.format_video_caption(updated, prefix="Saved & Organized!"),
                        "parse_mode": "HTML",
                        "reply_markup": self.build_video_keyboard(updated),
                    },
                )
            return

        if data.startswith("fav:"):
            _, video_id = data.split(":", 1)
            video = await asyncio.to_thread(self.db.get_video, video_id)
            if not video:
                await self._api_call(
                    session,
                    "answerCallbackQuery",
                    {"callback_query_id": cq_id, "text": "Video no longer exists."},
                )
                return
            updated = await asyncio.to_thread(
                self.db.update_video, video_id, favorite=not video["favorite"]
            )
            assert updated is not None
            await self._api_call(
                session,
                "answerCallbackQuery",
                {
                    "callback_query_id": cq_id,
                    "text": "Added to Favorites" if updated["favorite"] else "Removed from Favorites",
                },
            )
            if chat_id and message_id:
                await self._api_call(
                    session,
                    "editMessageReplyMarkup",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "reply_markup": self.build_video_keyboard(updated),
                    },
                )
            return

        if data.startswith("del:"):
            _, video_id = data.split(":", 1)
            deleted = await self.media.delete_video(video_id)
            await self._api_call(
                session,
                "answerCallbackQuery",
                {
                    "callback_query_id": cq_id,
                    "text": "Deleted from PC." if deleted else "Already deleted.",
                },
            )
            if chat_id and message_id:
                await self._api_call(
                    session,
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "text": "🗑️ <b>Deleted</b> from TeleKeep.",
                        "parse_mode": "HTML",
                    },
                )

    async def _handle_message(
        self, session: aiohttp.ClientSession, message: dict[str, Any]
    ) -> None:
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return
        user = message.get("from") or {}
        user_id = user.get("id")

        if not self._is_authorized(user_id):
            await self._send_text(
                session,
                chat_id,
                f"🔒 This TeleKeep bot is private.\nYour Telegram User ID is: <code>{user_id}</code>",
            )
            return

        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            await self._handle_command(session, chat_id, user_id, text)
            return

        caption_or_text = (message.get("caption") or message.get("text") or "").strip()
        target_category = self._pick_category(chat_id, caption_or_text)
        source_chat = _extract_forward_source(message)

        media_info = _extract_telegram_media(message)
        if media_info is not None:
            await self._handle_telegram_media(
                session,
                chat_id=chat_id,
                reply_to=message["message_id"],
                media_info=media_info,
                caption=caption_or_text,
                category=target_category,
                source_chat=source_chat,
            )
            return

        urls = URL_RE.findall(caption_or_text)
        if urls:
            await self._handle_url_download(
                session,
                chat_id=chat_id,
                reply_to=message["message_id"],
                url=urls[0],
                category=target_category,
                source_chat=source_chat,
            )
            return

        await self._send_text(
            session,
            chat_id,
            "Forward or send me any video, picture, or video link, and I'll save it to your Linux PC.\n"
            "Send /help for commands.",
        )

    def _pick_category(self, chat_id: int, text: str) -> str:
        for tag in HASHTAG_RE.findall(text):
            for cat in self.config.categories:
                if cat.lower() == tag.lower():
                    return cat
        return self._chat_modes.get(chat_id, self.config.default_category)

    async def _handle_command(
        self,
        session: aiohttp.ClientSession,
        chat_id: int,
        user_id: int | None,
        text: str,
    ) -> None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/help"):
            lock_tip = (
                f"🔓 Currently open to any user. Run /lockme to restrict to your ID (<code>{user_id}</code>)."
                if not self.config.allowed_user_ids
                else f"🔒 Restricted to {len(self.config.allowed_user_ids)} allowed user(s)."
            )
            cats = ", ".join(category_label(c) for c in self.config.categories)
            await self._send_text(
                session,
                chat_id,
                f"👋 <b>Welcome to TeleKeep!</b>\n\n"
                f"Forward any nature or health video or picture here and I'll save it straight to:\n"
                f"<code>{_html_escape(str(self.config.media_dir))}</code>\n\n"
                f"<b>Folders:</b> {cats}\n"
                f"<b>Web Gallery:</b> <code>http://{self.config.host}:{self.config.port}</code>\n\n"
                f"<b>Commands:</b>\n"
                f"• /newcat &lt;name&gt; — Create a new folder\n"
                f"• /delcat &lt;name&gt; — Delete a folder (moves videos to Inbox)\n"
                f"• /mode &lt;folder|ask&gt; — Auto-save to a folder (e.g. <code>/mode Nature</code>)\n"
                f"• /categories — View folders &amp; video counts\n"
                f"• /stats — Storage summary\n"
                f"• /lockme — Lock bot to your Telegram ID\n\n"
                f"{lock_tip}",
            )
            return

        if cmd == "/lockme":
            if user_id is None:
                await self._send_text(session, chat_id, "Could not detect your user ID.")
                return
            if user_id not in self.config.allowed_user_ids:
                self.config.allowed_user_ids.append(user_id)
                self.config.allowed_user_ids.sort()
                self.config.save()
            await self._send_text(
                session,
                chat_id,
                f"🔒 Locked! Only Telegram User ID <code>{user_id}</code> can use this bot.",
            )
            return

        if cmd == "/newcat":
            if not arg:
                await self._send_text(session, chat_id, "Usage: <code>/newcat Mindfulness</code>")
                return
            try:
                clean = self.media.ensure_category_folder(arg)
                await self._send_text(
                    session,
                    chat_id,
                    f"✅ Created folder <b>{_html_escape(clean)}</b>!",
                )
            except ValueError as exc:
                await self._send_text(session, chat_id, f"❌ {_html_escape(str(exc))}")
            return

        if cmd == "/delcat":
            if not arg:
                await self._send_text(session, chat_id, "Usage: <code>/delcat FolderName</code>")
                return
            try:
                res = await self.media.delete_category(arg)
                moved = res["moved_to_inbox"]
                extra = f" ({moved} video(s) moved to Inbox)" if moved else ""
                await self._send_text(
                    session,
                    chat_id,
                    f"🗑️ Deleted folder <b>{_html_escape(arg)}</b>{extra}.",
                )
            except (ValueError, KeyError) as exc:
                await self._send_text(session, chat_id, f"❌ {_html_escape(str(exc))}")
            return

        if cmd == "/mode":
            if not arg or arg.lower() in ("ask", "inbox", "reset", "default"):
                self._chat_modes.pop(chat_id, None)
                await self._send_text(
                    session,
                    chat_id,
                    f"📥 Auto-save mode reset to <b>{_html_escape(self.config.default_category)}</b>.",
                )
                return
            matched = next((c for c in self.config.categories if c.lower() == arg.lower()), None)
            if not matched:
                await self._send_text(
                    session,
                    chat_id,
                    f"❌ Folder <code>{_html_escape(arg)}</code> not found. Use /categories to see folders.",
                )
                return
            self._chat_modes[chat_id] = matched
            await self._send_text(
                session,
                chat_id,
                f"⚡ Auto-save mode set to <b>{_html_escape(matched)}</b>. New videos will go straight there!",
            )
            return

        if cmd in ("/categories", "/stats"):
            stats = await asyncio.to_thread(self.db.stats, self.config.categories)
            lines = [
                f"📊 <b>TeleKeep Library</b>: {stats['total_count']} items "
                f"({stats.get('video_count', 0)} videos, {stats.get('image_count', 0)} pictures · {format_bytes(stats['total_bytes'])})",
                f"⭐ Favorites: {stats['favorites_count']}",
                "",
            ]
            for cat, info in stats["categories"].items():
                lines.append(
                    f"• {category_label(cat)}: <b>{info['count']}</b> ({format_bytes(info['bytes'])})"
                )
            await self._send_text(session, chat_id, "\n".join(lines))
            return

        await self._send_text(session, chat_id, "Unknown command. Send /help for available commands.")

    async def _handle_telegram_media(
        self,
        session: aiohttp.ClientSession,
        *,
        chat_id: int,
        reply_to: int,
        media_info: dict[str, Any],
        caption: str,
        category: str,
        source_chat: str,
    ) -> None:
        unique_id = media_info.get("file_unique_id", "")
        existing = await asyncio.to_thread(self.db.get_by_telegram_unique_id, unique_id)
        if existing:
            await self._send_text(
                session,
                chat_id,
                self.format_video_caption(existing, prefix="Already in your library!"),
                reply_to=reply_to,
                reply_markup=self.build_video_keyboard(existing),
            )
            return

        media_type = media_info.get("_media_type", "video")
        kind_noun = "picture" if media_type == "image" else "video"
        default_ext = media_info.get("_default_ext", ".jpg" if media_type == "image" else ".mp4")

        file_size = int(media_info.get("file_size") or 0)
        if self.is_standard_api and file_size > MAX_STANDARD_BOT_FILE_BYTES:
            await self._send_text(
                session,
                chat_id,
                f"⚠️ This {kind_noun} is <b>{format_bytes(file_size)}</b>, which exceeds Telegram's "
                f"standard Bot API limit of <b>20 MB</b>.\n\n"
                f"You can still save it by:\n"
                f"1. Saving it in Telegram Desktop and dropping it into <code>{_html_escape(str(self.config.media_dir / category))}</code> (then click Rescan in the Web Gallery), or\n"
                f"2. Configuring a local Telegram Bot API server in Settings for up to 2 GB downloads.",
                reply_to=reply_to,
            )
            return

        status_msg = await self._send_text(
            session,
            chat_id,
            f"⬇️ Downloading {kind_noun} ({format_bytes(file_size) if file_size else 'checking size'})...",
            reply_to=reply_to,
        )
        status_msg_id = status_msg.get("message_id")

        tmp_dir = self.config.internal_dir / "tmp" / uuid.uuid4().hex[:10]
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            file_meta = await self._api_call(
                session, "getFile", {"file_id": media_info["file_id"]}, timeout_seconds=60
            )
            tg_file_path = file_meta.get("file_path", "")
            orig_name = media_info.get("file_name") or Path(tg_file_path).name or f"{kind_noun}{default_ext}"
            ext = Path(orig_name).suffix.lower()
            if ext not in MEDIA_EXTENSIONS:
                ext = default_ext
            local_tmp = tmp_dir / f"download{ext}"

            local_candidate = Path(tg_file_path)
            if not self.is_standard_api and local_candidate.is_file():
                await asyncio.to_thread(shutil.copy2, str(local_candidate), str(local_tmp))
            else:
                dl_url = self._file_url(tg_file_path)
                timeout = aiohttp.ClientTimeout(total=300)
                async with session.get(dl_url, timeout=timeout) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"Download failed with HTTP {resp.status}")
                    with local_tmp.open("wb") as out_f:
                        async for chunk in resp.content.iter_chunked(65536):
                            out_f.write(chunk)

            title = _derive_title(caption, orig_name, source_chat, media_type=media_type)
            saved = await self.media.ingest_file(
                local_tmp,
                title=title,
                category=category,
                media_type=media_type,
                source_type="telegram_photo" if media_type == "image" else "telegram_video",
                source_chat=source_chat,
                telegram_file_unique_id=unique_id,
                notes=caption,
                move_source=True,
            )
            self.status.processed_count += 1
            await self._update_or_send(
                session,
                chat_id=chat_id,
                message_id=status_msg_id,
                text=self.format_video_caption(saved),
                reply_markup=self.build_video_keyboard(saved),
            )
        except TelegramApiError as exc:
            err_msg = exc.description
            if "file is too big" in err_msg.lower():
                err_msg = (
                    "Telegram's standard Bot API limits bot downloads to 20 MB. "
                    "Drop this file into your TeleKeep folder manually or connect a local Bot API server in Settings."
                )
            await self._update_or_send(
                session,
                chat_id=chat_id,
                message_id=status_msg_id,
                text=f"❌ {_html_escape(err_msg)}",
            )
        except Exception as exc:
            await self._update_or_send(
                session,
                chat_id=chat_id,
                message_id=status_msg_id,
                text=f"❌ Download failed: {_html_escape(str(exc))}",
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def _handle_url_download(
        self,
        session: aiohttp.ClientSession,
        *,
        chat_id: int,
        reply_to: int,
        url: str,
        category: str,
        source_chat: str,
    ) -> None:
        status_msg = await self._send_text(
            session,
            chat_id,
            "⬇️ Downloading video from link...",
            reply_to=reply_to,
        )
        status_msg_id = status_msg.get("message_id")
        try:
            saved = await self.media.download_url(
                url,
                category=category,
                source_type="telegram_link",
                source_chat=source_chat,
            )
            self.status.processed_count += 1
            await self._update_or_send(
                session,
                chat_id=chat_id,
                message_id=status_msg_id,
                text=self.format_video_caption(saved),
                reply_markup=self.build_video_keyboard(saved),
            )
        except Exception as exc:
            hint = ""
            if "t.me/" in url.lower():
                hint = "\n\n💡 Tip: Instead of pasting a <code>t.me</code> link, forward the video message directly to me!"
            await self._update_or_send(
                session,
                chat_id=chat_id,
                message_id=status_msg_id,
                text=f"❌ Could not download link: {_html_escape(str(exc))}{hint}",
            )

    async def _send_text(
        self,
        session: aiohttp.ClientSession,
        chat_id: int,
        text: str,
        *,
        reply_to: int | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_to is not None:
            payload["reply_to_message_id"] = reply_to
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._api_call(session, "sendMessage", payload)

    async def _update_or_send(
        self,
        session: aiohttp.ClientSession,
        *,
        chat_id: int,
        message_id: int | None,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        if message_id is not None:
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if reply_markup is not None:
                payload["reply_markup"] = reply_markup
            try:
                await self._api_call(session, "editMessageText", payload)
                return
            except TelegramApiError:
                pass
        await self._send_text(session, chat_id, text, reply_markup=reply_markup)


def _html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _extract_forward_source(message: dict[str, Any]) -> str:
    origin = message.get("forward_origin") or {}
    if origin.get("type") == "channel":
        return (origin.get("chat") or {}).get("title", "")
    if origin.get("type") == "user":
        u = origin.get("sender_user") or {}
        return " ".join(x for x in [u.get("first_name"), u.get("last_name")] if x)
    if origin.get("type") == "hidden_user":
        return origin.get("sender_user_name", "")
    fwd_chat = message.get("forward_from_chat") or {}
    if fwd_chat.get("title"):
        return fwd_chat["title"]
    fwd_user = message.get("forward_from") or {}
    if fwd_user.get("first_name"):
        return fwd_user["first_name"]
    return ""


def _extract_telegram_media(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("video"):
        return {**message["video"], "_media_type": "video", "_default_ext": ".mp4"}
    if message.get("animation"):
        return {**message["animation"], "_media_type": "video", "_default_ext": ".mp4"}
    if message.get("video_note"):
        return {**message["video_note"], "_media_type": "video", "_default_ext": ".mp4"}
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        best_photo = max(photos, key=lambda p: (p.get("file_size") or 0, p.get("width") or 0))
        return {**best_photo, "_media_type": "image", "_default_ext": ".jpg"}
    doc = message.get("document")
    if doc:
        mime = (doc.get("mime_type") or "").lower()
        fname = (doc.get("file_name") or "").lower()
        suffix = Path(fname).suffix
        if mime.startswith("video/") or suffix in VIDEO_EXTENSIONS:
            return {**doc, "_media_type": "video", "_default_ext": suffix or ".mp4"}
        if mime.startswith("image/") or suffix in IMAGE_EXTENSIONS:
            ext = suffix if suffix in IMAGE_EXTENSIONS else _ext_from_image_mime(mime)
            return {**doc, "_media_type": "image", "_default_ext": ext}
    return None


def _ext_from_image_mime(mime: str) -> str:
    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
    }
    return mapping.get(mime, ".jpg")


def _derive_title(
    caption: str, orig_name: str, source_chat: str, media_type: str = "video"
) -> str:
    if caption:
        clean_lines = [line.strip() for line in caption.splitlines() if line.strip()]
        if clean_lines:
            first = HASHTAG_RE.sub("", clean_lines[0]).strip()
            if first:
                return first[:120]
    stem = Path(orig_name).stem.replace("_", " ").strip()
    generic_prefixes = ("video", "photo", "file ", "image")
    if (
        stem
        and not stem.lower().startswith(generic_prefixes)
        and not stem.isdigit()
    ):
        return stem[:120]
    noun = "photo" if media_type == "image" else "video"
    if source_chat:
        return f"{source_chat} {noun}"[:120]
    return "Telegram Photo" if media_type == "image" else (stem or "Telegram Video")
