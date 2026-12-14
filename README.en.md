# AI Second Brain

> AI agents asked to install this: follow [INSTALL.md](INSTALL.md).

A Markdown knowledge base (also an Obsidian vault) that AI coding agents keep organized for you: recordings, dropped files, links and your AI chats become notes every night; you spend a few minutes a day on a local "review desk" page to approve what should be kept — your working methods become agent skills, your own views go into a per-question timeline.

- Works with any agent that reads `AGENTS.md` and `SKILL.md`: Claude Code, Codex, Qwen Code, Kimi Code, CodeBuddy / WorkBuddy, Grok Build, Antigravity, Copilot CLI, OpenCode.
- Nightly runs call the headless CLI you configure; changes outside each task's allowed folders are reverted automatically; every run is snapshotted with git outside the vault.
- Audio: drop recordings into `录音收件箱/` (or upload from your phone via the review desk). Local transcription with FunASR (Chinese, speaker diarization) by default; Alibaba Cloud Bailian or faster-whisper as alternatives.
- Cold start: on first install the agent asks, source by source, to read what you already have (Documents, Desktop, files received in WeChat/QQ, the whole disk, Feishu via `lark-cli`, WPS cache, Apple Notes, Notion/Evernote/ChatGPT/Claude exports, local AI chat logs) and builds project, course and profile pages. Originals are read-only; keys, passwords and ID numbers are redacted before any model sees the text.
- Install: send this repo's link to your coding agent and ask it to install; it follows [INSTALL.md](INSTALL.md) end to end and asks you three questions. Manual: `curl -fsSL https://raw.githubusercontent.com/CityC196/ai-second-brain/main/install.sh | bash` (Windows: `install.ps1`), then open the folder with your agent and say "开始安装".

The vault, rules and UI are in Chinese. See `README.md` for details. License: MIT.
