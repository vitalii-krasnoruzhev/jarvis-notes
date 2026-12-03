"""One entry point for every channel: journal first, then decide, then write, then report."""
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import INBOX, TRASH
from .model import ModelUnavailable
from .vault import same_word, words

MAX_TEXT = 20_000
_QUESTION = re.compile(r"^\s*(\?|/спроси\b|/ask\b)\s*", re.I)
_NOTE = re.compile(r"^\s*(/заметка\b|/note\b|запиши\b|запомни\b|заметка\s*[:,—-])\s*[:,—-]?\s*", re.I)
_ASKS = re.compile(r"^\s*(что|какие|какая|какой|где|когда|найди|покажи|напомни,? что|есть ли)\b.*"
                   r"(запис|заметк|писал)", re.I | re.S)
_FOLLOW_UP = re.compile(r"^\s*(?!(а\s+)?(что\s+)?если\b|а\s+что\s+если\b)((а|и|ну)\s+)?(подробнее|поподробнее|дальше|ещ[её]|"
                        r"когда|где|кто|сколько|какой|какая|какие|как|почему|зачем|что|про|расскажи)\b", re.I)
_WRITTEN = re.compile(r"\b(записыва|записал|записан)|\bв (моих )?заметках\b(?!\s+джарвис)", re.I)
_KINDS = {"note": "записано как заметка", "question": "вопрос по заметкам", "project": "вопрос о проекте",
          "chat": "разговор", "command": "команда"}
_LAST = re.compile(r"\bпоследн", re.I)
_COUNT = re.compile(r"\b(\d{1,2}|две|два|три|четыре|пять)\b", re.I)
_YES = re.compile(r"^\W*(да|ага|угу|точно|верно|конечно|давай|удаляй|убирай|подтверждаю)\b[\w\s,]{0,20}\W*$", re.I)
_COMMAND_WORD = re.compile(r"^(замет|запис|удал|убер|убра|сотр|верн|восстан|корзин|последн|хотел|имел|вид|просто)")
_LAST_ONLY = re.compile(r"^(?:ну|а|и|теперь|пожалуйста|нет|тогда|удали\w*|убери|сотри|верни|мою|мои|заметк\w+|запис\w+|"
                        r"последн\w+|\d+|две|два|три|четыре|пять|ещ[её]|обратно|назад|е[её]|их|это|эту|штук\w*|"
                        r"только|что|удал[её]нн\w+|\W+)*$", re.I)
_COUNTS = {"две": 2, "два": 2, "три": 3, "четыре": 4, "пять": 5}
_REMIND = re.compile(r"^\s*(напомни|поставь (напоминание|будильник|таймер))\b", re.I)
MAX_BIN = 10
DIALOG_MINUTES = 30


@dataclass
class Reply:
    text: str
    message_id: int
    kind: str
    path: str | None = None


class Core:
    def __init__(self, journal, vault, model, sections: dict, clock=datetime.now):
        self.journal, self.vault, self.model, self.sections, self.clock = journal, vault, model, sections, clock
        self.lock = threading.RLock()

    def handle(self, source: str, external_id: str, text: str, projects=()) -> Reply:
        """projects: names the calling channel can answer about itself; such a question gets kind "project"."""
        text = text.strip()
        if not text:
            raise ValueError("empty message")
        if len(text) > MAX_TEXT:
            raise ValueError("message too long")
        with self.lock:
            row, _ = self.journal.add(source, external_id, text, self.clock())
            if row["reply"] is not None:
                return Reply(row["reply"], row["id"], row["kind"], row["path"])
            return self._process(row, projects)

    def _process(self, row, projects=()) -> Reply:
        raw, forced_question, forced_note = row["raw"], _QUESTION.match(row["raw"]), _NOTE.match(row["raw"])
        body = (_NOTE if forced_note else _QUESTION).sub("", raw, count=1).strip() or raw
        if row["path"]:  # a crash after planning the file: finish the same note
            return self._save(row, row["path"], body, (), sorted_ok=not row["path"].startswith(INBOX + "/"))
        if forced_question:
            return self._answer(row, body)
        dialog = self._dialog(row)
        confirmed = self._confirmed(row, dialog)
        if confirmed:
            return confirmed
        last = dialog[-1]["kind"] if dialog else ""
        if not forced_note and last in ("question", "project") and len(body.split()) <= 5 and _FOLLOW_UP.match(body) \
                and re.match(r"\s*(а|и|ну|под|попод|дальше|ещ)", body, re.I):
            if last == "question":
                return self._answer(row, body)
            if projects:
                return self._project(row)
        previous = "\n".join(f"человек ({_KINDS.get(t['kind'], t['kind'])}): {t['raw'][:200]}\n"
                             f"Jarvis: {plain(t['reply'])[:200]}" for t in dialog[-2:])
        try:
            label = self.model.classify(body, self.sections, force_note=bool(forced_note), previous=previous,
                                        projects=projects)
        except ModelUnavailable:
            if not forced_note and _ASKS.match(body):
                return self._answer(row, body)
            if projects and not forced_note and body.rstrip().endswith("?"):
                return self._project(row)
            label = None
        if label and label["kind"] == "project":
            # "what did I write about the projects" is about the notes, whatever the model says
            return self._answer(row, body) if _WRITTEN.search(body) else self._project(row)
        if label and label["kind"] == "chat":
            return self._talk(row, body, dialog)
        if label and label["kind"] in ("delete", "restore"):
            return self._bin(row, body, dialog, restore=label["kind"] == "restore")
        if label and label["kind"] == "question":
            return self._answer(row, body)
        created = datetime.fromisoformat(row["received_at"])
        if label is None:
            return self._save(row, self.vault.plan(INBOX, first_words(body), created), body, (), sorted_ok=False)
        return self._save(row, self.vault.plan(label["section"], label["title"] or first_words(body), created),
                          body, label["tags"], sorted_ok=True)

    def _save(self, row, path: str, body: str, tags, *, sorted_ok: bool) -> Reply:
        self.journal.update(row["id"], path=path, kind="note", status="writing")
        if not self.vault.is_note(path, row["id"]):
            self.vault.write(path, body, message_id=row["id"], source=row["source"],
                             created=datetime.fromisoformat(row["received_at"]), tags=tags)
        reply = report(path) if sorted_ok else ("Записал во «Входящие»: модель сейчас недоступна. "
                                                "Разложу по разделам, когда она появится.")
        if _REMIND.match(row["raw"]):
            reply += "\nНапоминать пока не умею, только записал."
        self.journal.update(row["id"], reply=reply, status="done" if sorted_ok else "unsorted")
        return Reply(reply, row["id"], "note", path)

    def _finish(self, row, reply: str, kind: str) -> Reply:
        self.journal.update(row["id"], reply=reply, kind=kind, status="done")
        return Reply(reply, row["id"], kind)

    def _talk(self, row, text: str, dialog) -> Reply:
        try:
            reply = self.model.talk(text, [(t["raw"], plain(t["reply"])) for t in dialog if t["reply"]], self.clock())
        except ModelUnavailable:
            reply = "Модель сейчас недоступна, поговорить не получится. Заметки записываю."
        return self._finish(row, reply, "chat")

    def _bin(self, row, request: str, dialog, *, restore: bool) -> Reply:
        """Move the notes the person means to the trash folder or back. Only notes Jarvis itself wrote."""
        known, pool = {}, []
        for item in self.journal.notes():
            known.setdefault(str(self.vault.root / item["path"]), item)
        notes = [n for n in self.vault.notes(trash=restore) if str(n.path) in known]
        newest = sorted(notes, key=lambda n: known[str(n.path)]["id"], reverse=True)
        about = set(words(request))
        hits = [n for n in newest if any(same_word(a, w) for a in about for w in words(f"{n.title} {n.text}"))]
        for note in newest[:15] + hits[:15]:
            if note not in pool:
                pool.append(note)
        if not pool:
            return self._finish(row, "В корзине пусто." if restore else "Моих заметок пока нет.", "command")
        chosen = self._obvious(request, newest, known, restore)
        sure = chosen is not None
        try:
            if chosen is None:
                chosen = [pool[i] for i in self.model.pick(request, pool, [(t["raw"], "") for t in dialog])]
        except ModelUnavailable:
            return self._finish(row, "Модель сейчас недоступна, ничего не тронул.", "command")
        if not chosen:
            return self._finish(row, "Не понял, какую заметку ты имеешь в виду, поэтому ничего не тронул. "
                                     "Назови её или скажи «последнюю».", "command")
        if len(chosen) > MAX_BIN:
            return self._finish(row, f"Под это подходит {len(chosen)} заметок. Столько сразу не трогаю, уточни.",
                                "command")
        named = [w for w in about if not _COMMAND_WORD.match(w)]
        if not sure and not all(any(same_word(a, w) for a in named for w in words(f"{n.title} {n.text}"))
                                for n in chosen):
            self.journal.save_setting("ask_bin", f"{row['id']}:{int(restore)}:" + ",".join(
                str(known[str(n.path)]["id"]) for n in chosen))
            listing = "\n".join(f"• {first_line(n.text)}" for n in chosen)
            return self._finish(row, f"Ты об {'этой' if len(chosen) == 1 else 'этих'}?\n{listing}\n"
                                     "Скажи «да», и я " + ("верну." if restore else "уберу в корзину."), "command")
        return self._move_all(row, [known[str(n.path)]["id"] for n in chosen], restore)

    def _confirmed(self, row, dialog):
        """"Yes" counts only right after Jarvis asked, and only for exactly the notes it named."""
        asked, flag, ids = (self.journal.setting("ask_bin") + "::").split(":")[:3]
        if not asked or not _YES.match(row["raw"]) or not dialog or dialog[-1]["id"] != int(asked):
            return None
        self.journal.save_setting("ask_bin", "")
        return self._move_all(row, [int(i) for i in ids.split(",")], flag == "1")

    def _move_all(self, row, ids, restore: bool) -> Reply:
        # A command is never replayed after a crash: "delete the last one" would then take another note.
        self._finish(row, "Команда прервалась. Проверь «Корзину».", "command")
        done, moved = [], []
        for number in ids:
            item = self.journal.get(number)
            if not self.vault.is_note(item["path"], number):
                continue
            text = first_line(self.vault.body(item["path"]))
            old = item["path"].split("/")[0]
            section = TRASH if not restore else (item["section"] or INBOX)
            path = self.vault.move(item["path"], section if section in (TRASH, INBOX, *self.sections) else INBOX)
            self.journal.update(number, path=path, status="done", section=None if restore else old)
            moved.append(str(number))
            done.append(("" if not restore else path.split("/")[0] + ": ") + text)
        self.journal.save_setting("last_binned", "" if restore else ",".join(moved))
        head = "Вернул" if restore else "Убрал в «Корзину»"
        tail = "" if restore else "\nЕсли зря, скажи «верни»."
        return self._finish(row, head + ":\n" + "\n".join(f"• {name}" for name in done) + tail if done
                            else "Файлы этих заметок изменили вручную, поэтому я их не тронул.", "command")

    def _obvious(self, request: str, newest, known, restore: bool):
        """"The last one", "the last three" and a bare "bring it back" are counted by Python, never guessed."""
        if not _LAST_ONLY.match(request):
            return None
        count = _COUNT.search(request)
        number = _COUNTS.get(count.group(1).lower()) or int(count.group(1)) if count else 1
        if restore and not count:
            ids = self.journal.setting("last_binned").split(",")
            return [n for n in newest if str(known[str(n.path)]["id"]) in ids] or newest[:1]
        return newest[:number] if _LAST.search(request) else None

    def answer_project(self, message_id: int, text: str) -> bool:
        """Mini Jarvis reports its project answer, so every channel has the whole conversation."""
        with self.lock:
            row = self.journal.get(message_id)
            if row is None or row["kind"] != "project" or row["reply"] or not text.strip():
                return False
            self.journal.update(message_id, reply=text.strip()[:8000])
            return True

    def _project(self, row) -> Reply:
        self.journal.update(row["id"], reply="", kind="project", status="done")
        return Reply("", row["id"], "project")

    def _dialog(self, row):
        return self.journal.recent_dialog(row["id"], self.clock() - timedelta(minutes=DIALOG_MINUTES))

    def _answer(self, row, question: str) -> Reply:
        now, dialog = self.clock(), self._dialog(row)
        listed = self.vault.listing(question, now)
        if listed:
            return self._list(row, *listed)
        follow_up = " ".join(turn["raw"] for turn in dialog[-1:]) if len(question.split()) <= 5 else ""
        matched, newest = self.vault.search(f"{question} {follow_up}")
        sources = [*matched, *newest]
        try:
            text = self.model.answer(question, matched, newest, [(t["raw"], plain(t["reply"])) for t in dialog if t["reply"]], now)
            text = text.split("\nИсточники:")[0].strip()  # only Python lists the sources
            used = [int(n) for n in dict.fromkeys(re.findall(r"\[(\d{1,2})\]", text)) if 0 < int(n) <= len(sources)]
            listing = "\n".join(f"[{n}] {sources[n - 1].section} / {sources[n - 1].title}" for n in used)
            reply = text + (f"\n\nИсточники:\n{listing}" if listing else "")
        except ModelUnavailable:
            reply = ("Модель сейчас недоступна, но вот что нашёл по словам:\n"
                     + "\n".join(f"• {n.section} / {n.title}: {n.text[:120]}" for n in matched[:5])
                     if matched else "Модель сейчас недоступна, и по словам ничего не нашлось.")
        self.journal.update(row["id"], reply=reply, kind="question", status="done")
        return Reply(reply, row["id"], "question")

    def _list(self, row, what: str, notes, total: int) -> Reply:
        """A complete list needs no model, so nothing can be left out or invented."""
        lines = [f"• {first_line(n.text) or n.title}" + ("" if "раздел «" in what else f"  ({n.section})")
                 for n in notes]
        head = f"Заметок: {total} ({what})" + (f", последние {len(notes)}" if len(notes) < total else "")
        reply = head + ":\n" + "\n".join(lines) if notes else f"Заметок нет ({what})."
        self.journal.update(row["id"], reply=reply, kind="question", status="done")
        return Reply(reply, row["id"], "question")

    def move(self, message_id: int, section: str) -> str:
        """Change the section or undo (section=TRASH moves the file to the vault trash)."""
        with self.lock:
            row = self.journal.get(message_id)
            if row is None or row["kind"] != "note" or not row["path"]:
                return "Не нашёл эту заметку."
            if not self.vault.is_note(row["path"], message_id):
                return "Файл заметки переместили или переименовали, поэтому я его не трогаю."
            old = row["path"].split("/")[0]
            if row["path"].split("/")[0] != section:
                path = self.vault.move(row["path"], section)
                if section == TRASH:
                    self.journal.save_setting("last_binned", str(message_id))
                self.journal.update(message_id, path=path, status="done", section=old if section == TRASH else None)
            else:
                path = row["path"]
            return "Убрал заметку в «Корзину»." if section == TRASH else report(path)

    def as_note(self, message_id: int) -> str:
        """The message was taken for a question, but the user meant a note."""
        with self.lock:
            row = self.journal.get(message_id)
            if row is None:
                return "Не нашёл это сообщение."
            return self.handle(row["source"], row["external_id"] + ":note",
                               "/заметка " + _QUESTION.sub("", row["raw"])).text

    def catch_up(self):
        """Finish interrupted messages and sort the inbox. Yields (row, report) for changed ones."""
        for row in self.journal.with_status("new", "writing"):
            with self.lock:
                row = self.journal.get(row["id"])
                if row["status"] not in ("new", "writing"):
                    continue
                try:
                    result = self._process(row).text
                except (OSError, ValueError) as exc:
                    print(f"message {row['id']} still not processed: {type(exc).__name__}", flush=True)
                    continue
            yield row, result
        for row in self.journal.with_status("unsorted"):
            with self.lock:
                if not row["path"] or not self.vault.is_note(row["path"], row["id"]):
                    self.journal.update(row["id"], status="done")  # the user moved or renamed it: leave it alone
                    continue
                try:
                    label = self.model.classify(row["raw"], self.sections, force_note=True)
                except ModelUnavailable:
                    return
                path = self.vault.move(row["path"], label["section"], label["title"],
                                       datetime.fromisoformat(row["received_at"]))
                self.journal.update(row["id"], path=path, status="done", reply=report(path))
                yield row, report(path)


def plain(reply: str) -> str:
    """An earlier reply without its source list: its numbers mean nothing in the next answer."""
    return re.sub(r"\s*\[\d{1,2}\]", "", reply.split("\nИсточники:")[0]).strip()


def first_line(text: str) -> str:
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return line if len(line) <= 90 else line[:89].rstrip() + "…"


def first_words(text: str) -> str:
    return " ".join(text.split()[:6])


def report(path: str) -> str:
    section, name = path.split("/", 1)
    return f"Записал в «{section}»: {re.sub(r'^[0-9-]{10} ', '', name[:-3])}"
