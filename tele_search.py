#!/usr/bin/env python3
"""tele-search: Telegram resource search tool powered by tdl"""

import argparse
import atexit
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from collections import defaultdict

import pymysql
import pymysql.cursors

DB_CONFIG = {
    "host": "192.168.123.7",
    "port": 3306,
    "user": "root",
    "password": "123456",
    "database": "telegram-search",
    "charset": "utf8mb4",
    "cursorclass": pymysql.cursors.DictCursor,
}

DEFAULT_DOWNLOAD_DIR = os.path.expanduser("~/downloads")
TDL_PROXY = "http://192.168.123.22:7893"
TDL_STORAGE = "type=bolt,path=/home/eifying/.tdl/data"
BATCH_SIZE = 1000


def get_conn():
    return pymysql.connect(**DB_CONFIG)


def init_db():
    conn = pymysql.connect(
        host=DB_CONFIG["host"], port=DB_CONFIG["port"],
        user=DB_CONFIG["user"], password=DB_CONFIG["password"],
        charset=DB_CONFIG["charset"],
    )
    with conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_CONFIG['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    conn.close()

    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS chats (
                chat_id     BIGINT PRIMARY KEY,
                chat_name   VARCHAR(512),
                chat_type   VARCHAR(32) DEFAULT 'channel',
                username    VARCHAR(256),
                enabled     TINYINT(1) DEFAULT 0,
                imported_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                msg_count   INT DEFAULT 0
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                chat_id     BIGINT NOT NULL,
                message_id  BIGINT NOT NULL,
                file_name   VARCHAR(1024),
                file_ext    VARCHAR(32),
                file_size   BIGINT DEFAULT 0,
                grouped_id  BIGINT DEFAULT 0,
                date        INT,
                date_str    VARCHAR(32),
                text        TEXT,
                PRIMARY KEY (chat_id, message_id),
                INDEX idx_file_ext (file_ext),
                INDEX idx_date (date),
                INDEX idx_text (text(191)),
                INDEX idx_grouped (chat_id, grouped_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        for col, spec in [
            ("enabled", "TINYINT(1) DEFAULT 0"),
            ("username", "VARCHAR(256)"),
            ("grouped_id", "BIGINT DEFAULT 0"),
            ("last_msg_id", "BIGINT DEFAULT 0"),
        ]:
            try:
                cur.execute(f"ALTER TABLE chats ADD COLUMN {col} {spec}")
            except Exception:
                pass
            try:
                cur.execute(f"ALTER TABLE messages ADD COLUMN {col} {spec}")
            except Exception:
                pass
    conn.commit()
    return conn


def run_tdl(args, check=True, capture=True):
    cmd = ["tdl", "--proxy", TDL_PROXY, "--storage", TDL_STORAGE] + args
    print(f"[tdl] {' '.join(cmd)}", file=sys.stderr)
    result = subprocess.run(cmd, capture_output=capture, text=True)
    if check and result.returncode != 0:
        print(f"[tdl error] {result.stderr}", file=sys.stderr)
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
    return result


def list_chats():
    result = run_tdl(["chat", "ls", "-o", "json"], check=False)
    if result.returncode != 0:
        result = run_tdl(["chat", "ls"], check=False)
        print(result.stdout)
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        print("[warn] Could not parse chat list JSON", file=sys.stderr)
        return None


def export_chat(chat_id, output_path, include_all=True, with_content=True, raw=True, after_id=0, limit=0):
    args = ["chat", "export", "-c", str(chat_id), "-o", output_path]
    if include_all:
        args.append("--all")
    if with_content:
        args.append("--with-content")
    if raw:
        args.append("--raw")
    if after_id > 0 and limit > 0:
        args.extend(["-T", "id", "-i", f"{after_id + 1},{after_id + limit}"])
    elif after_id > 0:
        args.extend(["-T", "id", "-i", f"{after_id + 1},999999999"])
    elif limit > 0:
        args.extend(["-T", "id", "-i", f"1,{limit}"])
    result = run_tdl(args, check=False)
    return result.returncode == 0


def propagate_group_text(conn, chat_id):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT grouped_id, MIN(text) as text FROM messages
            WHERE chat_id = %s AND grouped_id != 0 AND text IS NOT NULL AND text != ''
            GROUP BY grouped_id
        """, (chat_id,))
        groups = {row['grouped_id']: row['text'] for row in cur.fetchall()}

        updated = 0
        for gid, text in groups.items():
            cur.execute("""
                UPDATE messages SET text = %s
                WHERE chat_id = %s AND grouped_id = %s AND (text IS NULL OR text = '')
            """, (text, chat_id, gid))
            updated += cur.rowcount
    conn.commit()
    return updated


def cmd_chats(args):
    chats = list_chats()
    if chats is None:
        print("Could not list chats. Is tdl logged in? Run: tdl login")
        return 1

    if args.format == 'json':
        print(json.dumps(chats, indent=2, ensure_ascii=False))
        return 0

    init_db()
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute("SELECT chat_id, enabled FROM chats")
        db_chats = {row['chat_id']: row['enabled'] for row in cur.fetchall()}
    conn.close()

    print(f"{'En':<3} {'ID':<15} {'Username':<25} {'Name':<40} {'Type':<10}")
    print("-" * 93)
    for chat in chats:
        cid = chat.get('id', '')
        enabled = db_chats.get(cid, 0)
        mark = "✓" if enabled else " "
        name = str(chat.get('visible_name', ''))[:38]
        username = chat.get('username', '')
        ctype = chat.get('type', '')
        print(f"[{mark}] {cid:<13} @{username:<24} {name:<40} {ctype:<10}")
    return 0


def cmd_enable(args):
    init_db()
    conn = get_conn()

    chats = list_chats()
    if chats is None:
        print("Could not list chats.")
        return 1

    chat_map = {}
    for c in chats:
        chat_map[str(c['id'])] = c
        if c.get('username'):
            chat_map[c['username'].lower()] = c
        chat_map[c.get('visible_name', '').lower()] = c

    for chat_ref in args.chats:
        chat = chat_map.get(chat_ref) or chat_map.get(chat_ref.lstrip('@').lower())
        if not chat:
            print(f"[error] Chat not found: {chat_ref}")
            continue

        cid = chat['id']
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO chats (chat_id, chat_name, chat_type, username, enabled)
                VALUES (%s, %s, %s, %s, 1)
                ON DUPLICATE KEY UPDATE enabled=1, chat_name=VALUES(chat_name), username=VALUES(username)
            """, (cid, chat.get('visible_name', ''), chat.get('type', ''), chat.get('username', '')))
        conn.commit()
        print(f"✓ Enabled: {chat.get('visible_name', '')} ({cid})")

    conn.close()
    return 0


def cmd_disable(args):
    init_db()
    conn = get_conn()

    if args.all:
        with conn.cursor() as cur:
            cur.execute("UPDATE chats SET enabled = 0")
        conn.commit()
        print("✓ Disabled all chats")
        conn.close()
        return 0

    for chat_ref in args.chats:
        try:
            cid = int(chat_ref)
        except ValueError:
            with conn.cursor() as cur:
                cur.execute("SELECT chat_id FROM chats WHERE chat_name LIKE %s OR username = %s",
                           (f"%{chat_ref}%", chat_ref.lstrip('@')))
                row = cur.fetchone()
                if row:
                    cid = row['chat_id']
                else:
                    print(f"[error] Chat not found: {chat_ref}")
                    continue

        with conn.cursor() as cur:
            cur.execute("UPDATE chats SET enabled = 0 WHERE chat_id = %s", (cid,))
        conn.commit()
        print(f"✓ Disabled chat {cid}")

    conn.close()
    return 0


def cmd_import(args):
    if not args.chats:
        print("Usage: tele_search.py import <chat1> [chat2] ...")
        return 1

    conn = init_db()
    total_imported = 0

    chats = list_chats()
    chat_map = {}
    if chats:
        for c in chats:
            chat_map[str(c['id'])] = c
            if c.get('username'):
                chat_map[c['username'].lower()] = c

    for chat_ref in args.chats:
        chat_info = chat_map.get(chat_ref) or chat_map.get(chat_ref.lstrip('@').lower())
        chat_name = chat_info.get('visible_name', chat_ref) if chat_info else chat_ref

        after_id = 0
        if not args.full:
            with conn.cursor() as cur:
                if chat_info:
                    cur.execute("SELECT last_msg_id FROM chats WHERE chat_id = %s", (chat_info['id'],))
                else:
                    cur.execute("SELECT last_msg_id FROM chats WHERE chat_name LIKE %s OR username = %s",
                               (f"%{chat_ref}%", chat_ref.lstrip('@')))
                row = cur.fetchone()
                if row and row['last_msg_id']:
                    after_id = row['last_msg_id']

        batch_limit = args.limit if hasattr(args, 'limit') and args.limit else BATCH_SIZE

        if after_id > 0:
            print(f"\n{'='*60}")
            print(f"Exporting chat: {chat_name} (incremental from msg {after_id})")
            print(f"{'='*60}")
            total_imported += _import_batch(conn, chat_ref, chat_info, chat_name,
                                           after_id=after_id, batch_limit=0)
        else:
            print(f"\n{'='*60}")
            print(f"Exporting chat: {chat_name} (full, batch size {batch_limit})")
            print(f"{'='*60}")
            current_after = 0
            batch_num = 0
            while True:
                batch_num += 1
                print(f"\n--- Batch {batch_num} (after_id={current_after}) ---")
                imported = _import_batch(conn, chat_ref, chat_info, chat_name,
                                        after_id=current_after, batch_limit=batch_limit)
                total_imported += imported

                if imported == 0:
                    break

                with conn.cursor() as cur:
                    if chat_info:
                        cur.execute("SELECT last_msg_id FROM chats WHERE chat_id = %s", (chat_info['id'],))
                    else:
                        cur.execute("SELECT last_msg_id FROM chats WHERE chat_name LIKE %s OR username = %s",
                                   (f"%{chat_ref}%", chat_ref.lstrip('@')))
                    row = cur.fetchone()
                    if row and row['last_msg_id']:
                        current_after = row['last_msg_id']
                    else:
                        break

                if args.limit and total_imported >= args.limit:
                    print(f"Reached limit of {args.limit} messages")
                    break

    conn.close()
    print(f"\n{'='*60}")
    print(f"Total imported: {total_imported} messages")
    return 0


def _import_batch(conn, chat_ref, chat_info, chat_name, after_id=0, batch_limit=0):
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode='w') as tmp:
        tmp_path = tmp.name

    try:
        success = export_chat(
            chat_ref, tmp_path,
            include_all=True,
            with_content=True, raw=True,
            after_id=after_id,
            limit=batch_limit,
        )
        if not success:
            print(f"[error] Failed to export chat: {chat_ref}", file=sys.stderr)
            return 0

        with open(tmp_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        chat_id = data.get('id')
        messages = data.get('messages', [])

        if not chat_id:
            print(f"[warn] No chat ID in export for {chat_ref}", file=sys.stderr)
            return 0

        if not messages:
            print("No new messages")
            return 0

        username = chat_info.get('username', '') if chat_info else ''
        max_msg_id = 0

        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO chats (chat_id, chat_name, chat_type, username, enabled, imported_at, msg_count)
                VALUES (%s, %s, %s, %s, 1, NOW(), %s)
                ON DUPLICATE KEY UPDATE chat_name=VALUES(chat_name), chat_type=VALUES(chat_type),
                    username=VALUES(username), imported_at=VALUES(imported_at), msg_count=VALUES(msg_count)
            """, (chat_id, chat_name, data.get('type', 'channel'), username, len(messages)))

            inserted = 0
            skipped = 0
            for msg in messages:
                msg_id = msg.get('id', 0)
                if msg_id > max_msg_id:
                    max_msg_id = msg_id

                file_name = msg.get('file', '') or ''
                file_ext = ''
                if file_name:
                    _, ext = os.path.splitext(file_name)
                    file_ext = ext.lower()

                date_ts = msg.get('date', 0)
                date_str = ''
                if date_ts:
                    date_str = datetime.fromtimestamp(date_ts).strftime('%Y-%m-%d %H:%M:%S')

                raw = msg.get('raw', {})
                grouped_id = raw.get('GroupedID', 0) or 0
                text = msg.get('text', '') or ''

                try:
                    cur.execute("""
                        INSERT INTO messages (chat_id, message_id, file_name, file_ext, grouped_id, date, date_str, text)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            file_name=VALUES(file_name), file_ext=VALUES(file_ext),
                            grouped_id=VALUES(grouped_id), date=VALUES(date), date_str=VALUES(date_str),
                            text=CASE WHEN VALUES(text) != '' THEN VALUES(text) ELSE text END
                    """, (chat_id, msg_id, file_name, file_ext, grouped_id, date_ts, date_str, text))
                    if cur.rowcount > 0:
                        inserted += 1
                    else:
                        skipped += 1
                except Exception as e:
                    print(f"[warn] Failed to insert message {msg_id}: {e}", file=sys.stderr)

            if max_msg_id > 0:
                cur.execute("UPDATE chats SET last_msg_id = GREATEST(last_msg_id, %s) WHERE chat_id = %s",
                           (max_msg_id, chat_id))

        conn.commit()

        group_updated = propagate_group_text(conn, chat_id)
        print(f"✓ Imported {inserted} messages, skipped {skipped} duplicates, updated {group_updated} group texts")
        if max_msg_id > 0:
            print(f"  Last message ID: {max_msg_id}")
        return inserted

    except json.JSONDecodeError as e:
        print(f"[error] Invalid JSON from tdl export: {e}", file=sys.stderr)
        return 0
    except Exception as e:
        print(f"[error] Unexpected error: {e}", file=sys.stderr)
        return 0
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def cmd_sync(args):
    init_db()
    conn = get_conn()

    with conn.cursor() as cur:
        cur.execute("SELECT chat_id, chat_name, username FROM chats WHERE enabled = 1")
        enabled = cur.fetchall()
    conn.close()

    if not enabled:
        print("No chats enabled. Use 'enable' command first.")
        return 0

    print(f"Syncing {len(enabled)} enabled chats...")
    chat_refs = []
    for c in enabled:
        chat_refs.append(c['username'] if c.get('username') else str(c['chat_id']))

    args.chats = chat_refs
    args.media_only = False
    if not hasattr(args, 'full'):
        args.full = False
    if not hasattr(args, 'limit'):
        args.limit = 0
    return cmd_import(args)


def cmd_search(args):
    init_db()
    conn = get_conn()

    conditions = ["1=1"]
    params = []

    if args.keyword:
        conditions.append("(m.file_name LIKE %s OR m.text LIKE %s)")
        kw = f"%{args.keyword}%"
        params.extend([kw, kw])

    if args.ext:
        exts = ['.' + e.strip().lower() if not e.strip().startswith('.') else e.strip().lower() for e in args.ext.split(',')]
        placeholders = ','.join(['%s'] * len(exts))
        conditions.append(f"m.file_ext IN ({placeholders})")
        params.extend(exts)

    if args.chat:
        conditions.append("m.chat_id = %s")
        params.append(int(args.chat))

    if args.after:
        try:
            dt = datetime.strptime(args.after, '%Y-%m-%d')
            conditions.append("m.date >= %s")
            params.append(int(dt.timestamp()))
        except ValueError:
            print(f"[warn] Invalid date format: {args.after}", file=sys.stderr)

    if args.before:
        try:
            dt = datetime.strptime(args.before, '%Y-%m-%d')
            conditions.append("m.date <= %s")
            params.append(int(dt.timestamp()))
        except ValueError:
            print(f"[warn] Invalid date format: {args.before}", file=sys.stderr)

    if args.has_file:
        conditions.append("m.file_name IS NOT NULL AND m.file_name != ''")

    where = " AND ".join(conditions)
    limit = args.limit or 50

    query = f"""
        SELECT m.*, c.chat_name, c.username AS chat_username
        FROM messages m LEFT JOIN chats c ON m.chat_id = c.chat_id
        WHERE {where} ORDER BY m.date DESC LIMIT %s
    """
    params.append(limit)

    with conn.cursor() as cur:
        cur.execute(query, params)
        rows = cur.fetchall()

    if not rows:
        print("No results found.")
        return 0

    if args.format == 'json':
        for row in rows:
            if row.get('date'):
                row['date'] = int(row['date'])
        print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
    elif args.format == 'urls':
        for row in rows:
            uname = row.get('chat_username') or row.get('chat_name') or str(row['chat_id'])
            print(f"https://t.me/{uname}/{row['message_id']}")
    else:
        print(f"\nFound {len(rows)} results:\n")
        for i, row in enumerate(rows, 1):
            print(f"[{i}] Chat: {row.get('chat_name') or row['chat_id']}")
            print(f"    Msg ID: {row['message_id']}")
            if row.get('file_name'):
                print(f"    File: {row['file_name']}")
            if row.get('date_str'):
                print(f"    Date: {row['date_str']}")
            if row.get('text'):
                text = row['text'][:120]
                if len(row['text']) > 120:
                    text += '...'
                print(f"    Text: {text}")
            print()

    conn.close()
    return 0


def cmd_download(args):
    cmd_args = ["download"]

    if args.urls:
        for url in args.urls:
            cmd_args.extend(["-u", url])
    elif args.query:
        conn = get_conn()

        conditions = ["m.file_name IS NOT NULL AND m.file_name != ''"]
        params = []
        conditions.append("(m.file_name LIKE %s OR m.text LIKE %s)")
        kw = f"%{args.query}%"
        params.extend([kw, kw])

        if args.ext:
            exts = ['.' + e.strip().lower() if not e.strip().startswith('.') else e.strip().lower() for e in args.ext.split(',')]
            placeholders = ','.join(['%s'] * len(exts))
            conditions.append(f"m.file_ext IN ({placeholders})")
            params.extend(exts)

        where = " AND ".join(conditions)
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT m.*, c.chat_name, c.username AS chat_username
                FROM messages m LEFT JOIN chats c ON m.chat_id = c.chat_id
                WHERE {where} LIMIT %s
            """, params + [args.limit or 100])
            rows = cur.fetchall()
        conn.close()

        if not rows:
            print("No matching files found.")
            return 1

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode='w') as tmp:
            export_data = [{"id": row['message_id'], "type": "message", "file": row['file_name']} for row in rows]
            json.dump({"id": rows[0]['chat_id'], "messages": export_data}, tmp)
            tmp_path = tmp.name
        cmd_args.extend(["-f", tmp_path])
        atexit.register(lambda: os.unlink(tmp_path) if os.path.exists(tmp_path) else None)
    else:
        print("Specify --urls or --query for download source.", file=sys.stderr)
        return 1

    output = args.output or DEFAULT_DOWNLOAD_DIR
    cmd_args.extend(["-d", output])
    if args.threads:
        cmd_args.extend(["-t", str(args.threads)])
    if args.skip_same:
        cmd_args.append("--skip-same")
    if args.rewrite_ext:
        cmd_args.append("--rewrite-ext")

    result = run_tdl(cmd_args, check=False)
    return result.returncode


def cmd_stats(args):
    init_db()
    conn = get_conn()

    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM chats")
        chat_count = cur.fetchone()['cnt']
        cur.execute("SELECT COUNT(*) AS cnt FROM chats WHERE enabled = 1")
        enabled_count = cur.fetchone()['cnt']
        cur.execute("SELECT COUNT(*) AS cnt FROM messages")
        msg_count = cur.fetchone()['cnt']
        cur.execute("SELECT COUNT(*) AS cnt FROM messages WHERE file_name IS NOT NULL AND file_name != ''")
        file_count = cur.fetchone()['cnt']

    print(f"Host:     {DB_CONFIG['host']}:{DB_CONFIG['port']}")
    print(f"Database: {DB_CONFIG['database']}")
    print(f"Chats:    {chat_count} ({enabled_count} enabled)")
    print(f"Messages: {msg_count}")
    print(f"Files:    {file_count}")

    print(f"\nTop file types:")
    with conn.cursor() as cur:
        cur.execute("""
            SELECT file_ext, COUNT(*) AS cnt FROM messages
            WHERE file_ext IS NOT NULL AND file_ext != ''
            GROUP BY file_ext ORDER BY cnt DESC LIMIT 10
        """)
        for row in cur.fetchall():
            print(f"  {row['file_ext']:<10} {row['cnt']}")

    print(f"\nImported chats:")
    with conn.cursor() as cur:
        cur.execute("SELECT chat_name, chat_id, username, enabled, msg_count, last_msg_id, imported_at FROM chats ORDER BY enabled DESC, imported_at DESC")
        for row in cur.fetchall():
            mark = "✓" if row['enabled'] else " "
            uname = f"@{row['username']}" if row['username'] else ""
            last = f" last:{row['last_msg_id']}" if row['last_msg_id'] else ""
            print(f"  [{mark}] {row['chat_name'] or row['chat_id']} {uname} ({row['msg_count']} msgs{last}) - {row['imported_at']}")

    conn.close()
    return 0


def main():
    parser = argparse.ArgumentParser(
        prog="tele-search",
        description="Telegram resource search tool powered by tdl",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s chats                              List chats with enabled status
  %(prog)s enable @channel1 @channel2         Enable auto-sync for channels
  %(prog)s disable @channel1                  Disable auto-sync
  %(prog)s import @channel1                   Incremental import (new msgs only)
  %(prog)s import @channel1 --full            Full re-import
  %(prog)s import @channel1 -l 1000           Import last 1000 messages
  %(prog)s sync                               Sync all enabled chats (incremental)
  %(prog)s sync --full -l 500                 Full re-import, 500 msgs per chat
  %(prog)s search "keyword"                   Search by keyword
  %(prog)s search -e mp3,flac -n 20           Search audio files
  %(prog)s download --query "keyword" -e flac Search and download
  %(prog)s stats                              Show statistics
        """
    )
    subparsers = parser.add_subparsers(dest='command')

    p_chats = subparsers.add_parser('chats', help='List chats with enabled status')
    p_chats.add_argument('-f', '--format', choices=['table', 'json'], default='table')

    p_enable = subparsers.add_parser('enable', help='Enable auto-sync for chats')
    p_enable.add_argument('chats', nargs='+', help='Chat IDs or @usernames')

    p_disable = subparsers.add_parser('disable', help='Disable auto-sync for chats')
    p_disable.add_argument('chats', nargs='*', help='Chat IDs or @usernames')
    p_disable.add_argument('--all', action='store_true', help='Disable all')

    p_import = subparsers.add_parser('import', help='Import message metadata now')
    p_import.add_argument('chats', nargs='*', help='Chat IDs or @usernames')
    p_import.add_argument('--media-only', action='store_true')
    p_import.add_argument('--full', action='store_true', help='Full re-import (ignore last_msg_id)')
    p_import.add_argument('-l', '--limit', type=int, default=0, help='Limit messages per chat (0=unlimited)')

    p_sync = subparsers.add_parser('sync', help='Sync all enabled chats')
    p_sync.add_argument('--full', action='store_true', help='Full re-import for all')
    p_sync.add_argument('-l', '--limit', type=int, default=0, help='Limit messages per chat')

    p_search = subparsers.add_parser('search', help='Search for resources')
    p_search.add_argument('keyword', nargs='?', help='Search keyword')
    p_search.add_argument('-e', '--ext', help='File extension filter (comma-separated)')
    p_search.add_argument('-c', '--chat', help='Filter by chat ID')
    p_search.add_argument('-n', '--limit', type=int, default=50, help='Max results')
    p_search.add_argument('--after', help='Filter after date (YYYY-MM-DD)')
    p_search.add_argument('--before', help='Filter before date (YYYY-MM-DD)')
    p_search.add_argument('--has-file', action='store_true', help='Only results with files')
    p_search.add_argument('-f', '--format', choices=['table', 'json', 'urls'], default='table')

    p_download = subparsers.add_parser('download', help='Download resources using tdl')
    p_download.add_argument('-u', '--urls', nargs='+', help='Telegram message URLs')
    p_download.add_argument('-q', '--query', help='Search query to find files')
    p_download.add_argument('-e', '--ext', help='File extension filter')
    p_download.add_argument('-o', '--output', help='Download directory')
    p_download.add_argument('-t', '--threads', type=int, help='Download threads')
    p_download.add_argument('-l', '--limit', type=int, default=100, help='Max files')
    p_download.add_argument('--skip-same', action='store_true')
    p_download.add_argument('--rewrite-ext', action='store_true')

    p_stats = subparsers.add_parser('stats', help='Show database statistics')

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    commands = {
        'chats': cmd_chats,
        'enable': cmd_enable,
        'disable': cmd_disable,
        'import': cmd_import,
        'sync': cmd_sync,
        'search': cmd_search,
        'download': cmd_download,
        'stats': cmd_stats,
    }
    return commands[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
