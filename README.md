# TeleKeep — Personal Telegram Media Saver & Local Gallery

TeleKeep lets you save videos and pictures from Telegram on your phone or desktop straight into organized folders on your Linux PC (`~/Videos/TeleKeep/Nature`, `Health`, `Inbox`, etc.), complete with a local Web Gallery to watch, view, search, and organize them.

## Features

- **Save from phone or desktop in two taps:** Forward any Telegram video, animation, video note, photo, or image file to your personal bot.
- **One-tap folder sorting:** Reply buttons in Telegram (`🌿 Nature`, `💚 Health`, `📥 Inbox`, `☆ Favorite`, `🗑️ Delete`) plus `#nature` / `#health` hashtag shortcuts and `/mode <Folder>` batch mode.
- **Video link downloads:** Forward video URLs (YouTube, Vimeo, Reels, etc.) and TeleKeep downloads them as MP4 via `yt-dlp`.
- **Local Web Gallery:** Stream videos, view pictures, filter by **All / Videos / Pictures**, search, add notes, favorite items, upload local files, or create and delete folders (deleting a folder safely moves its items back to `Inbox`).
- **Background mode:** Run `./telekeep-ctl.sh start` so TeleKeep keeps running after you close your terminal.

## Requirements

- Linux / Python 3.11+
- `aiohttp` (`pip install -r requirements.txt`)
- `ffmpeg` / `ffprobe` (for thumbnails and media metadata)
- `yt-dlp` (optional, for downloading video links)

## Quick Start

1. **Start TeleKeep in the background (keeps running if you close the terminal):**
   ```bash
   ./telekeep-ctl.sh start
   ```
   Useful commands:
   - `./telekeep-ctl.sh status` — check if it's running
   - `./telekeep-ctl.sh stop` — stop the background process
   - `./telekeep-ctl.sh restart` — restart after updates
   - `./telekeep-ctl.sh logs` — view live logs
   - `./start.sh` — run in the foreground instead (stops when you close the terminal)

   Then open **http://127.0.0.1:8765** in your browser.

2. **Connect your personal Telegram bot (2 minutes):**
   - Open Telegram and message **`@BotFather`**.
   - Send `/newbot`, choose a name & username, and copy the Bot Token.
   - In TeleKeep's Web Gallery, click **Setup & Bot**, paste the token, and click **Save & Connect Bot**.
   - Open your new bot in Telegram, press **Start**, and send `/lockme` so only your Telegram account can save media to your PC.

3. **Save videos and pictures from anywhere:**
   - **Forward any video or picture** from a channel or chat to your bot -> it saves immediately and gives you one-tap folder buttons.
   - **Use hashtags** like `#nature` or `#health` in the caption/comment, or send `/mode Nature` to auto-file everything into `Nature`.
   - **Manage folders** in the Web Gallery sidebar (`+` to create, `✕` to delete) or in Telegram with `/newcat <name>` and `/delcat <name>`.

## Folder Structure

By default, saved media lives in `~/Videos/TeleKeep/`:
- `~/Videos/TeleKeep/Nature/`
- `~/Videos/TeleKeep/Health/`
- `~/Videos/TeleKeep/Inbox/`

If you move or copy video or image files into those folders manually from your Linux file manager, click **Rescan Folders** in the Web Gallery to index them.

## Note on Telegram's 20 MB Standard Bot Limit

Telegram's standard Bot API (`https://api.telegram.org`) allows bots to download files up to **20 MB**. For larger native Telegram videos:
- Save the file in Telegram Desktop into `~/Videos/TeleKeep/Nature` (or `Health`) and click **Rescan Folders**, or
- Run a local [`telegram-bot-api`](https://github.com/tdlib/telegram-bot-api) server and set its URL in **Setup & Bot** to unlock up to **2 GB** downloads.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
