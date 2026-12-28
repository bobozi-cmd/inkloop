# Inkloop · 回笺

Inkloop 是一个在本机运行的任务板。你可以在网页上给某一步工作留言。下次打开编程助手，哪怕换了聊天窗口，也能让它读出待回复的问题，在原来的讨论里回答。

任务和讨论保存在项目的 `.inkloop/task.db` 里。关掉网页也没关系。Inkloop 不会调用模型，也不会自动启动编程助手。

## 试着留一条评论

准备好 Git 和 Python 3.9 或更高版本，就能在终端里创建第一个任务。无需安装额外的 Python 包。

```sh
git clone https://github.com/bobozi-cmd/inkloop.git
cd inkloop
./inkloop init "整理项目文档"
./inkloop add "补充启动说明"
./inkloop serve
```

打开[本地网页](http://127.0.0.1:7842/)，点「补充启动说明」，在右侧输入「7842 端口被占用了，怎么换一个？」，点「发送」。

保持服务运行，在另一个终端进入刚才的 `inkloop` 目录，看看编程助手能读到什么。

```sh
./inkloop show
```

你会看到 `待回复: C-01`，下面有刚才写的问题。可以先自己试着回复一次。如果显示的是其他编号，把命令里的 `C-01` 换成那个编号。

```sh
./inkloop reply C-01 "用 ./inkloop serve --port 7843 启动，再打开 http://127.0.0.1:7843/。"
```

回到网页，回答就在原评论下方。确认问题解决后，点「标记已解决」。

## 让编程助手接着做

再留一条评论，试着把这句话发给能在这个目录里运行命令的编程助手。

> 先运行 `./inkloop show --json`，看看待回复的评论和对应的任务。处理完后，用 `./inkloop reply` 按评论编号回复，告诉我怎么验证。

服务只监听本机。按 Ctrl+C 停止，下次在同一目录运行 `./inkloop serve` 就能继续。这个仓库已忽略 `.inkloop/`，换台电脑重新克隆不会带上讨论记录。

想在不同项目里使用 Inkloop，先在 Inkloop 目录运行一次 `./inkloop skill install` 将用户级 Skill 安装到 `~/.agents/skills/inkloop/SKILL.md`（不改动任何项目的 `AGENTS.md` 或 `CLAUDE.md`），再按需在各项目目录初始化任务；用 `./inkloop project add /path/to/project` 登记项目后，单个 `./inkloop serve` 即可在顶栏切换多个项目。详细步骤请看[使用指南](docs/usage.md)。

[MIT 许可证](LICENSE)
