from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from telekeep.config import AppConfig, load_config, sanitize_category_name
from telekeep.db import VideoDatabase
from telekeep.media import MediaManager, resolve_safe_path


def make_sample_mp4(target: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=320x240:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    return proc.returncode == 0 and target.is_file()


class ConfigAndDbTests(unittest.TestCase):
    def test_sanitize_category_name(self) -> None:
        self.assertEqual(sanitize_category_name("  Nature & Walks! "), "Nature Walks")
        self.assertEqual(sanitize_category_name("Health-2026"), "Health-2026")
        with self.assertRaises(ValueError):
            sanitize_category_name("../etc")
        with self.assertRaises(ValueError):
            sanitize_category_name("...")

    def test_resolve_safe_path_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "media"
            base.mkdir()
            safe = resolve_safe_path(base, "Nature/clip.mp4")
            self.assertTrue(str(safe).startswith(str(base.resolve())))
            with self.assertRaises(ValueError):
                resolve_safe_path(base, "../../etc/passwd")

    def test_config_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                bot_token="123456:ABCDEF",
                allowed_user_ids=[42, 99],
                media_dir=root / "media",
                config_file=root / "config.json",
            )
            cfg.ensure_directories()
            cfg.save()

            loaded = load_config(config_file=root / "config.json")
            self.assertEqual(loaded.bot_token, "123456:ABCDEF")
            self.assertEqual(loaded.allowed_user_ids, [42, 99])
            self.assertIn("Nature", loaded.categories)
            self.assertIn("Health", loaded.categories)
            self.assertTrue((root / "media" / "Nature").is_dir())


class MediaAndDbAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_ingest_move_sync_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                media_dir=root / "media",
                config_file=root / "config.json",
            )
            cfg.ensure_directories()
            db = VideoDatabase(cfg.db_path)
            media = MediaManager(cfg, db)

            sample = root / "forest_walk.mp4"
            created = make_sample_mp4(sample)
            if not created:
                sample.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)

            video = await media.ingest_file(
                sample,
                title="Morning Forest Walk",
                category="Inbox",
                source_type="telegram_video",
                telegram_file_unique_id="uniq_1",
                move_source=True,
            )
            self.assertFalse(sample.exists())
            self.assertEqual(video["category"], "Inbox")
            self.assertTrue((cfg.media_dir / video["rel_path"]).is_file())
            if created:
                self.assertTrue(video["thumb_rel_path"])
                self.assertTrue((cfg.thumbnails_dir / video["thumb_rel_path"]).is_file())

            # Move from Inbox -> Nature
            moved = await media.move_video_category(video["id"], "Nature")
            assert moved is not None
            self.assertEqual(moved["category"], "Nature")
            self.assertTrue(moved["rel_path"].startswith("Nature/"))
            self.assertTrue((cfg.media_dir / moved["rel_path"]).is_file())

            # Duplicate lookup by telegram_file_unique_id
            dup = db.get_by_telegram_unique_id("uniq_1")
            self.assertIsNotNone(dup)
            self.assertEqual(dup["id"], video["id"])

            # Drop another file directly into Health folder and sync
            manual_file = cfg.media_dir / "Health" / "breathing_guide.mp4"
            manual_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512)
            sync_res = await media.sync_folders()
            self.assertEqual(sync_res["added"], 1)

            health_list = db.list_videos(category="Health")
            self.assertEqual(len(health_list), 1)
            self.assertEqual(health_list[0]["title"], "breathing guide")

            # Delete video removes DB record and file
            ok = await media.delete_video(video["id"])
            self.assertTrue(ok)
            self.assertIsNone(db.get_video(video["id"]))
            self.assertFalse((cfg.media_dir / moved["rel_path"]).exists())

    async def test_image_ingest_and_folder_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = AppConfig(
                media_dir=root / "media",
                config_file=root / "config.json",
            )
            cfg.ensure_directories()
            db = VideoDatabase(cfg.db_path)
            media = MediaManager(cfg, db)

            img_path = root / "mountain_sunrise.jpg"
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=orange:s=320x240",
                        "-frames:v",
                        "1",
                        str(img_path),
                    ],
                    capture_output=True,
                    timeout=15,
                    check=True,
                )
            else:
                img_path.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 128)

            saved = await media.ingest_file(
                img_path,
                title="Mountain Sunrise",
                category="Nature",
                source_type="telegram_photo",
                move_source=True,
            )
            self.assertEqual(saved["media_type"], "image")
            self.assertTrue(saved["rel_path"].endswith(".jpg"))
            self.assertIsNone(saved["duration"])

            # Drop another image into Health and rescan
            (cfg.media_dir / "Health" / "meal_prep.png").write_bytes(
                b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
            )
            sync_res = await media.sync_folders()
            self.assertEqual(sync_res["added"], 1)

            images = db.list_videos(media_type="image")
            self.assertEqual(len(images), 2)
            stats = db.stats(cfg.categories)
            self.assertEqual(stats["image_count"], 2)
            self.assertEqual(stats["video_count"], 0)
