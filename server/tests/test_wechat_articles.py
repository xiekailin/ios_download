from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))


class WechatArticleParsingTests(unittest.TestCase):
    def test_public_index_parser_keeps_only_verified_wechat_article_links(self) -> None:
        from app.services.wechat_articles import parse_public_index_detail

        html = """
        <h2>[请辩]文章阅读导航</h2>
        <div id="article_content">
          <a href="https://mp.weixin.qq.com/s/one">第一篇</a>
          <a href="/go?url=aHR0cHM6Ly9tcC53ZWl4aW4ucXEuY29tL3MvdHdv&amp;__biz=MzI0MDg5ODA2NQ%3D%3D">第二篇</a>
          <a href="https://example.com/not-wechat">不可信</a>
        </div>
        """

        items = parse_public_index_detail(
            html, account_id="MzI0MDg5ODA2NQ==", account_name="请辩"
        )

        self.assertEqual([item.title for item in items], ["第一篇", "第二篇"])
        self.assertEqual(items[1].url, "https://mp.weixin.qq.com/s/two")
        self.assertTrue(all(item.source == "public_index" for item in items))

    def test_public_index_parser_rejects_wrong_account_and_mismatched_biz(self) -> None:
        from app.services.wechat_articles import parse_public_index_detail

        wrong_heading = '<h2>[别的号]文章阅读导航</h2><div id="article_content"><a href="https://mp.weixin.qq.com/s/one">文章</a></div>'
        wrong_biz = '<h2>[请辩]文章阅读导航</h2><div id="article_content"><a href="/go?url=aHR0cHM6Ly9tcC53ZWl4aW4ucXEuY29tL3MvdHdv&amp;__biz=wrong">文章</a></div>'

        self.assertEqual(parse_public_index_detail(wrong_heading, account_id="id", account_name="请辩"), [])
        self.assertEqual(parse_public_index_detail(wrong_biz, account_id="id", account_name="请辩"), [])

    def test_public_index_search_prefers_exact_account_result(self) -> None:
        from app.services.wechat_articles import parse_public_index_search

        html = """
        <a href="/detail/9.html"><h5>[请思请辩]文章阅读导航</h5></a>
        <a href="/detail/10.html"><h5>[请辩]文章阅读导航</h5></a>
        """

        self.assertEqual(parse_public_index_search(html, "请辩"), "/detail/10.html")

    def test_parse_publish_page_keeps_every_article_in_multi_article_message(self) -> None:
        from app.services.wechat_articles import parse_publish_page

        page = {
            "publish_list": [
                {"publish_info": '{"appmsgex":[{"title":"第一篇","link":"https://mp.weixin.qq.com/s/one","cover":"https://example.com/1.jpg","update_time":1},{"title":"第二篇","link":"https://mp.weixin.qq.com/s/two","cover":"","update_time":2}]}'},
            ]
        }

        articles = parse_publish_page(page, account_id="fake-id", account_name="测试号")

        self.assertEqual([article.title for article in articles], ["第一篇", "第二篇"])
        self.assertEqual(articles[1].url, "https://mp.weixin.qq.com/s/two")

    def test_parse_publish_page_discards_untrusted_links(self) -> None:
        from app.services.wechat_articles import parse_publish_page

        page = {"publish_list": [{"publish_info": '{"appmsgex":[{"title":"x","link":"https://example.com/x"}]}' }]}
        self.assertEqual(parse_publish_page(page, account_id="id", account_name="name"), [])

    def test_parse_publish_page_accepts_appmsg_list_fallback(self) -> None:
        from app.services.wechat_articles import parse_publish_page

        page = {"app_msg_list": [{"title": "备用文章", "link": "https://mp.weixin.qq.com/s/fallback", "update_time": "3"}]}
        items = parse_publish_page(page, account_id="id", account_name="name")
        self.assertEqual(items[0].title, "备用文章")

    def test_extract_article_html_returns_only_main_content(self) -> None:
        from app.services.wechat_articles import extract_article_html

        html = '<html><body><div id="js_content"><p>Hello</p><script>bad()</script></div></body></html>'
        self.assertEqual(extract_article_html(html), "<p>Hello</p>")

    def test_extract_article_script_content_decodes_new_wechat_payload(self) -> None:
        from app.services.wechat_articles import extract_article_script_content

        html = r"<script>window.cgiData={content_noencode: '\x3csection\x3e正文内容\x3c/section\x3e'};</script>"

        self.assertEqual(extract_article_script_content(html), "<section>正文内容</section>")

    def test_repository_upserts_and_filters_articles(self) -> None:
        from app.services.database import Database
        from app.services.wechat_articles import CollectedWechatArticle, WechatArticleRepository

        with tempfile.TemporaryDirectory() as directory:
            settings = SimpleNamespace(database_path=Path(directory) / "app.db")
            database = Database(settings)
            database.initialize()
            repository = WechatArticleRepository(database)
            article = CollectedWechatArticle("fake-id", "测试号", "标题", "https://mp.weixin.qq.com/s/one", None, 123)
            repository.save_articles("fake-id", "测试号", None, [article])

            items = repository.list_articles(account_id="fake-id", query="标题", limit=20)

            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "标题")
            self.assertEqual(repository.count_articles("fake-id"), 1)

    def test_repository_lists_titles_in_discovery_order(self) -> None:
        from app.services.database import Database
        from app.services.wechat_articles import CollectedWechatArticle, WechatArticleRepository

        with tempfile.TemporaryDirectory() as directory:
            settings = SimpleNamespace(database_path=Path(directory) / "app.db")
            database = Database(settings)
            database.initialize()
            repository = WechatArticleRepository(database)
            repository.save_articles("id", "测试号", None, [
                CollectedWechatArticle("id", "测试号", "先加载", "https://mp.weixin.qq.com/s/first", None, 1),
                CollectedWechatArticle("id", "测试号", "随后加载", "https://mp.weixin.qq.com/s/second", None, 3),
            ])

            items = repository.list_articles(account_id="id", query="", limit=10)

            self.assertEqual([item["title"] for item in items], ["先加载", "随后加载"])

    def test_export_zip_contains_selected_formats(self) -> None:
        from app.services.database import Database
        from app.services.wechat_articles import CollectedWechatArticle, WechatArticleExporter, WechatArticleRepository

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            settings = SimpleNamespace(database_path=base / "app.db", artifacts_dir=base / "artifacts")
            database = Database(settings)
            database.initialize()
            repository = WechatArticleRepository(database)
            article = CollectedWechatArticle("id", "测试号", "标题", "https://mp.weixin.qq.com/s/one", None, 123)
            repository.save_articles("id", "测试号", None, [article])
            stored = repository.list_articles(account_id="id", query="", limit=10)[0]
            repository.update_content(stored["id"], "<p>正文</p>")

            result = WechatArticleExporter(settings, repository).export(
                account_id="id", article_ids=[stored["id"]], formats={"html", "md", "json", "csv", "docx"}
            )

            self.assertTrue(result.exists())
            import zipfile
            with zipfile.ZipFile(result) as archive:
                names = archive.namelist()
            self.assertTrue(any(name.endswith(".html") for name in names))
            self.assertTrue(any(name.endswith(".md") for name in names))
            self.assertTrue(any(name.endswith(".docx") for name in names))
            self.assertIn("articles.json", names)
            self.assertIn("articles.csv", names)

    def test_export_refuses_to_create_empty_full_content_file(self) -> None:
        from app.core.errors import ValidationAppError
        from app.services.database import Database
        from app.services.wechat_articles import CollectedWechatArticle, WechatArticleExporter, WechatArticleRepository

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            settings = SimpleNamespace(database_path=base / "app.db", artifacts_dir=base / "artifacts")
            database = Database(settings)
            database.initialize()
            repository = WechatArticleRepository(database)
            repository.save_articles("id", "测试号", None, [
                CollectedWechatArticle("id", "测试号", "空正文", "https://mp.weixin.qq.com/s/empty", None, 123)
            ])
            collector = SimpleNamespace(fetch_content=Mock(return_value=""))

            with self.assertRaises(ValidationAppError) as raised:
                WechatArticleExporter(settings, repository, collector).export(
                    account_id="id", article_ids=[], formats={"html"}
                )

            self.assertIn("空正文", raised.exception.user_message)
            self.assertEqual(list((base / "artifacts").rglob("*.zip")), [])

    def test_single_pdf_export_uses_direct_file_instead_of_zip(self) -> None:
        from app.services.wechat_articles import _direct_export_format

        self.assertEqual(_direct_export_format(1, {"pdf"}), "pdf")
        self.assertEqual(_direct_export_format(1, {"docx"}), "docx")
        self.assertIsNone(_direct_export_format(2, {"pdf"}))
        self.assertIsNone(_direct_export_format(1, {"pdf", "html"}))

    def test_single_html_export_writes_direct_html_file(self) -> None:
        from app.services.database import Database
        from app.services.wechat_articles import CollectedWechatArticle, WechatArticleExporter, WechatArticleRepository

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            settings = SimpleNamespace(database_path=base / "app.db", artifacts_dir=base / "artifacts")
            database = Database(settings)
            database.initialize()
            repository = WechatArticleRepository(database)
            repository.save_articles("id", "测试号", None, [
                CollectedWechatArticle("id", "测试号", "单篇", "https://mp.weixin.qq.com/s/one", None, 123)
            ])
            stored = repository.list_articles(account_id="id", query="", limit=10)[0]
            repository.update_content(stored["id"], "<p>正文</p>")

            result = WechatArticleExporter(settings, repository).export(
                account_id="id", article_ids=[stored["id"]], formats={"html"}
            )

            self.assertEqual(result.suffix, ".html")
            self.assertIn("正文", result.read_text(encoding="utf-8"))


class WechatArticleCollectorTests(unittest.TestCase):
    def _collector(self):
        from app.services.wechat_articles import WechatArticleCollector

        settings = SimpleNamespace(
            wechat_articles_session_file=Path("/tmp/unused-wechat-session.json"),
            wechat_articles_frequency_retry_seconds=0,
            wechat_articles_frequency_max_retries=1,
        )
        collector = WechatArticleCollector(settings)
        collector._session.load = Mock(return_value=("token", {"cookie": "value"}))
        return collector

    def test_collect_page_continues_after_http_404_endpoint(self) -> None:
        from app.services.wechat_articles import CollectedWechatArticle

        collector = self._collector()
        expected = CollectedWechatArticle(
            "fake-id", "测试号", "标题", "https://mp.weixin.qq.com/s/one", None, 1
        )
        with patch.object(collector, "_request_endpoint", side_effect=[None, [expected]]):
            items = collector.collect_page("fake-id", "测试号", 0)

        self.assertEqual(items, [expected])

    def test_collect_page_retries_frequency_control_before_succeeding(self) -> None:
        from app.services.wechat_articles import CollectedWechatArticle

        collector = self._collector()
        expected = CollectedWechatArticle(
            "fake-id", "测试号", "标题", "https://mp.weixin.qq.com/s/one", None, 1
        )
        with patch.object(
            collector,
            "_request_endpoint",
            side_effect=["frequency_control", [expected]],
        ) as request_endpoint, patch("app.services.wechat_articles.time.sleep") as sleep:
            items = collector.collect_page("fake-id", "测试号", 0)

        self.assertEqual(items, [expected])
        self.assertEqual(request_endpoint.call_count, 2)
        sleep.assert_called_once()

    def test_collect_page_reports_frequency_control_after_retry_budget(self) -> None:
        from app.core.errors import ValidationAppError

        collector = self._collector()
        with patch.object(
            collector,
            "_request_endpoint",
            return_value="frequency_control",
        ), patch("app.services.wechat_articles.time.sleep"):
            with self.assertRaises(ValidationAppError) as raised:
                collector.collect_page("fake-id", "测试号", 0)

        self.assertIn("频率保护", raised.exception.user_message)

    def test_incremental_collect_can_fail_fast_on_frequency_control(self) -> None:
        from app.core.errors import ValidationAppError

        collector = self._collector()
        with patch.object(
            collector,
            "_request_endpoint",
            return_value="frequency_control",
        ) as request_endpoint, patch("app.services.wechat_articles.time.sleep") as sleep:
            with self.assertRaises(ValidationAppError):
                collector.collect_page(
                    "fake-id", "测试号", 0, frequency_max_retries=0
                )

        request_endpoint.assert_called_once()
        sleep.assert_not_called()

    def test_collect_page_uses_public_index_only_after_official_frequency_control(self) -> None:
        from app.services.wechat_articles import CollectedWechatArticle

        collector = self._collector()
        fallback = CollectedWechatArticle(
            "fake-id", "测试号", "公开索引标题", "https://mp.weixin.qq.com/s/fallback",
            None, None, "public_index",
        )
        with patch.object(
            collector, "_request_endpoint", return_value="frequency_control"
        ), patch.object(
            collector, "_collect_public_index_page", return_value=[fallback]
        ) as public_index:
            items = collector.collect_page(
                "fake-id", "测试号", 10, frequency_max_retries=0
            )

        self.assertEqual(items, [fallback])
        public_index.assert_called_once_with("fake-id", "测试号", 10, 5)

    def test_collect_page_skips_official_endpoint_during_frequency_cooldown(self) -> None:
        from app.services.wechat_articles import CollectedWechatArticle

        collector = self._collector()
        fallback = CollectedWechatArticle(
            "fake-id", "测试号", "公开索引标题", "https://mp.weixin.qq.com/s/fallback",
            None, None, "public_index",
        )
        with patch.object(
            collector, "_request_endpoint", return_value="frequency_control"
        ) as official, patch.object(
            collector, "_collect_public_index_page", return_value=[fallback]
        ):
            collector.collect_page("fake-id", "测试号", 0, frequency_max_retries=0)
            collector.collect_page("fake-id", "测试号", 5, frequency_max_retries=0)

        official.assert_called_once()


if __name__ == "__main__":
    unittest.main()
