"""Run: .venv/bin/python dashboard/telegram_setup.py

One-time Telegram setup for operator alerts (fal balance low or empty).
1. In Telegram, message @BotFather, send /newbot, and copy the token it gives.
2. Put it in UltraFocusZone_Automation/config.json:
       "telegram": {"bot_token": "123:ABC...", "low_balance_usd": 5}
3. Open your new bot in Telegram and send it any message (for example "hi").
4. Run this script. It finds your chat id, saves it to config.json, and sends
   a test message to your phone.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notifications as n

cfg_path = n._CONFIG_FILE
c = n.telegram_config()
if not c["bot_token"]:
    sys.exit("No bot token yet. Add \"telegram\": {\"bot_token\": \"...\"} to " + str(cfg_path))

chat_id = c["chat_id"]
if not chat_id:
    r = n._telegram_post(c["bot_token"], "getUpdates", {})
    chats = [u.get("message", {}).get("chat", {}) for u in r.get("result", [])]
    chats = [ch for ch in chats if ch.get("id")]
    if not chats:
        sys.exit("No messages found. Send your bot any message in Telegram, then run this again.")
    chat_id = str(chats[-1]["id"])
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg.setdefault("telegram", {})["chat_id"] = chat_id
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"Saved chat id {chat_id} to {cfg_path.name}.")

res = n.send_telegram("AmbiHub: Telegram alerts are on. You will hear here when the fal "
                      f"balance drops below ${c['low_balance_usd']:.2f} or runs out.")
print("Test message sent." if res["ok"] else f"Test message failed: {res['error']}")
