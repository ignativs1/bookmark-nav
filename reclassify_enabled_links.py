# -*- coding: utf-8 -*-
from __future__ import annotations

import getpass
import os
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

import pymysql


DB_CONFIG = {
    "host": "192.168.1.111",
    "port": 3306,
    "user": "root",
    "password": os.getenv("BOOKMARKS_DB_PASSWORD") or getpass.getpass("MySQL password: "),
    "database": "bookmarks",
    "charset": "utf8mb4",
    "autocommit": False,
}


@dataclass(frozen=True)
class Category:
    key: str
    name: str
    path: str


CATEGORIES = {
    "github": Category("github", "GitHub项目", "书签栏 / GitHub项目"),
    "amazon": Category("amazon", "亚马逊", "书签栏 / 04_电商选品 / 亚马逊"),
    "ai": Category("ai", "AI工具与模型", "书签栏 / 01_AI与开发 / AI工具与模型"),
    "dev": Category("dev", "开发文档与教程", "书签栏 / 01_AI与开发 / 开发文档与教程"),
    "deploy": Category("deploy", "系统与部署资料", "书签栏 / 01_AI与开发 / 系统与部署资料"),
    "pdf": Category("pdf", "PDF与文档", "书签栏 / 02_工具箱 / PDF与文档"),
    "image": Category("image", "图片与设计工具", "书签栏 / 02_工具箱 / 图片与设计工具"),
    "online": Category("online", "在线工具", "书签栏 / 02_工具箱 / 在线工具"),
    "cloud": Category("cloud", "网盘与下载", "书签栏 / 02_工具箱 / 网盘与下载"),
    "software": Category("software", "软件与下载", "书签栏 / 02_工具箱 / 软件与下载"),
    "research": Category("research", "调研工具", "书签栏 / 04_电商选品 / 调研工具"),
    "sports": Category("sports", "体育与教育查询", "书签栏 / 05_工作业务与资料 / 体育与教育查询"),
    "media": Category("media", "视频与媒体", "书签栏 / 05_工作业务与资料 / 视频与媒体"),
    "work": Category("work", "工作与业务", "书签栏 / 05_工作业务与资料 / 工作与业务"),
    "resource": Category("resource", "资源", "书签栏 / 资源"),
    "unknown": Category("unknown", "未分类", "书签栏 / 未分类"),
}


def contains_any(text: str, needles: Iterable[str]) -> bool:
    return any(needle in text for needle in needles)


def classify(row: tuple) -> str:
    _, title, domain, url, page_title, description = row
    haystack = " ".join(str(value or "") for value in (title, domain, url, page_title, description)).lower()
    domain = (domain or "").lower()
    url = (url or "").lower()

    if "github.com" in domain or "github.com" in url or "github" in url:
        return "github"
    if "amazon." in domain or "amazon." in url or "aws.amazon" in domain:
        return "amazon"
    if contains_any(haystack, ["tennis", "网球", "cctv-5", "体育", "sport.gov.cn", "court.gov.cn", "chinatax", "youzy.cn"]):
        return "sports"
    if contains_any(domain, ["bilibili.com", "youtube.com", "youku.com", "cctv.com", "weibo.com", "xiaoyuzhoufm.com", "douban.com"]) or contains_any(
        haystack, ["直播", "视频", "媒体", "播客"]
    ):
        return "media"
    if contains_any(
        haystack,
        ["openai", "chatgpt", "claude", "gemini", "doubao", "deepseek", "aistudio", "civitai", "stable diffusion", "lora", "controlnet"],
    ) or contains_any(domain, ["openai", "doubao", "deepseek", "civitai", "modelscope", "huggingface"]):
        return "ai"
    if contains_any(domain, ["learn.microsoft.com", "cnblogs.com", "csdn.net", "runoob.com", "oschina.net", "jianshu.com"]) or contains_any(
        haystack, ["教程", "文档", "docs", "documentation", "asp.net", "mvc", ".net", "openwrt", "docker"]
    ):
        return "dev"
    if contains_any(haystack, ["nas", "openwrt", "docker", "服务器", "部署", "vps", "dns", "nextcloud", "immich", "webdav"]):
        return "deploy"
    if ".pdf" in url or contains_any(haystack, ["pdf", "文档", "sheet", "docs.qq.com"]):
        return "pdf"
    if contains_any(domain, ["pexels.com", "remove.bg", "rawpixel.com", "creativefabrica.com", "creativemarket.com", "color4bg.com", "imagesplitter", "imageonline"]) or contains_any(
        haystack, ["图片", "素材", "设计", "水彩", "背景", "花卉", "抠图", "image"]
    ):
        return "image"
    if contains_any(domain, ["aliyundrive.com", "pan.xunlei.com", "hub.docker.com"]) or contains_any(haystack, ["网盘", "下载", "磁力", "bt", "torrent", "资源下载"]):
        return "cloud"
    if contains_any(haystack, ["软件", "app", "ios", "mac", "windows", "photoshop", "sideloadly", "icloud"]) or contains_any(domain, ["ghxi.com", "jb51.net", "pc6.com", "icloud.com"]):
        return "software"
    if contains_any(haystack, ["选品", "关键词", "seller", "made-in-china", "builtwith", "amz123", "sellersprite", "电商"]) or contains_any(
        domain, ["made-in-china.com", "builtwith.com", "sellersprite.com", "amz123.com"]
    ):
        return "research"
    if "tool" in domain or contains_any(haystack, ["工具", "生成器", "格式化", "查询"]):
        return "online"
    if contains_any(haystack, ["采购", "供应商", "业务", "工作", "邮箱", "mail", "console.aliyun", "税务"]):
        return "work"
    if contains_any(haystack, ["资源", "导航", "搜索"]):
        return "resource"
    return "unknown"


def ensure_category(cur, category: Category, cache: dict[str, int]) -> int:
    if category.path in cache:
        return cache[category.path]

    parent_id = None
    parts = category.path.split(" / ")
    for index in range(len(parts)):
        path = " / ".join(parts[: index + 1])
        name = parts[index]
        if path in cache:
            parent_id = cache[path]
            continue
        cur.execute("SELECT id FROM categories WHERE path=%s", (path,))
        row = cur.fetchone()
        if row:
            category_id = row[0]
            cur.execute("UPDATE categories SET name=%s,parent_id=%s,source_file=%s WHERE id=%s", (name, parent_id, "manual", category_id))
        else:
            cur.execute("INSERT INTO categories (name,parent_id,path,source_file) VALUES (%s,%s,%s,%s)", (name, parent_id, path, "manual"))
            category_id = cur.lastrowid
        cache[path] = category_id
        parent_id = category_id

    return cache[category.path]


def run() -> None:
    conn = pymysql.connect(**DB_CONFIG)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id,title,domain,normalized_url,page_title,page_description FROM bookmarks WHERE enabled=1 ORDER BY id")
            rows = cur.fetchall()

            assignments = [(row[0], classify(row)) for row in rows]
            counts = Counter(key for _, key in assignments)

            category_cache: dict[str, int] = {}
            category_ids = {key: ensure_category(cur, category, category_cache) for key, category in CATEGORIES.items()}

            updated = 0
            for bookmark_id, key in assignments:
                category = CATEGORIES[key]
                cur.execute(
                    "UPDATE bookmarks SET category_id=%s, category_path=%s WHERE id=%s",
                    (category_ids[key], category.path, bookmark_id),
                )
                updated += cur.rowcount
                cur.execute(
                    "UPDATE bookmark_occurrences SET category_path=%s WHERE bookmark_id=%s",
                    (category.path, bookmark_id),
                )

            conn.commit()

        print(f"enabled_links: {len(rows)}")
        print(f"updated_bookmarks: {updated}")
        for key, count in counts.most_common():
            print(f"{CATEGORIES[key].path}: {count}")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
