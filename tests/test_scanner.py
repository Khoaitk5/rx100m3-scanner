"""Unit tests for filters, exchange rate, storage deduplication, embeds, and scrapers."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from exchange import fetch_jpy_to_vnd_rate, jpy_to_vnd
from filters import (
    LABEL_JUNK,
    LABEL_NORMAL,
    apply_detail_analysis,
    classify_condition,
    filter_and_enrich_listings,
    is_accessory,
    is_junk_text,
)
from models import Listing, ScraperBlockedError
from notifier import (
    COLOR_JUNK,
    COLOR_NORMAL,
    DiscordNotifier,
    build_listing_embed,
    build_watchlist_embed,
)
from scrapers.mercari import parse_mercari_api_items, parse_mercari_dom_items
from scrapers.yahoo import (
    format_remaining_seconds,
    parse_yahoo_detail_html,
    parse_yahoo_search_html,
)
from storage import SeenStorage


class TestFilters(unittest.TestCase):
    def test_accessory_blacklist_filters_standalone_accessories(self) -> None:
        accessories = [
            "SONY RX100M3 互換バッテリー NP-BX1",
            "RX100M3用 カメラケース カバー",
            "SONY DSC-RX100M3 ガラスフィルム 保護フィルム",
            "SONY RX100M3 液晶保護シート LCD プロテクター",
            "Sony RX100M3 Screen Protector Tempered Glass",
            "SONY VCT-SGR1 シューティンググリップ RX100M3対応",
            "SONY MPK-URX100A ハウジング RX100M3",
            "SONY DSC-RX100M3 元箱のみ",
            "Sony Cyber-shot DSC-RX100M3 元箱 マニュアル、カメラ無し",
            "SONY DSC-RX100M3 説明書",
            "SONY RX100M3 充電器 アダプター ケーブル",
            "SONY RX100M3 ネックストラップ",
            "【特価商品】TX2 TZ95 LX100M2 GH7 Panasonic II II III IV V VI VII RX100 A7SIII A7C ZV-1 ZV-E10 A6700",
            "【特価セール】NinoLite RM-VPR1 対応 リモートシャッター リモートコマンダー",
            "ソニー(SONY)デジタルカメラCyber-shotDSC-RX100M7/RX100M6/RX100M5/RX100M4/RX100M3/RX100",
            "ソニー SONY AC-UD10",
            "SONY VCT-SRG1",
            "ds-（まとめ）ケンコー・トキナー エキプロ Escorte ソニ- RX100V/IV/RX1RII用 KEN81705〔×2セット〕",
            "SONY RX100M3用 何かパーツ",
        ]
        for title in accessories:
            with self.subTest(title=title):
                self.assertTrue(is_accessory(title, keyword="rx100m3"))

    def test_camera_bodies_and_included_bonuses_are_kept(self) -> None:
        cameras = [
            "SONY Cyber-shot DSC-RX100M3 本体 動作確認済み",
            "SONY DSC-RX100M3 本体 バッテリー付き",
            "SONY DSC-RX100M3 本体 バッテリー 元箱 付き",
            "SONY DSC-RX100M3 バッテリー・充電器付き 美品",
            "SONY DSC-RX100M3 保護フィルム貼付済 説明書付属",
            "ソニー RX100M3 ジャンク 電源入らず",
        ]
        for title in cameras:
            with self.subTest(title=title):
                self.assertFalse(is_accessory(title))

    def test_lumix_tx1_tz100_zs100_matching_and_wrong_brand_exclusion(self) -> None:
        # Genuine Panasonic Lumix TX1 / TZ100 / ZS100 cameras -> KEPT
        self.assertFalse(
            is_accessory("Panasonic パナソニック LUMIX DMC-TX1 ブラック コンパクトデジタルカメラ", keyword="tx1")
        )
        self.assertFalse(
            is_accessory("Panasonic LUMIX DMC-TZ100 1型センサー", keyword="tx1")
        )
        self.assertFalse(
            is_accessory("Panasonic LUMIX DMC-ZS100 Digital Camera", keyword="tx1")
        )
        # Casio EX-ZS100 and Sony DSC-TX1 -> REJECTED!
        self.assertTrue(
            is_accessory("CASIO カシオ EXILIM EX-ZS100 ブラック", keyword="tx1")
        )
        self.assertTrue(
            is_accessory("SONY Cyber-shot DSC-TX1 デジカメ", keyword="tx1")
        )
        # Panasonic battery / TX1用 accessories -> REJECTED!
        self.assertTrue(
            is_accessory("DMW-BLG10 互換バッテリー LUMIX DMC-TX1対応", keyword="tx1")
        )
        self.assertTrue(
            is_accessory("Panasonic DMC-TX1用 保護シート", keyword="tx1")
        )
        self.assertTrue(
            is_accessory("TC112→Panasonic DMC-TX1 / DMCTX1 MC-GX7M", keyword="tx1")
        )

    def test_lumix_lx10_lx9_lx15_matching_and_lx100_exclusion(self) -> None:
        self.assertFalse(
            is_accessory("コンパクトデジタルカメラ Panasonic LUMIX DMC-LX9", keyword="lx10")
        )
        self.assertFalse(
            is_accessory("Panasonic LUMIX DMC-LX10 Digital Camera", keyword="lx10")
        )
        self.assertFalse(
            is_accessory("Panasonic LUMIX DMC-LX15 ブラック", keyword="lx10")
        )
        # Must NOT confuse LX100 / LX5 / LX7 with LX10/LX9!
        self.assertTrue(
            is_accessory("Panasonic LUMIX DMC-LX100 コンパクトデジタルカメラ", keyword="lx10")
        )
        self.assertTrue(
            is_accessory("Panasonic LUMIX DMC-LX5 ブラック", keyword="lx10")
        )
        self.assertTrue(
            is_accessory("DMW-BLH7 互換バッテリー DMC-LX9対応", keyword="lx10")
        )

    def test_description_junk_and_negation(self) -> None:
        # Negated defects -> NOT junk
        self.assertFalse(
            is_junk_text(
                "SONY DSC-RX100M3",
                description="動作確認済み。不具合はありません。破損なし。",
                official_condition="目立った傷や汚れなし",
            )
        )
        # Working camera with standard reseller legal disclaimer footer -> NOT junk
        self.assertFalse(
            is_junk_text(
                "SONY DSC-RX100M5A",
                description="本商品は動作確認済みで、正常に作動することを確認しております。動作未確認の商品についても、返品対応はいたしかねます。",
                official_condition="やや傷や汚れあり",
            )
        )
        self.assertFalse(
            is_junk_text(
                "SONY DSC-RX100M3 #1194",
                description="【動作】通電、シャッターOKでした。\n【入札についての注意事項】\n※不具合があってもそもそもジャンクの認識でお願いいたします。",
                official_condition="やや傷や汚れあり",
            )
        )
        # Truly defective description -> JUNK
        self.assertTrue(
            is_junk_text(
                "SONY DSC-RX100M3",
                description="電源が入りません。部品取り・ジャンク扱いでお願いします。",
                official_condition="やや傷や汚れあり",
            )
        )
        self.assertTrue(
            is_junk_text("SONY DSC-RX100M3", official_condition="USED80")
        )

    def test_detail_analysis_extracts_summary_and_filters_hidden_junk(self) -> None:
        good = Listing(
            "1",
            "yahoo",
            "SONY DSC-RX100M3",
            "https://page.auctions.yahoo.co.jp/jp/auction/1",
            28000,
            official_condition="目立った傷や汚れなし",
            description="【外観】美品です。\n【光学】レンズ綺麗です。\n【動作】動作確認済み、フラッシュOK。",
        )
        hidden_junk = Listing(
            "2",
            "yahoo",
            "SONY DSC-RX100M3",
            "https://page.auctions.yahoo.co.jp/jp/auction/2",
            20000,
            official_condition="やや傷や汚れあり",
            description="電源が入りません。部品取り・ジャンク扱いでお願いします。",
        )
        kept = apply_detail_analysis(
            [good, hidden_junk], hide_junk=True, translate_descriptions=False
        )
        self.assertEqual([x.item_id for x in kept], ["1"])
        self.assertIn("Đẹp", kept[0].condition_label)
        self.assertIn("Đã test hoạt động", kept[0].condition_summary)
        self.assertTrue(bool(kept[0].description_excerpt))

    def test_category_filtering(self) -> None:
        self.assertTrue(is_accessory("SONY RX100M3", category="カメラアクセサリー"))
        self.assertFalse(is_accessory("SONY RX100M3", category="コンパクトデジタルカメラ"))

    def test_junk_classification(self) -> None:
        self.assertEqual(classify_condition("RX100M3 ジャンク品"), (True, LABEL_JUNK))
        self.assertEqual(classify_condition("RX100M3 動作未確認 現状品"), (True, LABEL_JUNK))
        self.assertEqual(classify_condition("RX100M3 美品 動作確認済み"), (False, LABEL_NORMAL))

    def test_filter_and_enrich_respects_price_and_hide_junk(self) -> None:
        items = [
            Listing("1", "mercari", "SONY DSC-RX100M3 美品", "https://jp.mercari.com/item/1", 25000),
            Listing("2", "mercari", "SONY DSC-RX100M3 ジャンク", "https://jp.mercari.com/item/2", 12000),
            Listing("3", "mercari", "SONY DSC-RX100M3 高額", "https://jp.mercari.com/item/3", 45000),
            Listing("4", "mercari", "RX100M3用 ケース", "https://jp.mercari.com/item/4", 1500),
        ]
        # Rate = 161 -> 25000 JPY = 4,025,000 VND (<= 5M), 45000 JPY = 7,245,000 VND (> 5M)
        kept_all = filter_and_enrich_listings(items, 161.0, 5_000_000, hide_junk=False)
        self.assertEqual([x.item_id for x in kept_all], ["2", "1"])

        kept_no_junk = filter_and_enrich_listings(items, 161.0, 5_000_000, hide_junk=True)
        self.assertEqual([x.item_id for x in kept_no_junk], ["1"])
        self.assertEqual(kept_no_junk[0].price_vnd, jpy_to_vnd(25000, 161.0))


class TestExchange(unittest.TestCase):
    def test_fetch_rate_primary_success(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"rates": {"VND": 165.4}})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        res = fetch_jpy_to_vnd_rate(fallback_rate=161.0, client=client)
        self.assertFalse(res.is_fallback)
        self.assertAlmostEqual(res.rate, 165.4)

    def test_fetch_rate_fallback_on_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="Service Unavailable")

        client = httpx.Client(transport=httpx.MockTransport(handler))
        res = fetch_jpy_to_vnd_rate(fallback_rate=161.0, client=client)
        self.assertTrue(res.is_fallback)
        self.assertAlmostEqual(res.rate, 161.0)


class TestStorage(unittest.TestCase):
    def test_dedup_price_drop_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "seen_items.json"
            storage = SeenStorage(path)
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)

            # First scan: brand-new item
            item = Listing("m100", "mercari", "RX100M3", "https://jp.mercari.com/item/m100", 30000)
            to_notify = storage.evaluate_listings([item], exchange_rate=161.0, now=t0)
            self.assertEqual(len(to_notify), 1)
            self.assertFalse(to_notify[0].is_price_drop)
            storage.mark_notified(to_notify, now=t0)
            storage.save()

            # Reload and test 3% drop -> should NOT notify
            storage2 = SeenStorage(path)
            storage2.load()
            item_small_drop = Listing("m100", "mercari", "RX100M3", "https://jp.mercari.com/item/m100", 29100)
            self.assertEqual(
                storage2.evaluate_listings([item_small_drop], exchange_rate=161.0, now=t0 + timedelta(hours=5)),
                [],
            )

            # Test 6% drop -> SHOULD notify with old -> new price
            item_big_drop = Listing("m100", "mercari", "RX100M3", "https://jp.mercari.com/item/m100", 28200)
            notified_drop = storage2.evaluate_listings([item_big_drop], exchange_rate=161.0, now=t0 + timedelta(hours=10))
            self.assertEqual(len(notified_drop), 1)
            self.assertTrue(notified_drop[0].is_price_drop)
            self.assertEqual(notified_drop[0].previous_price_jpy, 30000)
            self.assertAlmostEqual(notified_drop[0].price_drop_pct, 6.0)

            # Prune records older than 30 days
            removed = storage2.prune_old(retention_days=30, now=t0 + timedelta(days=35))
            self.assertEqual(removed, 1)
            self.assertEqual(storage2.records, {})

    def test_closing_soon_re_alerts_once_under_12h(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "seen_items.json"
            storage = SeenStorage(path)
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            end_epoch = int((t0 + timedelta(hours=30)).timestamp())

            # First scan (30h left): notified as normal new item
            auction = Listing(
                "x999",
                "yahoo",
                "SONY DSC-RX100M3",
                "https://page.auctions.yahoo.co.jp/jp/auction/x999",
                25000,
                end_time_epoch=end_epoch,
            )
            first = storage.evaluate_listings([auction], 161.0, closing_soon_hours=12.0, now=t0)
            self.assertEqual(len(first), 1)
            self.assertFalse(first[0].is_closing_soon)
            storage.mark_notified(first, now=t0)

            # 10h later (20h left): NOT re-notified
            later_20h = storage.evaluate_listings(
                [auction], 161.0, closing_soon_hours=12.0, now=t0 + timedelta(hours=10)
            )
            self.assertEqual(later_20h, [])

            # 22h later (8h left <= 12h): MUST re-notify as IMPORTANT closing soon!
            later_8h = storage.evaluate_listings(
                [auction], 161.0, closing_soon_hours=12.0, now=t0 + timedelta(hours=22)
            )
            self.assertEqual(len(later_8h), 1)
            self.assertTrue(later_8h[0].is_closing_soon)
            storage.mark_notified(later_8h, now=t0 + timedelta(hours=22))

            # 27h later (3h left): already alerted for closing soon -> do NOT spam again
            later_3h = storage.evaluate_listings(
                [auction], 161.0, closing_soon_hours=12.0, now=t0 + timedelta(hours=27)
            )
            self.assertEqual(later_3h, [])

    def test_watchlist_tracks_bids_price_deltas_over_budget_and_ended(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "seen_items.json"
            storage = SeenStorage(path)
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            end_active = int((t0 + timedelta(hours=20)).timestamp())
            end_over = int((t0 + timedelta(hours=15)).timestamp())

            a1 = Listing(
                "y1", "yahoo", "RX100M3 Active", "https://page.auctions.yahoo.co.jp/jp/auction/y1",
                25000, bids=3, time_left="20 giờ", end_time_epoch=end_active, keyword="rx100m3",
            )
            a2 = Listing(
                "y2", "yahoo", "RX100M3 OverBudget", "https://page.auctions.yahoo.co.jp/jp/auction/y2",
                28000, bids=5, time_left="15 giờ", end_time_epoch=end_over, keyword="rx100m3",
            )
            storage.mark_notified([a1, a2], now=t0)

            # Next scan 5h later: y1 got +2 bids and +2000 JPY (still <= 5M VND); y2 jumped to 35000 (> 5M VND)
            t1 = t0 + timedelta(hours=5)
            live = {
                "yahoo:y1": Listing(
                    "y1", "yahoo", "RX100M3 Active", "https://page.auctions.yahoo.co.jp/jp/auction/y1",
                    27000, bids=5, time_left="15 giờ", end_time_epoch=end_active, keyword="rx100m3",
                ),
                "yahoo:y2": Listing(
                    "y2", "yahoo", "RX100M3 OverBudget", "https://page.auctions.yahoo.co.jp/jp/auction/y2",
                    35000, bids=10, time_left="10 giờ", end_time_epoch=end_over, keyword="rx100m3",
                ),
            }
            updates = storage.build_watchlist_updates(
                live_by_key=live,
                yahoo_detail_statuses={},
                exchange_rate=161.0,
                max_price_vnd=5_000_000,
                closing_soon_hours=12.0,
                now=t1,
            )
            by_id = {u.item_id: u for u in updates}
            self.assertEqual(by_id["y1"].status, "active")
            self.assertEqual(by_id["y1"].price_delta_jpy, 2000)
            self.assertEqual(by_id["y1"].bids_delta, 2)
            self.assertEqual(by_id["y2"].status, "over_budget")
            self.assertFalse(storage.records["yahoo:y2"]["tracking_active"])

            embed = build_watchlist_embed(updates, max_price_vnd=5_000_000, exchange_rate=161.0)
            self.assertIn("Vẫn đạt yêu cầu", embed["description"])
            self.assertIn("Vừa vượt ngưỡng", embed["description"])


class TestScrapersAndNotifier(unittest.TestCase):
    def test_yahoo_html_parser(self) -> None:
        sample_html = """
        <html><body>
          <ul class="Products__items">
            <li class="Product">
              <div class="Product__imageData"><img src="https://auctions.c.yimg.jp/img1.jpg" /></div>
              <a class="Product__titleLink"
                 href="https://page.auctions.yahoo.co.jp/jp/auction/x123456789"
                 data-auction-id="x123456789"
                 data-auction-title="SONY DSC-RX100M3 1円スタート"
                 data-auction-price="1"
                 data-auction-buynowprice="30000">SONY DSC-RX100M3 1円スタート</a>
              <div class="Product__price"><span class="Product__label">現在</span><span class="Product__priceValue">1円</span></div>
              <div class="Product__price"><span class="Product__label">即決</span><span class="Product__priceValue">30,000円</span></div>
              <span class="Product__postage">送料無料</span>
              <span class="Product__bid">3</span>
              <span class="Product__time">2日</span>
            </li>
          </ul>
        </body></html>
        """
        items = parse_yahoo_search_html(sample_html, keyword="rx100m3")
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it.item_id, "x123456789")
        self.assertEqual(it.price_jpy, 1)
        self.assertEqual(it.buyout_price_jpy, 30000)
        self.assertEqual(it.shipping_info, "送料無料")
        self.assertEqual(it.bids, 3)
        self.assertEqual(it.time_left, "2日")

    def test_yahoo_captcha_detection(self) -> None:
        captcha_html = "<html><title>文字認証</title><body>ロボットではないことを確認してください</body></html>"
        with self.assertRaises(ScraperBlockedError):
            parse_yahoo_search_html(captcha_html, keyword="rx100m3")

    def test_mercari_api_and_dom_parsers(self) -> None:
        api_items = [
            {
                "id": "m999888",
                "name": "SONY DSC-RX100M3 本体",
                "price": "26000",
                "status": "ITEM_STATUS_ON_SALE",
                "thumbnails": ["https://static.mercdn.net/thumb/m999888.jpg"],
                "shippingPayerId": "2",
            },
            {
                "id": "m777666",
                "name": "SOLD ITEM",
                "price": "20000",
                "status": "ITEM_STATUS_SOLD_OUT",
            },
        ]
        parsed = parse_mercari_api_items(api_items, keyword="rx100m3")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].item_id, "m999888")
        self.assertEqual(parsed[0].price_jpy, 26000)

        dom_items = [
            {
                "href": "/en/item/m111222",
                "title": "SONY RX100M3",
                "priceAttr": "24000",
                "priceText": "¥24,000",
                "text": "¥24,000\nSONY RX100M3",
                "sticker": "",
                "imgSrc": "https://static.mercdn.net/thumb/m111222.jpg",
            }
        ]
        dom_parsed, saw_foreign = parse_mercari_dom_items(dom_items, keyword="rx100m3")
        self.assertFalse(saw_foreign)
        self.assertEqual(len(dom_parsed), 1)
        self.assertEqual(dom_parsed[0].price_jpy, 24000)

    def test_discord_embed_and_batching(self) -> None:
        sent_payloads = []

        def handler(request: httpx.Request) -> httpx.Response:
            sent_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(204)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        notifier = DiscordNotifier(
            webhook_url="https://discord.com/api/webhooks/test/token",
            batch_size=5,
            batch_sleep_sec=0,
            client=client,
        )
        listings = [
            Listing(
                item_id=f"m{i}",
                source="mercari",
                title=f"SONY RX100M3 #{i}",
                url=f"https://jp.mercari.com/item/m{i}",
                price_jpy=25000,
                price_vnd=4025000,
                is_junk=(i % 2 == 1),
                condition_label=LABEL_JUNK if (i % 2 == 1) else LABEL_NORMAL,
            )
            for i in range(7)
        ]
        embed_normal = build_listing_embed(listings[0], 161.0)
        embed_junk = build_listing_embed(listings[1], 161.0)
        self.assertEqual(embed_normal["color"], COLOR_NORMAL)
        self.assertEqual(embed_junk["color"], COLOR_JUNK)

        sent = notifier.send_listings(listings, exchange_rate=161.0)
        self.assertEqual(len(sent), 7)
        self.assertEqual(len(sent_payloads), 2)
        self.assertEqual(len(sent_payloads[0]["embeds"]), 5)
        self.assertEqual(len(sent_payloads[1]["embeds"]), 2)


if __name__ == "__main__":
    unittest.main()
