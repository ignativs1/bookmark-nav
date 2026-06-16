from __future__ import annotations

import getpass
import html
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pymysql


ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PROJECT_ROOT = ROOT.parent
UPLOADS = ROOT / "uploads"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from import_bookmarks import import_bookmarks
from check_bookmark_links import check_bookmarks


IMPORT_TASKS: dict[str, dict[str, Any]] = {}
IMPORT_TASK_LOCK = threading.RLock()


def db_config() -> dict[str, Any]:
    password = os.getenv("BOOKMARKS_DB_PASSWORD")
    if not password:
        password = getpass.getpass("MySQL password: ")
    return {
        "host": os.getenv("BOOKMARKS_DB_HOST", "192.168.1.111"),
        "port": int(os.getenv("BOOKMARKS_DB_PORT", "3306")),
        "user": os.getenv("BOOKMARKS_DB_USER", "root"),
        "password": password,
        "database": os.getenv("BOOKMARKS_DB_NAME", "bookmarks"),
        "charset": "utf8mb4",
        "cursorclass": pymysql.cursors.DictCursor,
    }


def connect() -> pymysql.connections.Connection:
    return pymysql.connect(**db_config())


def json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else value.isoformat()
    return str(value)


def send_json(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    data = json.dumps(payload, ensure_ascii=False, default=json_default).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def send_text(handler: BaseHTTPRequestHandler, text: str, status: int = 200) -> None:
    data = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def send_download(handler: BaseHTTPRequestHandler, filename: str, content: str) -> None:
    data = content.encode("utf-8")
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def int_param(params: dict[str, list[str]], name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(params.get(name, [default])[0])
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def first_param(params: dict[str, list[str]], name: str, default: str = "") -> str:
    return params.get(name, [default])[0].strip()


def read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length <= 0:
        return {}
    data = handler.rfile.read(length)
    return json.loads(data.decode("utf-8"))


def sanitize_filename(value: str) -> str:
    value = Path(value.replace("\\", "/")).name
    value = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", value).strip("._")
    return value or "bookmarks.html"


def parse_multipart_file(handler: BaseHTTPRequestHandler, field_name: str) -> tuple[str, bytes]:
    content_type = handler.headers.get("Content-Type", "")
    match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
    if not match:
        raise ValueError("缺少上传边界")

    boundary = (match.group(1) or match.group(2)).encode("utf-8")
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length <= 0:
        raise ValueError("没有收到上传文件")
    if length > 20 * 1024 * 1024:
        raise ValueError("上传文件不能超过 20MB")

    body = handler.rfile.read(length)
    delimiter = b"--" + boundary
    for raw_part in body.split(delimiter):
        part = raw_part.strip(b"\r\n")
        if not part or part == b"--":
            continue
        header_blob, separator, content = part.partition(b"\r\n\r\n")
        if not separator:
            continue
        headers = header_blob.decode("utf-8", errors="replace")
        disposition = next((line for line in headers.splitlines() if line.lower().startswith("content-disposition:")), "")
        if f'name="{field_name}"' not in disposition:
            continue
        filename_match = re.search(r'filename="([^"]*)"', disposition)
        filename = sanitize_filename(filename_match.group(1) if filename_match else "bookmarks.html")
        return filename, content.rstrip(b"\r\n")

    raise ValueError("没有找到书签文件字段")


def task_snapshot(task_id: str) -> dict[str, Any]:
    with IMPORT_TASK_LOCK:
        task = IMPORT_TASKS.get(task_id)
        if not task:
            raise KeyError(task_id)
        return dict(task)


def update_import_task(task_id: str, **values: Any) -> None:
    with IMPORT_TASK_LOCK:
        task = IMPORT_TASKS[task_id]
        task.update(values)
        task["updated_at"] = datetime.now().isoformat(sep=" ", timespec="seconds")


def add_import_check(task_id: str, name: str, status: str, detail: str = "") -> None:
    with IMPORT_TASK_LOCK:
        IMPORT_TASKS[task_id].setdefault("checks", []).append({"name": name, "status": status, "detail": detail})
        IMPORT_TASKS[task_id]["updated_at"] = datetime.now().isoformat(sep=" ", timespec="seconds")


def run_import_task(task_id: str, file_path: Path, source_name: str) -> None:
    def progress(percent: int, message: str, extra: dict[str, Any] | None = None) -> None:
        mapped_percent = min(70, max(1, int(percent * 0.72)))
        update_import_task(task_id, percent=mapped_percent, message=message, extra=extra or {})

    try:
        update_import_task(task_id, status="running", percent=3, message="开始导入")
        add_import_check(task_id, "文件上传", "ok", source_name)
        if file_path.suffix.lower() not in {".html", ".htm"}:
            raise ValueError("请上传 Chrome 导出的 .html/.htm 书签文件")
        add_import_check(task_id, "文件类型", "ok", file_path.suffix.lower())

        result = import_bookmarks(file_path, source_name=source_name, progress=progress)
        add_import_check(task_id, "解析书签", "ok", f"{result['parsed_bookmarks']} 条链接")
        add_import_check(task_id, "更新分类", "ok", f"{result['category_paths']} 个文件夹")
        add_import_check(task_id, "更新链接", "ok", f"{result['inserted_or_updated']} 条")
        add_import_check(task_id, "更新标签", "ok", f"新增关联 {result['tag_links_added']} 条")
        add_import_check(task_id, "数据库提交", "ok")
        update_import_task(task_id, percent=70, check_percent=1, phase="check", message="开始巡检页面详情")

        def check_progress(index: int, total: int, bookmark_id: int | None) -> None:
            if total <= 0:
                update_import_task(task_id, percent=99, check_percent=100, phase="check", message="没有需要巡检的新链接")
                return
            check_percent = max(1, min(100, int(index / total * 100)))
            percent = 70 + int(index / total * 29)
            update_import_task(
                task_id,
                percent=min(99, percent),
                check_percent=check_percent,
                phase="check",
                message=f"巡检页面详情 {index}/{total}",
                extra={"checking_bookmark_id": bookmark_id, "checked": index, "total": total},
            )

        check_result = check_bookmarks(
            source_file=source_name,
            only_unchecked=True,
            retry_failed=False,
            timeout=8.0,
            delay=0.05,
            progress=check_progress,
        )
        add_import_check(task_id, "页面详情巡检", "ok", f"检查 {check_result['checked']} 条，成功 {check_result['ok']} 条，失败 {check_result['failed']} 条")
        result["link_check"] = check_result
        update_import_task(task_id, status="done", percent=100, check_percent=100, message="导入完成", result=result)
    except Exception as exc:
        add_import_check(task_id, "导入失败", "error", str(exc))
        update_import_task(task_id, status="error", percent=100, message="导入失败", error=str(exc))
    finally:
        try:
            file_path.unlink(missing_ok=True)
        except OSError:
            pass


def like_escape(value: str) -> str:
    return value


def repair_mojibake(value: str | None) -> str | None:
    if not value:
        return value
    markers = ("Ã", "Â", "Ä", "Å", "æ", "ç", "è", "é", "å", "ï¼", "\x80", "\x81", "\x82", "\x83", "\x84")
    if not any(marker in value for marker in markers):
        return value
    try:
        fixed = value.encode("latin1").decode("utf-8")
    except UnicodeError:
        return value
    original_score = sum(value.count(marker) for marker in markers)
    fixed_score = sum(fixed.count(marker) for marker in markers)
    return fixed if fixed_score < original_score else value


def text_quality(value: str | None) -> int:
    if not value:
        return -1000
    cjk = len(re.findall(r"[\u4e00-\u9fff]", value))
    ascii_letters = len(re.findall(r"[A-Za-z0-9]", value))
    bad = len(re.findall(r"[\u0080-\u009fÃÂÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞßàáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ¤½¼¦§¨©ª«¬®¯°±²³µ¶·¸¹º»]", value))
    replacement = value.count("\ufffd")
    return cjk * 5 + ascii_letters - bad * 4 - replacement * 12


def looks_broken(value: str | None) -> bool:
    if not value:
        return False
    bad = len(re.findall(r"[\u0080-\u009fÃÂÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞßàáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ¤½¼¦§¨©ª«¬®¯°±²³µ¶·¸¹º»]", value))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", value))
    return bad >= 3 and bad > cjk


def best_title(raw_title: str | None, page_title: str | None) -> str:
    raw = repair_mojibake(raw_title) or ""
    page = repair_mojibake(page_title) or ""
    if not page:
        return raw
    return page if text_quality(page) >= text_quality(raw) else raw


def fetch_bookmarks(params: dict[str, list[str]]) -> dict[str, Any]:
    q = first_param(params, "q")
    category = first_param(params, "category")
    tag = first_param(params, "tag")
    status = first_param(params, "status", "all")
    show_hidden = first_param(params, "hidden") == "1"
    page = int_param(params, "page", 1, 1, 100000)
    limit = int_param(params, "limit", 60, 10, 200)
    offset = (page - 1) * limit

    where = []
    values: list[Any] = []
    joins = ""

    if not show_hidden:
        where.append("b.enabled = 1")

    if q:
        needle = f"%{like_escape(q)}%"
        where.append(
            """
            (
                b.title LIKE %s
                OR b.page_title LIKE %s
                OR b.page_description LIKE %s
                OR b.domain LIKE %s
                OR b.normalized_url LIKE %s
                OR b.category_path LIKE %s
            )
            """
        )
        values.extend([needle] * 6)

    if category:
        where.append("b.category_path LIKE %s")
        values.append(f"{like_escape(category)}%")

    if status != "all":
        where.append("b.check_status = %s")
        values.append(status)

    if tag:
        joins = """
            JOIN bookmark_tags bt_filter ON bt_filter.bookmark_id = b.id
            JOIN tags t_filter ON t_filter.id = bt_filter.tag_id
        """
        where.append("t_filter.name = %s")
        values.append(tag)

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    sql = f"""
        SELECT
            b.id,
            b.title,
            b.page_title,
            b.normalized_url,
            b.final_url,
            b.domain,
            b.category_path,
            b.check_status,
            b.http_status,
            b.response_ms,
            b.page_description,
            b.last_error,
            b.last_checked_at,
            b.enabled,
            GROUP_CONCAT(DISTINCT t.name ORDER BY t.name SEPARATOR ',') AS tags
        FROM bookmarks b
        {joins}
        LEFT JOIN bookmark_tags bt ON bt.bookmark_id = b.id
        LEFT JOIN tags t ON t.id = bt.tag_id
        {where_sql}
        GROUP BY b.id
        ORDER BY
            CASE b.check_status
                WHEN 'ok' THEN 0
                WHEN 'http_error' THEN 1
                WHEN 'error' THEN 2
                ELSE 3
            END,
            b.domain,
            b.id
        LIMIT %s OFFSET %s
    """

    count_sql = f"""
        SELECT COUNT(DISTINCT b.id) AS total
        FROM bookmarks b
        {joins}
        {where_sql}
    """

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(count_sql, values)
            total = cur.fetchone()["total"]
            cur.execute(sql, [*values, limit, offset])
            rows = cur.fetchall()

    for row in rows:
        for key in ("title", "page_title", "page_description", "last_error"):
            row[key] = repair_mojibake(row.get(key))
        row["display_title"] = best_title(row.get("title"), row.get("page_title"))
        row["tags"] = [tag for tag in (row.get("tags") or "").split(",") if tag]
        row["url"] = row.get("final_url") or row.get("normalized_url")
        if row.get("page_description"):
            row["page_description"] = re.sub(r"\s+", " ", row["page_description"]).strip()[:240]
            if looks_broken(row["page_description"]):
                row["page_description"] = None
        if row.get("last_error"):
            row["last_error"] = re.sub(r"\s+", " ", row["last_error"]).strip()[:240]

    return {"items": rows, "total": total, "page": page, "limit": limit}


def fetch_all_bookmarks(params: dict[str, list[str]]) -> list[dict[str, Any]]:
    first_page_params = {key: list(value) for key, value in params.items()}
    first_page_params["page"] = ["1"]
    first_page_params["limit"] = ["200"]
    first_page = fetch_bookmarks(first_page_params)
    items = list(first_page["items"])
    total = int(first_page["total"])
    page = 2
    while len(items) < total:
        page_params = {key: list(value) for key, value in params.items()}
        page_params["page"] = [str(page)]
        page_params["limit"] = ["200"]
        payload = fetch_bookmarks(page_params)
        items.extend(payload["items"])
        page += 1
    return items


def chrome_bookmarks_html(params: dict[str, list[str]]) -> str:
    items = fetch_all_bookmarks(params)
    now = str(int(time.time()))
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        grouped.setdefault(item.get("category_path") or "未分类", []).append(item)

    lines = [
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
        "<!-- This is an automatically generated file.",
        "     It will be read and overwritten.",
        "     DO NOT EDIT! -->",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
        "<TITLE>Bookmarks</TITLE>",
        "<H1>Bookmarks</H1>",
        "<DL><p>",
    ]

    for category_path in sorted(grouped):
        lines.append(f'    <DT><H3 ADD_DATE="{now}" LAST_MODIFIED="{now}">{html.escape(category_path)}</H3>')
        lines.append("    <DL><p>")
        for item in grouped[category_path]:
            title = html.escape(item.get("display_title") or item.get("title") or item.get("url") or "")
            url = html.escape(item.get("url") or item.get("normalized_url") or "", quote=True)
            lines.append(f'        <DT><A HREF="{url}" ADD_DATE="{now}">{title}</A>')
        lines.append("    </DL><p>")
    lines.append("</DL><p>")
    return "\n".join(lines)


def fetch_categories(show_hidden: bool = False) -> list[dict[str, Any]]:
    where = "" if show_hidden else "WHERE enabled = 1"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT category_path AS path, COUNT(*) AS count
                FROM bookmarks
                {where}
                GROUP BY category_path
                ORDER BY category_path
                """
            )
            return cur.fetchall()


def fetch_tags(show_hidden: bool = False) -> list[dict[str, Any]]:
    enabled_sql = "" if show_hidden else "WHERE b.enabled = 1"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT t.name, COUNT(DISTINCT b.id) AS count
                FROM tags t
                JOIN bookmark_tags bt ON bt.tag_id = t.id
                JOIN bookmarks b ON b.id = bt.bookmark_id
                {enabled_sql}
                GROUP BY t.id, t.name
                ORDER BY count DESC, t.name
                LIMIT 80
                """
            )
            return cur.fetchall()


def fetch_stats() -> dict[str, Any]:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(enabled = 1) AS enabled,
                    SUM(enabled = 0) AS hidden,
                    SUM(enabled = 1 AND check_status = 'ok') AS ok_count,
                    SUM(enabled = 1 AND check_status = 'http_error') AS http_error_count,
                    SUM(enabled = 1 AND check_status = 'error') AS error_count
                FROM bookmarks
                """
            )
            stats = cur.fetchone()
            cur.execute(
                """
                SELECT domain, COUNT(*) AS count
                FROM bookmarks
                WHERE enabled = 1
                GROUP BY domain
                ORDER BY count DESC, domain
                LIMIT 8
                """
            )
            stats["top_domains"] = cur.fetchall()
            return stats


def update_enabled(bookmark_id: int, enabled: int) -> dict[str, Any]:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE bookmarks SET enabled = %s WHERE id = %s", (enabled, bookmark_id))
            conn.commit()
            return {"id": bookmark_id, "enabled": enabled, "updated": cur.rowcount}


def update_bookmark_category(bookmark_id: int, category_path: str) -> dict[str, Any]:
    category_path = category_path.strip()
    if not category_path:
        raise ValueError("缺少目标分类")

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM categories WHERE path = %s", (category_path,))
            if int(cur.fetchone()["count"] or 0) == 0:
                raise ValueError("目标分类不存在")

            cur.execute("SELECT category_path FROM bookmarks WHERE id = %s", (bookmark_id,))
            bookmark = cur.fetchone()
            if not bookmark:
                raise ValueError("书签不存在")

            old_path = bookmark.get("category_path")
            cur.execute("UPDATE bookmarks SET category_path = %s WHERE id = %s", (category_path, bookmark_id))
            updated_bookmarks = cur.rowcount
            cur.execute(
                "UPDATE bookmark_occurrences SET category_path = %s WHERE bookmark_id = %s",
                (category_path, bookmark_id),
            )
            updated_occurrences = cur.rowcount
            conn.commit()

    return {
        "id": bookmark_id,
        "old_path": old_path,
        "new_path": category_path,
        "updated_bookmarks": updated_bookmarks,
        "updated_occurrences": updated_occurrences,
    }


def renamed_category_path(old_path: str, new_name: str) -> str:
    parts = [part.strip() for part in old_path.split(" / ") if part.strip()]
    if not parts:
        return new_name
    parts[-1] = new_name
    return " / ".join(parts)


def replace_category_prefix(value: str | None, old_path: str, new_path: str) -> str | None:
    if not value:
        return value
    if value == old_path:
        return new_path
    prefix = f"{old_path} / "
    if value.startswith(prefix):
        return f"{new_path}{value[len(old_path):]}"
    return value


def rename_category(old_path: str, new_name: str) -> dict[str, Any]:
    old_path = old_path.strip()
    new_name = new_name.strip()
    if not old_path:
        raise ValueError("缺少原分类路径")
    if not new_name:
        raise ValueError("分类名称不能为空")
    if "/" in new_name or "\\" in new_name:
        raise ValueError("分类名称不能包含斜杠")

    new_path = renamed_category_path(old_path, new_name)
    if new_path == old_path:
        return {
            "old_path": old_path,
            "new_path": new_path,
            "updated_categories": 0,
            "updated_bookmarks": 0,
            "updated_occurrences": 0,
        }

    like_path = f"{old_path} / %"
    updated_categories = 0
    updated_bookmarks = 0
    updated_occurrences = 0

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, path, name FROM categories WHERE path = %s OR path LIKE %s",
                (old_path, like_path),
            )
            categories = cur.fetchall()
            if not categories:
                cur.execute(
                    "SELECT COUNT(*) AS count FROM bookmarks WHERE category_path = %s OR category_path LIKE %s",
                    (old_path, like_path),
                )
                if int(cur.fetchone()["count"] or 0) == 0:
                    raise ValueError("未找到分类")

            for category in categories:
                next_path = replace_category_prefix(category["path"], old_path, new_path)
                next_name = new_name if category["path"] == old_path else category["name"]
                cur.execute(
                    "UPDATE categories SET path = %s, name = %s WHERE id = %s",
                    (next_path, next_name, category["id"]),
                )
                updated_categories += cur.rowcount

            cur.execute(
                "SELECT id, category_path FROM bookmarks WHERE category_path = %s OR category_path LIKE %s",
                (old_path, like_path),
            )
            for bookmark in cur.fetchall():
                next_path = replace_category_prefix(bookmark["category_path"], old_path, new_path)
                cur.execute("UPDATE bookmarks SET category_path = %s WHERE id = %s", (next_path, bookmark["id"]))
                updated_bookmarks += cur.rowcount

            cur.execute(
                "SELECT id, category_path FROM bookmark_occurrences WHERE category_path = %s OR category_path LIKE %s",
                (old_path, like_path),
            )
            for occurrence in cur.fetchall():
                next_path = replace_category_prefix(occurrence["category_path"], old_path, new_path)
                cur.execute(
                    "UPDATE bookmark_occurrences SET category_path = %s WHERE id = %s",
                    (next_path, occurrence["id"]),
                )
                updated_occurrences += cur.rowcount

            conn.commit()

    return {
        "old_path": old_path,
        "new_path": new_path,
        "updated_categories": updated_categories,
        "updated_bookmarks": updated_bookmarks,
        "updated_occurrences": updated_occurrences,
    }


class NavHandler(BaseHTTPRequestHandler):
    server_version = "BookmarkNav/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        try:
            if parsed.path == "/":
                self.serve_file(STATIC / "index.html", "text/html; charset=utf-8")
            elif parsed.path == "/styles.css":
                self.serve_file(STATIC / "styles.css", "text/css; charset=utf-8")
            elif parsed.path == "/app.js":
                self.serve_file(STATIC / "app.js", "application/javascript; charset=utf-8")
            elif parsed.path == "/api/bookmarks":
                send_json(self, fetch_bookmarks(params))
            elif parsed.path == "/api/categories":
                send_json(self, fetch_categories(first_param(params, "hidden") == "1"))
            elif parsed.path == "/api/tags":
                send_json(self, fetch_tags(first_param(params, "hidden") == "1"))
            elif parsed.path == "/api/stats":
                send_json(self, fetch_stats())
            elif re.fullmatch(r"/api/import/[0-9a-f-]+", parsed.path):
                task_id = parsed.path.rsplit("/", 1)[-1]
                try:
                    send_json(self, task_snapshot(task_id))
                except KeyError:
                    send_json(self, {"error": "NotFound", "message": "导入任务不存在"}, HTTPStatus.NOT_FOUND)
            elif parsed.path == "/export/chrome-bookmarks.html":
                send_download(self, "chrome-bookmarks.html", chrome_bookmarks_html(params))
            else:
                send_text(self, "Not found", HTTPStatus.NOT_FOUND)
        except Exception as exc:
            send_json(self, {"error": type(exc).__name__, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/import":
            try:
                filename, content = parse_multipart_file(self, "bookmark_file")
                UPLOADS.mkdir(parents=True, exist_ok=True)
                task_id = uuid.uuid4().hex
                saved_path = UPLOADS / f"{task_id}_{filename}"
                saved_path.write_bytes(content)
                now = datetime.now().isoformat(sep=" ", timespec="seconds")
                with IMPORT_TASK_LOCK:
                    IMPORT_TASKS[task_id] = {
                        "id": task_id,
                        "status": "queued",
                        "percent": 0,
                        "message": "等待导入",
                        "checks": [],
                        "result": None,
                        "error": None,
                        "created_at": now,
                        "updated_at": now,
                    }
                thread = threading.Thread(target=run_import_task, args=(task_id, saved_path, filename), daemon=True)
                thread.start()
                send_json(self, task_snapshot(task_id), HTTPStatus.ACCEPTED)
            except ValueError as exc:
                send_json(self, {"error": "ValueError", "message": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                send_json(self, {"error": type(exc).__name__, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if parsed.path == "/api/categories/rename":
            try:
                payload = read_json_body(self)
                send_json(self, rename_category(str(payload.get("path", "")), str(payload.get("name", ""))))
            except ValueError as exc:
                send_json(self, {"error": "ValueError", "message": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                send_json(self, {"error": type(exc).__name__, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        category_match = re.fullmatch(r"/api/bookmarks/(\d+)/category", parsed.path)
        if category_match:
            try:
                payload = read_json_body(self)
                send_json(self, update_bookmark_category(int(category_match.group(1)), str(payload.get("path", ""))))
            except ValueError as exc:
                send_json(self, {"error": "ValueError", "message": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                send_json(self, {"error": type(exc).__name__, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        match = re.fullmatch(r"/api/bookmarks/(\d+)/(hide|delete|restore)", parsed.path)
        if not match:
            send_text(self, "Not found", HTTPStatus.NOT_FOUND)
            return

        bookmark_id = int(match.group(1))
        enabled = 1 if match.group(2) == "restore" else 0
        try:
            send_json(self, update_enabled(bookmark_id, enabled))
        except Exception as exc:
            send_json(self, {"error": type(exc).__name__, "message": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def serve_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            send_text(self, "Not found", HTTPStatus.NOT_FOUND)
            return
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        print("%s - %s" % (self.address_string(), format % args))


def main() -> None:
    host = os.getenv("BOOKMARKS_NAV_HOST", "127.0.0.1")
    port = int(os.getenv("BOOKMARKS_NAV_PORT", "8765"))
    server = ThreadingHTTPServer((host, port), NavHandler)
    print(f"Bookmark navigation server: http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
