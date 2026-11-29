# Digital Twin Telegram handoff

1. Create a dedicated bot with [@BotFather](https://t.me/BotFather). Open the new bot's private chat in Telegram and send `/start`.
2. Add `TELEGRAM_BOT_TOKEN` to the project's `.env`. Keep your existing model provider settings there.
3. From `1_foundations/twin`, with the project environment active and the app stopped, run the following to find your private chat ID. If nothing prints, send the bot another message and retry.

   ```bash
   python - <<'PY'
   import os

   import requests
   from dotenv import load_dotenv

   load_dotenv()
   token = os.environ["TELEGRAM_BOT_TOKEN"]
   response = requests.post(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10)
   data = response.json()
   if not data.get("ok"):
       raise SystemExit(f"Telegram getUpdates failed (HTTP {response.status_code}).")
   for update in data["result"]:
       chat = update.get("message", {}).get("chat", {})
       if chat.get("type") == "private":
           print(chat["id"], chat.get("username", ""))
   PY
   ```

4. Add your numeric `TELEGRAM_CHAT_ID` to `.env`, then run `python app.py` from `1_foundations/twin`.

When the twin cannot answer, the visitor can click **Send question to Vishwanth**. Use Telegram's **Reply** action on a bot message to send text back to that visitor. Reply `/close` to end the handoff, or let the visitor use **End live chat**. The visitor should keep the tab open for replies. The initial handoff shares the unanswered question. Messages sent during the live chat are also forwarded.

Run one app process per bot and use a bot without an active webhook. This app uses [Telegram long polling](https://core.telegram.org/bots/api#getupdates). Live chats are kept in memory and end on restart or after an hour of inactivity. Without the Telegram settings, the existing AI chat and Pushover tools are available as before.
