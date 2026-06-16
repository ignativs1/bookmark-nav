from __future__ import annotations

import hashlib
import html
import getpass
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import pymysql


BOOKMARK_FILE = Path(r"C:\Users\Administrator\Documents\bookmarks_2026_6_14.html")
SOURCE_NAME = BOOKMARK_FILE.name

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "spm",
    "spm_id_from",
    "vd_source",
    "from",
    "source",
    "channel",
    "ref",
    "referer",
    "fbclid",
    "gclid",
    "bd_vid",
}

TAG_RULES = [
    ("AI", ["openai", "chatgpt", "claude", "gemini", "doubao", "aistudio", "ai"]),
    ("AI绘图", ["stable-diffusion", "civitai", "lora", "controlnet", "midjourney", "jimeng"]),
    ("开发", ["github.com", "gitlab.com", "npmjs.com", "nodejs.org", "python.org", "developer"]),
    ("视频教程", ["bilibili.com", "youtube.com", "vimeo.com", "video"]),
    ("资源下载", ["download", "pan.baidu", "aliyundrive", "bt", "torrent", "磁力"]),
    ("工具导航", ["tool", "tools", "导航", "aig123", "skillsmp"]),
    ("文档教程", ["docs", "documentation", "教程", "tutorial", "guide", "article"]),
    ("搜索", ["google.com/search", "baidu.com", "bing.com", "search"]),
]

IGNORED_FOLDER_TAGS = {"书签栏", "未分类", "根目录", "Bookmarks Bar", "Other Bookmarks"}


@dataclass
class Category:
    name: str
    attrs: dict[str, str] = field(default_factory=dict)


@dataclass
class Bookmark:
    title: str
    url: str
    attrs: dict[str, str]
    category_path: list[str]


class BookmarkHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.bookmarks: list[Bookmark] = []
        self.categories_seen: set[tuple[str, ...]] = set()
        self.category_stack: list[Category] = []
        self.dl_stack: list[Category | None] = []
        self.pending_category: Category | None = None
        self.current_tag: str | None = None
        self.current_attrs: dict[str, str] = {}
        self.current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_dict = {k.upper(): v or "" for k, v in attrs}

        if tag == "h3":
            self.current_tag = "h3"
            self.current_attrs = attr_dict
            self.current_text = []
        elif tag == "a":
            self.current_tag = "a"
            self.current_attrs = attr_dict
            self.current_text = []
        elif tag == "dl":
            folder = self.pending_category
            self.dl_stack.append(folder)
            if folder is not None:
                self.category_stack.append(folder)
                self.categories_seen.add(tuple(c.name for c in self.category_stack))
            self.pending_category = None

    def handle_data(self, data: str) -> None:
        if self.current_tag in {"h3", "a"}:
            self.current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "h3" and self.current_tag == "h3":
            name = clean_text("".join(self.current_text))
            self.pending_category = Category(name=name or "未命名文件夹", attrs=self.current_attrs)
            self.current_tag = None
        elif tag == "a" and self.current_tag == "a":
            title = clean_text("".join(self.current_text))
            url = self.current_attrs.get("HREF", "").strip()
            if url:
                self.bookmarks.append(
                    Bookmark(
                        title=title or url,
                        url=html.unescape(url),
                        attrs=self.current_attrs,
                        category_path=[c.name for c in self.category_stack],
                    )
                )
            self.current_tag = None
        elif tag == "dl" and self.dl_stack:
            folder = self.dl_stack.pop()
            if folder is not None and self.category_stack:
                self.category_stack.pop()


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def normalize_url(url: str) -> str:
    url = html.unescape(url.strip())
    if not url:
        return url

    parts = urlsplit(url)
    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    if netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = quote(unquote(parts.path or "/"), safe="/:@")
    if path == "/" and not parts.query:
        path = ""

    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    query.sort()

    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def db_config() -> dict[str, Any]:
    return {
        "host": os.getenv("BOOKMARKS_DB_HOST", "192.168.1.111"),
        "port": int(os.getenv("BOOKMARKS_DB_PORT", "3306")),
        "user": os.getenv("BOOKMARKS_DB_USER", "root"),
        "password": os.getenv("BOOKMARKS_DB_PASSWORD") or getpass.getpass("MySQL password: "),
        "database": os.getenv("BOOKMARKS_DB_NAME", "bookmarks"),
        "charset": "utf8mb4",
        "autocommit": False,
    }


def unix_to_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(int(value))
    except (OSError, OverflowError, ValueError):
        return None


def domain_of(url: str) -> str:
    netloc = urlsplit(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def infer_tags(bookmark: Bookmark, normalized_url: str) -> set[str]:
    haystack = f"{bookmark.title} {normalized_url} {'/'.join(bookmark.category_path)}".lower()
    tags = set()
    for tag, needles in TAG_RULES:
        if any(needle.lower() in haystack for needle in needles):
            tags.add(tag)
    if bookmark.category_path:
        for part in bookmark.category_path[-2:]:
            if part and part not in IGNORED_FOLDER_TAGS:
                tags.add(part)
    return tags


def parse_bookmarks(path: Path) -> tuple[list[Bookmark], set[tuple[str, ...]]]:
    parser = BookmarkHTMLParser()
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))
    return parser.bookmarks, parser.categories_seen


def create_schema(conn: pymysql.connections.Connection) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS import_batches (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            source_file VARCHAR(255) NOT NULL,
            source_hash CHAR(64) NOT NULL,
            bookmark_count INT NOT NULL,
            imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_source_hash (source_hash)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS categories (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(255) NOT NULL,
            parent_id BIGINT UNSIGNED NULL,
            path VARCHAR(1024) NOT NULL,
            source_file VARCHAR(255) NOT NULL,
            add_date DATETIME NULL,
            last_modified DATETIME NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_category_path (path(255), source_file),
            KEY idx_parent_id (parent_id),
            CONSTRAINT fk_categories_parent
                FOREIGN KEY (parent_id) REFERENCES categories(id)
                ON DELETE SET NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS bookmarks (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            title VARCHAR(1024) NOT NULL,
            raw_title VARCHAR(1024) NOT NULL,
            url TEXT NOT NULL,
            normalized_url TEXT NOT NULL,
            normalized_url_hash CHAR(64) NOT NULL,
            domain VARCHAR(255) NOT NULL,
            category_id BIGINT UNSIGNED NULL,
            category_path VARCHAR(1024) NOT NULL,
            add_date DATETIME NULL,
            icon MEDIUMTEXT NULL,
            source_file VARCHAR(255) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY uk_normalized_url_hash (normalized_url_hash),
            KEY idx_domain (domain),
            KEY idx_category_id (category_id),
            CONSTRAINT fk_bookmarks_category
                FOREIGN KEY (category_id) REFERENCES categories(id)
                ON DELETE SET NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS bookmark_occurrences (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            bookmark_id BIGINT UNSIGNED NOT NULL,
            source_file VARCHAR(255) NOT NULL,
            source_index INT NOT NULL,
            title VARCHAR(1024) NOT NULL,
            url TEXT NOT NULL,
            category_path VARCHAR(1024) NOT NULL,
            add_date DATETIME NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_source_position (source_file, source_index),
            KEY idx_occurrence_bookmark_id (bookmark_id),
            CONSTRAINT fk_bookmark_occurrences_bookmark
                FOREIGN KEY (bookmark_id) REFERENCES bookmarks(id)
                ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS tags (
            id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(255) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_tag_name (name)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS bookmark_tags (
            bookmark_id BIGINT UNSIGNED NOT NULL,
            tag_id BIGINT UNSIGNED NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (bookmark_id, tag_id),
            CONSTRAINT fk_bookmark_tags_bookmark
                FOREIGN KEY (bookmark_id) REFERENCES bookmarks(id)
                ON DELETE CASCADE,
            CONSTRAINT fk_bookmark_tags_tag
                FOREIGN KEY (tag_id) REFERENCES tags(id)
                ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ]
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)


def get_or_create_category(
    cur: pymysql.cursors.Cursor,
    path: tuple[str, ...],
    attrs_by_path: dict[tuple[str, ...], dict[str, str]],
    cache: dict[tuple[str, ...], int],
    source_name: str = SOURCE_NAME,
) -> int | None:
    if not path:
        return None
    if path in cache:
        return cache[path]

    parent_id = get_or_create_category(cur, path[:-1], attrs_by_path, cache, source_name)
    category_path = " / ".join(path)
    attrs = attrs_by_path.get(path, {})
    cur.execute(
        """
        INSERT INTO categories (name, parent_id, path, source_file, add_date, last_modified)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            id = LAST_INSERT_ID(id),
            name = VALUES(name),
            parent_id = VALUES(parent_id),
            add_date = VALUES(add_date),
            last_modified = VALUES(last_modified)
        """,
        (
            path[-1],
            parent_id,
            category_path,
            source_name,
            unix_to_datetime(attrs.get("ADD_DATE")),
            unix_to_datetime(attrs.get("LAST_MODIFIED")),
        ),
    )
    cache[path] = int(cur.lastrowid)
    return cache[path]


def get_or_create_tag(cur: pymysql.cursors.Cursor, name: str) -> int:
    cur.execute(
        """
        INSERT INTO tags (name)
        VALUES (%s)
        ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)
        """,
        (name[:255],),
    )
    return int(cur.lastrowid)


ProgressCallback = Callable[[int, str, dict[str, Any] | None], None]


def import_bookmarks(
    bookmark_file: Path | str | None = None,
    source_name: str | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    input_path = Path(bookmark_file) if bookmark_file is not None else BOOKMARK_FILE
    name = source_name or input_path.name

    def report(percent: int, message: str, extra: dict[str, Any] | None = None) -> None:
        if progress:
            progress(percent, message, extra)

    if not input_path.exists():
        raise FileNotFoundError(str(input_path))

    report(8, "验证文件", {"file": str(input_path)})
    raw_text = input_path.read_text(encoding="utf-8", errors="replace")
    if "<A " not in raw_text.upper() and "<DT>" not in raw_text.upper():
        raise ValueError("文件不像 Chrome/Netscape 书签 HTML")

    report(18, "解析书签文件")
    bookmarks, category_paths = parse_bookmarks(input_path)
    if not bookmarks:
        raise ValueError("没有解析到任何书签链接")
    source_hash = sha256(raw_text)

    attrs_by_path: dict[tuple[str, ...], dict[str, str]] = {}
    parser = BookmarkHTMLParser()
    parser.feed(raw_text)
    for category_path in parser.categories_seen:
        attrs_by_path[category_path] = {}

    report(30, "连接数据库", {"bookmarks": len(bookmarks), "categories": len(category_paths)})
    conn = pymysql.connect(**db_config())
    inserted_or_updated = 0
    occurrences = 0
    unique_domains: set[str] = set()
    tag_links = 0

    try:
        report(38, "检查数据库结构")
        create_schema(conn)
        with conn.cursor() as cur:
            report(46, "写入导入批次")
            cur.execute(
                """
                INSERT INTO import_batches (source_file, source_hash, bookmark_count)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    id = LAST_INSERT_ID(id),
                    bookmark_count = VALUES(bookmark_count),
                    imported_at = CURRENT_TIMESTAMP
                """,
                (name, source_hash, len(bookmarks)),
            )

            category_cache: dict[tuple[str, ...], int] = {}
            report(56, "更新文件夹分类")
            for category_path in sorted(category_paths, key=len):
                get_or_create_category(cur, category_path, attrs_by_path, category_cache, name)

            total = max(1, len(bookmarks))
            for source_index, item in enumerate(bookmarks, start=1):
                normalized = normalize_url(item.url)
                domain = domain_of(normalized)
                unique_domains.add(domain)
                category_path = tuple(item.category_path)
                category_id = get_or_create_category(cur, category_path, attrs_by_path, category_cache, name)

                cur.execute(
                    """
                    INSERT INTO bookmarks (
                        title, raw_title, url, normalized_url, normalized_url_hash,
                        domain, category_id, category_path, add_date, icon, source_file, enabled
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1)
                    ON DUPLICATE KEY UPDATE
                        title = VALUES(title),
                        raw_title = VALUES(raw_title),
                        url = VALUES(url),
                        domain = VALUES(domain),
                        category_id = VALUES(category_id),
                        category_path = VALUES(category_path),
                        add_date = VALUES(add_date),
                        icon = VALUES(icon),
                        source_file = VALUES(source_file),
                        enabled = 1,
                        id = LAST_INSERT_ID(id)
                    """,
                    (
                        item.title[:1024],
                        item.title[:1024],
                        item.url,
                        normalized,
                        sha256(normalized),
                        domain[:255],
                        category_id,
                        " / ".join(item.category_path),
                        unix_to_datetime(item.attrs.get("ADD_DATE")),
                        item.attrs.get("ICON"),
                        name,
                    ),
                )
                bookmark_id = int(cur.lastrowid)
                inserted_or_updated += 1

                cur.execute(
                    """
                    INSERT INTO bookmark_occurrences (
                        bookmark_id, source_file, source_index, title, url, category_path, add_date
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        bookmark_id = VALUES(bookmark_id),
                        title = VALUES(title),
                        url = VALUES(url),
                        category_path = VALUES(category_path),
                        add_date = VALUES(add_date)
                    """,
                    (
                        bookmark_id,
                        name,
                        source_index,
                        item.title[:1024],
                        item.url,
                        " / ".join(item.category_path),
                        unix_to_datetime(item.attrs.get("ADD_DATE")),
                    ),
                )
                occurrences += 1

                for tag in sorted(infer_tags(item, normalized)):
                    tag_id = get_or_create_tag(cur, tag)
                    cur.execute(
                        """
                        INSERT IGNORE INTO bookmark_tags (bookmark_id, tag_id)
                        VALUES (%s, %s)
                        """,
                        (bookmark_id, tag_id),
                    )
                    tag_links += cur.rowcount

                if source_index % 10 == 0 or source_index == total:
                    percent = 56 + int(source_index / total * 34)
                    report(percent, "更新书签数据", {"current": source_index, "total": total})

        report(94, "提交数据库更新")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "source": str(input_path),
        "source_name": name,
        "parsed_bookmarks": len(bookmarks),
        "category_paths": len(category_paths),
        "inserted_or_updated": inserted_or_updated,
        "occurrences": occurrences,
        "unique_domains": len(unique_domains),
        "tag_links_added": tag_links,
    }


if __name__ == "__main__":
    try:
        result = import_bookmarks()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise

    for key, value in result.items():
        print(f"{key}: {value}")
