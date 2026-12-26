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

在已初始化的项目里点击顶部「新建需求」，填写标题和可选说明。新建时只创建一个独立的「需求」节点，悬浮在画布上方独立区，不改变原任务的进度，也不会自动启动 Agent。

推进遵循「需求 → 设计 → 纳入当前任务 → 实现」：
- 设计与实现阶段由 Agent 或 CLI 通过 `./inkloop stage` 按步添加；不允许跳过设计直接进入实现。
- 独立需求至少经过设计后，可在网页侧栏点击「纳入当前任务」（或 `./inkloop bind`）将其连入当前任务树并计入任务进度（整条需求按 1 个交付项统计），随后再进入实现阶段。
- 评审不通过时，支持在网页侧栏分别「否决当前设计」（保留需求本身，后续可重新设计）或「否决需求」（整条需求移出当前任务并归档，支持重新打开）。
- 点击侧栏右上角垃圾桶可软删除节点（删除根节点或有效设计时会一并移除下游阶段，误删可用 `restore` 恢复）。

```sh
./inkloop requirement "支持流式输出" --body "首个结果可用时立即返回" --json
./inkloop stage N-05 design --body "补充方案与取舍"
./inkloop bind N-05
./inkloop stage N-05 implementation --body "记录实现与验证"
./inkloop reject N-06 --reason "成本过高"
./inkloop delete N-05
./inkloop restore N-05
./inkloop show --json
```

节点的 `kind` 表示阶段（`node`、`request`、`design`、`implementation`），`requirement_id` 指向所属根节点，`parent_id` 指向上一个阶段，`bound` 表示是否已纳入当前任务。首次运行新版会自动升级本地数据库。

## 全局信息与关联产物

Inkloop 将**全局信息**与**节点产物**分开管理，正文与图表均保留在磁盘或 URL 中，不将正文写入 SQLite：
- **全局信息（顶栏「任务图 | 全局信息」双视图切换）**：承载随迭代持续演进的代码目录约束、系统架构图、UML 类图、ER 图等全局文档与图表。提供「设计 / 规范 / 资料」三个常用分类建议并支持任意自定义短标签，支持动态分类筛选、图片/SVG 缩略图画廊、在线缩放预览、鲜活度标记（`已同步` / `待更新`）以及 `artifact_revision` **演进历史**（升级新版本路径时旧文件与历史节点保持不变，可按时间线回看每一代架构图）。
- **节点产物（侧栏「产物」）**：关联单次迭代的 PR 链接或快照文件，支持一键「沉淀为全局」（新建全局信息或作为已有全局项的新版本）。
- **可视化能力**：网络链接保持新标签跳转；本地文件点击在线预览（图片/SVG 缩放拖拽、Markdown 渲染与源码切换、代码/文本行号与 JSON 格式化、CSV/TSV 表格、PDF 原生预览）。节点描述、评论及 AI 回复默认支持安全 Markdown 渲染（内置离线 `marked` + `DOMPurify`）与文本框放大查看/编辑。

```sh
./inkloop global add docs/architecture/inkloop-er-diagram.svg --title "SQLite 数据库 ER 图" --category 设计 --summary "修改表结构后需同步" --node N-19
./inkloop global stale A-15 --reason "新增字段待补入 ER 图"
./inkloop global sync A-15 --location docs/architecture/n25-er-diagram.svg --node N-25 --note "补齐新字段"
./inkloop global promote A-12 --title "Python 后端 UML 类图" --category 设计
./inkloop global list
./inkloop artifact add N-01 results/benchmark.csv
./inkloop artifact remove A-01
```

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
