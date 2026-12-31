# Inkloop · 回笺

Inkloop 是一个在本机运行的任务板。你可以在网页上给某一步工作留言。下次打开编程助手，哪怕换了聊天窗口，也能让它读出待回复的问题，在原来的讨论里回答。

任务和讨论保存在项目的 `.inkloop/task.db` 里。关掉网页也没关系。Inkloop 不会调用模型，也不会自动启动编程助手。

## 一条命令安装

准备好 Python 3.9 或更高版本，在任意目录运行下面的命令即可安装 `inkloop` CLI、Web 界面资源和用户级 Skill（`~/.agents/skills/inkloop/SKILL.md`），无需克隆或保留源码仓库，也不需要安装额外的 Python 包。

```sh
curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh
```

安装脚本会把程序放到 `~/.local/share/inkloop`、命令放到 `~/.local/bin/inkloop`，并自动为新终端配置 `PATH`。安装过程不会修改任何项目的 `AGENTS.md` 或 `CLAUDE.md`，也不会自动初始化任务。

## 试着留一条评论

新开一个终端，进入你的项目目录（或先建一个空目录 `mkdir ~/inkloop-demo && cd ~/inkloop-demo`），创建第一个任务并启动网页服务。

```sh
inkloop init "整理项目文档"
inkloop add "补充启动说明"
inkloop serve
```

打开[本地网页](http://127.0.0.1:7842/)，点「补充启动说明」，在右侧输入「7842 端口被占用了，怎么换一个？」，点「发送」。

保持服务运行，在另一个终端进入同一个项目目录，看看编程助手能读到什么。

```sh
inkloop show
```

你会看到 `待回复: C-01`，下面有刚才写的问题。可以先自己试着回复一次。如果显示的是其他编号，把命令里的 `C-01` 换成那个编号。

```sh
inkloop reply C-01 "用 inkloop serve --port 7843 启动，再打开 http://127.0.0.1:7843/。"
```

回到网页，回答就在原评论下方。确认问题解决后，点「标记已解决」。

## 让编程助手接着做

再留一条评论，在项目目录里打开编程助手，明确提到 Inkloop 即可让它通过已安装的 Skill 读取并回复任务，例如：

> 用 Inkloop 看看待回复的评论。处理完后，按评论编号回复，告诉我怎么验证。

服务只监听本机。按 Ctrl+C 停止，下次在同一目录运行 `inkloop serve` 就能继续。用 `inkloop project add /path/to/project` 登记其他项目后，可以在网页顶栏切换项目。

## 手动备份和恢复

日常编辑只写本地 `.inkloop/task.db`。要把已有任务备份成可用 Git 合并的文本，在项目根目录运行 `inkloop sync enable`。以后每次备份运行 `inkloop sync export`，用 `inkloop sync status` 确认显示「已同步」。

**导出只在本机生成文件。** 检查讨论内容后，把配置和文本目录另存到安全位置，或提交到私有仓库。新设备拿到这些文件后，在项目根目录运行 `inkloop sync import` 和 `inkloop show` 核对任务。详见[手动备份、Git 协作和冲突恢复](docs/usage.md#手动备份和恢复)。

自定义安装目录、其他助手的 Skill 目录、卸载和完整命令用法请看[使用指南](docs/usage.md)。

[MIT 许可证](LICENSE)
