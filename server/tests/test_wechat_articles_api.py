from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.api.deps import build_container  # noqa: E402
from app.main import app  # noqa: E402
from app.services.wechat_articles import CollectedWechatArticle  # noqa: E402


class WechatArticlesAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        os.environ.update({
            "XDL_ENV": "development",
            "XDL_DATA_DIR": str(base / "data"),
            "XDL_DATABASE_PATH": str(base / "data/app.db"),
            "XDL_ARTIFACTS_DIR": str(base / "data/artifacts"),
            "XDL_BOOTSTRAP_CODE": "test-bootstrap",
            "XDL_LOCAL_SECRET": "test-local-secret",
            "XDL_WORKER_ENABLED": "false",
            "XDL_WECHAT_ARTICLES_PAGE_INTERVAL_SECONDS": "0",
        })
        self.container = build_container()
        app.state.container = self.container
        self.client = TestClient(app)
        self.local = {"X-XDownloader-Local-Secret": "test-local-secret"}

    def tearDown(self) -> None:
        self.container.close()
        self.temp.cleanup()

    def headers(self, platform: str = "macos") -> dict[str, str]:
        response = self.client.post("/api/v1/devices/register", headers=self.local, json={
            "device_name": "Test", "platform": platform, "app_version": "0.1.0"
        })
        token = response.json()["data"]["access_token"]
        return {**self.local, "Authorization": f"Bearer {token}"}

    def test_article_archive_is_macos_only(self) -> None:
        response = self.client.get("/api/v1/wechat-articles/login/status", headers=self.headers("ios"))
        self.assertEqual(response.status_code, 403)

    def test_search_maps_official_account_response(self) -> None:
        self.container.wechat_article_collector.search = Mock(return_value=[{
            "fakeid": "fake-1", "nickname": "测试公众号", "round_head_img": "https://example.com/a.jpg"
        }])
        response = self.client.get("/api/v1/wechat-articles/accounts/search?query=测试", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["items"][0]["id"], "fake-1")

    def test_collect_stops_at_empty_page_and_persists_articles(self) -> None:
        self.container.wechat_article_collector.collect_page = Mock(side_effect=[[
            CollectedWechatArticle("fake-1", "测试公众号", "文章一", "https://mp.weixin.qq.com/s/one", None, 123)
        ], []])
        response = self.client.post("/api/v1/wechat-articles/collect", headers=self.headers(), json={
            "account_id": "fake-1", "account_name": "测试公众号", "max_pages": 20
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["data"]["reached_end"])
        listed = self.client.get("/api/v1/wechat-articles/articles?account_id=fake-1", headers=self.headers())
        self.assertEqual(listed.json()["data"]["items"][0]["title"], "文章一")

    def test_collect_single_page_returns_titles_immediately(self) -> None:
        self.container.wechat_article_collector.collect_page = Mock(return_value=[
            CollectedWechatArticle("fake-1", "测试公众号", "刚读到的标题", "https://mp.weixin.qq.com/s/new", None, 456)
        ])

        response = self.client.post("/api/v1/wechat-articles/collect-page", headers=self.headers(), json={
            "account_id": "fake-1", "account_name": "测试公众号", "start_page": 3
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["scanned_pages"], 1)
        self.assertEqual(response.json()["data"]["discovered_count"], 1)
        self.assertEqual(response.json()["data"]["source"], "official")
        self.container.wechat_article_collector.collect_page.assert_called_once_with(
            "fake-1", "测试公众号", 15, frequency_max_retries=0
        )
        listed = self.client.get("/api/v1/wechat-articles/articles?account_id=fake-1", headers=self.headers())
        self.assertEqual(listed.json()["data"]["items"][0]["title"], "刚读到的标题")

    def test_collect_single_page_reports_public_index_fallback(self) -> None:
        self.container.wechat_article_collector.collect_page = Mock(return_value=[
            CollectedWechatArticle(
                "fake-1", "测试公众号", "兜底标题",
                "https://mp.weixin.qq.com/s/fallback", None, None, "public_index",
            )
        ])

        response = self.client.post("/api/v1/wechat-articles/collect-page", headers=self.headers(), json={
            "account_id": "fake-1", "account_name": "测试公众号", "start_page": 0
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["source"], "public_index")

    def test_login_status_route_works_with_local_authentication(self) -> None:
        response = self.client.get("/api/v1/wechat-articles/login/status", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["is_configured"])

    def test_single_pdf_export_returns_pdf_response(self) -> None:
        target = Path(self.temp.name) / "单篇文章.pdf"
        target.write_bytes(b"%PDF-1.4\n%%EOF")
        self.container.wechat_article_exporter.export = Mock(return_value=target)

        response = self.client.post("/api/v1/wechat-articles/export", headers=self.headers(), json={
            "account_id": "fake-1", "article_ids": ["a1"], "formats": ["pdf"]
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertIn(".pdf", response.headers["content-disposition"])


if __name__ == "__main__":
    unittest.main()
