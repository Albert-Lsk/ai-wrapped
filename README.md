# AI Wrapped：你和 AI 一起干活的年度报告

读本机 Claude Code 和 Codex 的对话记录，统计你一年和 AI 一起干了多少活，生成一张 1080 宽的竖版长图，适合年底发朋友圈、即刻或公众号。

灵感来自 GitHub 年度卡片。全部在本地跑，不上传任何数据。

<img src="docs/demo.png" width="360" alt="示例图（随机假数据）">

*示例图用的是随机假数据（`python3 wrapped.py --demo` 生成）。*

## 卡片上有什么

- 时间范围从你今年第一次用 AI（发消息或者用掉 token，哪个早算哪个）算起，不是固定从 1 月或某个月开始
- 一年发给 AI 的消息数，Claude / Codex 各多少，按月柱状图；Codex 子代理发的消息单独标出来，不算进总数
- 最长连续天数、全年在线天数、最卷的月份和最卷的一天
- 开过多少对话，别的 agent、子代理、定时任务派给 Codex 的活单独计数
- 最常出没的时间、一天里最安静的三个小时
- 年度口头禅和其他高频短句
- 切换模型次数、最常开的推理档位、一共吞吐多少 token（包括本机其他 AI 编程工具，见下表）
- 用得最多的五个模型（按 token，所有工具放一起排）
- 泡得最久的五个项目
- 每天消息数的热力图
- 可选的圣诞装饰：彩灯、圣诞帽、飘雪、积雪、礼物盒

## 用法

需要 Python 3.9 以上，不用装第三方库。Codex 的旧会话是 zstd 压缩的，Python 3.14 以上自带解压；更低的版本要有 `zstd` 命令（macOS：`brew install zstd`），没有的话会跳过这些会话并提示。

```bash
git clone https://github.com/Albert-Lsk/ai-wrapped.git && cd ai-wrapped
cp config.example.json config.json   # 改成你自己的
python3 wrapped.py                    # 统计 → index.html → 截长图
```

其他命令：

```bash
python3 wrapped.py --no-shot   # 只出网页 index.html，不截图
python3 wrapped.py --demo      # 用随机假数据出示例图 docs/demo.png
python3 wrapped.py --test      # 自检
```

截图按顺序找这几样，有哪个用哪个：

1. ego-browser（Ego Lite 浏览器的命令行），能找到 `ego-browser` 命令就用它
2. Playwright：`pip install playwright && playwright install chromium`
3. 都没有就只出网页，用浏览器打开 `index.html` 自己截

## 配置 `config.json`

| 字段 | 说明 |
|---|---|
| `year` | 统计哪一年 |
| `timezone` / `tz_label` | 按哪个时区算时间，`tz_label` 是卡片上显示的地名；常用时区见下表 |
| `handle` | 卡片上的署名 |
| `tagline` | 时间那一格右边的一句话，可以留空 |
| `avatar` | 头像图片路径，相对项目目录；留空就显示署名首字母 |
| `out` | 长图文件名 |
| `christmas` | `true` 打开圣诞装饰 |
| `skip_projects` | 不上项目榜的文件夹名；家目录自动跳过 |
| `project_labels` | 文件夹名 → 卡片上显示的名字，不想露出真实文件夹名就在这里改 |
| `ignore_phrases` | 不上口头禅榜的短句，标点不用管 |

常用时区（夏令时自动处理）：

| `timezone` | 地区 |
|---|---|
| `Asia/Shanghai` | 北京 / 上海 |
| `Asia/Hong_Kong` | 香港 |
| `Asia/Taipei` | 台北 |
| `Asia/Tokyo` | 东京 |
| `Asia/Singapore` | 新加坡 |
| `Europe/London` | 伦敦 |
| `America/New_York` | 纽约 / 新泽西 / 多伦多（美东） |
| `America/Chicago` | 芝加哥 / 达拉斯（美中） |
| `America/Denver` | 丹佛（山地时间） |
| `America/Phoenix` | 凤凰城（不实行夏令时） |
| `America/Los_Angeles` | 洛杉矶 / 旧金山 / 西雅图 / 温哥华（太平洋） |

例如人在纽约：`"timezone": "America/New_York", "tz_label": "纽约"`。其他城市查 [IANA 时区列表](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)。

`config.json`、头像、生成的网页和长图都在 `.gitignore` 里，不会被提交。

## 数据从哪来、怎么算

| 数据 | 来源 |
|---|---|
| Claude 消息 | `~/.claude/history.jsonl`（你在 Claude Code 里输入的每一条） |
| Codex 消息 | `~/.codex/sessions/<年>/` 和 `~/.codex/archived_sessions/` 里你发的消息，包括 Codex 自动压缩成 `.jsonl.zst` 的旧会话和你归档的会话；同一个会话只算一次。`codex exec`、Codex 子代理、自动审查这类会话里的消息是 agent 写的，不算你的，会话只计入“派给 Codex 的活”；定时任务（Automation）的第一条是任务提示词不算，你在里面的追问照算 |
| token | Codex 按每个会话里累计用量的增量算：子代理从父会话分叉时会带着父会话的累计值，老版本还会原样抄一份父会话的 token 记录，这两种都去掉，只算新用掉的；Claude 取对话记录里每条回复的 usage，按消息 id 去重。两边都包含缓存的重复读取，所以数字会很大 |
| 切换模型 | Claude 数你输入 `/model` 的次数；Codex 不留这条命令，数的是同一个会话里模型前后变了几次（终端 `/model` 和桌面端选模型都算） |
| 推理档位 | Claude 取主对话每条回复记录的档位，子代理的不算；Codex 取你自己开的会话里每一轮的档位 |
| 模型用量 | Claude 按每条回复的 token 记到对应模型，Claude Code 接了 DeepSeek、Kimi 这类第三方模型的也算；Codex 按 token 累计值的增量，记到当时那一轮用的模型。和 token 总数一样，Claude 只算得到还留着的对话 |
| 其他工具的 token | 见下面“其他工具” |
| 项目 | 对话所在文件夹的名字；Codex 桌面端没选项目的聊天（`~/Documents/Codex/` 下）合成一个“Codex 聊天” |

### 其他工具

消息数、作息、口头禅这些只看 Claude Code 和 Codex；token 和模型排行还会读下面这些工具留在本机的记录，没装的自动跳过：

| 工具 | 读哪里 |
|---|---|
| DSH | `~/.dsh/sessions/` |
| Command Code | `~/.commandcode/projects/`、`session-backups/` |
| ZCode | `~/.zcode/cli/db/db.sqlite` |
| Pi | `~/.pi/agent/sessions/`、`~/.multica/pi-sessions/` |
| OMP | `~/.omp/agent/sessions/` |
| OpenClaw | `~/.openclaw/agents/*/sessions/` |
| OpenCode | `~/.local/share/opencode/opencode.db` |
| MiMo Code | `~/.local/share/mimocode/mimocode.db`（只算小米自己的模型，里面镜像的 Claude Code 记录不重复算） |
| Kimi | `~/.kimi/sessions/`、`~/.kimi-code/sessions/` |
| Gemini CLI | `~/.gemini/tmp/*/chats/` |
| Antigravity | `~/.gemini/antigravity*/brain/` |
| WorkBuddy / CodeBuddy | `~/.workbuddy/projects/`、`~/.codebuddy/projects/` |

读不到的：Cursor 的用量只在它的云端，要登录才能拿；Grok CLI、Qwen Code、Factory Droid 本机不留用量记录。数据库都是只读打开，不改任何文件。各家的记录格式随版本会变，读某个工具出错时会跳过它并提示，不影响别的。

几点要知道：

- **Claude Code 默认只保留 30 天的完整对话。** 想算全年的 token，先在 `~/.claude/settings.json` 里把 `cleanupPeriodDays` 调大。`history.jsonl` 里的输入不受这个影响，消息数照样能算全。
- 口头禅只看 8 个字以内、不是纯英文的短句。
- 生成的网页里如果出现疑似 API Key 的字符串（`sk-`、`ghp_` 之类开头），会自动打码。
- 网页从 Google Fonts 加载字体，这是唯一的网络请求。

## 改版式

版式在 `template.html`。数据由 `wrapped.py` 注入到页面里的 `S` 对象，改样式不用动 Python。

## License

MIT
