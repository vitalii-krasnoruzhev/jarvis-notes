"""Markdown notes in an Obsidian vault. Writes stay inside the vault and never overwrite a file."""
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .config import INBOX, TRASH

_STOP = set("и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне было вот "
            "от меня еще нет о об из ему теперь когда даже ну ли если уже или быть был него до вас нибудь опять уж вам "
            "ведь там потом себя ничего ей может они тут где есть надо для мы тебя их чем была сам чтоб без будто чего "
            "раз тоже себе под будет про это этот какой какие какая был была были мой моя мои записал записывал "
            "заметка заметки заметках расскажи напомни найди покажи".split())

_LISTING_WORDS = set("сегодня вчера позавчера неделе неделю недели прошлой прошлую этой эту этом месяце месяц день "
                     "записано писал писала записала добавил сохранил раздел разделе разделу списком список все всё "
                     "мои новое нового сейчас вообще последнее".split())


@dataclass
class Note:
    path: Path
    title: str
    section: str
    created: str
    text: str


class Vault:
    def __init__(self, root: Path, sections):
        self.root = Path(root)
        self.sections = list(sections)
        for name in (INBOX, *self.sections):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def _inside(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root.resolve()) or path == self.root.resolve():
            raise ValueError("path outside the vault")
        return path

    def plan(self, section: str, title: str, created: datetime) -> str:
        if section not in (INBOX, *self.sections):
            raise ValueError("unknown section")
        return self._free(section, f"{created:%Y-%m-%d} {clean_title(title)}")

    def _free(self, section: str, stem: str) -> str:
        for number in range(1, 1000):
            name = f"{section}/{stem}{'' if number == 1 else f' ({number})'}.md"
            if not self._inside(name).exists():
                return name
        raise ValueError("no free name")

    def write(self, relative: str, text: str, *, message_id: int, source: str, created: datetime, tags=()):
        path = self._inside(relative)
        header = [f"jarvis_id: {message_id}", f"created: {created:%Y-%m-%dT%H:%M:%S}", f"source: {source}"]
        if tags:
            header.append("tags: [" + ", ".join(tags) + "]")
        data = "---\n" + "\n".join(header) + "\n---\n\n" + text.strip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    def is_note(self, relative: str, message_id: int) -> bool:
        path = self._inside(relative)
        return path.is_file() and f"\njarvis_id: {message_id}\n" in path.read_text("utf-8")[:400]

    def body(self, relative: str) -> str:
        text = self._inside(relative).read_text("utf-8")
        return re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()

    def move(self, relative: str, section: str, title: str | None = None, created: datetime | None = None) -> str:
        if section not in (INBOX, TRASH, *self.sections):
            raise ValueError("unknown section")
        source = self._inside(relative)
        if not source.is_file():
            raise FileNotFoundError(relative)
        stem = f"{created:%Y-%m-%d} {clean_title(title)}" if title and created else source.stem
        (self.root / section).mkdir(exist_ok=True)
        target = self._free(section, stem)
        os.rename(source, self._inside(target))
        return target

    def notes(self, trash: bool = False):
        for path in sorted(self.root.rglob("*.md")):
            parts = path.relative_to(self.root).parts
            if any(part.startswith(".") for part in parts) or (parts[0] == TRASH) is not trash:
                continue
            try:
                text = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            created, body = "", text
            match = re.match(r"---\n(.*?)\n---\n", text, re.S)
            if match:
                body = text[match.end():]
                found = re.search(r"^created: (\S+)", match.group(1), re.M)
                created = found.group(1) if found else ""
            created = created or datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%dT%H:%M")
            yield Note(path, path.stem, parts[0] if len(parts) > 1 else "", created, body.strip())

    def listing(self, question: str, now: datetime, limit: int = 40):
        """Notes for "what did I write today" or "my tasks": chosen by date and section, not by words.

        Returns (what, notes, total) or None when the question names neither."""
        text, today = question.lower().replace("ё", "е"), now.date()
        week = today - timedelta(days=today.weekday())
        days = next((pair for pattern, pair in (
            (r"\bпозавчера\b", (today - timedelta(2), today - timedelta(2))),
            (r"\bвчера\b", (today - timedelta(1), today - timedelta(1))),
            (r"\bсегодня\b", (today, today)),
            (r"\bпрошл\w+ недел", (week - timedelta(7), week - timedelta(1))),
            (r"\b(эт\w+ недел|за неделю)", (week, today) if "эт" in text else (today - timedelta(7), today)),
            (r"\b(эт\w+ месяц|за месяц)", (today.replace(day=1) if "эт" in text else today - timedelta(30), today)),
        ) if re.search(pattern, text)), None)
        asked = [w for w in words(text)]
        section = next((name for name in (INBOX, *self.sections)
                        if any(same_word(name.lower(), w) for w in asked)), None)
        extra = [w for w in asked if not (section and same_word(section.lower(), w)) and w not in _LISTING_WORDS and not w.startswith("замет")]
        if (days is None and section is None) or extra:
            return None
        notes = [n for n in self.notes() if (section is None or n.section == section)
                 and (days is None or days[0].isoformat() <= n.created[:10] <= days[1].isoformat())]
        notes.sort(key=lambda n: n.created)
        what = (f"раздел «{section}»" if section else "все разделы") + (
            "" if days is None else f", {days[0]:%d.%m}" + ("" if days[0] == days[1] else f"–{days[1]:%d.%m}"))
        return what, notes[-limit:], len(notes)

    def search(self, question: str, *, matched: int = 8, recent: int = 4):
        """Word search tolerant to Russian endings, then the newest notes for questions about time."""
        notes = list(self.notes())
        wanted = set(words(question))
        documents = [set(words(f"{n.title} {n.section} {n.text}")) for n in notes]
        hits = [{w for w in wanted if any(same_word(w, other) for other in d)} for d in documents]
        weight = {w: math.log(1 + len(notes) / (1 + sum(w in h for h in hits))) for w in wanted}
        scored = [(sum(weight[w] for w in h), n.created, i) for i, (n, h) in enumerate(zip(notes, hits))]
        best = [i for score, _, i in sorted(scored, reverse=True) if score > 0][:matched]
        newest = [i for _, i in sorted(((n.created, i) for i, n in enumerate(notes)), reverse=True)][:recent]
        return [notes[i] for i in best], [notes[i] for i in newest if i not in best]


def words(text: str):
    for word in re.findall(r"[0-9a-zа-яё]+", text.lower().replace("ё", "е")):
        if word not in _STOP and (len(word) >= 3 or word.isdigit()):
            yield word


def same_word(a: str, b: str) -> bool:
    """Forms of one word share everything but a short ending."""
    if a == b:
        return True
    if a[:3] != b[:3] or a.isdigit() or b.isdigit():
        return False
    common = len(os.path.commonprefix((a, b)))
    return common >= min(len(a), len(b)) - 2 and max(len(a), len(b)) - common <= 3


def clean_title(title: str) -> str:
    title = re.sub(r"[\\/:*?\"<>|#^\[\]\x00-\x1f]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")
    return title[:60].rstrip(" .") or "Заметка"
