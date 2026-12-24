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

## 独立提出新需求

在已初始化的项目里点击顶部「新建需求」，填写标题和可选说明。即使没有普通节点或当前选中了其他节点，也会独立创建一个「需求」节点，不改变原任务的进度，也不会自动启动 Agent。

需要推进时，在侧栏点击「+ 添加设计」或「+ 添加实现」，按「需求 → 设计 → 实现」逐步补充阶段。每个阶段都可以单独编辑标题、说明和状态，并拥有自己的评论区。筛选时，同一条需求中不匹配的阶段会淡化，方便追溯上下文。点击侧栏右上角垃圾桶可删除不需要的节点（删除需求或设计时会一并移除下游阶段，误删可用 `restore` 恢复）。

```sh
./inkloop requirement "支持流式输出" --body "首个结果可用时立即返回" --json
./inkloop stage N-05 design --body "补充方案与取舍"
./inkloop stage N-05 implementation --body "记录实现与验证"
./inkloop delete N-05
./inkloop restore N-05
./inkloop show --json
```

节点的 `kind` 表示阶段（`request`、`design`、`implementation`），`requirement_id` 指向所属需求，`parent_id` 指向上一个阶段。普通节点的这两个关联字段为空。首次运行新版会自动升级本地数据库。

## 让 AI 接手

在点阵画布上拖动空白区域平移，使用滚轮或左下角按钮缩放，点击节点查看侧栏。网页选择节点后发表评论，支持 ⌘/Ctrl + Enter。网页会自动刷新，切换节点时保留本页草稿，刷新页面会丢失未发送的草稿。

```sh
./inkloop show
./inkloop show --json
./inkloop update N-01 --status done --body "写入实际结论"
./inkloop reply C-01 "已更新节点说明，具体结果见 N-01。"
```

用实际编号替换示例。也可用 `./inkloop comment N-01 "留言"` 添加用户评论。状态支持 todo、active、blocked、done。读取不会清除待回复标记。AI 回复后移出 pending，仍由人判断是否解决，节点完成状态单独维护。

## 管理评论

讨论区每条评论右上角依次是编辑、标记已解决和删除。已解决的讨论可在「已解决」中重新打开。改写正文后保留已有回复，修改后的评论重新进入待回复列表。若编辑时另一会话更新了讨论，网页保留草稿并提示冲突。

```sh
./inkloop edit C-01 "修正后的评论"
./inkloop resolve C-01
./inkloop reopen C-01
./inkloop delete C-01
./inkloop restore C-01
```

网页删除前会请求确认。删除会隐藏整条讨论，包括所有回复，后续任务简报不再显示它。本地数据库保留数据，使用上面的 restore 命令可恢复。

此项目使用 [AGENTS.md](AGENTS.md) 和 CLAUDE.md 约定接手流程。其他工具可在项目指令中引用 AGENTS.md，或让 Agent 运行 `./inkloop show --json` 并按评论编号回复。Inkloop 自身不调用模型，不会在后台启动 Agent。请勿把敏感信息写入供模型读取的任务。

## 测试

`python3 -m unittest discover -s tests -v` 使用临时数据库和本机随机端口，覆盖评论写入、跨进程读取、回复、状态修改、非法输入和不同节点间的隔离。
