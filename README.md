# tele-search

Telegram 资源搜索工具，基于 [tdl](https://github.com/iyear/tdl) 构建。

## 功能

- **数据导入**：使用 tdl 批量导出频道/群组消息元数据到 MySQL
- **增量同步**：自动跳过已导入的消息，支持分批导入大型频道
- **资源搜索**：按关键词、文件类型、时间范围搜索
- **资源下载**：集成 tdl 下载功能
- **专辑文本同步**：同组(album)消息自动共享文本描述

## 安装

```bash
pip install pymysql
```

确保已安装并登录 tdl：
```bash
# 安装 tdl
go install github.com/iyear/tdl@latest

# 登录 Telegram
tdl login
```

## 配置

编辑 `tele_search.py` 顶部的配置：

```python
DB_CONFIG = {
    "host": "192.168.123.7",
    "port": 3306,
    "user": "root",
    "password": "123456",
    "database": "telegram-search",
}

TDL_PROXY = "http://192.168.123.22:7893"
TDL_STORAGE = "type=bolt,path=/home/eifying/.tdl/data"
```

## 使用方法

### 查看频道列表

```bash
python3 tele_search.py chats
```

输出示例：
```
En  ID              Username                  Name                                     Type
---------------------------------------------------------------------------------------------
[✓] 1510031978      @VmoMusic                 一起听音乐                                  channel
[ ] 1760093743      @FLAC_HR                  热门音乐FLAC Music                           channel
```

### 启用自动同步

```bash
# 启用单个频道
python3 tele_search.py enable @VmoMusic

# 启用多个频道
python3 tele_search.py enable @VmoMusic @FLAC_HR @qing_03

# 禁用频道
python3 tele_search.py disable @VmoMusic

# 禁用所有
python3 tele_search.py disable --all
```

### 导入数据

```bash
# 增量导入（只导入新消息）
python3 tele_search.py import @VmoMusic

# 完整重新导入（分批，每批 1000 条）
python3 tele_search.py import @VmoMusic --full

# 完整导入，每批 500 条
python3 tele_search.py import @VmoMusic --full -l 500

# 只导入最近 1000 条
python3 tele_search.py import @bigchannel -l 1000

# 导入多个频道
python3 tele_search.py import @channel1 @channel2 @channel3
```

### 同步所有已启用频道

```bash
# 增量同步
python3 tele_search.py sync

# 完整同步，每个频道限制 500 条
python3 tele_search.py sync --full -l 500
```

### 搜索资源

```bash
# 按关键词搜索
python3 tele_search.py search "刘德华"

# 按文件类型搜索
python3 tele_search.py search -e flac,mp3

# 组合搜索
python3 tele_search.py search "周杰伦" -e flac -n 20

# 按时间范围搜索
python3 tele_search.py search --after 2024-01-01 --before 2024-12-31

# 只搜索有文件的结果
python3 tele_search.py search --has-file

# 输出 t.me 链接（用于 tdl 下载）
python3 tele_search.py search -e flac -f urls

# JSON 格式输出
python3 tele_search.py search "keyword" -f json
```

### 下载资源

```bash
# 通过链接下载
python3 tele_search.py download -u https://t.me/VmoMusic/123

# 搜索并下载
python3 tele_search.py download --query "刘德华" -e flac -o ~/music

# 指定线程数
python3 tele_search.py download --query "keyword" -t 8

# 跳过重复文件
python3 tele_search.py download -u https://t.me/ch/1 --skip-same
```

### 查看统计信息

```bash
python3 tele_search.py stats
```

输出示例：
```
Host:     192.168.123.7:3306
Database: telegram-search
Chats:    3 (2 enabled)
Messages: 5234
Files:    4812

Top file types:
  .flac      2100
  .m4a       1500
  .mp3       1200

Imported chats:
  [✓] 一起听音乐 @VmoMusic (1646 msgs last:2275) - 2026-05-03 08:00:23
  [✓] 热门音乐FLAC Music @FLAC_HR (2100 msgs last:5432) - 2026-05-03 09:15:00
  [ ] 精选音乐收藏馆 @qing_03 (1488 msgs last:8901) - 2026-05-02 12:00:00
```

## 数据库结构

### chats 表

| 字段 | 类型 | 说明 |
|------|------|------|
| chat_id | BIGINT | Telegram 频道/群组 ID |
| chat_name | VARCHAR(512) | 频道名称 |
| chat_type | VARCHAR(32) | 类型：channel/group |
| username | VARCHAR(256) | @username |
| enabled | TINYINT(1) | 是否启用自动同步 |
| imported_at | DATETIME | 最后导入时间 |
| msg_count | INT | 消息数量 |
| last_msg_id | BIGINT | 最后导入的消息 ID |

### messages 表

| 字段 | 类型 | 说明 |
|------|------|------|
| chat_id | BIGINT | 所属频道 ID |
| message_id | BIGINT | 消息 ID |
| file_name | VARCHAR(1024) | 文件名 |
| file_ext | VARCHAR(32) | 文件扩展名 |
| grouped_id | BIGINT | 专辑分组 ID |
| date | INT | 消息时间戳 |
| date_str | VARCHAR(32) | 格式化时间 |
| text | TEXT | 消息文本/描述 |

## 增量导入机制

1. 首次导入：分批导出频道消息（默认每批 1000 条）
2. 记录最大 message_id 到 `chats.last_msg_id`
3. 后续导入：只导出 `message_id > last_msg_id` 的新消息
4. 自动跳过已存在的消息（基于主键去重）
5. 专辑消息自动同步文本（同 grouped_id 共享描述）

**分批导入**：大型频道使用 `--full` 时自动分批，每批默认 1000 条，可通过 `-l` 调整。

## 典型工作流

```bash
# 1. 启用频道
python3 tele_search.py enable @VmoMusic @FLAC_HR

# 2. 首次导入（限制数量避免过久）
python3 tele_search.py import @VmoMusic -l 1000
python3 tele_search.py import @FLAC_HR -l 1000

# 3. 设置定时任务增量同步
# crontab -e
# 0 */6 * * * cd /path/to/tele-search && python3 tele_search.py sync

# 4. 搜索并下载
python3 tele_search.py search "周杰伦" -e flac -f urls | xargs -I {} python3 tele_search.py download -u {}
```
