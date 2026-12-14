# 安装说明（写给 AI 智能体）

用户把这个仓库的链接发给你，让你帮他装上「AI 第二大脑」。从头到尾由你来装：命令都由你跑，不要让用户自己开终端、敲命令。用户只需要做三件事：回答你一条消息里的三个问题、在系统弹窗里点「允许」、需要密钥时在自己的软件设置里填。

全程用中文，一次只让用户做一件事。

除了知识库文件夹，安装还会写两处用户主目录：`~/.ai-second-brain/`（框架副本、快照历史、密钥文件）和转写模型的缓存（`~/.cache/modelscope`）。卸载见 README。

## 第 0 步：先跟用户说一句

用三四句话说清：接下来要装什么（一个放在他电脑上的 Markdown 知识库，每天夜里由 AI 自动整理录音、文件和链接，他每天在「审批台」网页上点一点）、大约 15 分钟、中间只问他一次问题，可能会弹几个系统授权窗口。

## 第 1 步：装骨架

默认装在 `~/第二大脑`。用户指定了别的位置就用他说的。

macOS、Linux：

```bash
curl -fsSL https://raw.githubusercontent.com/CityC196/ai-second-brain/main/install.sh | bash -s -- ~/第二大脑
```

Windows（PowerShell）：

```powershell
irm https://raw.githubusercontent.com/CityC196/ai-second-brain/main/install.ps1 | iex
```

- GitHub 连不上：请用户在能上 GitHub 的网络里下载仓库压缩包 `https://github.com/CityC196/ai-second-brain/archive/refs/heads/main.zip` 发给你，解压后跑里面的 `bash install.sh ~/第二大脑`。
- 你已经把仓库下载到本地了：直接跑仓库里的 `bash install.sh ~/第二大脑`。
- 你的工具弹出命令确认、或者沙盒不让写用户主目录、不让联网：告诉用户这一步要装软件、下载文件，请他在你的工具里批准。

脚本最后会打出一段 JSON 的体检结果，留着下一步用。

## 第 2 步：照安装向导做完

1. 之后所有命令都在知识库文件夹里跑（先 `cd ~/第二大脑`，或者每条命令前都加上 `cd`）。
2. 读 `~/第二大脑/AGENTS.md`，再读安装向导 `~/第二大脑/_系统/技能/setup/SKILL.md`。向导的第 1 步（体检）安装脚本已经跑过，你从向导的第 2 步（问三件事）开始，一直做到最后。
3. 「每天自动整理用哪个 AI」不用问用户：就用你自己。`--智能体` 填下表里你对应的那个值：

| 你是 | `--智能体` |
|---|---|
| Claude Code（包括 Claude 桌面端的 Code） | `claude` |
| Codex | `codex` |
| Qwen Code | `qwen` |
| Kimi Code | `kimi` |
| CodeBuddy Code、WorkBuddy | `codebuddy` |
| Grok Build | `grok` |
| Cursor 的 cursor-agent | `cursor` |
| Antigravity | `antigravity` |
| Gemini CLI | `gemini` |
| Copilot CLI | `copilot` |
| OpenCode | `opencode` |

你没有命令行版本（只是一个聊天窗口、桌面 App 里也没有命令行工具），就看体检结果里「AI 命令行工具」找到了哪个，选一个；一个都没有时照向导第 2 步推荐的装。

## 第 3 步：交代以后怎么用

装完了，除了向导最后那三句话，再告诉用户：以后要找 AI 帮忙整理时，在这个文件夹里打开 AI 工具（例如 `cd ~/第二大脑` 再运行 `claude`，或者在桌面 App 里选这个文件夹），它就会照这里的规则和技能做事。
