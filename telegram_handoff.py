"""Relay website conversations through the owner's private Telegram bot chat."""

import logging
import os
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from time import monotonic

import requests


LOGGER = logging.getLogger(__name__)
IDLE_TIMEOUT = 3600
MAX_VISITOR_MESSAGE = 3500


class TelegramError(Exception):
    pass


@dataclass(eq=False)
class TelegramConversation:
    expires_at: float = field(default_factory=lambda: monotonic() + IDLE_TIMEOUT)
    message_ids: set[int] = field(default_factory=set)
    replies: list[str] = field(default_factory=list)
    closed: bool = False


class TelegramHandoff:
    def __init__(self, token: str, chat_id: int):
        self._url = f"https://api.telegram.org/bot{token}"
        self._chat_id = chat_id
        self._routes: dict[int, TelegramConversation] = {}
        self._lock = Lock()
        self._stop = Event()

    @classmethod
    def from_env(cls):
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if not token and not chat_id:
            return None
        if not token or not chat_id.isascii() or not chat_id.isdecimal() or int(chat_id) < 1:
            LOGGER.warning("Telegram handoff needs a bot token and a positive private chat ID.")
            return None
        return cls(token, int(chat_id))

    def _call(self, method, payload, timeout):
        try:
            response = requests.post(
                f"{self._url}/{method}", json=payload, timeout=timeout, allow_redirects=False
            )
            data = response.json()
        except (requests.RequestException, ValueError):
            # Request exceptions can contain the bot token in the URL.
            raise TelegramError(f"{method} could not reach the Telegram Bot API.") from None
        if not response.ok or not isinstance(data, dict) or data.get("ok") is not True:
            raise TelegramError(f"{method} failed (HTTP {response.status_code}).")
        return data["result"]

    def start(self):
        Thread(target=self._poll, name="telegram-handoff", daemon=True).start()

    def stop(self):
        self._stop.set()

    def send(self, conversation: TelegramConversation, text: str):
        with self._lock:
            if conversation.closed or conversation.expires_at <= monotonic():
                self._close(conversation)
                raise TelegramError("The live conversation has ended.")
            if len(text) > MAX_VISITOR_MESSAGE:
                raise TelegramError("The visitor message exceeds the Telegram handoff limit.")

            result = self._call(
                "sendMessage",
                {
                    "chat_id": self._chat_id,
                    "text": (
                        "Website visitor\nReply to this message to respond on the site. "
                        "Reply /close to end the chat.\n\n" + text
                    ),
                    "link_preview_options": {"is_disabled": True},
                },
                timeout=(3, 5),
            )
            message_id = result["message_id"]
            self._routes[message_id] = conversation
            conversation.message_ids.add(message_id)
            conversation.expires_at = monotonic() + IDLE_TIMEOUT

    def _close(self, conversation):
        conversation.closed = True
        for message_id in conversation.message_ids:
            self._routes.pop(message_id, None)
        conversation.message_ids.clear()

    def close(self, conversation):
        with self._lock:
            self._close(conversation)

    def receive(self, conversation):
        with self._lock:
            if conversation.expires_at <= monotonic():
                self._close(conversation)
            replies = conversation.replies
            conversation.replies = []
            return replies, conversation.closed

    def _handle_update(self, update):
        message = update.get("message", {})
        chat = message.get("chat", {})
        sender = message.get("from", {})
        if chat.get("type") != "private" or chat.get("id") != self._chat_id:
            return
        if sender.get("id") != self._chat_id or sender.get("is_bot"):
            return
        text = message.get("text", "").strip()
        reply_to = message.get("reply_to_message", {}).get("message_id")
        if not text or reply_to is None:
            return

        with self._lock:
            conversation = self._routes.get(reply_to)
            if conversation is None:
                return
            if text == "/close" or conversation.expires_at <= monotonic():
                self._close(conversation)
                return
            conversation.replies.append(text)
            conversation.expires_at = monotonic() + IDLE_TIMEOUT

    def _poll(self):
        offset = 0
        retry_delay = 1
        while not self._stop.is_set():
            with self._lock:
                for conversation in set(self._routes.values()):
                    if conversation.expires_at <= monotonic():
                        self._close(conversation)
            try:
                updates = self._call(
                    "getUpdates",
                    {"offset": offset, "timeout": 20, "allowed_updates": ["message"]},
                    timeout=(3, 25),
                )
            except TelegramError as error:
                LOGGER.warning("Telegram handoff polling: %s", error)
                self._stop.wait(retry_delay)
                retry_delay = min(2 * retry_delay, 30)
                continue
            retry_delay = 1
            for update in updates:
                if update["update_id"] >= offset:
                    self._handle_update(update)
                    offset = update["update_id"] + 1
