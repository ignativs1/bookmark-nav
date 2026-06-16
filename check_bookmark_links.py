from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import time
from datetime import datetime
from email.message import Message
from typing import Any
from urllib.parse import urlsplit

import pymysql
import requests
from bs4 import BeautifulSoup


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36 BookmarkChecker/1.0"
)
MAX_READ_BYTES = 1024 * 1024
MAX_TEXT_CHARS = 60000
MAX_ERROR_CHARS = 4000


DETAIL_COLUMNS = {
    "is_alive": "TINYINT(1) NULL",
    "check_status": "VARCHAR(32) NULL",
    "http_status": "INT NULL",
    "final_url": "TEXT NULL",
    "final_domain": "VARCHAR(255) NULL",
    "content_type": "VARCHAR(255) NULL",
    "content_length": "INT NULL",
    "response_ms": "INT NULL",
    "page_title": "VARCHAR(1024) NULL",
    "page_description": "TEXT NULL",
    "page_text": "MEDIUMTEXT NULL",
    "content_hash": "CHAR(64) NULL",
    "page_detail_json": "MEDIUMTEXT NULL",
    "last_error": "TEXT NULL",
    "last_checked_at": "DATETIME NULL",
}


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


def sha256(value: bytes | str) -> str:
    if isinstance(value, str):
        value = value.encode("utf-8", errors="replace")
    return hashlib.sha256(value).hexdigest()


def clean_text(value: str | None, limit: int | None = None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if limit and len(text) > limit:
        return text[:limit]
    return text


def choose_encoding(response: requests.Response, content: bytes) -> str:
    content_type = response.headers.get("Content-Type", "")
    message = Message()
    message["content-type"] = content_type
    charset = message.get_content_charset()
    if charset:
        return charset

    head = content[:4096].decode("ascii", errors="ignore")
    match = re.search(r"<meta[^>]+charset=[\"']?([a-zA-Z0-9._-]+)", head, re.I)
    if match:
        return match.group(1)

    apparent = response.apparent_encoding
    if apparent:
        return apparent
    return "utf-8"


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    netloc = urlsplit(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def ensure_detail_columns(conn: pymysql.connections.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM bookmarks")
        existing = {row[0] for row in cur.fetchall()}
        missing = [(name, ddl) for name, ddl in DETAIL_COLUMNS.items() if name not in existing]
        for name, ddl in missing:
            cur.execute(f"ALTER TABLE bookmarks ADD COLUMN {name} {ddl}")
        if missing:
            index_statements = [
                "ALTER TABLE bookmarks ADD INDEX idx_check_status (check_status)",
                "ALTER TABLE bookmarks ADD INDEX idx_last_checked_at (last_checked_at)",
                "ALTER TABLE bookmarks ADD INDEX idx_final_domain (final_domain)",
            ]
            for statement in index_statements:
                try:
                    cur.execute(statement)
                except pymysql.err.OperationalError as exc:
                    if exc.args and exc.args[0] == 1061:
                        continue
                    raise
    conn.commit()


def fetch_page(url: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    result: dict[str, Any] = {
        "is_alive": 0,
        "check_status": "error",
        "http_status": None,
        "final_url": None,
        "final_domain": None,
        "content_type": None,
        "content_length": None,
        "response_ms": None,
        "page_title": None,
        "page_description": None,
        "page_text": None,
        "content_hash": None,
        "page_detail_json": None,
        "last_error": None,
        "last_checked_at": datetime.now(),
    }

    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError(f"unsupported URL scheme: {parsed.scheme or '(empty)'}")

        with requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
            allow_redirects=True,
            timeout=(timeout, timeout),
            stream=True,
        ) as response:
            content_type = response.headers.get("Content-Type", "")
            content_length_header = response.headers.get("Content-Length")
            body = bytearray()

            for chunk in response.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                body.extend(chunk)
                if len(body) >= MAX_READ_BYTES:
                    break

            elapsed_ms = int((time.monotonic() - started) * 1000)
            final_url = response.url
            content = bytes(body)

            result.update(
                {
                    "is_alive": 1 if response.ok else 0,
                    "check_status": "ok" if response.ok else "http_error",
                    "http_status": response.status_code,
                    "final_url": final_url,
                    "final_domain": domain_of(final_url),
                    "content_type": clean_text(content_type, 255),
                    "content_length": int(content_length_header) if content_length_header and content_length_header.isdigit() else len(content),
                    "response_ms": elapsed_ms,
                    "content_hash": sha256(content),
                }
            )

            text = ""
            if "text/html" in content_type.lower() or "application/xhtml" in content_type.lower():
                text = content.decode(choose_encoding(response, content), errors="replace")
                extracted = extract_html(text)
                result.update(extracted)
            elif content_type.lower().startswith("text/"):
                text = content.decode(choose_encoding(response, content), errors="replace")
                result["page_text"] = clean_text(text, MAX_TEXT_CHARS)

            detail = {
                "checked_at": result["last_checked_at"].isoformat(timespec="seconds"),
                "requested_url": url,
                "final_url": result["final_url"],
                "status_code": result["http_status"],
                "ok": bool(result["is_alive"]),
                "content_type": result["content_type"],
                "content_length": result["content_length"],
                "response_ms": result["response_ms"],
                "truncated": len(content) >= MAX_READ_BYTES,
            }
            result["page_detail_json"] = json.dumps(detail, ensure_ascii=False)
            return result

    except requests.RequestException as exc:
        result["response_ms"] = int((time.monotonic() - started) * 1000)
        result["last_error"] = clean_text(f"{type(exc).__name__}: {exc}", MAX_ERROR_CHARS)
        result["page_detail_json"] = json.dumps(
            {
                "checked_at": result["last_checked_at"].isoformat(timespec="seconds"),
                "requested_url": url,
                "ok": False,
                "error": result["last_error"],
                "response_ms": result["response_ms"],
            },
            ensure_ascii=False,
        )
        return result
    except Exception as exc:
        result["response_ms"] = int((time.monotonic() - started) * 1000)
        result["last_error"] = clean_text(f"{type(exc).__name__}: {exc}", MAX_ERROR_CHARS)
        result["page_detail_json"] = json.dumps(
            {
                "checked_at": result["last_checked_at"].isoformat(timespec="seconds"),
                "requested_url": url,
                "ok": False,
                "error": result["last_error"],
                "response_ms": result["response_ms"],
            },
            ensure_ascii=False,
        )
        return result


def extract_html(markup: str) -> dict[str, str | None]:
    soup = BeautifulSoup(markup, "html.parser")

    for tag in soup(["script", "style", "noscript", "svg", "canvas"]):
        tag.decompose()

    title = soup.title.get_text(" ", strip=True) if soup.title else None
    description = None
    desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if not desc_tag:
        desc_tag = soup.find("meta", attrs={"property": re.compile(r"^og:description$", re.I)})
    if desc_tag:
        description = desc_tag.get("content")

    text = soup.get_text(" ", strip=True)

    return {
        "page_title": clean_text(title, 1024),
        "page_description": clean_text(description),
        "page_text": clean_text(text, MAX_TEXT_CHARS),
    }


def select_bookmarks(
    conn: pymysql.connections.Connection,
    limit: int | None,
    only_unchecked: bool,
    retry_failed: bool,
    source_file: str | None = None,
    bookmark_ids: list[int] | None = None,
) -> list[tuple[int, str]]:
    where = []
    if only_unchecked:
        where.append("last_checked_at IS NULL")
    if not retry_failed:
        where.append("(check_status IS NULL OR check_status <> 'error')")
    values: list[Any] = []
    if source_file:
        where.append("source_file = %s")
        values.append(source_file)
    if bookmark_ids:
        placeholders = ", ".join(["%s"] * len(bookmark_ids))
        where.append(f"id IN ({placeholders})")
        values.extend(bookmark_ids)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    limit_sql = " LIMIT %s" if limit else ""
    sql = f"SELECT id, normalized_url FROM bookmarks {where_sql} ORDER BY id{limit_sql}"

    with conn.cursor() as cur:
        if limit:
            values.append(limit)
        cur.execute(sql, values or None)
        return [(int(row[0]), row[1]) for row in cur.fetchall()]


def update_bookmark(conn: pymysql.connections.Connection, bookmark_id: int, detail: dict[str, Any]) -> None:
    columns = list(DETAIL_COLUMNS)
    assignments = ", ".join(f"{column} = %s" for column in columns)
    values = [detail.get(column) for column in columns]
    values.append(bookmark_id)

    conn.ping()
    with conn.cursor() as cur:
        cur.execute(f"UPDATE bookmarks SET {assignments} WHERE id = %s", values)
    conn.commit()


def check_bookmarks(
    *,
    source_file: str | None = None,
    bookmark_ids: list[int] | None = None,
    limit: int | None = None,
    only_unchecked: bool = True,
    retry_failed: bool = False,
    timeout: float = 12.0,
    delay: float = 0.2,
    progress: Any | None = None,
) -> dict[str, Any]:
    conn = pymysql.connect(**db_config())
    try:
        ensure_detail_columns(conn)
        rows = select_bookmarks(
            conn,
            limit=limit,
            only_unchecked=only_unchecked,
            retry_failed=retry_failed,
            source_file=source_file,
            bookmark_ids=bookmark_ids,
        )
        total = len(rows)
        ok_count = 0
        failed_count = 0

        for index, (bookmark_id, url) in enumerate(rows, start=1):
            if progress:
                progress(index - 1, total, bookmark_id)
            detail = fetch_page(url, timeout=timeout)
            try:
                update_bookmark(conn, bookmark_id, detail)
            except pymysql.err.OperationalError:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = pymysql.connect(**db_config())
                update_bookmark(conn, bookmark_id, detail)

            if detail.get("is_alive"):
                ok_count += 1
            else:
                failed_count += 1

            if delay > 0:
                time.sleep(delay)

        if progress:
            progress(total, total, None)
        return {"checked": total, "ok": ok_count, "failed": failed_count}
    finally:
        conn.close()


def run_check(args: argparse.Namespace) -> None:
    def print_progress(index: int, total: int, bookmark_id: int | None) -> None:
        if bookmark_id is not None:
            print(f"[{index + 1}/{total}] id={bookmark_id}")

    result = check_bookmarks(
        source_file=args.source_file,
        bookmark_ids=args.ids,
        limit=args.limit,
        only_unchecked=not args.all,
        retry_failed=args.retry_failed,
        timeout=args.timeout,
        delay=args.delay,
        progress=print_progress,
    )
    print(f"to_check: {result['checked']}")
    print(f"done: ok={result['ok']}, failed={result['failed']}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check bookmark URLs and update page detail columns.")
    parser.add_argument("--limit", type=int, default=None, help="Only check the first N selected bookmarks.")
    parser.add_argument("--all", action="store_true", help="Recheck all bookmarks instead of only unchecked rows.")
    parser.add_argument("--retry-failed", action="store_true", help="Include rows whose previous check_status was error.")
    parser.add_argument("--timeout", type=float, default=12.0, help="Connect/read timeout seconds. Default: 12.")
    parser.add_argument("--delay", type=float, default=0.2, help="Delay between requests. Default: 0.2 seconds.")
    parser.add_argument("--source-file", default=None, help="Only check bookmarks from a specific source_file.")
    parser.add_argument("--ids", type=int, nargs="*", default=None, help="Only check these bookmark IDs.")
    return parser.parse_args()


if __name__ == "__main__":
    run_check(parse_args())
