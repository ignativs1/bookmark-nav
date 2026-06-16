# 书签导航系统需求文档

## 1. 背景

用户有一份 Chrome/Netscape 格式书签文件，需要将其中链接导入 MySQL 数据库，进行清洗、分类、可用性检测，并提供一个本地网页导航页用于查看、筛选、删除和导出书签。

当前数据库：

- 数据库名：`bookmarks`
- 地址：`192.168.1.111:3306`
- 用户：`root`
- 密码通过环境变量 `BOOKMARKS_DB_PASSWORD` 提供

当前本地导航页：

- 地址：`http://127.0.0.1:8765`
- 服务入口：`nav_app/server.py`

## 2. 已完成需求

### 2.1 环境安装

- 安装 Node.js。
- 安装 Python。
- 安装 Python 依赖：
  - `PyMySQL`
  - `requests`
  - `beautifulsoup4`
  - `ftfy`

### 2.2 数据库连接验证

- 验证 MySQL 服务端口 `3306` 可连接。
- 验证 `bookmarks` 数据库可访问。
- 确认 MySQL 版本为 `5.7.44`。

### 2.3 书签导入数据库

来源文件：

- `C:\Users\Administrator\Documents\bookmarks_2026_6_14.html`

导入脚本：

- `import_bookmarks.py`

导入内容：

- 解析 Netscape Bookmark HTML。
- 提取文件夹结构。
- 提取链接标题、URL、图标、添加时间。
- URL 规范化。
- 去除常见追踪参数。
- 按规范化 URL 去重。
- 保留原始出现记录。

数据库表：

- `import_batches`
- `categories`
- `bookmarks`
- `bookmark_occurrences`
- `tags`
- `bookmark_tags`

导入结果：

- 原始书签出现记录：`447`
- 去重后链接主表：`435`
- 原始分类：`27`

### 2.4 链接可用性巡检

巡检脚本：

- `check_bookmark_links.py`

功能：

- 逐条读取数据库链接。
- 请求页面。
- 判断是否可访问。
- 获取 HTTP 状态码。
- 获取最终跳转 URL。
- 获取页面标题。
- 获取页面描述。
- 获取页面正文摘要。
- 记录响应时间。
- 记录错误原因。
- 支持断点续跑。
- 支持全量重新巡检。

写入字段：

- `is_alive`
- `check_status`
- `http_status`
- `final_url`
- `final_domain`
- `content_type`
- `content_length`
- `response_ms`
- `page_title`
- `page_description`
- `page_text`
- `content_hash`
- `page_detail_json`
- `last_error`
- `last_checked_at`

### 2.5 编码乱码修复

已处理问题：

- 部分网页抓取标题/描述时出现 UTF-8 被错误解码的问题。
- 修复抓取脚本编码识别逻辑。
- 批量修复数据库中部分已存在乱码。
- 导航页显示层增加兜底逻辑：
  - 原始书签标题正常时优先回退使用原始标题。
  - 页面标题疑似乱码时不作为主标题显示。
  - 页面描述疑似乱码时隐藏。

### 2.6 软删除机制

新增字段：

- `bookmarks.enabled`

规则：

- `enabled = 1`：正常显示。
- `enabled = 0`：隐藏/软删除。
- 页面默认只显示 `enabled=1` 的链接。
- 删除按钮不物理删除数据库记录，只更新 `enabled=0`。
- 隐藏视图中可恢复为 `enabled=1`。

### 2.7 批量删除/隐藏操作

已处理过的批量隐藏：

- 淘宝/天猫/极有家相关链接。
- Pinterest 相关链接。
- `mikoohome` 域名相关链接。

### 2.8 书签分类

最新确认规则：

- 不再把 GitHub、Pinterest、网球、淘宝、Baidu 等作为独立的“分类整理”需求。
- 书签分类以原 Chrome 书签文件夹路径为准。
- 页面左侧显示数据库中的文件夹分类，点击分类后筛选该文件夹下的链接。
- 分类支持在页面中修改名称。
- 修改分类名称时，只修改当前路径最后一级文件夹名，并同步更新：
  - `categories.path`
  - `categories.name`
  - `bookmarks.category_path`
  - `bookmark_occurrences.category_path`

### 2.9 本地导航页

本地项目目录：

- `nav_app/`

主要文件：

- `nav_app/server.py`
- `nav_app/static/index.html`
- `nav_app/static/styles.css`
- `nav_app/static/app.js`

页面功能：

- 展示书签链接。
- 默认展示 `enabled=1` 链接。
- 左侧分类筛选。
- 左侧分类按原书签文件夹命名。
- 左侧分类支持修改名称。
- 支持拖动书签卡片或卡片标签到左侧分类，从而更换该书签分类。
- 顶部搜索。
- 状态筛选：
  - 全部状态
  - 可访问
  - HTTP 错误
  - 连接错误
- 标签筛选。
- 卡片标签可点击筛选。
- 显示统计数据。
- 显示链接状态、响应时间、域名、分类、标签、描述。
- 链接详情弹窗。
- 删除按钮。
- 恢复按钮。
- 删除/恢复后保持页面滚动位置。
- 支持移动端布局。

### 2.10 Chrome 书签导出

页面新增：

- `导出书签` 按钮

导出接口：

- `/export/chrome-bookmarks.html`

功能：

- 按当前筛选条件导出链接。
- 导出格式为 Chrome 可导入的 Netscape Bookmark HTML。
- 保留分类目录结构。
- 文件名：`chrome-bookmarks.html`

## 3. 当前启动方式

```powershell
$env:BOOKMARKS_DB_PASSWORD='<your-password>'
& 'C:\Program Files\Python314\python.exe' 'C:\Users\Administrator\Documents\书签栏\nav_app\server.py'
```

访问：

```text
http://127.0.0.1:8765
```

## 4. 当前数据状态

数据状态会随用户删除/恢复变化。页面通过接口实时读取：

- `/api/stats`
- `/api/categories`
- `/api/tags`
- `/api/bookmarks`

最近一次整理后，系统中存在大量已隐藏记录，页面默认只展示启用记录。

## 5. 后续可扩展需求

### 5.1 分类管理

- 页面支持新建分类。
- 页面支持拖拽链接到分类。
- 页面支持批量移动链接分类。
- 页面支持合并两个文件夹分类。

### 5.2 标签管理

- 页面支持新增标签。
- 页面支持删除标签。
- 页面支持批量打标签。
- 页面支持标签合并。

### 5.3 链接管理

- 页面支持编辑链接标题。
- 页面支持编辑 URL。
- 页面支持重新检测单条链接。
- 页面支持批量检测当前筛选结果。
- 页面支持永久删除。

### 5.4 导入导出

- 支持重新导入 Chrome 书签文件。
- 支持导出全部启用链接。
- 支持导出当前筛选链接。
- 支持在页面上传 Chrome 书签 HTML 并导入数据库。
- 导入过程中显示进度条和验证结果。
- 导入时更新分类、链接、出现记录和标签关联。
- 支持导出 CSV。
- 支持导出 JSON。

### 5.5 自动化

- 定时巡检链接可用性。
- 自动标记长期失效链接。
- 新导入链接按原书签文件夹写入分类。
- 自动修复乱码标题。

### 5.6 安全与配置

- 数据库密码不写死在脚本中。
- 使用 `.env` 或配置文件管理连接信息。
- 增加登录认证。
- 限制删除/恢复等管理操作权限。

## 6. 注意事项

- 当前删除都是软删除，不会物理删除记录。
- Chrome 书签导出只导出当前筛选结果。
- 部分链接因站点反爬、登录限制、SSL 问题或超时可能被标记为错误，但不一定真的失效。
- 页面分类数据实时读取数据库，通常刷新页面即可看到最新结果。
