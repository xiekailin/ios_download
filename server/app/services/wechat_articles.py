"""Local collection primitives for WeChat Official Account articles.

This module deliberately keeps the authenticated-network layer separate from
parsing.  The desktop client supplies a locally captured official-account
session; no system proxy, root certificate, or remote credential storage is
used.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import sys
from threading import RLock
import time
from urllib.parse import parse_qs, urljoin, urlparse
import uuid
import zipfile
from xml.sax.saxutils import escape as xml_escape

import httpx

from app.core.errors import ValidationAppError
from app.core.config import Settings
from app.services.database import Database


@dataclass(frozen=True, slots=True)
class CollectedWechatArticle:
    account_id: str
    account_name: str
    title: str
    url: str
    cover_url: str | None
    published_at: int | None
    source: str = "official"


def _is_article_url(value: object) -> bool:
    parsed = urlparse(str(value or ""))
    return parsed.scheme == "https" and parsed.hostname == "mp.weixin.qq.com" and parsed.path.startswith("/s")


def parse_publish_page(page: object, *, account_id: str, account_name: str) -> list[CollectedWechatArticle]:
    """Parse a cgi-bin ``publish_page`` response, including multi-article posts."""
    if not isinstance(page, dict):
        return []
    result: list[CollectedWechatArticle] = []
    direct_items = page.get("app_msg_list", []) or page.get("appmsg_list", []) or []
    for item in direct_items:
        parsed = _parse_article_item(item, account_id=account_id, account_name=account_name)
        if parsed is not None:
            result.append(parsed)
    for message in page.get("publish_list", []) or []:
        if not isinstance(message, dict):
            continue
        raw = message.get("publish_info")
        try:
            info = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            continue
        if not isinstance(info, dict):
            continue
        for item in info.get("appmsgex", []) or []:
            parsed = _parse_article_item(item, account_id=account_id, account_name=account_name)
            if parsed is not None:
                result.append(parsed)
    return result


def _parse_article_item(item: object, *, account_id: str, account_name: str) -> CollectedWechatArticle | None:
    if not isinstance(item, dict) or not _is_article_url(item.get("link")):
        return None
    title = str(item.get("title") or "未命名文章").strip() or "未命名文章"
    timestamp = item.get("update_time") or item.get("create_time")
    try:
        published_at = int(timestamp) if timestamp else None
    except (TypeError, ValueError):
        published_at = None
    return CollectedWechatArticle(
        account_id=account_id,
        account_name=account_name,
        title=title,
        url=str(item["link"]),
        cover_url=str(item.get("cover") or item.get("cover_img") or "") or None,
        published_at=published_at,
    )


class _PublicIndexSearchParser(HTMLParser):
    def __init__(self, account_name: str) -> None:
        super().__init__(convert_charrefs=True)
        self._expected = f"[{account_name}]文章阅读导航"
        self._anchor_href: str | None = None
        self._heading_parts: list[str] | None = None
        self.matches: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a":
            self._anchor_href = values.get("href")
        elif tag == "h5" and self._anchor_href:
            self._heading_parts = []

    def handle_data(self, data: str) -> None:
        if self._heading_parts is not None:
            self._heading_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h5" and self._heading_parts is not None:
            heading = "".join(self._heading_parts).strip()
            if heading == self._expected and self._anchor_href and self._anchor_href not in self.matches:
                self.matches.append(self._anchor_href)
            self._heading_parts = None
        elif tag == "a":
            self._anchor_href = None


def parse_public_index_search(html: str, account_name: str) -> str | None:
    parser = _PublicIndexSearchParser(account_name.strip())
    parser.feed(html)
    parser.close()
    return parser.matches[0] if parser.matches else None


class _PublicIndexDetailParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.heading = ""
        self._heading_parts: list[str] | None = None
        self._content_depth = 0
        self._link_href: str | None = None
        self._link_parts: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "h2" and self._heading_parts is None:
            self._heading_parts = []
        if tag == "div" and values.get("id") == "article_content" and self._content_depth == 0:
            self._content_depth = 1
            return
        if not self._content_depth:
            return
        self._content_depth += 1
        if tag == "a":
            self._link_href = values.get("href")
            self._link_parts = []

    def handle_data(self, data: str) -> None:
        if self._heading_parts is not None:
            self._heading_parts.append(data)
        if self._content_depth and self._link_href:
            self._link_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h2" and self._heading_parts is not None:
            self.heading = "".join(self._heading_parts).strip()
            self._heading_parts = None
        if not self._content_depth:
            return
        if tag == "a" and self._link_href:
            self.links.append((self._link_href, "".join(self._link_parts).strip()))
            self._link_href = None
            self._link_parts = []
        self._content_depth -= 1


def _public_index_article_url(href: str, account_id: str) -> str | None:
    if _is_article_url(href):
        return href
    parsed = urlparse(href)
    if parsed.path != "/go":
        return None
    query = parse_qs(parsed.query)
    biz = (query.get("__biz") or [""])[0]
    if biz and biz != account_id:
        return None
    encoded = (query.get("url") or [""])[0]
    if not encoded:
        return None
    try:
        padding = "=" * (-len(encoded) % 4)
        decoded = base64.urlsafe_b64decode(f"{encoded}{padding}").decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return decoded if _is_article_url(decoded) else None


def parse_public_index_detail(
    html: str, *, account_id: str, account_name: str
) -> list[CollectedWechatArticle]:
    parser = _PublicIndexDetailParser()
    parser.feed(html)
    parser.close()
    if parser.heading != f"[{account_name.strip()}]文章阅读导航":
        return []
    result: list[CollectedWechatArticle] = []
    seen: set[str] = set()
    for href, title in parser.links:
        url = _public_index_article_url(href, account_id)
        clean_title = " ".join(title.split())
        if not url or not clean_title or url in seen:
            continue
        seen.add(url)
        result.append(CollectedWechatArticle(
            account_id=account_id,
            account_name=account_name,
            title=clean_title,
            url=url,
            cover_url=None,
            published_at=None,
            source="public_index",
        ))
    return result


class _MainContentExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._depth = 0
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div" and dict(attrs).get("id") == "js_content" and self._depth == 0:
            self._depth = 1
            return
        if not self._depth:
            return
        self._depth += 1
        if tag in {"script", "style"}:
            self._skip_depth += 1
        if not self._skip_depth:
            attrs_text = "".join(f' {key}="{value or ""}"' for key, value in attrs)
            self._parts.append(f"<{tag}{attrs_text}>")

    def handle_endtag(self, tag: str) -> None:
        if not self._depth:
            return
        if self._depth == 1 and tag == "div":
            self._depth = 0
            return
        if tag in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
        elif not self._skip_depth:
            self._parts.append(f"</{tag}>")
        self._depth -= 1

    def handle_data(self, data: str) -> None:
        if self._depth and not self._skip_depth:
            self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._depth and not self._skip_depth:
            self._parts.append(f"&{name};")


def extract_article_html(html: str) -> str:
    extractor = _MainContentExtractor()
    extractor.feed(html)
    extractor.close()
    return "".join(extractor._parts).strip()


def _decode_javascript_string(value: str) -> str:
    result: list[str] = []
    index = 0
    simple = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v"}
    while index < len(value):
        char = value[index]
        if char != "\\" or index + 1 >= len(value):
            result.append(char)
            index += 1
            continue
        escaped = value[index + 1]
        if escaped == "x" and index + 3 < len(value):
            try:
                result.append(chr(int(value[index + 2:index + 4], 16)))
                index += 4
                continue
            except ValueError:
                pass
        if escaped == "u" and index + 5 < len(value):
            try:
                codepoint = int(value[index + 2:index + 6], 16)
                if 0xD800 <= codepoint <= 0xDBFF and value[index + 6:index + 8] == "\\u":
                    low = int(value[index + 8:index + 12], 16)
                    if 0xDC00 <= low <= 0xDFFF:
                        codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + low - 0xDC00
                        index += 6
                result.append(chr(codepoint))
                index += 6
                continue
            except ValueError:
                pass
        if escaped in "\\/'\"":
            result.append(escaped)
        elif escaped in simple:
            result.append(simple[escaped])
        elif escaped in "\r\n":
            if escaped == "\r" and index + 2 < len(value) and value[index + 2] == "\n":
                index += 1
        else:
            result.append(escaped)
        index += 2
    return "".join(result)


def extract_article_script_content(html: str) -> str:
    """Decode the lazy ``content_noencode`` payload used by current article pages."""
    patterns = (
        r"\bcontent_noencode\s*:\s*'((?:\\.|[^'\\])*)'",
        r'\bcontent_noencode\s*:\s*"((?:\\.|[^"\\])*)"',
    )
    for pattern in patterns:
        match = re.search(pattern, html, flags=re.DOTALL)
        if match:
            decoded = _decode_javascript_string(match.group(1)).strip()
            if decoded.startswith("<"):
                return decoded
    return ""


class WechatOfficialSession:
    """Encrypted-by-permissions local session, never sent to another service."""
    def __init__(self, settings: Settings) -> None:
        self._path = settings.wechat_articles_session_file

    def load(self) -> tuple[str, dict[str, str]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise ValidationAppError("wechat official session missing", "请先扫码登录微信公众号后台。") from exc
        token = str(data.get("token") or "")
        cookies = data.get("cookies")
        if not token or not isinstance(cookies, dict):
            raise ValidationAppError("wechat official session invalid", "微信公众号后台登录状态无效，请重新扫码登录。")
        return token, {str(k): str(v) for k, v in cookies.items()}

    def save(self, *, token: str, cookies: dict[str, str]) -> None:
        if not token or not cookies:
            raise ValidationAppError("wechat official session incomplete", "未能读取公众号后台登录状态，请重新扫码登录。")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self._path.parent, 0o700)
        fd, temporary = tempfile.mkstemp(prefix="session-", suffix=".json", dir=self._path.parent)
        temp_path = Path(temporary)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"token": token, "cookies": cookies}, handle, ensure_ascii=False)
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, self._path)
            os.chmod(self._path, 0o600)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    def configured(self) -> bool:
        try:
            self.load()
            return True
        except ValidationAppError:
            return False


class WechatArticleCollector:
    def __init__(self, settings: Settings) -> None:
        self._session = WechatOfficialSession(settings)
        self._timeout = httpx.Timeout(30)
        self._frequency_retry_seconds = settings.wechat_articles_frequency_retry_seconds
        self._frequency_max_retries = settings.wechat_articles_frequency_max_retries
        self._public_index_cache: dict[tuple[str, str], tuple[float, list[CollectedWechatArticle]]] = {}
        self._public_index_lock = RLock()
        self._official_frequency_cooldown: dict[tuple[str, str], float] = {}

    def search(self, query: str) -> list[dict[str, str]]:
        token, cookies = self._session.load()
        payload = self._get("https://mp.weixin.qq.com/cgi-bin/searchbiz", token, cookies, {
            "action": "search_biz", "begin": 0, "count": 10, "query": query, "token": token,
            "lang": "zh_CN", "f": "json", "ajax": "1",
        })
        self._assert_ok(payload)
        return [item for item in payload.get("list", []) if isinstance(item, dict)]

    def collect_page(
        self,
        account_id: str,
        account_name: str,
        begin: int,
        *,
        frequency_max_retries: int | None = None,
    ) -> list[CollectedWechatArticle]:
        token, cookies = self._session.load()
        cooldown_key = (account_id, account_name.strip())
        with self._public_index_lock:
            cooldown_until = self._official_frequency_cooldown.get(cooldown_key, 0)
        if time.monotonic() < cooldown_until:
            public_page = self._collect_public_index_page(account_id, account_name, begin, 5)
            if public_page is not None:
                return public_page
        common = {"begin": begin, "count": 5, "fakeid": account_id, "token": token, "lang": "zh_CN", "f": "json", "ajax": "1"}
        endpoints = [
            ("https://mp.weixin.qq.com/cgi-bin/free_publish", {**common, "action": "list"}),
            ("https://mp.weixin.qq.com/cgi-bin/publish", {**common, "action": "publish_list"}),
            ("https://mp.weixin.qq.com/cgi-bin/appmsgpublish", {**common, "sub": "list", "sub_action": "list_ex"}),
            ("https://mp.weixin.qq.com/cgi-bin/appmsg", {**common, "action": "list_ex", "type": "9"}),
        ]
        last_error: ValidationAppError | None = None
        retry_limit = self._frequency_max_retries if frequency_max_retries is None else max(0, frequency_max_retries)
        retries = 0
        while True:
            frequency_limited = False
            for endpoint, params in endpoints:
                result = self._request_endpoint(
                    endpoint, token, cookies, params,
                    account_id=account_id, account_name=account_name,
                )
                if result == "frequency_control":
                    frequency_limited = True
                    break
                if isinstance(result, ValidationAppError):
                    last_error = result
                    continue
                if result is not None:
                    return result
            if not frequency_limited or retries >= retry_limit:
                break
            retries += 1
            time.sleep(self._frequency_retry_seconds * retries)
        if frequency_limited:
            with self._public_index_lock:
                self._official_frequency_cooldown[cooldown_key] = time.monotonic() + 600
            public_page = self._collect_public_index_page(account_id, account_name, begin, 5)
            if public_page is not None:
                return public_page
            raise ValidationAppError(
                "wechat official frequency control",
                "微信触发了频率保护。请等待几分钟后从当前页继续采集，已保存的文章不会丢失。",
            )
        if last_error is not None:
            raise last_error
        return []

    def _collect_public_index_page(
        self, account_id: str, account_name: str, begin: int, count: int
    ) -> list[CollectedWechatArticle] | None:
        key = (account_id, account_name.strip())
        now = time.monotonic()
        with self._public_index_lock:
            cached = self._public_index_cache.get(key)
            if cached and now - cached[0] < 1800:
                articles = cached[1]
                return articles[begin:begin + count]
        try:
            with httpx.Client(
                timeout=httpx.Timeout(25),
                follow_redirects=True,
                trust_env=False,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/151 Safari/537.36"},
            ) as client:
                search = client.get(
                    "https://reading.quanlitu.com/search", params={"kw": account_name}
                )
                search.raise_for_status()
                if len(search.content) > 1_000_000:
                    return None
                detail_path = parse_public_index_search(search.text, account_name)
                if not detail_path:
                    return None
                detail_url = urljoin("https://reading.quanlitu.com/", detail_path)
                parsed = urlparse(detail_url)
                if parsed.hostname != "reading.quanlitu.com" or not re.fullmatch(r"/detail/\d+\.html", parsed.path):
                    return None
                detail = client.get(detail_url)
                detail.raise_for_status()
                if len(detail.content) > 5_000_000:
                    return None
                articles = parse_public_index_detail(
                    detail.text, account_id=account_id, account_name=account_name
                )
        except (httpx.HTTPError, ValueError):
            return None
        if not articles:
            return None
        with self._public_index_lock:
            self._public_index_cache[key] = (now, articles)
        return articles[begin:begin + count]

    def _request_endpoint(
        self,
        endpoint: str,
        token: str,
        cookies: dict[str, str],
        params: dict[str, object],
        *,
        account_id: str,
        account_name: str,
    ) -> list[CollectedWechatArticle] | ValidationAppError | str | None:
        try:
            payload = self._get(endpoint, token, cookies, params)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {404, 405, 410}:
                return None
            raise
        base = payload.get("base_resp") or {}
        try:
            ret = int(base.get("ret", 0) or 0)
        except (TypeError, ValueError):
            ret = 0
        if ret == 200013:
            return "frequency_control"
        try:
            self._assert_ok(payload)
        except ValidationAppError as exc:
            return exc
        raw_page = payload.get("publish_page", payload)
        try:
            page = json.loads(raw_page) if isinstance(raw_page, str) else raw_page
        except json.JSONDecodeError:
            page = {}
        articles = parse_publish_page(page, account_id=account_id, account_name=account_name)
        return articles or None

    def fetch_content(self, url: str) -> str:
        if not _is_article_url(url):
            return ""
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/151 Safari/537.36"},
        ) as client:
            response = client.get(url)
            response.raise_for_status()
        return extract_article_html(response.text) or extract_article_script_content(response.text)

    def _get(self, url: str, token: str, cookies: dict[str, str], params: dict[str, object]) -> dict:
        with httpx.Client(timeout=self._timeout, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://mp.weixin.qq.com/"}) as client:
            response = client.get(url, params=params, cookies=cookies)
            response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValidationAppError("wechat official response invalid", "公众号后台登录状态已失效，请重新扫码登录。") from exc
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _assert_ok(payload: dict) -> None:
        base = payload.get("base_resp") or {}
        if int(base.get("ret", 0) or 0) != 0:
            raise ValidationAppError("wechat official request rejected", "公众号后台拒绝了请求，请重新扫码登录后再试。")


def _article_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


class WechatArticleRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def save_articles(
        self,
        account_id: str,
        account_name: str,
        avatar_url: str | None,
        articles: list[CollectedWechatArticle],
        description: str | None = None,
    ) -> int:
        now = datetime.now(tz=UTC).isoformat()
        with self._database.connection() as conn:
            conn.execute(
                """INSERT INTO wechat_article_accounts(id, name, avatar_url, description, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, avatar_url=COALESCE(excluded.avatar_url, avatar_url),
                description=COALESCE(excluded.description, description), updated_at=excluded.updated_at""",
                (account_id, account_name, avatar_url, description, now),
            )
            before = conn.total_changes
            for article in articles:
                conn.execute(
                    """INSERT INTO wechat_articles(
                        id, account_id, account_name, title, url, cover_url, published_at, content_html, collected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(url) DO UPDATE SET title=excluded.title, cover_url=COALESCE(excluded.cover_url, cover_url),
                    published_at=COALESCE(excluded.published_at, published_at), account_name=excluded.account_name""",
                    (_article_id(article.url), account_id, account_name, article.title, article.url,
                     article.cover_url, article.published_at, now),
                )
            changed = conn.total_changes - before
            conn.commit()
        return changed

    def list_accounts(self) -> list[dict[str, object]]:
        with self._database.connection() as conn:
            rows = conn.execute(
                """SELECT a.*, COUNT(w.id) AS article_count
                FROM wechat_article_accounts a LEFT JOIN wechat_articles w ON w.account_id = a.id
                GROUP BY a.id ORDER BY a.updated_at DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    def count_articles(self, account_id: str) -> int:
        with self._database.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS total FROM wechat_articles WHERE account_id = ?", (account_id,)).fetchone()
        return int(row["total"] if row else 0)

    def list_articles(self, *, account_id: str | None, query: str, limit: int = 500) -> list[dict[str, object]]:
        clauses: list[str] = []
        values: list[object] = []
        if account_id:
            clauses.append("account_id = ?")
            values.append(account_id)
        if query.strip():
            clauses.append("(title LIKE ? OR account_name LIKE ?)")
            keyword = f"%{query.strip()}%"
            values.extend([keyword, keyword])
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(max(1, min(limit, 5000)))
        with self._database.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM wechat_articles{where} ORDER BY collected_at ASC, rowid ASC LIMIT ?",
                values,
            ).fetchall()
        return [dict(row) for row in rows]

    def get_articles(self, *, account_id: str | None, article_ids: list[str]) -> list[dict[str, object]]:
        if article_ids:
            placeholders = ",".join("?" for _ in article_ids)
            sql = f"SELECT * FROM wechat_articles WHERE id IN ({placeholders}) ORDER BY published_at DESC"
            values: list[object] = list(article_ids)
        elif account_id:
            sql = "SELECT * FROM wechat_articles WHERE account_id = ? ORDER BY published_at DESC"
            values = [account_id]
        else:
            return []
        with self._database.connection() as conn:
            rows = conn.execute(sql, values).fetchall()
        return [dict(row) for row in rows]

    def update_content(self, article_id: str, content_html: str) -> None:
        with self._database.connection() as conn:
            conn.execute("UPDATE wechat_articles SET content_html = ? WHERE id = ?", (content_html, article_id))
            conn.commit()


class _PlainTextExtractor(HTMLParser):
    _break_tags = {"p", "div", "section", "article", "br", "li", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._break_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._break_tags:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def _plain_text(content_html: str) -> str:
    parser = _PlainTextExtractor()
    parser.feed(content_html or "")
    return parser.text()


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", value).strip(" .")
    return (cleaned or "未命名文章")[:120]


def _direct_export_format(article_count: int, chosen: set[str]) -> str | None:
    if article_count == 1 and len(chosen) == 1:
        return next(iter(chosen))
    return None


def _docx_bytes(title: str, text: str) -> bytes:
    paragraphs = [title, *text.splitlines()]
    body = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{xml_escape(line)}</w:t></w:r></w:p>'
        for line in paragraphs if line.strip()
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}<w:sectPr/></w:body></w:document>"
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/document.xml", document)
    return output.getvalue()


def _bundled_chromium_executable() -> str | None:
    roots: list[Path] = []
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured:
        roots.append(Path(configured))
    roots.append(Path(sys.executable).resolve().parent / "playwright-browsers")
    pattern = "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    for root in roots:
        for candidate in sorted(root.glob(pattern), reverse=True):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


class WechatArticleExporter:
    _supported = {"html", "md", "json", "csv", "docx", "pdf"}

    def __init__(self, settings: Settings, repository: WechatArticleRepository, collector: WechatArticleCollector | None = None) -> None:
        self._settings = settings
        self._repository = repository
        self._collector = collector

    def export(self, *, account_id: str | None, article_ids: list[str], formats: set[str]) -> Path:
        chosen = formats & self._supported
        if not chosen:
            raise ValidationAppError("no export format selected", "请至少选择一种导出格式。")
        articles = self._repository.get_articles(account_id=account_id, article_ids=article_ids)
        if not articles:
            raise ValidationAppError("no articles selected", "没有可导出的公众号文章。")
        export_dir = Path(self._settings.artifacts_dir) / "wechat-article-exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        direct_format = _direct_export_format(len(articles), chosen)
        if direct_format is not None:
            article = articles[0]
            direct_date = datetime.fromtimestamp(int(article["published_at"]), tz=UTC).strftime("%Y-%m-%d") if article.get("published_at") else "未知日期"
            target = export_dir / f"{direct_date}_{_safe_name(str(article['title']))}_{uuid.uuid4().hex[:6]}.{direct_format}"
        else:
            target = export_dir / f"公众号文章_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.zip"
        needs_content = bool(chosen & {"html", "md", "docx", "pdf", "json"})
        completed = False
        archive: zipfile.ZipFile | None = None
        pdf_runtime = None
        pdf_playwright = None
        pdf_browser = None
        if "pdf" in chosen:
            try:
                from app.services.wechat_channels_browser_login import WechatChannelsBrowserLoginService
                pdf_runtime = WechatChannelsBrowserLoginService(self._settings)
                pdf_playwright = pdf_runtime._playwright_factory()().start()
                executable = _bundled_chromium_executable()
                launch_options = {"headless": True}
                if executable:
                    launch_options["executable_path"] = executable
                pdf_browser = pdf_playwright.chromium.launch(**launch_options)
            except Exception as exc:
                if pdf_playwright is not None:
                    pdf_playwright.stop()
                raise ValidationAppError("pdf renderer unavailable", "PDF 排版组件不可用，请重新安装最新版应用。") from exc
        try:
            if direct_format is None:
                archive = zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED)

            def write_output(name: str, payload: str | bytes) -> None:
                if direct_format is not None:
                    if not name.endswith(f".{direct_format}"):
                        raise RuntimeError("direct export received an unexpected output format")
                    target.write_bytes(payload if isinstance(payload, bytes) else payload.encode("utf-8"))
                elif archive is not None:
                    archive.writestr(name, payload)

            csv_buffer = io.StringIO()
            csv_writer = csv.writer(csv_buffer)
            csv_writer.writerow(["公众号", "标题", "发布时间", "原文链接"])
            json_items: list[dict[str, object]] = []
            for index, article in enumerate(articles, start=1):
                    content = str(article.get("content_html") or "")
                    if needs_content and not content and self._collector is not None:
                        try:
                            content = self._collector.fetch_content(str(article["url"]))
                        except Exception:
                            content = ""
                        if content:
                            self._repository.update_content(str(article["id"]), content)
                    if needs_content and not content:
                        raise ValidationAppError(
                            "wechat article content unavailable",
                            f"《{article['title']}》正文读取失败，未生成空文件。请稍后重试导出。",
                        )
                    text = _plain_text(content)
                    display_content = re.sub(r"\bdata-src\s*=", "src=", content, flags=re.IGNORECASE)
                    date = datetime.fromtimestamp(int(article["published_at"]), tz=UTC).strftime("%Y-%m-%d") if article.get("published_at") else "未知日期"
                    base = f"{index:04d}_{date}_{_safe_name(str(article['title']))}"
                    title = str(article["title"])
                    source = str(article["url"])
                    page_html = f'<!doctype html><meta charset="utf-8"><style>body{{font-family:-apple-system,"PingFang SC",sans-serif;max-width:760px;margin:40px auto;line-height:1.75;color:#222}}img{{max-width:100%;height:auto}}h1{{line-height:1.3}}.source{{color:#666;font-size:12px}}</style><title>{xml_escape(title)}</title><h1>{xml_escape(title)}</h1><p class="source">原文：{xml_escape(source)}</p>{display_content}'
                    if "html" in chosen:
                        write_output(f"{base}.html", page_html)
                    if "md" in chosen:
                        write_output(f"{base}.md", f"# {title}\n\n原文：{source}\n\n{text}\n")
                    if "docx" in chosen:
                        write_output(f"{base}.docx", _docx_bytes(title, f"原文：{source}\n\n{text}"))
                    if "pdf" in chosen and pdf_browser is not None:
                        page = pdf_browser.new_page()
                        try:
                            page.set_content(page_html, wait_until="load", timeout=30_000)
                            page.wait_for_timeout(1000)
                            write_output(f"{base}.pdf", page.pdf(format="A4", print_background=True, margin={"top": "16mm", "right": "14mm", "bottom": "16mm", "left": "14mm"}))
                        finally:
                            page.close()
                    csv_writer.writerow([article["account_name"], title, date, source])
                    json_items.append({"title": title, "account_name": article["account_name"], "published_at": article.get("published_at"), "url": source, "content_html": content})
            if "csv" in chosen:
                write_output("articles.csv", "\ufeff" + csv_buffer.getvalue())
            if "json" in chosen:
                write_output("articles.json", json.dumps(json_items, ensure_ascii=False, indent=2))
            completed = True
        finally:
            if archive is not None:
                archive.close()
            if pdf_browser is not None:
                pdf_browser.close()
            if pdf_playwright is not None:
                pdf_playwright.stop()
            if not completed:
                target.unlink(missing_ok=True)
        return target
