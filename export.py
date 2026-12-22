#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export.py — экспорт истории чата Telegram в JSONL + HTML «как приложение».

Запуск без аргументов открывает мастер:
  вход -> список чатов -> выбор цифрой -> экспорт.
Для опытных пользователей — обычные флаги (python export.py --help).

Только официальный Telegram API (MTProto, библиотека Telethon).
Без ботов, сторонних сервисов и неофициальных клиентов.

Зависимости:  pip install "telethon>=1.36,<2"
"""

import argparse
import asyncio
import html
import json
import os
import re
import shutil
import sys
import time
from datetime import timezone

try:
    from telethon import TelegramClient, errors
except ImportError:
    print('Telethon не установлен. Выполните:  pip install "telethon>=1.36,<2"')
    sys.exit(1)

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".tg_export_config.json")


# ------------------------- учётные данные -------------------------

def load_saved_credentials():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return str(cfg.get("api_id") or ""), str(cfg.get("api_hash") or "")
    except (OSError, ValueError):
        return "", ""


def save_credentials(api_id, api_hash):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"api_id": api_id, "api_hash": api_hash}, f)
        os.chmod(CONFIG_PATH, 0o600)
        print(f"Сохранено в {CONFIG_PATH} (права 600). Удалить: rm {CONFIG_PATH}")
        return True
    except OSError as e:
        print(f"Не удалось сохранить конфиг: {e}")
        return False


def get_credentials(args):
    saved_id, saved_hash = load_saved_credentials()
    api_id = args.api_id or os.environ.get("TG_API_ID") or saved_id
    api_hash = args.api_hash or os.environ.get("TG_API_HASH") or saved_hash
    if not api_id or not api_hash:
        print("api_id / api_hash берутся на https://my.telegram.org -> API development tools")
        api_id = input("Введите api_id: ").strip()
        api_hash = input("Введите api_hash: ").strip()
        if api_id and api_hash and input(
                "Запомнить их на этом устройстве (локальный файл, никому не передавать)? [y/N]: "
        ).strip().lower() in ("y", "да", "1"):
            save_credentials(api_id, api_hash)
    try:
        api_id = int(str(api_id))
    except ValueError:
        sys.exit("api_id должен быть числом (см. my.telegram.org).")
    if not api_hash:
        sys.exit("api_hash не может быть пустым.")
    return api_id, api_hash


# ------------------------- поиск чата -------------------------

async def resolve_chat(client, raw):
    s = raw.strip()
    if s.lstrip("-").isdigit():
        ident = int(s)
        try:
            return await client.get_entity(ident)
        except (ValueError, TypeError):
            await client.get_dialogs(limit=500)  # прогрев кэша сущностей
            return await client.get_entity(ident)
    if "t.me/" in s:
        s = s.split("t.me/", 1)[1].split("?")[0]
    if not s.startswith("@"):
        s = "@" + s
    try:
        return await client.get_entity(s)
    except (ValueError, TypeError):
        await client.get_dialogs(limit=500)
        return await client.get_entity(s)


# ------------------------- сериализация сообщений -------------------------

def media_kind(msg):
    checks = (
        ("photo", "фото"), ("video", "видео"), ("video_note", "кружок"),
        ("voice", "голосовое"), ("audio", "аудио"), ("sticker", "стикер"),
        ("gif", "gif"), ("contact", "контакт"), ("geo", "гео"),
        ("poll", "опрос"), ("web_preview", "ссылка"), ("document", "документ"),
    )
    for attr, label in checks:
        if getattr(msg, attr, None):
            return label
    return "другое" if msg.media else None


def message_to_dict(msg, media_file=None):
    sender = None
    try:
        sender = msg.sender
    except Exception:
        pass
    name = ""
    if sender is not None:
        name = " ".join(p for p in (getattr(sender, "first_name", None),
                                    getattr(sender, "last_name", None),
                                    getattr(sender, "title", None)) if p)
        if not name:
            name = getattr(sender, "username", "") or ""
    if not name and msg.post_author:
        name = msg.post_author

    d = {
        "id": msg.id,
        "date_utc": msg.date.astimezone(timezone.utc).isoformat() if msg.date else None,
        "from_id": msg.sender_id,
        "from_name": name,
        "out": bool(msg.out),
        "reply_to": getattr(msg.reply_to, "reply_to_msg_id", None) if msg.reply_to else None,
        "text": msg.text or "",
        "service": type(msg.action).__name__ if msg.action else None,
    }

    fwd = msg.forward
    if fwd:
        d["forward_from"] = fwd.from_name or ""
        d["forward_date_utc"] = fwd.date.astimezone(timezone.utc).isoformat() if fwd.date else None

    kind = media_kind(msg)
    if kind:
        d["media"] = {
            "type": kind,
            "file": os.path.basename(media_file) if media_file else None,
        }
    return d


# ------------------------- скачивание медиа -------------------------

async def download_media_safe(msg, media_dir, max_mb):
    if max_mb and msg.file is not None and msg.file.size:
        if msg.file.size > max_mb * 1024 * 1024:
            print(f"  пропуск медиа #{msg.id}: {msg.file.size / 1048576:.0f} МБ > лимита {max_mb} МБ")
            return None
    for _ in range(2):
        try:
            return await msg.download_media(file=media_dir)
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            print(f"  FloodWait {wait} с при скачивании медиа, жду…")
            await asyncio.sleep(wait)
        except errors.RPCError as e:
            print(f"  не скачалось медиа #{msg.id}: {e}")
            return None
    print(f"  не скачалось медиа #{msg.id}: повторный FloodWait, пропускаю")
    return None


# ------------------------- HTML -------------------------

def build_html(title, msgs):
    parts = [
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{html.escape(title)}</title><style>",
        "body{background:#17212b;color:#e1e6eb;font-family:system-ui,sans-serif;"
        "max-width:760px;margin:0 auto;padding:10px}",
        ".m{background:#1f2c38;border-radius:10px;padding:8px 10px;margin:6px 0}",
        ".m.me{background:#2b5278}.meta{font-size:12px;color:#9ab3cf;margin-bottom:4px}",
        ".t{white-space:pre-wrap;word-break:break-word}",
        "img,video{max-width:100%;border-radius:8px;margin-top:6px}",
        "</style></head><body><h2>", html.escape(title), "</h2>",
    ]
    for d in msgs:
        cls = "m me" if d.get("out") else "m"
        when = (d.get("date_utc") or "")[:19].replace("T", " ") + " UTC"
        who = d.get("from_name") or (str(d.get("from_id")) if d.get("from_id") else "")
        parts.append(f"<div class='{cls}'><div class='meta'>{html.escape(str(who))} · {when}</div>")
        if d.get("service"):
            parts.append(f"<div class='t'><i>служебное сообщение: {html.escape(d['service'])}</i></div>")
        if d.get("text"):
            parts.append(f"<div class='t'>{html.escape(d['text'])}</div>")
        if d.get("forward_from"):
            parts.append(f"<div class='meta'>переслано от: {html.escape(d['forward_from'])}</div>")
        m = d.get("media")
        if m:
            if m.get("file"):
                rel = "media/" + m["file"]
                ext = os.path.splitext(m["file"])[1].lower()
                if ext in (".jpg", ".jpeg", ".png", ".webp"):
                    parts.append(f"<img src='{rel}' alt='{html.escape(m['file'])}'>")
                elif ext in (".mp4", ".mov", ".webm", ".m4v"):
                    parts.append(f"<video controls src='{rel}'></video>")
                else:
                    parts.append(f"<div class='t'><a href='{rel}' style='color:#8ab4f8'>{html.escape(m['file'])}</a></div>")
            else:
                parts.append(f"<div class='t'><i>медиа ({m['type']}) — не скачано</i></div>")
        parts.append("</div>")
    parts.append("</body></html>")
    return "\n".join(parts)


# ------------------------- экспорт чата -------------------------

async def export_chat(client, chat, *, limit, media, media_dir, max_media_mb, out):
    title = getattr(chat, "title", None) or getattr(chat, "first_name", "") or "chat"
    print(f"\nЭкспортирую: {title} (id={getattr(chat, 'id', '?')})")
    if media:
        os.makedirs(media_dir, exist_ok=True)

    started = time.time()
    msgs, seen, min_id, count = [], set(), 0, 0
    while True:
        limit_left = None if limit is None else max(0, limit - count)
        if limit_left == 0:
            break
        try:
            async for m in client.iter_messages(chat, limit=limit_left, min_id=min_id):
                if m.id in seen:
                    continue
                seen.add(m.id)
                media_file = None
                if media and m.media is not None:
                    media_file = await download_media_safe(m, media_dir, max_media_mb)
                msgs.append(message_to_dict(m, media_file))
                count += 1
                if min_id == 0 or m.id < min_id:
                    min_id = m.id
                if count % 200 == 0:
                    print(f"  получено: {count}")
            break  # дошли до начала истории
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            print(f"FloodWait: Telegram просит паузу {wait} с, продолжаю автоматически…")
            await asyncio.sleep(wait)

    msgs.sort(key=lambda d: d["id"])

    jsonl_path = f"{out}.jsonl"
    html_path = f"{out}.html"
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for d in msgs:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(f"{title} — экспорт Telegram", msgs))

    print(f"\nГотово: {count} сообщений за {time.time() - started:.0f} с")
    print(f"JSONL: {os.path.abspath(jsonl_path)}")
    print(f"HTML : {os.path.abspath(html_path)}")
    if media:
        print(f"Медиа: {os.path.abspath(media_dir)} (держите папку рядом с HTML)")

    result = {"jsonl": jsonl_path, "html": html_path, "count": count, "media_dir": media_dir if media else None}

    # удобство Termux: копия в общее хранилище
    dest = os.path.expanduser("~/storage/downloads")
    if os.path.isdir(dest):
        ans = input("\nСкопировать результат в Downloads? [Y/n]: ").strip().lower()
        if ans not in ("n", "нет"):
            try:
                shutil.copy2(jsonl_path, dest)
                shutil.copy2(html_path, dest)
                if media:
                    shutil.copytree(media_dir, os.path.join(dest, os.path.basename(media_dir.rstrip("/"))),
                                    dirs_exist_ok=True)
                print(f"Скопировано в {dest}")
            except OSError as e:
                print(f"Не удалось скопировать: {e}")
    return result


# ------------------------- мастер -------------------------

def ask(prompt, default=""):
    try:
        return input(prompt).strip()
    except EOFError:
        return default


async def wizard(client, args):
    print("\n— Мастер экспорта —")
    print(f"Загружаю список чатов (до {args.dialogs_limit})…")
    dialogs = []
    async for d in client.iter_dialogs(limit=args.dialogs_limit):
        dialogs.append(d)
    for i, d in enumerate(dialogs, 1):
        print(f"  [{i:>3}] {type(d.entity).__name__:<8} {d.name}")
    print("\nЕсли нужного чата нет в списке — перезапустите с --dialogs-limit 500.")

    chat = None
    while chat is None:
        raw = ask("\nНомер чата из списка (или ID чата, Enter — выход): ")
        if not raw:
            return None
        if raw.lstrip("-").isdigit():
            try:
                chat = await resolve_chat(client, raw)
                break
            except (ValueError, TypeError, errors.RPCError) as e:
                print(f"Не удалось найти чат по ID: {e}")
                continue
        if raw.isdigit() and 1 <= int(raw) <= len(dialogs):
            chat = dialogs[int(raw) - 1].entity
            break
        print("Введите число из списка или ID чата.")

    title = getattr(chat, "title", None) or getattr(chat, "first_name", "") or "chat"
    slug = re.sub(r"[^\w\-]+", "_", title).strip("_")[:40] or "chat"
    out = ask(f"Имя файлов без расширения [export_{slug}]: ") or f"export_{slug}"

    raw = ask("Сколько ПОСЛЕДНИХ сообщений выгрузить? (Enter — все): ")
    limit = int(raw) if raw.isdigit() and int(raw) > 0 else None

    media = ask("Скачивать медиа? Это долго и занимает место. [y/N]: ").lower() in ("y", "да", "1")
    max_mb = args.max_media_mb
    if media:
        raw = ask("Пропускать файлы больше N МБ? (Enter — 200, 0 — без лимита): ")
        if raw.isdigit():
            max_mb = int(raw)

    return await export_chat(client, chat, limit=limit, media=media,
                             media_dir=args.media_dir, max_media_mb=max_mb, out=out)


# ------------------------- основной поток -------------------------

async def run(args):
    api_id, api_hash = get_credentials(args)
    client = TelegramClient(args.session, api_id, api_hash)
    await client.start()
    try:
        me = await client.get_me()
        print(f"Вход выполнен: {getattr(me, 'first_name', '')} (@{getattr(me, 'username', '')}), id={me.id}")

        if args.list:
            print(f"\n{'ID':>16}  {'тип':<10}  название")
            async for d in client.iter_dialogs(limit=args.dialogs_limit):
                print(f"{d.id:>16}  {type(d.entity).__name__:<10}  {d.name}")
            print("\nТипы: User = личный чат (id положительный), Chat = обычная группа (id отрицательный),"
                  "\nChannel = канал или супергруппа (id вида -100...)")
            return

        if args.chat:
            try:
                chat = await resolve_chat(client, args.chat)
            except (ValueError, TypeError):
                sys.exit("Чат не найден. Для приватных чатов/групп используйте --list или мастер (запуск без флагов).")
            except errors.RPCError as e:
                sys.exit(f"Telegram отклонил запрос к чату: {e}")
            await export_chat(client, chat, limit=args.limit, media=args.media,
                              media_dir=args.media_dir, max_media_mb=args.max_media_mb, out=args.out)
            return

        # без флагов — интерактивный мастер
        if not sys.stdin.isatty():
            sys.exit("Нет интерактивного ввода. Используйте флаги: python export.py --chat ID [опции]")
        result = await wizard(client, args)
        if result is None:
            print("Выход без экспорта.")
    finally:
        await client.disconnect()


def main():
    p = argparse.ArgumentParser(
        description="Экспорт чата Telegram в JSONL + HTML (официальный API, Telethon). "
                    "Запуск без флагов открывает мастер.",
        epilog="Примеры: python export.py | python export.py --list | "
               "python export.py --chat -1001234567890 --media --out mychat")
    p.add_argument("--chat", help="@username, ссылка t.me или числовой ID из --list (пропустить мастер)")
    p.add_argument("--limit", type=int, default=None, help="сколько ПОСЛЕДНИХ сообщений выгрузить (для теста)")
    p.add_argument("--media", action="store_true", help="скачивать медиа в --media-dir")
    p.add_argument("--media-dir", default="media", help="папка для медиа (по умолчанию media)")
    p.add_argument("--max-media-mb", type=int, default=200,
                   help="пропускать файлы больше N МБ (0 — без лимита, по умолчанию 200)")
    p.add_argument("--out", default="chat_export", help="базовое имя файлов: PREFIX.jsonl и PREFIX.html")
    p.add_argument("--session", default="tg_export", help="имя session-файла (по умолчанию tg_export)")
    p.add_argument("--list", action="store_true", help="показать чаты с их ID и выйти")
    p.add_argument("--dialogs-limit", type=int, default=100, help="сколько диалогов показывать (по умолчанию 100)")
    p.add_argument("--api-id", help="api_id с my.telegram.org (или переменная окружения TG_API_ID)")
    p.add_argument("--api-hash", help="api_hash с my.telegram.org (или переменная окружения TG_API_HASH)")
    args = p.parse_args()

    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")
    except errors.PhoneNumberInvalidError:
        print("Неверный номер. Вводите в международном формате, например +79001234567.")
    except errors.PhoneCodeInvalidError:
        print("Неверный код подтверждения — запустите снова.")
    except errors.UnauthorizedError:
        print(f"Сессия недействительна или отозвана. Удалите {args.session}.session и войдите заново.")
    except errors.RPCError as e:
        print(f"Ошибка Telegram API: {e}")


if __name__ == "__main__":
    main()
