"""Telegram notifications (Bot API sendMessage). Never raises: a failed send must not break trading."""
import asyncio
import threading

import requests

import constants


def is_configured():
    return bool(constants.TELEGRAM_BOT_TOKEN and constants.TELEGRAM_CHAT_IDS)


def notify_sync(text):
    """Send text to every configured chat. Returns True if all sends succeeded."""
    if not is_configured():
        return False
    url = f"https://api.telegram.org/bot{constants.TELEGRAM_BOT_TOKEN}/sendMessage"
    ok = True
    for chat_id in constants.TELEGRAM_CHAT_IDS:
        try:
            resp = requests.post(url, data={"chat_id": chat_id, "text": text}, timeout=10)
            if not resp.ok:
                ok = False
                print(f"Telegram error: HTTP {resp.status_code} for chat {chat_id}")
        except Exception as e:
            ok = False
            # type only: requests errors embed the URL, which contains the bot token
            print(f"Telegram error: {type(e).__name__} for chat {chat_id}")
    return ok


def notify_background(text):
    """Fire-and-forget for sync code: returns immediately, and the process waits for the send."""
    if is_configured():
        threading.Thread(target=notify_sync, args=(text,)).start()


async def notify(text):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, notify_sync, text)


if __name__ == "__main__":
    import sys
    print("sent" if notify_sync(" ".join(sys.argv[1:]) or "polyScript test message") else "not sent")
