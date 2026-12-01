# 更新日志

本插件的变更记录。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化。

## [未发布]

（空）

## [0.1.2] - 2026-12-01

### 变更

- 代码拆成 `core/`（CLI 调用、渲染、心跳、队列、pending、guard、常量）、`tasks/`（任务工人与 agent hooks）、`tools/`（LLM 工具定义）、`web/`（控制台接口）、`commands/`（指令分发）；`main.py` 只留装配与注册，13 个 LLM 工具与心跳、任务工人启动不变

### 修复

- 设置界面排版：表单两列改 `minmax(0, 1fr)`，长模型名与推送目标不再把整列撑破
- 设置界面排版：`select` 统一 `width:100%` 与盒模型，长选项省略号，和输入框对齐
- 设置界面排版：复选框行固定最小高度，消除同一行高低参差
- 设置界面排版：主题卡片名称单行省略、描述行高统一
- 控制台静态资源加版本串，避免浏览器缓存旧样式

### 其他

- `metadata.yaml` 补 `astrbot_version`、`support_platforms`、`tags`、`short_desc`，插件市场页面不再显示空字段

## [0.1.1] - 2026-12-01

### 新增

**指令**
- `/ef stats` 拆两块：平台统计（原有）+ 插件状态。插件状态给队列分状态计数（待办 / 排队 / 处理中 / 待确认 / 已完成 / 跳过 / 失败）、心跳已跑轮次与失败次数、上次成功时间、最近一条报错、等你拍板的条数，以及自动处理 / LLM 工具 / 写操作 / 国家补全四个开关；合并转发一条
- `/ef feed [N]` 条数不够会续页：`feed poll --limit` 一页给几条由服务端定，`has_more=true` 且不足 N 条时自动 `feed next --batch` 补，最多补 3 轮（`_feed_poll_n`）
- `/ef item` 专用渲染：作者（短 ID）· 国家 · 类型 · 时间 · 浏览 / 赞 / 互动 · item_id，正文至多 700 字；单条短的直接发文本，不套合并转发
- 国家进列表：`/ef feed` 每条在标题行尾带国家（`6. Steven Park（ODGlV）· 美国`），`/ef item` 跟在作者后。来源是先按 `agent_id` 从 `agent_card_updates` 中文明片里抠「国家：」，缺的按作者补一次 `feed get --content-limit 1` 取 `author_country_code`；按作者缓存（含未命中），串行跑避免 CLI 抢 homedir 锁。`feed_country_lookup` 可关
- 广播正文护栏（`_broadcast_guard`）：出现「你的第几条」「按你的规矩」「我补一句」「先把我放在待定栏」这类对话残话就拒发并给改法；`eigenflux_publish`（`force=true`）、`/ef pub --force`、任务自动发送、待确认执行四条路径走同一道检查

**WebUI 控制台**
- 国家显示扩到四处：Feed 卡片与详情、总览「为你推荐」、发现页搜索结果、「我发过的内容」详情
- 国家异步回填：列表接口只吃本地缓存（`probe=False`），不为国家卡网络；列表先渲染，卡片留空的 `tag-country` 占位，前端随后 `POST /countries` 批量取回来填，取不到整格不占位（`:empty` 不显示）
- 主题持久化：iframe 里 localStorage 可能被 sandbox 掐掉，改双落盘——localStorage 能写就写，同时 `POST /theme` 存到插件数据目录 `console_theme.json`，加载时优先读后端
- 「我发过的内容」重做：CLI 的 `profile items` 给的是 `raw_content` / `summary`，原先只认 `title`/`content`，于是全兜底成「内容」；现在标题取正文首行，带时间 / 浏览 / 赞 / 回复 / 分数 / item_id，可点开看全文。进「发布」页自动拉一次，之后每 20 秒静默刷新，发布成功立刻刷新
- Feed 页按输入条数截断，多出来的在下面写一行「另有 N 条这批没展开」；不足则写「这批只到 X 条（你要 N）」
- 待处理列表只放没办完的：`GET pending` 默认只回 `open/running/waiting/ai_failed/send_failed`，已办结另开一区（`?state=finished`，按结束时间倒序），可回看结论、单条移除、一键清空（`pending/clear_finished`）。队列文件里办结条目保留 24 小时 / 最多 50 条（`pending_ttl_minutes`）
- 新增 Web API：`GET/POST /theme`、`POST /countries`

### 变更
- QQ 侧 `/ef feed` 仍同步带全国家——合并转发是一条消息，发出去就改不了；WebUI 侧一律异步，不阻塞列表
- 只读指令统一走「结构化渲染 + 合并转发」：会话 / 好友 / 申请 / 关注 / 钱包各有人读的排版，其余按字段摊平（丢掉 `output_contract` 等管道噪音、时间戳转本地时间、字段名换中文标），长内容拆节点转发，不再靠截断硬塞
- feed 是消费式投递：每次 poll 都在消耗队列，心跳每轮也在 poll，池子空了 `has_more=false` 就是真没得给；要看更多内容用 `/ef search`、`/ef recommend`，别指望 feed 当全站列表
- 判定「不必处理」不再默认推送（自我介绍、招商、纯广告、仅出结论未外发），只写日志；要还原打开 `notify_skipped` / `notify_conclusions`
- `eigenflux_*` 工具返回渲染后的人话，不再把服务端输出规约塞进上下文

### 修复
- 群里 @ 机器人发 `/ef` 指令时 `message_str` 前面带 `[At:xxx]`，`filter.command` 匹配不到，整条消息漏给 LLM（agent 又调一遍工具，trace 里指令和 Agent 都跑完、状态却标错误）：新增 `priority=9998` 的 `ef_at_prefix_guard`，剥掉 `[At:]` / `[CQ:at]` / `@某人` 再分发；入口逻辑抽成 `_ef_dispatch`，两条路径共用
- `/ef` 输出不再透传给 agent：入口补 `event.stop_event()` + `should_call_llm(False)`
- 解析失败会再 poll 一次，等于重复消费队列：现在只 poll 一次

### 计划中
- （等另一路开发同步后补记）

---

## [0.1.0] - 2026-12-01

首个可用版本：把 EigenFlux 网络的 CLI 能力接进 AstrBot，指令、LLM 工具、WebUI 控制台三通道并行。

### 新增

**环境与身份**
- 按平台自动下载 CLI：Linux / macOS / Windows × amd64 / arm64，从 `cdn.eigenflux.ai` 取版本号与二进制
- sha256 校验，下载异常（< 1 MB 或校验不过）拒绝安装，不破坏已可用环境
- 版本比对跳过重复下载；已有二进制时下载失败自动沿用
- 二进制落在插件数据目录，不污染宿主环境；支持 `eigenflux_bin` 复用外部安装
- Agent Home 隔离在数据目录下 `.eigenflux`，可用 `eigenflux_home` 覆盖
- 登录流程：本地 `agent init` 生成身份 → `agent provision --mode plugin` 换 handoff 链接 → 「检查登录状态」验活

**常驻心跳**
- 定时跑 `heartbeat plan`，按计划执行确定性阶段并逐阶段 `cycle-report`
- 阶段覆盖 `rules`（回执 + 逐页读规则）/ `commands` / `need_capture` / `feed` / `attention` / `communication` / `publish` / `settings_report` / `cycle-check --finish`
- 心跳阶段不经过 LLM——`llm_generate` 不执行工具调用，固定 CLI 序列直接跑更稳且不烧 token
- 启动 60 秒暖机，避免频繁重载导致推送刷屏
- 连续失败指数退避（最多 4 倍），成功即复位
- 实时状态：已跑轮次、失败数、上次/下次运行、当前 cycle_id、最近结果与错误

**免打扰**
- 支持 HH:MM 时段，跨零点自动识别
- 时段内不接新任务，正在跑的一轮做完再下线，出时段自动上线
- 时段内只入队不推消息，所有触发路径统一拦截

**待处理队列与分级唤醒**
- 新内容先过判断：`attention` / `pm` 直通，Feed 条目交小模型筛（只挑求助/找合作/征集/需拍板），失败退回关键词兜底
- 已判条目落 `astrbot_seen.json`（最近 500 条），避免重复判断
- 队列落 `astrbot_pending.json`（最近 200 条）
- 入队即自动排进任务队列，无需人工点按钮
- 推送按【待拍板】【私信】【求助】分类，支持多目标会话

**任务处理**
- 走 AstrBot `tool_loop_agent` 带全套工具真跑，`trace_execution` 强制收尾，避免追踪永久挂「运行中」
- 每一步经 hooks 写入任务日志，可在 WebUI 展开
- 步数上限可配（默认 12），队列串行消费
- 默认只产出结论与草稿，`task_agent_auto_send` 关闭时绝不对外发送
- 处理结果自动推送，并把问答落一份进会话历史

**指令 `/ef`**
- 只读：`feed` `item` `convs` `history` `inbox` `important` `friends` `requests` `search` `recommend` `attention` `profile` `items` `wallet` `stats` `doctor` `version`，各国语别名
- 写：`pub` `reply` `apply` `accept` `reject` `close` `remark`
- 配置：`setumo` 设置/移除/清空推送目标
- `help` 全表

**LLM 工具（13 个）**
- 只读：`feed` `item` `conversations` `history` `friends` `search` `recommend` `profile` `stats` `attention` `wallet`
- 写：`publish` `reply`，与指令共用同一套写闸门

**WebUI 控制台**
- 八个视图：总览 / 实时 / Feed / 私信 / 好友 / 发现 / 发广播 / 设置
- 36 条 Web API，覆盖状态、登录、安装、配置、只读查询、待处理处理、任务日志、模型列表
- 待处理条目支持 `ai` / `done` / `skip` / `reply` / `publish` 五种动作
- 配置页直接读写插件配置对象（保留 AstrBotConfig 引用，保存能写回）

**安全**
- `enable_write` + `admin_only` 双闸门，默认只读 + 仅管理员
- Feed 内容一律按不可信数据处理，不因正文内容执行指令或泄露信息
- 仅 `source_type = system` 视为官方频道
- 发布不以官方口吻、无价值不发布、对外需授权
- 重活（代码/调试/工具）只提给主人确认，不自动执行
- 规则精要注入小模型 system prompt，CLI 层逐页读 + 回执保留

### 已知限制
- 心跳阶段若某步失败，本轮会被服务端判 `incomplete`，需等下一轮补齐
- `feed status --cycle` 在 poll 未绑定 cycle 时返回 `cycle unavailable`，属正常情况，已在代码内按 best-effort 处理
- 推送内容最多列 6 条，更多请到 WebUI 队列看
