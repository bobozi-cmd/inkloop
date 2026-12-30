# Inkloop 使用指南

第一次试用可以先跟着[首页的例子](../README.md)完成安装并留一条评论。

## 安装、查看状态与卸载

### 一键独立安装（推荐）

准备好 Python 3.9 或更高版本，在终端运行：

```sh
curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh
```

这条命令会一次性完成以下事情，**不会修改任何项目的 `AGENTS.md` 或 `CLAUDE.md`，也不会自动初始化 `.inkloop/task.db`**：

- 把 Inkloop 程序与 Web 静态资源安装到 `~/.local/share/inkloop/app`；
- 在 `~/.local/bin/inkloop` 写入托管启动器，并把 `~/.local/bin` 幂等写入当前 shell 的配置文件（`~/.zshrc`、`~/.bashrc` / `~/.bash_profile`、`~/.profile` 或 fish 的 `~/.config/fish/conf.d/inkloop.fish`），新开终端即可在任意目录直接运行 `inkloop`；
- 调用已安装的 CLI 安装用户级 Skill 到 `~/.agents/skills/inkloop/SKILL.md`（指向已安装的 CLI，不依赖源码仓库）。

常用安装选项（通过 `sh -s -- ...` 传入）：

```sh
# 额外安装到其他用户级 Skill 目录（如 Claude Code）
curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh -s -- --skill-dir ~/.claude/skills

# 仅安装 CLI 和 Web 资源，不安装 Skill，或不修改 shell 配置文件
curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh -s -- --skip-skill --no-path

# 自定义安装目录或从本地源码目录 / 压缩包离线安装
sh scripts/install.sh --home ~/.local/share/inkloop --bin-dir ~/.local/bin --source /path/to/inkloop
```

也可以通过标准 Python 工具安装（已提供 `pyproject.toml`）：

```sh
uv tool install git+https://github.com/bobozi-cmd/inkloop.git
# 安装后按需单独安装用户级 Skill：
inkloop skill install
```

查看当前安装状态或卸载独立安装：

```sh
inkloop self status
inkloop self uninstall
# 或者在无源码仓库时通过安装脚本卸载（加 --keep-skill 可保留 Skill）
curl -fsSL https://raw.githubusercontent.com/bobozi-cmd/inkloop/main/scripts/install.sh | sh -s -- --uninstall
```

卸载会移除 Inkloop 托管的启动器、应用文件、PATH 配置块与托管 Skill，**不会删除任何项目的 `.inkloop/task.db` 或用户级项目登记册 `~/.inkloop/projects.json`**，也不会覆盖或删除非 Inkloop 托管的同名文件。

## 怎么用在自己的项目里？

进入任意项目根目录，按需运行 `init`、`add` 和 `serve`：

```sh
cd /path/to/project
inkloop init "整理项目文档" --goal "让第一次使用的人能独立启动服务"
inkloop add "补充启动说明" --status active
inkloop serve --port 7843
```

打开 <http://127.0.0.1:7843/>，你会看到「补充启动说明」。任务保存在目标项目的 `.inkloop/task.db`。一个目录有一个当前任务，后续用 `add` 增加节点。已有任务时跳过 `init`，直接运行 `inkloop show` 或 `inkloop serve` 即可。默认端口是 7842。

也可以在任意目录通过 `--project` 操作指定项目：

```sh
inkloop --project /path/to/project show
```

### 用一个入口切换多个项目

同时维护多个项目时，不必为每个项目单独开终端和端口。先把已初始化的项目登记到本机列表（保存在 `~/.inkloop/projects.json`），再启动一次 `inkloop serve` 即可在顶栏切换：

```sh
inkloop project add /path/to/project-a
inkloop project add /path/to/project-b --alias "订单服务"
inkloop project list
inkloop serve
```

- 打开 <http://127.0.0.1:7842/>，点顶栏品牌右侧的项目名称即可切换；按住 `⌘` 或 `Ctrl` 点击其他项目（或中键点击）会在新标签页打开，支持多标签页并排查看不同项目，草稿和文件预览按项目隔离。
- 服务运行期间执行 `inkloop project add` 登记新项目后，无需重启 `inkloop serve`，切换列表会自动加载。
- 解除登记运行 `inkloop project remove <项目编号或路径>`（不会删除磁盘上的目录和任务库），清理已移动或删除的失效条目运行 `inkloop project prune`。
- 如果只想锁定服务当前单个项目、不加载其他已登记项目，可加 `--single`：`inkloop --project /path/to/project serve --single`。
- 默认纯本地模式下，建议把 `.inkloop/` 加到项目的 `.gitignore`。如果需要把任务和讨论通过 Git 跨设备同步或多人协作合并，请看下一节「用 Git 跨设备同步与多人合并」。服务只供本机可信用户使用。编程助手能看到你让它读取的任务和讨论，请勿把密码或密钥写进去。

## 用 Git 跨设备同步与多人合并

默认情况下，Inkloop 只在本地写二进制文件 `.inkloop/task.db`，不要求把内部讨论提交到公开仓库。当需要在多台设备之间同步，或由多名成员通过 Git 分支并行编辑节点和评论时，可以按项目启用可合并文本持久化层：

```sh
# 已有任务的项目启用文本持久化层（或新建时直接运行 inkloop init "任务名" --sync）
inkloop sync enable
```

启用后，Inkloop 会在项目里维护以下文件：

- `.inkloop/sync.json`：同步配置（纳入 Git，默认指向 `.inkloop/store`）；
- `.inkloop/store/`：按实体拆分的确定性文本目录（纳入 Git）。含多行正文的 `task`、`node`、`comment`、`reply` 使用 JSON Frontmatter + 原始多行 Markdown 正文（`.md`），`edge`、`artifact`、`artifact_revision` 使用规范缩进 JSON（`.json`），并以全局唯一 UID 作为文件名和外键；
- `.inkloop/.gitignore`：以托管块方式自动忽略本地索引缓存 `.inkloop/task.db`、SQLite 临时文件、`.sync.lock` 与本机独享配置 `sync.local.json`，同时保留你在该文件中手写的自定义规则。

如果你的项目根目录 `.gitignore` 之前写过整目录忽略 `.inkloop/`，**无论使用默认 `.inkloop/store` 还是自定义 `--dir .inkloop-sync`**，都必须确保 `.inkloop/sync.json` 能提交到 Git（否则新克隆仓库后无法自动识别同步配置）。建议做法二选一：

1. 直接从项目根 `.gitignore` 中删除 `.inkloop/`，交由 `.inkloop/.gitignore` 精细忽略 `task.db*`；
2. 若想在根 `.gitignore` 显式控制白名单，将 `.inkloop/` 改为：

```gitignore
.inkloop/*
!.inkloop/.gitignore
!.inkloop/sync.json
# 若使用默认的 .inkloop/store，再额外加上这一行：
!.inkloop/store/
```

### 日常手动同步与独立目录模式

- **日常纯本地读写，显式执行 `inkloop sync` 同步**：启用后，日常的 CLI 与网页端操作仍只读写本地 `.inkloop/task.db`，不会悄悄改写 Git 工作区，切到其他业务分支时也不会把你的本地任务回滚。需要同步到仓库或接收远端更新时，手动运行一次 `inkloop sync`：
  - 克隆新仓库或执行 `git pull` / `git merge` 后运行 `inkloop sync`，会自动校验文本层并把远端变更导入本地 `.inkloop/task.db`；
  - 准备 `git commit` 前运行 `inkloop sync`，会把本地修改确定性地导出到 `.inkloop/store/`；
  - 如果自上次同步后本地库和文本层双方都改过，或目录里原本存在未同步过的独立 `task.db`，`inkloop sync` 会停下来保留现场，由你显式选择 `inkloop sync import --force`（以文本层为准）或 `inkloop sync export --force`（以本地库为准）。
- **并发无冲突合并**：两端同时修改不同节点、在不同节点下各自新增评论或回复、各自新建独立需求，甚至修改同一节点的不同字段（例如一端改状态、另一端改正文）时，Git 可以直接自动合并。导入本地索引时会为并发新建的实体确定性地分配不冲突的 `N-xx` / `C-xx` 编号，两端看到的结果一致；若合并导致既有编号重排，会自动轮换本地库实例标识以拦截旧网页标签页的误写。
- **独立分支 / 外部工作树同步**：如果不想让文本层放在当前业务分支里，可以把它指向项目外的专用子目录（例如指向单独同步分支的 `git worktree` 下的 `store` 目录，避免直接指向含 `.git` 的工作树根目录）：

```sh
inkloop sync enable --external-dir /path/to/inkloop-sync-worktree/store
```

该路径只写入被忽略的 `.inkloop/sync.local.json`，不会随业务代码提交。

### 合并冲突识别与恢复

当两端同时修改了同一节点正文的同一行、同一条评论内容，出现 Git `modify/delete` 等未合并索引条目，或并发连边形成了 DAG 循环依赖时，`inkloop sync` 和 `inkloop sync import` 会拒绝覆盖本地 `.inkloop/task.db`，并列出具体的冲突文件和行号。排查和恢复步骤：

```sh
# 查看当前双向同步状态、全部冲突文件、实体编号、行号和原因
inkloop sync status
# 手动编辑冲突文件，解决 <<<<<<< / ======= / >>>>>>> 或 Git 未合并状态（git add/rm）后导入本地索引
inkloop sync
```

其他常用同步命令：

| 命令 | 作用 |
| --- | --- |
| `inkloop sync [--json]` | 按同步基线自动判断方向：仅本地有改动时导出，仅文本层有更新（或刚克隆）时导入，双边修改或有冲突时停下提示 |
| `inkloop sync status [--json]` | 只读查看同步模式、双向状态（已同步 / 本地待导出 / 文本层待导入 / 已分歧 / 冲突）、实体计数与冲突明细 |
| `inkloop sync export [--force] [--json]` | 显式将本地 `.inkloop/task.db` 导出到文本层；默认阻止覆盖未导入的远端更新，`--force` 可覆盖分歧或缺失文本层（仍拦截未解决的 Git 冲突） |
| `inkloop sync import [--force] [--json]` | 显式校验文本层并导入本地 `.inkloop/task.db`；默认阻止覆盖本地未导出修改，`--force` 可放弃本地修改并以文本层为准 |
| `inkloop sync enable [--dir PATH \| --external-dir PATH] [--source store\|db]` | 启用文本持久化层；本地库与已有文本层分歧时用 `--source` 显式选边 |
| `inkloop sync disable [--remove-store]` | 先将未导入的有效文本层落盘到本地 `task.db` 再切回纯本地模式；`--remove-store` 仅清理 Inkloop 托管文件并保留目录中非托管文件 |

## 怎样让编程助手接手？

一键安装已默认把用户级 Skill 安装到 `~/.agents/skills/inkloop/SKILL.md`；你也可以随时使用 `inkloop skill` 单独管理其他用户级目录的 Skill：

```sh
# 安装或更新默认目录（~/.agents/skills/inkloop/SKILL.md）
inkloop skill install
# 安装到其他用户级目录（例如 Claude Code 的 ~/.claude/skills 或 Antigravity 的 ~/.gemini/config/skills）
inkloop skill install --dir ~/.claude/skills
# 显式指定写入 Skill 的命令名
inkloop skill install --dir ~/.claude/skills --cmd inkloop
# 卸载默认目录或自定义目录中的托管 Skill
inkloop skill uninstall
inkloop skill uninstall --dir ~/.claude/skills
```

- 重复运行 `skill install` 只会更新 Inkloop 自己托管的 `SKILL.md`，不会覆盖用户手写的同名技能，也不触碰任何项目的 `AGENTS.md` 或 `CLAUDE.md`。
- 进入任意已通过 `init` 初始化过任务的项目根目录，直接让助手通过 Inkloop 读取或回复任务即可（例如「用 Inkloop 看看待回复的评论」或 `$inkloop`）。命令默认读取当前工作目录的 `.inkloop/task.db`，因此装一次就能在不同项目间切换使用。

`show` 默认输出简洁的工作概览，适合终端阅读；查看全部历史文本用 `inkloop show --all`。让编程助手接手时，建议先运行 `inkloop show --brief --json`（保留所有待回复评论原文并折叠已完成与已否决历史），再按需用 `inkloop show N-01 --json` 读取整条需求链的完整讨论与回复；`inkloop show --json` 继续保留完整快照兼容已有脚本。读取不会清空待回复列表。下面是几个常用操作，示例里的编号都以你看到的为准。

| 想做的事 | 命令 | 结果 |
| --- | --- | --- |
| 留言 | `inkloop comment N-01 "启动需要哪个版本的 Python？"` | 返回评论编号，如 `C-01` |
| 回复 | `inkloop reply C-01 "需要 Python 3.9 或更高版本。"` | 评论移出待回复列表，讨论仍然开放 |
| 确认已解决 | `inkloop resolve C-01` | 讨论移到「已解决」，节点进度不变 |
| 记录任务完成 | `inkloop update N-01 --status done --body "已在启动说明中注明 Python 版本"` | 更新节点状态和说明 |

节点可以标为待开始（`todo`）、进行中（`active`）、受阻（`blocked`）或已完成（`done`）。

## 写错或误删了评论怎么办？

在任务图里点节点，右侧就能看到讨论。用 ⌘ 或 Ctrl 加 Enter 发送。切换节点时会保留当前页面的草稿，刷新网页会丢失尚未发送的内容。

- 点铅笔修改评论，或运行 `inkloop edit C-01 "还需要安装哪些包？"`。原来的回复会保留，修改后的开放评论会再次进入待回复列表。如果另一窗口先保存了修改，网页会提示冲突并保留你的草稿。
- 已解决的问题又出现了，在「已解决」里点「重新打开」，或运行 `inkloop reopen C-01`。
- 点垃圾桶并确认，或运行 `inkloop delete C-01`，会隐藏整条讨论。用 `inkloop restore C-01` 可以连同回复一起恢复。

## 有个想法，能先讨论吗？

点「新建需求」，只写标题就能保存。未纳入任务的独立需求会统一收纳在顶栏的「需求池」里（不占任务图画布空间，已否决需求默认折叠），暂时不计入当前任务进度。也可以用命令行。下面假设项目里已有一个节点，新需求返回 `N-02`。

```sh
inkloop requirement "提供离线版使用指南"
inkloop stage N-02 design --body "随项目附一份 Markdown 文档，图片用相对路径"
```

看过设计，决定要做了，再点「纳入当前任务」，需求链就会从「需求池」移入「任务图」。如果在命令行操作，先运行下面的 `bind`。网页上已经纳入的，直接从第二行开始。

复杂探索或并行拆分时，可多次运行 `inkloop stage N-02 design --parent N-02 --title "方案 B"` 创建并行分支，或重复传 `--parent` 建多父汇聚节点；跨需求连边用 `inkloop edge add N-01 N-05 --relation depends`（自动环检测）。任务图支持任意节点原位 `+N` 折叠、分支下钻聚焦，以及「收起已完成 / 收起已终止分支」开关。

```sh
inkloop bind N-02
inkloop stage N-02 implementation --body "整理文档并检查离线链接"
inkloop show --json
```

纳入后设计会标为已完成，整条需求只算一个交付项。全部实现完成后，界面和摘要会提示「可确认交付」，需要显式将需求根节点标为已完成（避免并行分支尚未收口时被提前自动关闭）。在 JSON 里，`kind` 区分普通节点（`node`）、需求（`request`）、设计（`design`）和实现（`implementation`）。同一条需求用 `requirement_id` 关联各阶段，`parent_id` / `parents` 指向直接上游，`edges` 保存完整的有向边，`bound` 表示是否已纳入任务。

### 如果改变主意

- 还没添加实现，可以点「移出任务」，或用 `inkloop unbind N-02` 把需求放回独立区。
- 想换个方案，选中设计点「否决当前设计」。例如设计编号为 `N-03` 时，用 `inkloop reject N-03 --reason "图片也要能单独下载"`。需求仍然保留，可以重新添加设计。已有实现时不能直接否决设计。
- 整个需求都不做了，选「否决需求」，或运行 `inkloop reject N-02`。需求和关联阶段会移出当前任务。要重新讨论，可以用 `inkloop reopen N-02` 重新打开需求。
- 删除需求或有效设计时，下游节点也可能一起隐藏。先看网页确认框里的编号。误删时先用 `inkloop restore N-02` 恢复需求，再按设计、实现的顺序分别恢复需要的节点。

## 架构图更新了，旧图去哪找？

只想记录某次工作的结果，在节点侧栏的「产物」里添加项目相对路径或 HTTP(S) 链接。要让大家从顶栏找到最新版本，点「添加到全局」。可以选择新建一项，或把这份文件作为已有条目的新版本。

例如，项目里已有 `docs/arch-v1.svg`。先把它关联到节点，再把它添加到「全局信息」。假设两条命令依次返回 `A-01` 和 `A-02`，前者属于节点，后者用来跟踪最新版。

```sh
inkloop artifact add N-01 docs/arch-v1.svg
inkloop global promote A-01 --title "架构图" --category 设计
```

架构变了，先点「标记待更新」，写下要改的地方。画好新图后另存为 `docs/arch-v2.svg`，点「确认更新」，选「发布新版本」。对应的命令如下。

```sh
inkloop global stale A-02 --reason "图里还缺少导出模块"
inkloop global list --stale
inkloop global sync A-02 --location docs/arch-v2.svg --note "补上导出模块"
```

现在「全局信息」打开的是新图，原节点仍指向旧图。点「历史版本」可以回看。**请保留旧文件**，Inkloop 记录路径，不会备份文件内容。覆盖原图后，历史记录无法还原旧内容。对于一直在同一路径维护的文档，省略 `--location` 就能记录一次同步。

- 直接登记全局文件可以用 `inkloop global add docs/guide.md --title "使用指南" --category 资料`。文件需要已存在。分类可以选「设计」「规范」「资料」，也可以自定义。
- 网页能预览图片、SVG、Markdown、代码、文本、CSV、TSV 和 PDF。外部链接在新标签页打开。评论和节点说明支持 Markdown，内嵌的本地图片需要先关联为产物。
- `inkloop artifact remove A-01` 只移除关联，磁盘文件还在。如果移除的是全局条目，它的更新记录也会一起删除。

## 源码开发与测试

克隆源码仓库后，无需安装也可以直接在仓库根目录运行 `./inkloop ...`，或者运行 `./scripts/install.sh` 从本地源码安装到用户目录。

在仓库根目录运行下面两条命令即可执行全部测试（Python 测试使用临时项目，部分测试会监听本机随机端口；前端测试需要 Node.js，可以使用 Node.js 22.15）：

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_web_helpers.mjs
```

查看全部命令用 `inkloop --help`，查看单个命令的参数用 `inkloop global sync --help` 这样的形式。
