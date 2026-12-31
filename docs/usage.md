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
- 默认纯本地模式下，建议把 `.inkloop/` 加到项目的 `.gitignore`。如果需要把任务和讨论通过 Git 跨设备同步或多人协作合并，请看下一节「手动备份和恢复」。服务只供本机可信用户使用。编程助手能看到你让它读取的任务和讨论，请勿把密码或密钥写进去。

## 手动备份和恢复

命令行和网页日常只读写项目的 `.inkloop/task.db`。启用后也要手动导出，**上次导出之后的编辑只在本地库里**。Git 拉取或切换分支不会刷新这个库。下面的命令都在项目根目录运行。

### 备份到自己保管的目录

已有任务第一次运行 `inkloop sync enable`，在默认目录为空时会直接导出。新项目可以用 `inkloop init "发布检查" --sync` 一步完成初始化和首次导出。

```sh
# 以后每次备份
inkloop sync export
inkloop sync status
```

看到「已同步」表示本地库和当前文本目录一致。把 `.inkloop/sync.json`、`.inkloop/store/` 和 `.inkloop/.gitignore` 一起复制到独立的备份位置，保留目录结构。每次使用新的备份目录，避免残留上次的文件。也可以按下文用 Git 保存版本。

文本包括节点、评论、回复、删除记录、依赖关系和产物路径。检查其中的私密内容，限制备份的访问权限。**产物指向的图片、文档等文件需另行备份**，恢复时保留它们相对项目根目录的路径。

已有文本备份仍可导入。为避免两个分支合并正文时丢失反斜杠，新导出的 Markdown 文件会在开头的 JSON 中统一写入 `body_encoding`。第一次重新导出旧备份时，Git 可能显示多份文件的头部或换行符发生变化。检查差异后再提交，后续没有编辑时重复导出应显示「写入 0 个」。

### 在新目录验证和恢复

把备份的 `.inkloop/` 放在新项目根目录，或克隆存有备份的仓库。确认当前分支和文本版本正确，再运行以下命令。无需执行 `init`。

```sh
inkloop sync status --json   # 首次恢复应看到 cold_clone
inkloop sync import
inkloop show --brief --json
inkloop sync status          # 应显示「已同步」
```

核对任务标题、节点和待回复评论，再打开网页。合并后如有节点编号重新分配，刷新旧标签页并按标题核对节点。如果目录里已有本地库，先检查同步状态，遇到分歧按下文保留两份副本。

### 用 Git 保存和合并备份

如果根目录的 `.gitignore` 忽略了 `.inkloop/`，把该条规则改成下面的白名单。首次提交时也要提交这项规则。Inkloop 会在 `.inkloop/.gitignore` 中维护本地库、临时文件和本机配置的忽略规则。

```gitignore
.inkloop/*
!.inkloop/.gitignore
!.inkloop/sync.json
!.inkloop/store/
```

如果过去提交过本地库，忽略规则不会让 Git 停止跟踪它。用 `git ls-files '.inkloop/task.db*' .inkloop/sync.local.json` 检查，正常应没有输出。若仍有结果，先保存独立备份，再与协作者确认如何停止跟踪这些文件。已提交的内容仍会留在 Git 历史中。

先导出再拉取，便于 Git 在两端各有修改时合并文本。Inkloop 不会替你执行 Git 操作。

```sh
inkloop sync export
git add .inkloop/.gitignore .inkloop/sync.json .inkloop/store
git diff --cached
# 确认暂存区没有 task.db、sync.local.json 或不应共享的讨论，再提交
git commit -m "更新发布检查任务和讨论"
git pull --no-rebase
inkloop sync status
inkloop sync import
inkloop show
# 核对合并结果后再推送
git push
```

如果备份只放在某个分支，先切回该分支再同步。在旧分支执行导入可能把本地库恢复成旧版本。想让备份独立于业务分支，可以用 `inkloop sync enable --external-dir /path/to/backup-worktree/store` 指向另一工作树的专用子目录。路径只写入本机的 `.inkloop/sync.local.json`，Git 操作应在另一工作树执行。新设备可用相同命令指向已有备份。要改用仓库内的相对路径，使用 `inkloop sync enable --dir task-backup` 并把上述命令中的文本目录换成该路径。

### 根据同步状态选择操作

`inkloop sync status --json` 只检查状态。只想备份时用 `sync export`，只想恢复时用 `sync import`。普通导出遇到未导入的更新会停止，普通导入也会保护未导出的本地修改。允许两个方向时可以直接运行 `inkloop sync`。

| 状态 | `inkloop sync` 的行为 |
| --- | --- |
| `disabled` | 尚未启用。已有任务可用 `sync enable` 首次导出 |
| `in_sync` | 两边一致，无需传输 |
| `local_ahead` | 仅本地库变了，导出文本 |
| `cold_clone` / `store_ahead` | 没有本地库或仅文本变了，校验后导入 |
| `diverged` | 两边都变了、任务标识不同或缺少共同基线，停止并保留双方 |
| `store_missing` | 已配置但缺少任务文件，停止。先核对分支和目录，再恢复文件 |
| `conflict` | 停止。按提示检查 Git 未合并文件、冲突标记和数据关系 |

### 两边都改过，如何保留修改？

先暂停编辑和 Git 操作。以下示例适用于默认目录且两边都存在的情况，需要系统的 `sqlite3` 命令。在仓库外新建私有目录，分别保存本地库和当前文本。

```sh
backup=$(mktemp -d "$HOME/inkloop-backup.XXXXXXXX") &&
  sqlite3 -readonly .inkloop/task.db ".backup '$backup/task.db'" &&
  cp -R .inkloop/store .inkloop/sync.json "$backup/" &&
  sqlite3 -readonly "$backup/task.db" 'PRAGMA integrity_check;' &&
  echo "$backup"
```

确认输出为 `ok`，并检查备份路径和文件。要保留双方内容，可以在两个空目录里各建一个 `.inkloop/`。把备份的 `task.db` 放到第一份，把 `sync.json` 和 `store/` 放到第二份。在第二个目录运行 `inkloop sync import`，分别用 `inkloop show --all` 对照。把需要的修改补回选定的一方，核对后再覆盖另一方。

| 确认要保留的版本 | 命令 | 会被覆盖的内容 |
| --- | --- | --- |
| 文本备份 | `inkloop sync import --force` | 本地库中尚未导出的修改 |
| 本地任务库 | `inkloop sync export --force` | 文本目录中尚未导入的更新 |

首次启用时遇到内容不同，`sync enable --source store` 和 `sync enable --source db` 分别选择文本和本地库，同样应先备份。不要连续执行两个覆盖命令。

如果 Git 报冲突，用 `git status` 和 `inkloop sync status` 定位文件。合并正文并移除冲突标记，按保留或删除的决定用 `git add` 或 `git rm` 标记已解决。即使 Git 合并成功，也可能出现循环依赖，或一端否决设计、另一端新增实现。根据提示同时核对关联节点，保留有效设计和绑定关系，或撤回不再适用的实现。重新检查状态后再导入。`import --force` 也会拒绝无效数据。

同步期间请勿同时切换分支、拉取或修改备份文件。中断后先检查 `git status` 和 `inkloop sync status`。如果进程被强制终止或机器断电，可能需要从保留的副本恢复部分文件。

### 停用备份

`inkloop sync disable` 会删除同步配置并保留文本文件。仅文本有更新或本地库不存在时，会先导入有效备份。双方分歧时会保留两份数据。确认已另存副本且确实要清理文本时，才用 `inkloop sync disable --remove-store`。它只删除通过校验的托管文件和空目录，遇到分歧或冲突会停止。提交配置或文本的删除也会影响其他人拉取后的工作区。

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
