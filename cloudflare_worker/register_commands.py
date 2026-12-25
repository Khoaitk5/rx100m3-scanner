"""Register /help, /start, /stop, /status slash commands for a Discord App (guild-scoped for instant update)."""

from __future__ import annotations

import os
import sys

import httpx
from dotenv import load_dotenv

COMMANDS = [
    {
        "name": "help",
        "description": "Xem hướng dẫn sử dụng bot săn máy ảnh RX100M3",
    },
    {
        "name": "start",
        "description": "Bật lịch quét tự động mỗi 5 tiếng và chạy quét ngay",
    },
    {
        "name": "stop",
        "description": "Tạm dừng lịch quét tự động",
    },
    {
        "name": "status",
        "description": "Xem trạng thái bật/tắt của hệ thống quét",
    },
    {
        "name": "reset",
        "description": "Xóa sạch lịch sử seen_items.json để quét lại đầy đủ như mới",
        "options": [
            {
                "name": "scan_now",
                "description": "Chạy quét lại ngay lập tức sau khi reset?",
                "type": 5,
                "required": False,
            }
        ],
    },
    {
        "name": "clear",
        "description": "Dọn sạch tin nhắn trong kênh chat hiện tại",
        "default_member_permissions": "8192",
        "options": [
            {
                "name": "amount",
                "description": "Số tin nhắn gần nhất muốn xóa (mặc định 100, tối đa 100)",
                "type": 4,
                "min_value": 1,
                "max_value": 100,
                "required": False,
            }
        ],
    },
]


def main() -> int:
    load_dotenv()
    app_id = os.getenv("DISCORD_APP_ID", "").strip()
    bot_token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()

    if not app_id or not bot_token:
        print("Thiếu DISCORD_APP_ID hoặc DISCORD_BOT_TOKEN trong .env!", file=sys.stderr)
        return 1

    if guild_id:
        url = f"https://discord.com/api/v10/applications/{app_id}/guilds/{guild_id}/commands"
    else:
        url = f"https://discord.com/api/v10/applications/{app_id}/commands"

    resp = httpx.put(
        url,
        headers={"Authorization": f"Bot {bot_token}"},
        json=COMMANDS,
        timeout=15.0,
    )
    if resp.is_success:
        print(f"Đã đăng ký thành công {len(COMMANDS)} lệnh: /help, /start, /stop, /status")
        return 0

    print(f"Lỗi HTTP {resp.status_code}: {resp.text}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
