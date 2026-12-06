from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from telekeep.bot import TelegramBotService, _extract_telegram_media
from telekeep.config import AppConfig
from telekeep.db import VideoDatabase
from telekeep.media import MediaManager
from telekeep.web import create_web_app
from tests.test_core import make_sample_mp4


class WebAndBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.cfg = AppConfig(
            bot_token="",
            media_dir=root / "media",
            config_file=root / "config.json",
        )
        self.cfg.ensure_directories()
        self.db = VideoDatabase(self.cfg.db_path)
        self.media = MediaManager(self.cfg, self.db)
        self.bot = TelegramBotService(self.cfg, self.db, self.media)
        self.app = create_web_app(self.cfg, self.db, self.media, self.bot)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self._tmp.cleanup()

    async def test_web_api_flow(self) -> None:
        resp = await self.client.get("/api/status")
        self.assertEqual(resp.status, 200)
        status_data = await resp.json()
        self.assertEqual(status_data["bot"]["state"], "unconfigured")
        self.assertIn("Nature", status_data["config"]["categories"])

        # Upload a real/mock video file via multipart
        sample = Path(self._tmp.name) / "ocean_waves.mp4"
        if not make_sample_mp4(sample):
            sample.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512)

        form = aiohttp.FormData()
        form.add_field("category", "Nature")
        form.add_field("title", "Ocean Waves")
        form.add_field(
            "file",
            sample.read_bytes(),
            filename="ocean_waves.mp4",
            content_type="video/mp4",
        )
        up_resp = await self.client.post("/api/videos/upload", data=form)
        self.assertEqual(up_resp.status, 201)
        video = (await up_resp.json())["video"]
        self.assertEqual(video["category"], "Nature")

        # List videos
        list_resp = await self.client.get("/api/videos?category=Nature")
        self.assertEqual(list_resp.status, 200)
        videos = (await list_resp.json())["videos"]
        self.assertEqual(len(videos), 1)

        # Stream with Range header
        stream_resp = await self.client.get(
            video["stream_url"], headers={"Range": "bytes=0-15"}
        )
        self.assertIn(stream_resp.status, (200, 206))

        # Patch video: move to Health, star favorite, update notes
        patch_resp = await self.client.patch(
            f"/api/videos/{video['id']}",
            json={"category": "Health", "favorite": True, "notes": "Great for sleep"},
        )
        self.assertEqual(patch_resp.status, 200)
        updated = (await patch_resp.json())["video"]
        self.assertEqual(updated["category"], "Health")
        self.assertTrue(updated["favorite"])
        self.assertEqual(updated["notes"], "Great for sleep")

        # Create custom category, move a video into it, then delete the category
        cat_resp = await self.client.post("/api/categories", json={"name": "Mindfulness"})
        self.assertEqual(cat_resp.status, 201)
        self.assertTrue((self.cfg.media_dir / "Mindfulness").is_dir())

        await self.client.patch(
            f"/api/videos/{video['id']}", json={"category": "Mindfulness"}
        )
        del_cat_resp = await self.client.delete("/api/categories/Mindfulness")
        self.assertEqual(del_cat_resp.status, 200)
        del_cat_data = await del_cat_resp.json()
        self.assertEqual(del_cat_data["moved_to_inbox"], 1)
        self.assertNotIn("Mindfulness", del_cat_data["categories"])

        # Inbox cannot be deleted
        inbox_del = await self.client.delete("/api/categories/Inbox")
        self.assertEqual(inbox_del.status, 400)

        # Upload an image via multipart and filter by media_type=image
        img_form = aiohttp.FormData()
        img_form.add_field("category", "Nature")
        img_form.add_field("title", "Forest Trail Photo")
        img_form.add_field(
            "file",
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
            filename="trail.png",
            content_type="image/png",
        )
        img_resp = await self.client.post("/api/videos/upload", data=img_form)
        self.assertEqual(img_resp.status, 201)
        img_item = (await img_resp.json())["video"]
        self.assertEqual(img_item["media_type"], "image")

        only_images = await self.client.get("/api/videos?media_type=image")
        self.assertEqual(only_images.status, 200)
        self.assertEqual(len((await only_images.json())["videos"]), 1)

        only_videos = await self.client.get("/api/videos?media_type=video")
        self.assertEqual(only_videos.status, 200)
        self.assertEqual(len((await only_videos.json())["videos"]), 1)

        # Delete video and image
        del_resp = await self.client.delete(f"/api/videos/{video['id']}")
        self.assertEqual(del_resp.status, 200)
        del_img_resp = await self.client.delete(f"/api/videos/{img_item['id']}")
        self.assertEqual(del_img_resp.status, 200)

    async def test_bot_commands_and_callbacks(self) -> None:
        self.cfg.bot_token = "999999:TEST_TOKEN"
        sent_calls: list[tuple[str, dict[str, Any]]] = []

        async def fake_api_call(
            _session: Any, method: str, payload: dict[str, Any] | None = None, **_kwargs: Any
        ) -> Any:
            sent_calls.append((method, payload or {}))
            return {"message_id": 77}

        self.bot._api_call = fake_api_call  # type: ignore[method-assign]

        async with aiohttp.ClientSession() as session:
            # /lockme locks to user 555
            await self.bot.handle_update(
                session,
                {
                    "update_id": 1,
                    "message": {
                        "message_id": 10,
                        "from": {"id": 555, "first_name": "Alex"},
                        "chat": {"id": 555},
                        "text": "/lockme",
                    },
                },
            )
            self.assertEqual(self.cfg.allowed_user_ids, [555])

            # Unauthorized user 999 gets rejected
            sent_calls.clear()
            await self.bot.handle_update(
                session,
                {
                    "update_id": 2,
                    "message": {
                        "message_id": 11,
                        "from": {"id": 999, "first_name": "Stranger"},
                        "chat": {"id": 999},
                        "text": "/stats",
                    },
                },
            )
            self.assertIn("private", sent_calls[0][1]["text"].lower())

            # Ingest a video and simulate inline button tap to move to Nature
            sample = Path(self._tmp.name) / "clip.mp4"
            sample.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 256)
            saved = await self.media.ingest_file(
                sample, title="Forest Rain", category="Inbox", move_source=True
            )

            sent_calls.clear()
            await self.bot.handle_update(
                session,
                {
                    "update_id": 3,
                    "callback_query": {
                        "id": "cb_1",
                        "from": {"id": 555},
                        "data": f"cat:{saved['id']}:Nature",
                        "message": {"message_id": 77, "chat": {"id": 555}},
                    },
                },
            )
            moved = self.db.get_video(saved["id"])
            assert moved is not None
            self.assertEqual(moved["category"], "Nature")
            methods = [m for m, _ in sent_calls]
            self.assertIn("answerCallbackQuery", methods)
            self.assertIn("editMessageText", methods)

            # Test standard Bot API >20 MB friendly guard
            sent_calls.clear()
            await self.bot.handle_update(
                session,
                {
                    "update_id": 4,
                    "message": {
                        "message_id": 12,
                        "from": {"id": 555},
                        "chat": {"id": 555},
                        "caption": "Big 4K Nature Doc #nature",
                        "video": {
                            "file_id": "big_file_id",
                            "file_unique_id": "big_uniq",
                            "file_size": 35 * 1024 * 1024,
                        },
                    },
                },
            )
            self.assertIn("20 MB", sent_calls[0][1]["text"])

            # Test photo & image document extraction picks highest resolution photo
            extracted_photo = _extract_telegram_media(
                {
                    "photo": [
                        {"file_id": "small", "file_size": 1000, "width": 90, "height": 90},
                        {"file_id": "large", "file_size": 50000, "width": 1280, "height": 960},
                    ]
                }
            )
            assert extracted_photo is not None
            self.assertEqual(extracted_photo["file_id"], "large")
            self.assertEqual(extracted_photo["_media_type"], "image")

            extracted_img_doc = _extract_telegram_media(
                {
                    "document": {
                        "file_id": "doc_img",
                        "mime_type": "image/webp",
                        "file_name": "herb_chart.webp",
                    }
                }
            )
            assert extracted_img_doc is not None
            self.assertEqual(extracted_img_doc["_media_type"], "image")
            self.assertEqual(extracted_img_doc["_default_ext"], ".webp")
