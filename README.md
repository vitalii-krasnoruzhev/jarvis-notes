# Jarvis Notes

A personal notes assistant with one core on the Mac and several ways in: a Telegram bot, a small macOS client (Mini Jarvis) and, later, the watch. Notes are stored as plain Markdown files in an Obsidian vault. A local language model (LM Studio) sorts each note into a section and answers questions about the notes. No cloud AI, no third-party Python packages.

The interface language is Russian. A Russian README is in [README.ru.md](README.ru.md).

## What it does

- **Any thought is saved word for word** into the matching section. Buttons let you move it to another section or undo it (to the trash).
- **Talking is not note-taking.** The core tells notes, questions, small talk and commands apart; when a request is unclear it asks back instead of guessing.
- **Questions about notes** ("what did I write today?", "what are my tasks?") are answered from the files; lists are built without the model.
- **Delete and restore** ("delete the note about…", "delete the last two", "bring it back") work through a trash with a size limit.
- **Works without the model:** if LM Studio is not running, the note goes to an inbox and is sorted later.
- **One conversation across channels:** what you say on the Mac also appears in the Telegram topic.

## Design

- `jarvis_notes/core.py` — one entry point for every channel: write to the journal first, then decide, then write the note, then report back.
- `jarvis_notes/vault.py` — the Markdown vault: sections, inbox, trash.
- `jarvis_notes/journal.py` — a SQLite journal: every incoming message is stored before anything else happens, so a crash never loses it.
- `jarvis_notes/model.py` — the local model client (OpenAI-compatible API of LM Studio).
- `jarvis_notes/telegram.py` — long-polling bot; it listens only to its owner, in one forum topic or the private chat.
- `jarvis_notes/server.py` — a local HTTP endpoint for the Mac client, protected by a token.
- `jarvis_notes/service.py` — runs as a macOS LaunchAgent; the bot token is kept in the Keychain, never in files.

## Running

```sh
./jarvis-notes setup      # once: Telegram bot token from @BotFather (stored in the Keychain)
./jarvis-notes install    # run in the background and start at login
./jarvis-notes run        # run in a terminal window instead
./jarvis-notes say "idea: ..."   # add a note without Telegram
./jarvis-notes status
```

Requires macOS, Python 3.13 and LM Studio with its local server on.

## Tests

```sh
python3.13 -B -m unittest discover -s tests -t .
```

50 tests; some start a local HTTP server and need a normal (unsandboxed) shell.

## Status

Version 1 works on the Mac and in Telegram. Watch support is the next step.
