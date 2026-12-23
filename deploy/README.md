# 域名部署与 Mac 转写

入口：https://www.zz-home.site/podcast/ 。Finance 继续使用 `/finance/`，两者是独立进程。

## 数据与转写

云端 MongoDB 是唯一主库，保留原账号、订阅、阅读状态、字幕和简报。迁移后的完整集合计数保存在服务器 `/etc/podcast/migration-counts.json`。原本机 Docker 前后端已停止，MongoDB 和迁移前备份保留；不要同时使用旧站点写入数据。

```mermaid
flowchart LR
  U[浏览器] -->|HTTPS| S[云端网页、API、主库]
  M[Mac worker] -->|领取任务、心跳、上传字幕| S
  M --> A[本机 ASR 模型]
```

用户在网站触发转写，云端持久化排队。Mac 通过出站 HTTPS 领取任务，按需启动已有 Paraformer、Qwen3-ASR 或说话人分离服务。云端已有音频时提供受租约保护的下载，否则 Mac 从节目来源下载。识别结果先保存在本地，再上传云端；连接中断后可复用已生成结果。没有新增公网入口或开放 Mac 的 ASR 端口到互联网。

工作进程每 15 秒领取任务，执行时每 25 秒续租；90 秒无心跳显示离线，租约 180 秒到期后任务可重新领取。每次提交最多尝试 3 次，耗尽后显示失败，检查设备后手动重试。重复上传不会生成重复字幕；取消任务会撤销租约。Mac 离线时网页与已有内容仍可用，新转写等待上线。任务恢复使用单个 Gunicorn worker 配合线程；不要直接增加进程数，保存阶段的锁目前在进程内。

Mac LaunchAgent：`~/Library/LaunchAgents/com.zz.podcast-asr-worker.plist`。登录后自动运行，睡眠或关机期间不会转写。配置与日志在 `~/.local/share/podcast-deploy/worker.env`、`worker.log`；目录权限 700，配置权限 600。该配置只需要独立 worker token，不需要数据库、Aiping 或 Tavily 凭证。模型启动标签在 `backend/remote_asr_worker.py` 的 `ENGINES` 中；此部署复用现有模型，不重新下载权重。

安装工作进程依赖：在 `backend` 目录执行 `uv sync --group remote-worker`。参照 `worker.env.example` 建立私有配置，将 `PODCAST_WORKER_ENV` 指向它，再运行 `python remote_asr_worker.py`。运行环境的 PATH 必须包含 ffmpeg。在私有配置中将 ffmpeg 所在目录加入 PATH。

## 服务与凭证

- 当前代码：`/opt/podcast/current` 指向版本目录；前端软链接 `/var/www/podcast`。
- Python 环境：`/opt/podcast/venv`，当前服务器使用 Python 3.11；安装依赖使用 `pip install -r deploy/requirements.txt`。服务 `podcast.service` 监听 `127.0.0.1:5100`。
- MongoDB：仅监听 `127.0.0.1:27017`，启用认证，应用账号只可读写 podcast 库。
- 数据与媒体：`/var/lib/podcast`；原文件路径已转换为云端路径。
- 服务端密钥：`/etc/podcast/podcast.env`，root 所有、600，父目录 700。systemd 读取后注入应用。数据库保存受限的 `env:` 引用，管理接口遮盖密钥。
- Nginx 使用现有域名证书，保留 Finance 路由。业务 API 验证登录、管理接口验证管理员身份，媒体文件延续现有公开资源路由。登录与 API 分别限流；API access log 关闭，避免音频 query token 被记入访问日志。

Aiping 的默认模型是 `DeepSeek-V4.1-Flash-1017`，只允许 `DeepSeek` 官方服务商；`GLM-5.3-Flash` 只允许 `智谱`，`allow_fallbacks=false`。2026-11-17 验证时 DeepSeek 可用，GLM 官方线路返回 503“暂无可用服务商”；保留配置但不自动换商。

搜索优先 Tavily，失败或没有结果时可使用 Aiping 的 DeepSeek `deepseek_web_search` 工具。引用只取上游真实搜索结果，不能把模型生成文字当作检索证据。设置了包含/排除域名过滤时不切换到不支持同等过滤的搜索方式。

Finance 与播客可以共享上游 key，但会共享额度与泄露影响范围。此部署只修改播客配置。建议上游支持时使用独立项目 key 和消费限额。服务端存储可以避免正常浏览器请求暴露 key，但应用漏洞、恶意管理员、服务器入侵、配置或备份泄露仍然可能泄密；服务器密码不是唯一保护。

更换上游 key：更新服务器私有环境文件中的对应变量并 `systemctl restart podcast`。更换 worker token 时，同步修改 Mac 私有配置与服务器 `ASR_WORKER_TOKEN_SHA256`，然后重启服务及 LaunchAgent；不要把原始 token 放到命令行、日志或仓库。

## 发布、回滚与备份

构建前端时使用 `vite build --base=/podcast/`。发布包仅包含后端源码、前端构建产物和 deploy 文件，不包含 `.env`、数据库、日志、虚拟环境或模型。新版本放入 `/opt/podcast/releases/`，将其 `backend/.runtime` 链接到 `/var/lib/podcast/runtime`；切换 `current` 软链接后重启服务。回滚时将链接切回上一个版本，再重启；不要回滚数据库或覆盖用户新产生的数据。

`podcast-backup.timer` 每日台北时间 03:45 后随机延迟最多 5 分钟备份，保留 14 天。备份位置 `/var/backups/podcast/<UTC 时间>/`，包含 `database.gz`、`files.tar.gz`、`podcast.env`，目录仅 root 可访问。迁移前快照也保存在该父目录。这是同机备份；应另行加密复制到不同机器才能覆盖服务器磁盘损坏。

恢复前停止 podcast 并保存当前快照。数据库使用私有 `mongorestore --config` 文件认证，先以 `--nsFrom=podcast.* --nsTo=podcast_restore_check.*` 恢复到临时库核对，再决定是否替换生产数据。媒体与 runtime 解包到 `/var/lib/podcast`，确保归属 podcast 用户、非公开权限。环境文件恢复到 `/etc/podcast` 后按需轮换旧密钥，再启动服务。

## 验收

- 真实链路：云端下发约 40 秒的现有英文音频，Mac 自动启动 Qwen3-ASR，约 7 秒完成并上传字幕；临时验证记录已清理，原节目未改动。此验证没有覆盖三个模型的所有语言和说话人功能。
- 针对性测试覆盖租约并发、离线排队、重试上限、取消、重复上传、密钥作用域、官方服务商约束及搜索证据。
- 桌面与手机浏览器验证登录页、历史内容及子路径，无浏览器错误或横向溢出。
- 在线转写状态卡片、音频 Range 请求（206）、管理接口匿名拒绝（401）、私有文件路径拒绝（403）及 Finance 页面（200）已实测。
- 最终备份已恢复到独立临时数据库并核对核心集合，文件归档可读取。临时恢复库已删除。
- 发布前从实际候选提交运行前后端测试及构建，分别报告通过、失败与依赖环境跳过的项目。

## 日报与问答

- 日报：`/podcast/briefing?period_type=day` 默认打开最新有内容的一期。往期列表只列已生成的期刊；浏览空日期不会调用模型。管理员在日报页底部手动更新选中的期刊，生成失败或没有新内容时保留已发布的版本。旧版日报和问答链接会进入统一阅读器。
- 日报 PDF：已发布的日报可导出为连续单页。部署需安装 WeasyPrint 的 Pango 系统库与 `fonts-noto-cjk`，并在服务环境设置 `PODCAST_PUBLIC_URL=https://www.zz-home.site/podcast`，供 PDF 里的日报和节目链接使用。
- 问答：`/podcast/qa` 默认跨资料库检索。从日报、周报、月报进入「问本期」时，服务端只读取对应期刊；从日报条目进入可以继续查对应节目的文稿。引用预览提供原文片段，带时间戳的节目可直接开始播放。对话及草稿按用户和范围保存在当前浏览器标签页的会话存储，返回时可以接着问。

## 日报运维

- 手机从站点子路径下的 `today` 进入。生产构建使用 `npm run build -- --base=/podcast/`，静态站点需要把页面深链接交给同一份入口文件，保留 `/podcast/api/`。从主屏幕启动时用独立窗口打开。设备仍需联网，服务端保存日报。
- 发布前可从 frontend 目录运行 `node scripts/mobile-check.mjs`。测试使用本机 Playwright 和合成的节目，覆盖登录、断线重连、播放、横竖屏、日期切换与主屏幕入口。用 `PHONE_SHOTS` 指定截图目录。
- 每五分钟归档最近三个已结束的自然日，首次检查在服务启动约 30 秒后进行。跨零点到首次检查之间可直接读取昨天的节目。归档保留节目原始发布日期，迟到节目在补收窗口内自动更新。关闭 AI 不影响归档。
- 订阅刷新与日报编辑是两个任务。RSS 和 YouTube 从设置读取间隔，按最久未检查优先。暂停源、手动更新的 B 站和需要 Mac 的音频转写不计入自动订阅覆盖率。服务启动后等待 30 秒，设置库短暂故障时一分钟后再读。
- 香港时间 00:05 起每五分钟检查一次，优先昨天，再查前两个自然日。每次最多生成一期。没有节目材料不会占用次数。AI 总开关关闭时不自动生成，管理员手动生成返回 423，已有日报仍可读。
- 每期最多四次自动尝试，未出刊最少间隔一小时，编辑返回空列表同样计入。第三、四次分别不早于次日 07 点、13 点。13 点后对早先自动发布的期刊额外核对一次材料，节目或文稿变化时才重编，仍受总次数约束。失败不替换已发布版本，管理员生成的版本不自动重编。
- 共享库使用 daily_report_runs 的日期主键互斥。申请两小时的租约，正常退出即释放，崩溃后自动过期，手动请求冲突返回 409。检查只需日期、尝试次数、租约截止、发布状态和条目数量，日志和公开报告中不要复制订阅名、节目、文稿或密钥。
- 切换前确认 AI 设置、时区、当前任务和备份。按现有单 worker 配置重启，在应用实际环境中只读核对订阅检查时间、已到期节目材料、daily_report_runs 与 daily_reports。没有材料和上游失败要分别报告。回退只切换代码，旧版忽略新增的运行记录。

回归可在 backend 目录运行 `python scripts/verify_daily_mongo.py /path/to/mongod`。它启动一个只监听本机的临时实例并核验进程身份，使用合成数据检查跨日查询、索引、八方并发和租约过期。上线前另行只读检查现有 daily_reports 日期重复数、daily_notes 键重复数以及 date_1、key_1 索引，发现冲突先保留原数据并核实。
