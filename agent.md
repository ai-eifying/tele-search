# tele-search 开发记录

## 2026-05-07 修复 sync/import 分批导入逻辑

### 问题描述

`sync` 命令在导入新频道时只导入了最后 1000 条消息，而不是从头开始全量导入。

### 根本原因

`export_chat` 函数中的 tdl 命令参数有两个问题：

1. **首批使用 `-T last` 而非 `-T id`**：`-T last -i 1000` 会导出最后 1000 条，而非从 ID 1 开始的前 1000 条
2. **分批参数格式错误**：tdl 的 `-i` 参数需要逗号分隔（`1,1000`），而非空格分隔（`1 1000`）
3. **第二批丢失 limit**：`after_id > 0` 时 `limit` 被设为 0，导致第二批直接导出到 999999999，不再分批

### 修复内容

**文件**: `tele_search.py`

**修改 1** - `export_chat` 函数（第 127-132 行）：

```python
# 修复前
if after_id > 0:
    args.extend(["-T", "id", "-i", str(after_id + 1), "999999999"])
elif limit > 0:
    args.extend(["-T", "last", "-i", str(limit)])

# 修复后
if after_id > 0 and limit > 0:
    args.extend(["-T", "id", "-i", f"{after_id + 1},{after_id + limit}"])
elif after_id > 0:
    args.extend(["-T", "id", "-i", f"{after_id + 1},999999999"])
elif limit > 0:
    args.extend(["-T", "id", "-i", f"1,{limit}"])
```

**修改 2** - `_import_batch` 函数（第 341-347 行）：

```python
# 修复前
limit=batch_limit if after_id == 0 else 0,

# 修复后
limit=batch_limit,
```

### 修复后的分批逻辑

| 批次 | after_id | limit | 生成的 tdl 命令 |
|---|---|---|---|
| 1 | 0 | 1000 | `-T id -i 1,1000` |
| 2 | 1000 | 1000 | `-T id -i 1001,2000` |
| 3 | 2000 | 1000 | `-T id -i 2001,3000` |
| N | ... | 1000 | `-T id -i {N*1000+1},{(N+1)*1000}` |

增量导入（`batch_limit=0`）：`-T id -i {last_msg_id+1},999999999`

### 使用方法

```bash
# 启用新频道
python3 tele_search.py enable @ChannelName

# 全量导入（自动分批，每批 1000 条）
python3 tele_search.py sync -l 1000

# 增量同步（只导入新消息）
python3 tele_search.py sync

# 重新全量导入已有频道
python3 tele_search.py sync --full -l 1000
```
