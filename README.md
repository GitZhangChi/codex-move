# codex-move

Move a closed Codex CLI or VS Code session between trusted Macs or between Windows and a Mac over SSH. The tool verifies the destination through Codex before archiving the source. It leaves your working tree, uncommitted edits and external attachments behind.

**Experimental.** This writes to local Codex SQLite databases and rollout files. Back up both Codex home directories privately first. Use matching Codex versions on both ends. The original workflow targeted CLI 0.177.3 and state_5.sqlite. Test with a disposable conversation after upgrades. History can include sensitive prompts, paths and tool output. Only use machines and accounts you control.

## Setup

Use Python 3.14+ with zstd support, OpenSSH and an initialized Codex CLI on each machine. On each Apple Silicon Mac the worker expects /opt/homebrew/bin/python3 and ~/.local/bin/codex. From this directory run

~~~sh
install -d -m 700 ~/.local/share/codex-move
install -m 700 session.py ~/.local/share/codex-move/session.py
~~~

Configure SSH so the Mac's short hostname (the first component of its Python socket hostname) is also its SSH alias. Verify the SSH host key and key-based login before use. Start transfers involving Windows from Windows, where the local name is windows. On Macs use the actual short hostname for both ends.

## Example from Windows

Close the session everywhere and unpin it. Prepare the destination workspace separately. Replace studio, the example ID and destination directory with your own values.

~~~powershell
python session.py list
python session.py list studio
python session.py move windows studio 1234abcd --cwd /path/to/project
~~~

Use the printed resume command on the destination. Specify an existing absolute --cwd when paths differ. With identical paths on two Macs it can be omitted. After an interruption check both lists before retrying. Keep private backups and move logs outside Git. Never run the same session concurrently.

## Tests

Run python3 -m unittest -v for offline tests with simulated hosts. No live sessions are needed.

## 中文

在可信设备间迁移已关闭的独立会话。先备份两端的 Codex 数据，准备好目标项目，关闭会话并取消置顶。跨系统迁移时从 Windows 发起，用 --cwd 指定目标机已有的绝对路径。目标端校验通过后才归档源会话。中断后先检查两端，避免同时续写。

MIT licensed. Independent community tool.
