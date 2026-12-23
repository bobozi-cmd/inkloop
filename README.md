# Inkloop · 回笺

本地 CLI 和 Web UI 共享同一份 SQLite 数据。人在任务节点上留言，Agent 在下次读取任务时查看并回复。Python 3.9+，仅使用标准库。

## 运行

在这个目录下执行 `./inkloop serve`，打开 [本地网页](http://127.0.0.1:7842/)。按 Ctrl+C 停止服务，数据仍保存在 `.inkloop/task.db`。更换端口可使用 `./inkloop serve --port 7843`。服务仅监听本机，适合单人可信环境。

一个目录对应一个当前任务，可以包含多个节点。数据库不会随 Git 提交。初次克隆时，在仓库根目录创建任务并启动服务。已有本地任务时，直接执行 `./inkloop serve`。

```sh
./inkloop init "优化 KV Cache" --goal "在相同负载下减少显存占用"
./inkloop add "记录基线" --body "固定模型、输入、并发和硬件" --status active
./inkloop serve
```

也可以在子命令前加 `--project /path/to/project`，指定任务数据所在的项目目录。

## 让 AI 接手

网页选择节点后发表评论，支持 ⌘/Ctrl + Enter。网页会自动刷新，切换节点时保留本页草稿，刷新页面会丢失未发送的草稿。

```sh
./inkloop show
./inkloop show --json
./inkloop update N-01 --status done --body "写入实际结论"
./inkloop reply C-01 "已更新节点说明，具体结果见 N-01。"
```

用实际编号替换示例。也可用 `./inkloop comment N-01 "留言"` 添加用户评论。状态支持 todo、active、blocked、done。读取不会清除待回复标记，第一次回复后移出 pending，讨论历史始终保留。回复和完成节点是两个独立操作。

此项目使用 [AGENTS.md](AGENTS.md) 和 CLAUDE.md 约定接手流程。其他工具可在项目指令中引用 AGENTS.md，或让 Agent 运行 `./inkloop show --json` 并按评论编号回复。Inkloop 自身不调用模型，不会在后台启动 Agent。请勿把敏感信息写入供模型读取的任务。

## 测试

`python3 -m unittest discover -s tests -v` 使用临时数据库和本机随机端口，覆盖评论写入、跨进程读取、回复、状态修改、非法输入和不同节点间的隔离。
