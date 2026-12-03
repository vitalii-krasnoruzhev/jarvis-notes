import json, shutil, tempfile, threading, unittest, urllib.error, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jarvis_notes.config import DEFAULT_SECTIONS, INBOX, TRASH, Config
from jarvis_notes.core import Core
from jarvis_notes.journal import Journal
from jarvis_notes.model import ModelUnavailable
from jarvis_notes.server import make_server
from jarvis_notes.telegram import Bot, TelegramChannel, TelegramError
from jarvis_notes.vault import Vault, same_word

NOW = datetime(2026, 11, 30, 12, 0)


class FakeModel:
    """Only the model is a stand-in here; the vault, journal, HTTP and Telegram protocol are real."""
    def __init__(self): self.up, self.section, self.kind, self.previous, self.seen = True, "Идеи", "note", None, None
    def classify(self, text, sections, *, force_note=False, previous="", projects=()):
        self.projects = projects
        if not self.up: raise ModelUnavailable("down")
        self.previous = previous
        return {"kind": "note" if force_note else self.kind, "section": self.section, "title": text[:30], "tags": ["тег"]}
    def talk(self, text, dialog, now):
        if not self.up: raise ModelUnavailable("down")
        self.seen = (text, dialog); return "Привет!"
    def pick(self, request, notes, dialog):
        if not self.up: raise ModelUnavailable("down")
        self.offered = [n.text for n in notes]; return self.choose(notes)
    def answer(self, question, matched, newest, dialog, now):
        if not self.up: raise ModelUnavailable("down")
        self.seen = (question, matched, newest, dialog)
        return "Ответ [1]" if matched or newest else "В заметках этого нет"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.dir, True)
        self.root, self.model = self.dir / "vault", FakeModel(); self.open()
    def open(self):
        self.journal = Journal(self.dir / "j.sqlite3"); self.addCleanup(self.journal.close)
        self.core = Core(self.journal, Vault(self.root, DEFAULT_SECTIONS), self.model, DEFAULT_SECTIONS, lambda: NOW)
    def files(self): return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*.md"))


class CoreTests(Base):
    def test_note_is_saved_verbatim_in_its_section(self):
        reply = self.core.handle("mac", "1", "Сделать  альбом\nс двумя строками")
        self.assertEqual(reply.path.split("/")[0], "Идеи"); self.assertIn("«Идеи»", reply.text)
        self.assertTrue((self.root / reply.path).read_text().endswith("\n\nСделать  альбом\nс двумя строками\n"))
    def test_repeated_delivery_does_not_create_a_second_note(self):
        first = self.core.handle("telegram", "7", "мысль"); second = self.core.handle("telegram", "7", "мысль")
        self.assertEqual((first.text, len(self.files())), (second.text, 1))
    def test_same_title_never_overwrites(self):
        for number in range(3): self.core.handle("mac", str(number), "мысль")
        self.assertEqual(len(self.files()), 3)
    def test_dangerous_title_stays_inside_the_vault(self):
        reply = self.core.handle("mac", "1", "../../../etc/passwd: [[x]] #y")
        self.assertTrue((self.root / reply.path).resolve().is_relative_to(self.root.resolve()))
        self.assertEqual(reply.path.count("/"), 1)
    def test_model_down_saves_to_inbox_and_sorts_later(self):
        self.model.up = False; reply = self.core.handle("telegram", "1", "мысль про альбом")
        self.assertTrue(reply.path.startswith(INBOX)); self.assertEqual(list(self.core.catch_up()), [])
        self.model.up = True; (row, text), = self.core.catch_up()
        self.assertIn("«Идеи»", text); self.assertEqual([f.split("/")[0] for f in self.files()], ["Идеи"])
        self.assertEqual(list(self.core.catch_up()), [])
    def test_inbox_note_moved_by_hand_is_left_alone(self):
        self.model.up = False; reply = self.core.handle("mac", "1", "мысль"); self.model.up = True
        (self.root / reply.path).rename(self.root / "Личное" / "моё.md")
        self.assertEqual(list(self.core.catch_up()), []); self.assertEqual(self.files(), ["Личное/моё.md"])
    def test_crash_before_classification_is_finished_after_restart(self):
        self.journal.add("telegram", "5", "важная мысль", NOW); self.open()
        (_, text), = self.core.catch_up(); self.assertIn("«Идеи»", text); self.assertEqual(len(self.files()), 1)
    def test_crash_after_the_file_was_written_does_not_duplicate_it(self):
        reply = self.core.handle("mac", "1", "/заметка мысль")
        self.journal.update(reply.message_id, status="writing", reply=None); self.open()
        (_, _), = self.core.catch_up(); self.assertEqual(len(self.files()), 1)
    def test_crash_between_plan_and_write_keeps_text(self):
        row, _ = self.journal.add("mac", "1", "/заметка мысль", NOW)
        self.journal.update(row["id"], path="Идеи/2026-11-30 мысль.md", status="writing"); self.open()
        list(self.core.catch_up()); self.assertTrue((self.root / "Идеи/2026-11-30 мысль.md").read_text().endswith("\nмысль\n"))
    def test_question_creates_no_note_and_names_sources(self):
        self.core.handle("mac", "1", "Рецепт борща: свёкла и капуста"); reply = self.core.handle("mac", "2", "? что про борщ")
        self.assertEqual((reply.kind, len(self.files())), ("question", 1)); self.assertIn("Источники:\n[1] Идеи /", reply.text)
    def test_question_without_the_model_still_lists_matches(self):
        self.core.handle("mac", "1", "Рецепт борща"); self.model.up = False
        self.assertIn("борща", self.core.handle("mac", "2", "что я записывал про борщ?").text)
    def test_history_is_shared_between_channels(self):
        self.core.handle("watch", "1", "? что про борщ"); self.core.handle("telegram", "2", "? а подробнее")
        self.assertEqual([t[0] for t in self.model.seen[3]], ["? что про борщ"])
        self.core.handle("mac", "3", "мысль"); self.assertEqual(self.model.previous, "человек (вопрос по заметкам): ? что про борщ\nJarvis: В заметках этого нет\nчеловек (вопрос по заметкам): ? а подробнее\nJarvis: В заметках этого нет")
    def test_move_undo_and_edited_file(self):
        reply = self.core.handle("mac", "1", "мысль")
        self.assertIn("«Личное»", self.core.move(reply.message_id, "Личное"))
        self.assertIn("Корзину", self.core.move(reply.message_id, TRASH)); self.assertTrue(self.files()[0].startswith(TRASH))
        self.assertEqual(list(self.core.vault.notes()), [])
        with self.assertRaises(ValueError): self.core.move(reply.message_id, "../x")
    def test_renamed_file_is_not_touched(self):
        reply = self.core.handle("mac", "1", "мысль"); (self.root / reply.path).rename(self.root / "Идеи/другое.md")
        self.assertIn("не трогаю", self.core.move(reply.message_id, TRASH)); self.assertEqual(self.files(), ["Идеи/другое.md"])
    def test_question_can_be_turned_into_a_note_once(self):
        reply = self.core.handle("mac", "1", "? купить свёклу")
        for _ in range(2): self.assertIn("Записал", self.core.as_note(reply.message_id))
        self.assertEqual(len(self.files()), 1)
    def test_russian_word_forms_are_found(self):
        for a, b in (("альбом", "альбома"), ("идея", "идеи"), ("борщ", "борщом"), ("наушники", "наушников")): self.assertTrue(same_word(a, b), a)
        for a, b in (("дом", "домофон"), ("2025", "2026"), ("кот", "код")): self.assertFalse(same_word(a, b), a)
        (self.root / "Личное/руками.md").write_text("Купил новые наушники")
        self.assertEqual(self.core.vault.search("где мои наушников")[0][0].title, "руками")
    def test_old_sources_do_not_leak_into_the_next_answer(self):
        self.core.handle("mac", "1", "Рецепт борща"); self.core.handle("mac", "2", "? что про борщ")
        self.core.handle("mac", "3", "? а подробнее"); self.assertEqual(self.model.seen[3][-1][1], "Ответ")
        self.model.answer = lambda *a: "Ответ [1]\n\nИсточники:\n[1] Выдумка"
        text = self.core.handle("mac", "4", "? борщ").text; self.assertNotIn("Выдумка", text); self.assertEqual(text.count("Источники"), 1)
    def test_lists_by_day_and_section_are_complete_and_need_no_model(self):
        for number in range(12): self.core.handle("mac", str(number), f"мысль номер {number}")
        (self.root / "Дела/старое.md").write_text("---\ncreated: 2026-11-29T10:00\n---\n\nПозвонить врачу\n"); self.model.up = False
        ask = lambda t: self.core.handle("mac", t, "? " + t).text
        for text in ("что я записал сегодня", "покажи заметки за сегодня"): self.assertEqual(ask(text).count("•"), 12, text)
        self.assertIn("Заметок: 1 (все разделы, 29.11):\n• Позвонить врачу  (Дела)", ask("что я записал вчера?"))
        for text in ("какие у меня дела?", "покажи раздел дела", "мои дела за прошлую неделю"): self.assertIn("• Позвонить врачу", ask(text), text)
        self.assertIn("Заметок нет", ask("мои дела сегодня")); self.assertIsNone(self.core.vault.listing("что я писал про альбом", NOW))
        self.assertIsNone(self.core.vault.listing("что я сегодня писал про врача", NOW))
    def test_spoken_note_prefix(self):
        self.model.kind = "question"
        for number, text in enumerate(("Запиши купить струны", "запомни: купить струны", "Заметка: купить струны", "/заметка купить струны")):
            reply = self.core.handle("mac", str(number), text); self.assertTrue((self.root / reply.path).read_text().endswith("\n\nкупить струны\n"), text)
        self.assertEqual(self.core.handle("mac", "9", "заметка про струны где?").kind, "question")
    def test_project_question_goes_back_to_the_caller_and_stays_in_history(self):
        self.model.kind = "project"; reply = self.core.handle("mac", "1", "что с job-agent?", ("job-agent",))
        self.assertEqual((reply.kind, reply.text, self.files()), ("project", "", []))
        self.model.kind = "note"; self.core.handle("mac", "2", "мысль", ("job-agent",))
        self.assertEqual(self.model.previous, "человек (вопрос о проекте): что с job-agent?\nJarvis: ")
        self.core.handle("telegram", "3", "? мысль"); self.assertNotIn("", [t[1] for t in self.model.seen[3]])
    def test_short_follow_up_is_never_a_note(self):
        for number, (text, kind) in enumerate((("а подробнее про первый пункт", "project"), ("подробнее", "project"), ("а что если сделать приложение", "note"),
                                               ("купить молоко", "note"), ("запиши а когда", "note"), ("а", "note"))):
            self.model.kind = "project"; self.core.handle("mac", f"q{number}", "что с job-agent?", ("job-agent",))
            self.model.kind = "note"; self.assertEqual(self.core.handle("mac", str(number), text, ("job-agent",)).kind, kind, text)
        self.core.handle("mac", "x", "? что про борщ"); self.assertEqual(self.core.handle("telegram", "y", "а когда").kind, "question")
        self.core.handle("mac", "z", "мысль"); self.assertEqual(self.core.handle("telegram", "w", "а когда").kind, "note")
    def test_what_was_written_about_projects_is_a_notes_question(self):
        for number, (text, kind) in enumerate((("что я записывал про проекты", "question"), ("что у меня в заметках про проекты", "question"),
                                               ("как дела в заметках джарвиса", "project"), ("что по проектам", "project"))):
            self.model.kind = "project"; self.assertEqual(self.core.handle("mac", f"w{number}", text, ("job-agent",)).kind, kind, text)

    def test_project_kind_is_not_offered_to_other_channels(self):
        self.core.handle("telegram", "1", "что с job-agent?"); self.assertEqual(self.model.projects, ())
        self.model.up = False; self.assertEqual(self.core.handle("mac", "2", "что с job-agent?", ("job-agent",)).kind, "project")
        self.assertEqual(self.core.handle("mac", "3", "купить струны", ("job-agent",)).kind, "note")
    def test_conversation_saves_nothing_and_remembers_the_dialog(self):
        self.model.kind = "chat"; reply = self.core.handle("mac", "1", "Эй привет"); self.assertEqual((reply.kind, reply.text, self.files()), ("chat", "Привет!", []))
        self.core.handle("telegram", "2", "как дела"); self.assertEqual(self.model.seen, ("как дела", [("Эй привет", "Привет!")]))
        self.core.as_note(reply.message_id); self.assertEqual(len(self.files()), 1)
    def test_delete_and_restore_by_words(self):
        for number, text in enumerate(("Эй привет", "важное дело", "Приветствия")): self.core.handle("mac", str(number), text)
        (self.root / "Личное/руками.md").write_text("привет, я сам это написал"); hello = lambda notes: [i for i, n in enumerate(notes) if "ривет" in n.text]
        self.model.kind, self.model.choose = "delete", hello; reply = self.core.handle("mac", "d", "удали заметки приветствия")
        self.assertIn("Ты об этих?\n• Приветствия\n• Эй привет", reply.text); self.assertIn("Убрал", self.core.handle("mac", "y", "да удали").text); self.assertNotIn("я сам это написал", self.model.offered)
        self.assertEqual([f.split("/")[0] for f in self.files()], ["Идеи", TRASH, TRASH, "Личное"])
        self.core.handle("mac", "d", "удали заметки приветствия"); self.assertEqual(len(self.files()), 4)
        self.model.kind = "restore"; self.assertIn("Вернул", self.core.handle("telegram", "r", "верни").text)
        self.assertEqual([f.split("/")[0] for f in self.files()], ["Идеи", "Идеи", "Идеи", "Личное"])
    def test_the_last_ones_and_bare_restore_never_ask_the_model(self):
        self.model.choose = lambda n: 1 / 0
        for text in ("первая", "вторая", "третья", "четвёртая"): self.core.handle("mac", text, text)
        def say(text, kind): self.model.kind = kind; return self.core.handle("mac", text, text).text
        self.assertIn("• четвёртая\nЕсли", say("а теперь удали последнюю заметку", "delete"))
        self.assertIn("• третья\n• вторая\nЕсли", say("удали две последние", "delete"))
        text = say("верни", "restore"); self.assertIn("третья", text); self.assertIn("вторая", text); self.assertNotIn("четвёртая", text)
        self.assertIn("четвёртая", say("верни последнюю", "restore"))
        self.assertEqual(sum(f.startswith(TRASH) for f in self.files()), 0)
        with self.assertRaises(ZeroDivisionError): say("удали последнюю заметку про музыку", "delete")
        with self.assertRaises(ZeroDivisionError): say("удали ту про кота", "delete")
        self.core.move(self.core.handle("mac", "n", "/заметка кнопка").message_id, TRASH); self.assertIn("кнопка", say("верни её обратно", "restore"))
    def test_delete_without_matching_words_asks_first(self):
        ids = [self.core.handle("mac", text, text).message_id for text in ("батарейки", "струны", "молоко")]
        self.model.choose = lambda n: [0, 2]; say = lambda key, text: self.core.handle("mac", key, text).text
        self.model.kind = "delete"; self.assertIn("Ты об этих?\n• молоко\n• батарейки", say("1", "удали мои инструкции"))
        self.model.kind = "chat"; self.assertEqual(say("2", "расскажи анекдот"), "Привет!"); say("3", "да"); self.assertEqual(sum(f.startswith(TRASH) for f in self.files()), 0)
        self.model.kind = "delete"; say("4", "удали мои инструкции"); self.core.handle("mac", "new", "/заметка ещё одна")
        self.model.kind = "chat"; say("5", "да"); self.assertEqual(sum(f.startswith(TRASH) for f in self.files()), 0)
        self.model.kind = "delete"; say("6", "удали мои инструкции"); self.model.kind = "chat"
        self.assertIn("Убрал в «Корзину»:\n• ещё одна\n• струны", say("7", "да, убирай")); say("8", "да"); self.assertEqual(sum(f.startswith(TRASH) for f in self.files()), 2)
    def test_reminder_request_is_honest(self):
        self.assertIn("Напоминать пока не умею", self.core.handle("mac", "1", "напомни завтра позвонить врачу").text)
    def test_restore_returns_to_the_section_the_note_left(self):
        reply = self.core.handle("mac", "1", "мысль"); self.core.move(reply.message_id, "Личное"); self.core.move(reply.message_id, TRASH)
        self.model.kind, self.model.choose = "restore", lambda notes: [0]; self.assertIn("Личное: мысль", self.core.handle("mac", "2", "верни").text)
    def test_unclear_delete_touches_nothing(self):
        for number in range(12): self.core.handle("mac", str(number), f"мысль {number}")
        before, self.model.kind = self.files(), "delete"
        for choose, words in ((lambda n: [], "Не понял"), (lambda n: list(range(len(n))), "Столько сразу не трогаю")):
            self.model.choose = choose; reply = self.core.handle("mac", words, "удали"); self.assertIn(words, reply.text); self.assertEqual(reply.kind, "command")
        self.model.choose = lambda n: 1 / 0
        with self.assertRaises(ZeroDivisionError): self.core.handle("mac", "z", "удали")
        self.assertEqual(self.files(), before)
    def test_interrupted_delete_is_not_replayed(self):
        for number in range(3): self.core.handle("mac", str(number), f"мысль {number}")
        self.model.kind = "delete"; move, calls = self.core.vault.move, []
        def crash(*args):
            if calls: raise KeyboardInterrupt
            calls.append(1); return move(*args)
        self.core.vault.move = crash
        with self.assertRaises(KeyboardInterrupt): self.core.handle("mac", "d", "удали две последние")
        self.open(); self.assertEqual(list(self.core.catch_up()), []); self.assertIn("прервалась", self.core.handle("mac", "d", "удали две последние").text)
        self.assertEqual(sum(f.startswith(TRASH) for f in self.files()), 1)
    def test_project_answer_is_reported_once(self):
        self.model.kind = "project"; reply = self.core.handle("mac", "1", "что с job-agent?", ("job-agent",))
        self.assertEqual([self.core.answer_project(reply.message_id, "Всё идёт") for _ in range(2)], [True, False])
        self.assertFalse(self.core.answer_project(99, "x")); self.assertEqual(self.journal.get(reply.message_id)["reply"], "Всё идёт")
    def test_old_journal_gets_the_new_column(self):
        self.journal.db.execute("ALTER TABLE messages DROP COLUMN section"); self.journal.db.commit(); self.open()
        self.assertIsNotNone(self.core.handle("mac", "1", "мысль").path); self.assertEqual(len(self.journal.notes()), 1)
    def test_question_with_filler_words_is_a_complete_list(self):
        self.core.handle("mac", "1", "мысль"); self.assertIn("Заметок: 1", self.core.handle("mac", "2", "? Что там по заметкам у меня сегодня было").text)
    def test_empty_and_huge_messages_are_refused(self):
        for text in ("  ", "x" * 20_001):
            with self.assertRaises(ValueError): self.core.handle("mac", "1", text)


class ServerTests(Base):
    def post(self, data, token="secret", path="/message"):
        server = make_server(self.core, 0, "secret"); threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", json.dumps(data).encode(), {"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(request, timeout=5) as response: return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc: exc.close(); return exc.code, None
        finally: server.shutdown(); server.server_close()
    def test_message_and_refusals(self):
        status, data = self.post({"text": "мысль", "source": "watch", "id": "a"}); self.assertEqual((status, data["kind"]), (200, "note"))
        self.assertEqual(self.post({"text": "мысль", "source": "watch", "id": "a"})[1], data)
        self.assertEqual(self.post({"text": "x"}, token="wrong")[0], 401)
        for bad in ({"text": 1}, {"text": "x", "source": "telegram"}, {}, [], {"text": " "}): self.assertEqual(self.post(bad)[0], 400)
        self.assertEqual(self.post({"text": "x"}, path="/other")[0], 404); self.assertEqual(len(self.files()), 1)


    def get(self, path, token="secret"):
        server = make_server(self.core, 0, "secret"); threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", headers={"Authorization": f"Bearer {token}"}), timeout=5) as r: return json.loads(r.read())
        except urllib.error.HTTPError as exc: exc.close(); return exc.code
        finally: server.shutdown(); server.server_close()
    def test_shared_feed(self):
        self.core.handle("telegram", "1", "из телеги"); self.core.handle("mac", "2", "с мака"); data = self.get("/recent?after=0")
        self.assertEqual([(m["source"], m["raw"]) for m in data["messages"]], [("telegram", "из телеги"), ("mac", "с мака")])
        self.assertEqual([m["id"] for m in self.get("/recent?after=1")["messages"]], [2]); self.assertEqual(data["sections"][0], "Идеи")
        self.assertEqual((self.get("/recent", "bad"), self.get("/x"), self.get("/recent?after=z")), (401, 404, 400))
    def test_actions(self):
        self.core.handle("mac", "1", "мысль"); post = lambda d: self.post(d, path="/action")
        self.assertIn("«Дела»", post({"id": 1, "action": "move", "section": "Дела"})[1]["reply"])
        self.assertIn("Корзину", post({"id": 1, "action": "undo"})[1]["reply"])
        for bad in ({"id": 1, "action": "move", "section": "../x"}, {"id": "1", "action": "undo"}, {"id": 1, "action": "x"}, {"id": True, "action": "undo"}, {}): self.assertEqual(post(bad)[0], 400)
        self.assertEqual(self.post({"text": "x", "projects": "job"})[0], 400)


class TelegramTests(Base):
    def setUp(self):
        super().setUp(); self.calls, self.updates, self.fail, self.results = [], [], set(), {}; test = self
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                method = self.path.split("/")[-1]; payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.calls.append((method, payload)); status = 500 if method in test.fail else 200
                result = [u for u in test.updates if u["update_id"] >= payload["offset"]] if method == "getUpdates" else test.results.get(method, True)
                body = json.dumps({"ok": True, "result": result}).encode(); self.send_response(status); self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        self.config = Config(self.dir / "home")
        self.channel = TelegramChannel(self.core, self.config, Bot("T", f"http://127.0.0.1:{server.server_port}"), wait=0)
    def message(self, text, number=1, user=42, chat=None, kind="private", **extra):
        self.updates.append({"update_id": number, "message": {"message_id": number, "chat": {"id": chat or user, "type": kind}, "from": {"id": user}, "text": text, **extra}})
        self.channel.poll()
    def sent(self): return [p["text"] for m, p in self.calls if m in ("sendMessage", "editMessageText")]
    def test_pairing_needs_the_code_and_then_only_the_owner_is_heard(self):
        self.message("мысль"); self.message("/notes 00000000", 2); self.assertEqual((self.sent(), self.files()), ([], []))
        self.message(f"/notes {self.config.pairing_code()}", 3); self.assertEqual(Config(self.dir / "home")["owner_id"], 42)
        self.message("чужое", 4, user=7); self.message("группа", 5, chat=-1, kind="group"); self.assertEqual(self.files(), [])
        self.message("моё", 6); self.assertEqual(len(self.files()), 1); self.assertIn("Записал", self.sent()[-1])
    def test_pairing_code_cannot_be_guessed_by_many_tries(self):
        code = self.config.pairing_code()
        for number in range(1, 12): self.message("/notes 00000001", number)
        self.message(f"/notes {code}", 20); self.assertIsNone(self.config["owner_id"])
    def test_failed_reply_is_retried_without_a_duplicate(self):
        self.config.set("owner_id", 42); self.fail.add("sendMessage")
        with self.assertRaises(TelegramError): self.message("мысль")
        self.assertEqual(self.journal.setting("telegram_offset"), ""); self.fail.clear(); self.channel.poll()
        self.assertEqual((len(self.files()), self.journal.setting("telegram_offset")), (1, "2"))
    def test_buttons(self):
        self.config.set("owner_id", 42); self.message("мысль"); number = self.journal.with_status("done")[0]["id"]
        def press(update, data, user=42):
            self.updates.append({"update_id": update, "callback_query": {"id": "q", "from": {"id": user}, "data": data, "message": {"message_id": 9, "chat": {"id": 42}}}}); self.channel.poll()
        press(2, f"undo:{number}", user=7); self.assertTrue(self.files()[0].startswith("Идеи"))
        press(3, f"pick:{number}"); press(4, f"to:{number}:3"); self.assertTrue(self.files()[0].startswith("Личное"))
        for bad in ("to:1:99", "x", "to:a:b", "undo:999"): press(len(self.updates) + 10, bad)
        press(50, f"undo:{number}"); self.assertTrue(self.files()[0].startswith(TRASH))
    def topic(self, text, number, thread=5, user=42, **extra):
        self.message(text, number, user=user, chat=-100, kind="supergroup", message_thread_id=thread, is_topic_message=True, **extra)
    def test_group_topic_is_bound_and_other_topics_are_ignored(self):
        self.results = {"getMe": {"id": 1, "can_read_all_group_messages": False}, "getChatMember": {"status": "administrator"}}
        self.topic("/notes", 1); self.topic("мысль", 2); self.assertEqual((self.sent(), self.files()), ([], []))
        self.topic(f"/notes@jarvis_bot {self.config.pairing_code()}", 3)
        self.assertEqual((self.config["owner_id"], self.config["topic"]), (42, {"chat_id": -100, "message_thread_id": 5}))
        self.assertNotIn("администратором", self.sent()[-1])
        self.topic("чужая ветка", 4, thread=6); self.topic("чужой человек", 5, user=7); self.message("общая", 6, chat=-100, kind="supergroup")
        self.topic("аноним", 7, sender_chat={"id": -100}); self.topic("", 8, forum_topic_created={}); self.assertEqual((len(self.sent()), self.files()), (1, []))
        self.topic("мысль", 9); method, payload = [c for c in self.calls if c[0] == "sendMessage"][-1]
        self.assertEqual((payload["chat_id"], payload["message_thread_id"], len(self.files())), (-100, 5, 1))
        self.topic("/notes", 10, thread=6, user=7); self.assertEqual(self.config["topic"]["message_thread_id"], 5)
        self.topic("/notes", 11, thread=8); self.assertEqual(self.config["topic"]["message_thread_id"], 8)
        self.message("лично тоже можно", 12); self.assertEqual(len(self.files()), 2)
    def test_bot_without_rights_says_so(self):
        self.results = {"getMe": {"id": 1}, "getChatMember": {"status": "member"}}; self.topic(f"/notes {self.config.pairing_code()}", 1)
        self.assertIn("администратором", self.sent()[-1])
    def test_late_result_goes_to_the_topic(self):
        self.config.set("owner_id", 42); self.config.set("topic", {"chat_id": -100, "message_thread_id": 5}); self.model.up = False
        self.topic("мысль", 1); self.model.up = True
        for row, text in self.core.catch_up(): self.channel.report(row, text)
        self.assertEqual((self.calls[-1][1]["message_thread_id"], self.sent()[-1]), (5, "Записал в «Идеи»: мысль"))
    def test_mac_messages_appear_in_telegram_once_in_order_and_silently(self):
        self.config.set("owner_id", 42); self.config.set("topic", {"chat_id": -100, "message_thread_id": 5})
        self.core.handle("mac", "0", "старое"); self.channel.mirror(); self.assertEqual(self.sent(), [])
        self.core.handle("mac", "1", "мысль"); self.model.kind = "project"; project = self.core.handle("mac", "2", "что с job-agent", ("job-agent",))
        self.model.kind = "chat"; self.core.handle("watch", "3", "привет"); self.channel.mirror(); self.channel.mirror()
        self.assertEqual(self.sent(), ["Mac: мысль\n\nЗаписал в «Идеи»: мысль"])
        self.core.answer_project(project.message_id, "идёт"); self.topic("из телеги", 1); self.channel.mirror(); self.channel.mirror()
        sent = [p for m, p in self.calls if m == "sendMessage" and p["text"].startswith(("Mac", "Часы"))]
        self.assertEqual([(p["text"].split("\n")[0], p["disable_notification"], p["message_thread_id"]) for p in sent],
                         [("Mac: мысль", True, 5), ("Mac: что с job-agent", True, 5), ("Часы: привет", False, 5)])
        self.core.as_note(project.message_id); self.channel.mirror(); self.assertEqual(len([m for m, p in self.calls if m == "sendMessage"]), 4)
    def test_failed_mirror_is_retried(self):
        self.config.set("owner_id", 42); self.channel.mirror(); self.journal.save_setting("mirrored", "0"); self.core.handle("mac", "1", "мысль"); self.fail.add("sendMessage")
        with self.assertRaises(TelegramError): self.channel.mirror()
        self.fail.clear(); self.calls.clear(); self.channel.mirror(); self.channel.mirror(); self.assertEqual(len(self.sent()), 1)
    def test_unanswered_project_question_does_not_block_the_mirror(self):
        self.config.set("owner_id", 42); self.journal.save_setting("mirrored", "0"); self.model.kind = "project"
        self.core.handle("mac", "1", "что с job-agent", ("job-agent",)); self.core.clock = lambda: datetime(2026, 11, 30, 12, 4); self.channel.mirror()
        self.assertEqual(self.sent(), ["Mac: что с job-agent\n\n(без ответа)"])
    def test_voice_is_not_silently_lost(self):
        self.config.set("owner_id", 42); self.message("", voice={}); self.assertIn("Голосовые пока не понимаю", self.sent()[-1])
    def test_private_files_have_private_modes(self):
        self.config.pairing_code(); self.config.http_token(); self.config.set("owner_id", 1)
        for name in ("pairing_code", "http_token", "config.json"): self.assertEqual((self.dir / "home" / name).stat().st_mode & 0o777, 0o600)
