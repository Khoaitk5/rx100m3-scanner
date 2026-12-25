"""Interactive Discord Bot supporting /help, /start, /stop (and !help, !start, !stop)."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import Settings, load_settings
from main import ScanSummary, execute_scan

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("bot")


class CameraScannerBot(commands.Bot):
    """Discord Bot that manages scheduled 5-hour scans with help, start, and stop commands."""

    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,  # Replace built-in !help with custom Vietnamese help
        )
        self.settings = settings
        self.is_running_scanner: bool = False
        self.last_scan_at: Optional[datetime] = None
        self.last_summary: Optional[ScanSummary] = None
        self._scan_lock = asyncio.Lock()

        # Configure interval from settings (default 5 hours)
        self.scheduled_scan.change_interval(hours=settings.scan_interval_hours)

    async def setup_hook(self) -> None:
        if self.settings.discord_guild_id:
            guild = discord.Object(id=self.settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info(
                "Đã đồng bộ Slash Commands (/help, /start, /stop, /status) cho server %s.",
                self.settings.discord_guild_id,
            )
        else:
            await self.tree.sync()
            logger.info("Đã đồng bộ Slash Commands toàn cục.")

    async def on_ready(self) -> None:
        logger.info("Bot đã đăng nhập: %s (ID: %s)", self.user, self.user.id if self.user else "?")
        if self.settings.scanner_enabled and not self.scheduled_scan.is_running():
            self.is_running_scanner = True
            self.scheduled_scan.start()
            logger.info(
                "Đã tự động bật chu kỳ quét mỗi %d tiếng.",
                self.settings.scan_interval_hours,
            )

    @tasks.loop(hours=5)
    async def scheduled_scan(self) -> None:
        if not self.is_running_scanner:
            return
        await self.run_scan_cycle(triggered_by="auto")

    @scheduled_scan.before_loop
    async def before_scheduled_scan(self) -> None:
        await self.wait_until_ready()

    async def run_scan_cycle(self, triggered_by: str = "manual") -> Optional[ScanSummary]:
        """Run one scan cycle in a background thread without blocking Discord."""
        if self._scan_lock.locked():
            logger.info("Đợt quét khác đang chạy, bỏ qua yêu cầu (%s).", triggered_by)
            return None

        async with self._scan_lock:
            logger.info("Bắt đầu quét (nguồn kích hoạt: %s)...", triggered_by)
            summary = await asyncio.to_thread(execute_scan, self.settings, True)
            self.last_scan_at = datetime.now(timezone.utc)
            self.last_summary = summary
            return summary

    def build_help_embed(self) -> discord.Embed:
        status_text = (
            f"🟢 Đang chạy (mỗi {self.settings.scan_interval_hours} tiếng)"
            if self.is_running_scanner
            else "🔴 Đang tạm dừng"
        )
        embed = discord.Embed(
            title="📷 Hướng dẫn Bot Săn Máy Ảnh Sony RX100M3",
            description=(
                "Bot tự động quét **Mercari Japan** & **Yahoo Auctions Japan**, "
                "lọc bỏ phụ kiện rời, gắn nhãn Junk/Bình thường và quy đổi giá JPY → VND."
            ),
            color=0x3498DB,
        )
        embed.add_field(
            name="📌 Các lệnh hỗ trợ (Slash `/` hoặc `!`)",
            value=(
                "• `/help` hoặc `!help` — Xem hướng dẫn và cấu hình hiện tại\n"
                "• `/start` hoặc `!start` — Bật quét tự động mỗi 5 tiếng & quét ngay 1 lượt\n"
                "• `/stop` hoặc `!stop` — Tạm dừng lịch quét tự động\n"
                "• `/status` hoặc `!status` — Xem trạng thái & kết quả đợt quét gần nhất\n"
                "• `/reset` hoặc `!reset` — Xóa sạch lịch sử `seen_items.json` để quét lại đầy đủ như mới\n"
                "• `/clear` hoặc `!clear` — Dọn sạch tin nhắn trong kênh chat hiện tại"
            ),
            inline=False,
        )
        embed.add_field(name="⚙️ Trạng thái", value=status_text, inline=True)
        embed.add_field(
            name="💰 Giá tối đa",
            value=f"{self.settings.max_price_vnd:,} ₫",
            inline=True,
        )
        embed.add_field(
            name="🔍 Ẩn hàng Junk",
            value="Có" if self.settings.hide_junk else "Không (gắn nhãn cam)",
            inline=True,
        )
        embed.add_field(
            name="🏷️ Từ khóa đang quét",
            value=", ".join(f"`{kw}`" for kw in self.settings.keywords),
            inline=False,
        )
        if self.settings.discord_channel_id:
            embed.add_field(
                name="📢 Kênh nhận thông báo",
                value=f"<#{self.settings.discord_channel_id}>",
                inline=True,
            )
        embed.set_footer(text="RX100M3 Auto Scanner • Mercari JP & Yahoo Auctions JP")
        return embed

    def build_status_embed(self) -> discord.Embed:
        status_text = (
            f"🟢 Đang BẬT (mỗi {self.settings.scan_interval_hours} tiếng)"
            if self.is_running_scanner
            else "🔴 Đang TẮT (gõ `/start` hoặc `!start` để bật lại)"
        )
        color = 0x2ECC71 if self.is_running_scanner else 0xE74C3C
        embed = discord.Embed(title="📊 Trạng thái Scanner", color=color)
        embed.add_field(name="Trạng thái", value=status_text, inline=False)
        if self.last_scan_at and self.last_summary:
            ts = int(self.last_scan_at.timestamp())
            s = self.last_summary
            embed.add_field(
                name="Lần quét gần nhất",
                value=(
                    f"<t:{ts}:R> (<t:{ts}:f>)\n"
                    f"• Thu thập: **{s.total_scraped}** tin | Đạt lọc: **{s.total_filtered}** tin | Đã báo: **{s.total_notified}** tin\n"
                    f"• Tỷ giá: `1 JPY = {s.exchange_rate:.2f} VND` ({s.exchange_source})"
                ),
                inline=False,
            )
        else:
            embed.add_field(
                name="Lần quét gần nhất",
                value="Chưa có đợt quét nào trong phiên chạy này.",
                inline=False,
            )
        return embed

    async def handle_start(self) -> tuple[discord.Embed, bool]:
        """Start the periodic scanner and report whether an immediate scan should run."""
        already_running = self.is_running_scanner
        self.is_running_scanner = True
        if not self.scheduled_scan.is_running():
            self.scheduled_scan.start()

        if self._scan_lock.locked():
            embed = discord.Embed(
                title="⏳ Scanner đang quét rồi!",
                description=(
                    f"Lịch quét tự động mỗi **{self.settings.scan_interval_hours} tiếng** đang bật "
                    "và một đợt quét đang chạy ngay lúc này."
                ),
                color=0xF1C40F,
            )
            return embed, False

        title = "▶️ Đã bật & đang quét ngay!" if not already_running else "🔄 Đang chạy quét ngay!"
        embed = discord.Embed(
            title=title,
            description=(
                f"• Chu kỳ tự động: **mỗi {self.settings.scan_interval_hours} tiếng**\n"
                f"• Từ khóa: {', '.join(f'`{k}`' for k in self.settings.keywords)}\n"
                f"• Ngưỡng giá: **≤ {self.settings.max_price_vnd:,} ₫**\n\n"
                "Đang tiến hành quét **Mercari Japan** & **Yahoo Auctions Japan**... "
                "Nếu có tin mới hoặc giảm giá ≥ 5%, bot sẽ gửi ngay vào kênh!"
            ),
            color=0x2ECC71,
        )
        return embed, True

    async def handle_stop(self) -> discord.Embed:
        """Stop the periodic scanner."""
        was_running = self.is_running_scanner
        self.is_running_scanner = False
        if self.scheduled_scan.is_running():
            self.scheduled_scan.cancel()

        if was_running:
            return discord.Embed(
                title="⏹️ Đã dừng quét tự động",
                description=(
                    "Hệ thống đã tạm dừng lịch quét Mercari & Yahoo Auctions.\n"
                    "Gõ `/start` hoặc `!start` bất cứ lúc nào để bật lại."
                ),
                color=0xE74C3C,
            )
        return discord.Embed(
            title="ℹ️ Scanner vốn đang tạm dừng",
            description="Gõ `/start` hoặc `!start` để bật quét tự động.",
            color=0x95A5A6,
        )


def create_bot(settings: Settings) -> CameraScannerBot:
    bot = CameraScannerBot(settings)

    async def _run_and_report(send_followup) -> None:
        summary = await bot.run_scan_cycle(triggered_by="command:/start")
        if summary is None:
            return
        if summary.total_notified > 0:
            msg = (
                f"✅ Quét xong! Đã gửi **{summary.total_notified}** tin mới/giảm giá "
                f"(tỷ giá `1 JPY = {summary.exchange_rate:.2f} VND`)."
            )
        else:
            msg = (
                f"✅ Quét xong (đã kiểm tra **{summary.total_scraped}** tin, đạt lọc **{summary.total_filtered}** tin). "
                "Hiện chưa có tin mới hoặc tin giảm giá ≥ 5% nào."
            )
        await send_followup(msg)

    # ---------- Slash Commands (/help, /start, /stop, /status) ----------
    @bot.tree.command(name="help", description="Xem hướng dẫn sử dụng và cấu hình quét máy ảnh")
    async def slash_help(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=bot.build_help_embed())

    @bot.tree.command(name="start", description="Bật quét tự động mỗi 5 tiếng và chạy quét ngay")
    async def slash_start(interaction: discord.Interaction) -> None:
        embed, should_scan = await bot.handle_start()
        await interaction.response.send_message(embed=embed)
        if should_scan:
            asyncio.create_task(
                _run_and_report(lambda text: interaction.followup.send(text))
            )

    @bot.tree.command(name="stop", description="Tạm dừng lịch quét tự động")
    async def slash_stop(interaction: discord.Interaction) -> None:
        embed = await bot.handle_stop()
        await interaction.response.send_message(embed=embed)

    @bot.tree.command(name="status", description="Xem trạng thái bật/tắt và lần quét gần nhất")
    async def slash_status(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=bot.build_status_embed())

    @bot.tree.command(name="reset", description="Xóa sạch lịch sử seen_items.json để quét lại đầy đủ như mới")
    @app_commands.describe(scan_now="Chạy quét lại ngay lập tức sau khi reset?")
    async def slash_reset(interaction: discord.Interaction, scan_now: bool = False) -> None:
        bot.settings.seen_items_path.parent.mkdir(parents=True, exist_ok=True)
        bot.settings.seen_items_path.write_text("{}\n", encoding="utf-8")
        embed = discord.Embed(
            title="🔄 Đã reset sạch dữ liệu theo dõi!",
            description=(
                "Đã đặt lại `data/seen_items.json` về rỗng (`{}`). "
                + (
                    "Đang chạy quét lại đầy đủ ngay bây giờ..."
                    if scan_now
                    else "Lần quét tiếp theo hoặc khi gõ `/start` sẽ báo lại đầy đủ như mới!"
                )
            ),
            color=0x3498DB,
        )
        await interaction.response.send_message(embed=embed)
        if scan_now:
            asyncio.create_task(
                _run_and_report(lambda text: interaction.followup.send(text))
            )

    @bot.tree.command(name="clear", description="Dọn sạch tin nhắn trong kênh chat hiện tại")
    @app_commands.describe(amount="Số tin nhắn gần nhất muốn xóa (mặc định 100)")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def slash_clear(interaction: discord.Interaction, amount: int = 100) -> None:
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Lệnh này chỉ dùng trong kênh text.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=max(1, min(amount, 100)))
        await interaction.followup.send(
            f"🧹 Đã dọn sạch **{len(deleted)}** tin nhắn trong kênh này!",
            ephemeral=True,
        )

    # ---------- Prefix Commands (!help, !start, !stop, !status, !reset, !clear) ----------
    @bot.command(name="help")
    async def prefix_help(ctx: commands.Context) -> None:
        await ctx.send(embed=bot.build_help_embed())

    @bot.command(name="start")
    async def prefix_start(ctx: commands.Context) -> None:
        embed, should_scan = await bot.handle_start()
        await ctx.send(embed=embed)
        if should_scan:
            asyncio.create_task(_run_and_report(ctx.send))

    @bot.command(name="stop")
    async def prefix_stop(ctx: commands.Context) -> None:
        embed = await bot.handle_stop()
        await ctx.send(embed=embed)

    @bot.command(name="status")
    async def prefix_status(ctx: commands.Context) -> None:
        await ctx.send(embed=bot.build_status_embed())

    @bot.command(name="reset")
    async def prefix_reset(ctx: commands.Context) -> None:
        bot.settings.seen_items_path.parent.mkdir(parents=True, exist_ok=True)
        bot.settings.seen_items_path.write_text("{}\n", encoding="utf-8")
        await ctx.send(
            embed=discord.Embed(
                title="🔄 Đã reset sạch dữ liệu theo dõi!",
                description="Đã đặt lại `data/seen_items.json` về rỗng (`{}`). Gõ `!start` hoặc `/start` để quét lại đầy đủ như mới!",
                color=0x3498DB,
            )
        )

    @bot.command(name="clear")
    @commands.has_permissions(manage_messages=True)
    async def prefix_clear(ctx: commands.Context, amount: int = 100) -> None:
        if isinstance(ctx.channel, discord.TextChannel):
            deleted = await ctx.channel.purge(limit=max(1, min(amount, 100)) + 1)
            msg = await ctx.send(f"🧹 Đã dọn sạch **{max(0, len(deleted) - 1)}** tin nhắn!")
            await asyncio.sleep(4)
            await msg.delete()

    return bot


def main() -> int:
    settings = load_settings()
    if not settings.discord_bot_token:
        logger.error(
            "Thiếu DISCORD_BOT_TOKEN trong file .env hoặc biến môi trường! "
            "Hãy dán Bot Token từ Discord Developer Portal vào .env rồi chạy lại."
        )
        return 1

    bot = create_bot(settings)
    bot.run(settings.discord_bot_token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
