"""Telegram channel: one paired owner, in a private chat or in one chosen group topic. All else is ignored."""
import hmac
import json
import re
import urllib.error
import urllib.request

from datetime import datetime

from .config import TRASH

API = "https://api.telegram.org"
_COMMAND = re.compile(r"^/notes(?:@\w+)?(?:\s+(\d{8}))?\s*$")
HELP = ("Пиши любую мысль, я положу её в нужный раздел, или просто поговори со мной.\n"
        "Чтобы спросить по заметкам, просто спроси или начни с «?».\n"
        "«удали заметку про…», «верни» — убрать в корзину и вернуть.\n"
        "«/заметка текст» — точно записать.")


class TelegramError(Exception):
    pass


class Bot:
    def __init__(self, token: str, api: str = API):
        self.base = f"{api}/bot{token}/"

    def call(self, method: str, payload: dict | None = None, http_timeout: int = 20):
        request = urllib.request.Request(self.base + method, json.dumps(payload or {}).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=http_timeout) as response:
                data = json.loads(response.read(4_000_000))
        except urllib.error.HTTPError as exc:  # never chain: the URL holds the token
            raise TelegramError(f"http_{exc.code}") from None
        except (OSError, ValueError) as exc:
            raise TelegramError(type(exc).__name__) from None
        if not data.get("ok"):
            raise TelegramError("not_ok")
        return data["result"]


class TelegramChannel:
    def __init__(self, core, config, bot: Bot, wait: int = 25):
        self.core, self.config, self.bot, self.wait, self.failures = core, config, bot, wait, 0
        self.pairing_attempts = 0

    def run(self, stop):
        while not stop.is_set():
            try:
                self.poll()
                self.failures = 0
            except TelegramError as exc:
                self.failures += 1
                print("telegram: этого бота уже слушает другая программа" if str(exc) == "http_409"
                      else f"telegram: {exc}", flush=True)
                stop.wait(min(60, 2 ** self.failures))

    def poll(self):
        journal = self.core.journal
        offset = int(journal.setting("telegram_offset", "0"))
        updates = self.bot.call("getUpdates", {"offset": offset, "timeout": self.wait,
                                               "allowed_updates": ["message", "callback_query"]}, self.wait + 10)
        for update in updates:
            try:
                self.handle(update)
            except TelegramError as exc:
                if str(exc).startswith("http_4") and str(exc) != "http_429":
                    print(f"telegram reply refused: {exc}", flush=True)  # the note is already saved
                else:
                    raise  # not confirmed: delivered again, the journal prevents a second note
            except Exception as exc:  # one bad message must not stop the channel
                print(f"telegram update failed: {type(exc).__name__}", flush=True)
                if (update.get("message") or {}).get("from", {}).get("id") == self.config["owner_id"] is not None:
                    self.send(self.config["topic"] or {"chat_id": self.config["owner_id"]},
                              "Не получилось обработать одно сообщение. Попробуй ещё раз.")
            journal.save_setting("telegram_offset", str(update["update_id"] + 1))

    def handle(self, update: dict):
        if "callback_query" in update:
            return self._button(update["callback_query"])
        message = update.get("message") or {}
        chat, user = message.get("chat") or {}, (message.get("from") or {}).get("id")
        private = chat.get("type") == "private" and chat.get("id") == user
        group = chat.get("type") == "supergroup" and isinstance(chat.get("id"), int)
        if not user or not (private or group) or "sender_chat" in message:
            return None  # an anonymous group admin cannot be told apart from the owner
        thread = message.get("message_thread_id") if message.get("is_topic_message") else None
        place = {"chat_id": chat["id"], **({"message_thread_id": thread} if thread else {})}
        text = message.get("text") or message.get("caption") or ""
        command = _COMMAND.match(text)
        if command:
            return self._bind(user, place, command.group(1))
        owner = self.config["owner_id"]
        if owner is None or user != owner or not (private or place == self.config["topic"]):
            return None
        if text.strip().split("@")[0] in ("/start", "/help"):
            return self.send(place, HELP)
        attachment = next((kind for kind in ("voice", "audio", "video_note", "photo", "document", "video", "sticker")
                           if kind in message), None)
        if not text.strip():
            if attachment is None:
                return None  # service messages such as "topic created"
            return self.send(place, "Голосовые пока не понимаю, напиши текстом или надиктуй с клавиатуры."
                             if attachment in ("voice", "audio", "video_note") else "Пока понимаю только текст.")
        self.bot.call("sendChatAction", {**place, "action": "typing"})
        reply = self.core.handle("telegram", f"{chat['id']}:{message['message_id']}", text)
        extra = "\n(Вложение не сохранил, только текст.)" if attachment else ""
        return self.send(place, reply.text + extra, self._keyboard(reply.kind, reply.message_id))

    def _bind(self, user: int, place: dict, code: str | None):
        """/notes CODE pairs the owner once; /notes from the owner chooses the topic for notes."""
        owner, paired = self.config["owner_id"], False
        if owner is None:
            if not code or self.pairing_attempts >= 10:
                return None
            self.pairing_attempts += 1
            if not hmac.compare_digest(code.encode(), self.config.pairing_code().encode()):
                return None
            self.config.set("owner_id", user)
            self.config.clear_pairing_code()
            paired = True
        elif user != owner:
            return None
        private = place["chat_id"] == user
        if not private:
            self.config.set("topic", place)
        text = ("Готово, теперь я слушаю только тебя.\n\n" if paired else "") + HELP
        if not private:
            text = "Заметки подключены к этой ветке. В остальные ветки я не пишу.\n\n" + text
            if not self._hears(place["chat_id"]):
                text += "\n\nВажно: сделай меня администратором группы, иначе я не вижу обычные сообщения."
        return self.send(place, text)

    def _hears(self, chat_id: int) -> bool:
        me = self.bot.call("getMe")
        if me.get("can_read_all_group_messages"):
            return True
        member = self.bot.call("getChatMember", {"chat_id": chat_id, "user_id": me["id"]})
        return member.get("status") == "administrator"

    def _button(self, query: dict):
        owner, data = self.config["owner_id"], str(query.get("data", ""))
        if owner is None or (query.get("from") or {}).get("id") != owner:
            return None
        message = query.get("message") or {}
        place = {"chat_id": (message.get("chat") or {}).get("id"), "message_id": message.get("message_id")}
        try:
            action, number, *rest = data.split(":")
            message_id, sections = int(number), list(self.core.sections)
            if action == "pick":
                rows = [[{"text": name, "callback_data": f"to:{message_id}:{index}"}]
                        for index, name in enumerate(sections)]
                self.bot.call("editMessageReplyMarkup", {**place, "reply_markup": {"inline_keyboard": rows}})
            elif action in ("to", "undo", "note"):
                text = (self.core.as_note(message_id) if action == "note" else
                        self.core.move(message_id, TRASH if action == "undo" else sections[int(rest[0])]))
                keyboard = self._keyboard("note", message_id) if action == "to" else {"inline_keyboard": []}
                self.bot.call("editMessageText", {**place, "text": text, "reply_markup": keyboard})
        except (ValueError, IndexError):
            pass
        finally:
            try:
                self.bot.call("answerCallbackQuery", {"callback_query_id": query.get("id")})
            except TelegramError:
                pass  # an old button press cannot be answered; the action itself is done
        return None

    def report(self, row, text: str):
        """A late result goes back to the chat and topic the message came from."""
        chat_id = int(row["external_id"].split(":")[0])
        topic = self.config["topic"]
        place = topic if topic and topic["chat_id"] == chat_id else {"chat_id": chat_id}
        if chat_id == self.config["owner_id"] or place is topic:
            kind = self.core.journal.get(row["id"])["kind"]
            self.send(place, text, self._keyboard(kind, row["id"]))

    def mirror(self):
        """What was said on the Mac or the watch also appears in Telegram, in order, without a sound for the Mac."""
        journal, place = self.core.journal, self.config["topic"] or {"chat_id": self.config["owner_id"]}
        if not place["chat_id"]:
            return
        known = journal.setting("mirrored")
        if not known:
            return journal.save_setting("mirrored", str(journal.last_id()))
        for row in journal.after(int(known)):
            age = (self.core.clock() - datetime.fromisoformat(row["received_at"])).total_seconds()
            if not row["reply"] and age < 180:
                return  # still being answered; keep the order
            if row["source"] != "telegram" and not row["external_id"].endswith(":note"):
                name = {"mac": "Mac", "watch": "Часы"}.get(row["source"], row["source"])
                self.send(place, f"{name}: {row['raw']}\n\n{row['reply'] or '(без ответа)'}",
                          self._keyboard(row["kind"], row["id"]), silent=row["source"] == "mac")
            journal.save_setting("mirrored", str(row["id"]))

    @staticmethod
    def _keyboard(kind: str, message_id: int) -> dict:
        if kind == "command":
            return {"inline_keyboard": []}
        if kind != "note":
            return {"inline_keyboard": [[{"text": "Это была заметка", "callback_data": f"note:{message_id}"}]]}
        return {"inline_keyboard": [[{"text": "Другой раздел", "callback_data": f"pick:{message_id}"},
                                     {"text": "Отменить", "callback_data": f"undo:{message_id}"}]]}

    def send(self, place: dict, text: str, keyboard: dict | None = None, silent: bool = False):
        payload = {**place, "text": text[:4000], "disable_notification": silent, "link_preview_options": {"is_disabled": True}}
        if keyboard:
            payload["reply_markup"] = keyboard
        return self.bot.call("sendMessage", payload)
