"""其他 AI 编程工具的 token 读取器。只读本机文件，不联网，没装的工具返回空。
每个 read_xxx(H, y0, y1) 返回 Counter{模型: token}，只算 [y0, y1) 内的记录；
token = 输入（含缓存读）+ 缓存写 + 输出，推理 token 单独记的才另加。
读不到的：Cursor（用量只在云端，要登录态）、Grok CLI（本机不留用量）、Qwen Code、Factory Droid（本机没有会话记录）。"""
import collections, datetime, glob, json, os, re, shutil, sqlite3, subprocess, tempfile, urllib.parse

UTC = datetime.timezone.utc
T2020 = datetime.datetime(2020, 1, 1, tzinfo=UTC)


def _n(x):
    try: return max(0, int(x or 0))
    except (TypeError, ValueError): return 0


def _ts(*vals):
    """毫秒数或 ISO 字符串 → aware datetime，取第一个像样的；早于 2020 的当占位符丢掉"""
    for v in vals:
        try:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                t = datetime.datetime.fromtimestamp(v / 1000, UTC)
            elif isinstance(v, str) and v:
                t = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
                if t.tzinfo is None: t = t.replace(tzinfo=UTC)
            else: continue
        except (ValueError, OverflowError, OSError): continue
        if t >= T2020: return t
    return None


def _lines(f):
    """逐行读；.zst/.zstd 调 zstd 命令边解压边读，没装 zstd 就当空文件"""
    if not f.endswith((".zst", ".zstd")):
        try:
            with open(f, errors="ignore") as fh: yield from fh
        except OSError: pass
        return
    if not shutil.which("zstd"): return
    with subprocess.Popen(["zstd", "-dcq", f], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="ignore") as p:
        yield from p.stdout


def _records(files, needle):
    """逐条读 JSON 行；needle 是子串（或几个子串），不含的行先跳过，省得每行都解析"""
    needles = (needle,) if isinstance(needle, str) else needle
    for f in files:
        for l in _lines(f):
            if not any(n in l for n in needles): continue
            try: d = json.loads(l)
            except ValueError: continue
            if isinstance(d, dict): yield d


def _query(db, sql):
    """只读打开 SQLite；被锁就连同 -wal/-shm 复制到临时目录再读；都不行返回 []"""
    if not os.path.exists(db): return []
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(db)}?mode=ro", uri=True, timeout=5)
        try: return con.execute(sql).fetchall()
        finally: con.close()
    except sqlite3.Error: pass
    try:
        with tempfile.TemporaryDirectory() as d:
            for suf in ("", "-wal", "-shm"):
                if os.path.exists(db + suf): shutil.copy2(db + suf, f"{d}/db{suf}")
            con = sqlite3.connect(f"{d}/db")
            try: return con.execute(sql).fetchall()
            finally: con.close()
    except (sqlite3.Error, OSError): return []


def _day(t, y0):
    # 按卡片的时区记到哪一天，用来找“第一次用 token 的那天”
    return t.astimezone(y0.tzinfo).date()


def merge_models(c):
    """deepseek/deepseek-v4.1-flash、DeepSeek-V4.1-Flash 是同一个模型：去掉厂商前缀、不分大小写合并，名字用用量最大的写法"""
    groups = collections.defaultdict(collections.Counter)
    for m, n in c.items():
        s = str(m or "unknown").strip().split("/")[-1] or "unknown"
        groups[s.lower()][s] += n
    return collections.Counter({g.most_common(1)[0][0]: sum(g.values()) for g in groups.values() if sum(g.values())})


def read_dsh(H, y0, y1):
    """DSH：~/.dsh/sessions/<项目>/<会话>/session[.vN].jsonl[.zstd]，assistant/message 的 data.usage 各项互不包含。
    同一会话留了多份（旧版本、明文 + 压缩）取最新写的；分叉会话会原样抄父会话的消息，按 message.id 去重"""
    seen = set(); out = collections.Counter()
    for d in sorted(glob.glob(f"{H}/.dsh/sessions/*/*/")):
        logs = [f for f in glob.glob(f"{d}session*.jsonl*") if re.fullmatch(r"session(\.v\d+)?\.jsonl(\.zstd?)?", os.path.basename(f))]
        if not logs: continue
        for e in _records([max(logs, key=os.path.getmtime)], ('"assistant/message"', '"message/assistant"')):
            data = e.get("data") if isinstance(e.get("data"), dict) else {}
            msg = data.get("message") if isinstance(data.get("message"), dict) else {}
            u = data.get("usage") or e.get("usage"); t = _ts(e.get("time"), data.get("time")); mid = msg.get("id")
            if not isinstance(u, dict) or t is None or not y0 <= t < y1 or (mid and mid in seen): continue
            if mid: seen.add(mid)
            n = sum(_n(u.get(k)) for k in ("inputTokens", "cacheReadTokens", "cacheWriteTokens", "outputTokens", "reasoningTokens"))
            if n: out[(msg.get("source") or {}).get("model") or data.get("model") or "unknown", _day(t, y0)] += n
    return out


def read_commandcode(H, y0, y1):
    """Command Code：~/.commandcode/projects/**/*.jsonl 和 session-backups/*/transcript.jsonl，type=message 的顶层 usage。
    inputTokens 已含缓存读写，total = inputTokens + outputTokens。续写、分叉会抄旧记录，按 (id, 时间) 去重"""
    fs = [f for f in glob.glob(f"{H}/.commandcode/projects/**/*.jsonl", recursive=True)
          if not f.endswith(".checkpoints.jsonl") and ".prompts." not in f] + glob.glob(f"{H}/.commandcode/session-backups/*/transcript.jsonl")
    seen = set(); out = collections.Counter()
    for e in _records(sorted(fs), '"usage"'):
        u = e.get("usage"); t = _ts(e.get("timestamp")); k = (e.get("id"), e.get("timestamp"))
        if e.get("type") != "message" or not isinstance(u, dict) or t is None or not y0 <= t < y1 or k in seen: continue
        seen.add(k)
        n = max(_n(u.get("inputTokens")), _n(u.get("cacheReadTokens")) + _n(u.get("cacheWriteTokens"))) + _n(u.get("outputTokens"))
        if n: out[e.get("model") or "unknown", _day(t, y0)] += n
    return out


def _pi_style(files, y0, y1):
    """pi-ai 系（Pi、OMP、OpenClaw）：type=message、role=assistant 的 message.usage。
    input 不含缓存，totalTokens = input + output + cacheRead + cacheWrite，推理已在 output 里。
    分叉、续写会原样抄前面的记录，按 (条目 id, 时间) 去重"""
    c = collections.Counter(); seen = set()
    for d in _records(files, '"usage"'):
        m = d.get("message")
        if d.get("type") != "message" or not isinstance(m, dict) or m.get("role") != "assistant" or not isinstance(m.get("usage"), dict): continue
        u = m["usage"]; t = _ts(m.get("timestamp"), d.get("timestamp")); k = (d.get("id"), t)
        if not d.get("id") or k in seen or t is None or not y0 <= t < y1: continue
        seen.add(k)
        n = _n(u.get("totalTokens")) or sum(_n(u.get(x)) for x in ("input", "output", "cacheRead", "cacheWrite"))
        if n: c[m.get("model") or "unknown", _day(t, y0)] += n
    return c


def read_pi(H, y0, y1):
    # Multica 在后台调起的 Pi 写在 ~/.multica/pi-sessions
    return _pi_style(sorted(glob.glob(f"{H}/.pi/agent/sessions/**/*.jsonl", recursive=True) + glob.glob(f"{H}/.multica/pi-sessions/*.jsonl")), y0, y1)


def read_omp(H, y0, y1):
    return _pi_style(sorted(glob.glob(f"{H}/.omp/agent/sessions/**/*.jsonl", recursive=True)), y0, y1)


def read_openclaw(H, y0, y1):
    # 归档、重置留下的副本（x.jsonl.reset.<时间>）也读，靠 id 去重
    return _pi_style(sorted(f for sub in ("sessions", "session-sqlite-import-archive")
                            for f in glob.glob(f"{H}/.openclaw/agents/*/{sub}/*.jsonl*") if not f.endswith(".json")), y0, y1)


def _kimi_default(root):
    # 只用正则取 default_model 这一行，配置里别的东西不碰
    try: m = re.search(r'^\s*default_model\s*=\s*"([^"]+)"', open(f"{root}/config.toml").read(), re.M)
    except OSError: m = None
    return m.group(1) if m else "kimi-for-coding"


def read_kimi(H, y0, y1):
    """Kimi：老版 ~/.kimi/sessions/**/wire.jsonl（StatusUpdate.token_usage，秒级时间，没模型名，用 config.toml 的 default_model）；
    新版 ~/.kimi-code/sessions/**/wire.jsonl（step.end 的 usage，毫秒，模型看前面的 llm.request）。
    迁移会把老会话抄到新版，先读老的，按消息 id / step id 去重；usage 各项互不包含"""
    seen = set(); out = collections.Counter()
    for root in (f"{H}/.kimi", f"{H}/.kimi-code"):
        default = _kimi_default(root)
        for f in sorted(glob.glob(f"{root}/sessions/**/wire.jsonl", recursive=True)):
            model = default
            for e in _records([f], "{"):
                if e.get("type") in ("config.update", "profile.bind", "llm.request"):
                    model = e.get("modelAlias") or e.get("model") or model; continue
                msg = e.get("message") if isinstance(e.get("message"), dict) else {}
                ev = e.get("event") if isinstance(e.get("event"), dict) else {}
                if msg.get("type") == "StatusUpdate":
                    p = msg.get("payload") or {}; u = p.get("token_usage"); ids = [f"m:{p.get('message_id')}"]
                    s = e.get("timestamp") or p.get("timestamp"); t = _ts(s * 1000) if isinstance(s, (int, float)) else None
                    keys = ("input_other", "input_cache_read", "input_cache_creation", "output")
                elif e.get("type") == "context.append_loop_event" and ev.get("type") == "step.end":
                    u = ev.get("usage"); ids = [f"s:{ev.get('uuid')}"] + ([f"m:{ev['messageId']}"] if ev.get("messageId") else [])
                    t = _ts(e.get("time"), ev.get("time")); keys = ("inputOther", "inputCacheRead", "inputCacheCreation", "output")
                else: continue
                if not isinstance(u, dict) or t is None or not y0 <= t < y1 or any(i in seen for i in ids): continue
                seen.update(ids)
                n = sum(_n(u.get(k)) for k in keys)
                if n: out[model, _day(t, y0)] += n
    return out


# OpenCode 系（OpenCode、ZCode、MiMo）：message 表每行一条消息，data 是 JSON；字段名各版本写法不一
_OC_SQL = """SELECT time_created, json_extract(data,'$.time.created'), json_extract(data,'$.time.completed'),
  coalesce(json_extract(data,'$.modelID'), json_extract(data,'$.modelId'), json_extract(data,'$.model.id'), json_extract(data,'$.model.modelID')),
  coalesce(json_extract(data,'$.providerID'), json_extract(data,'$.providerId'), json_extract(data,'$.model.providerID')),
  json_extract(data,'$.tokens') FROM message WHERE json_extract(data,'$.role')='assistant' AND json_extract(data,'$.tokens') IS NOT NULL"""


def _opencode_rows(db):
    """→ [(时间, 模型, 厂商, tokens)]。分叉会话会把父会话的消息换个 id 原样抄一份，按时间、token、模型一起去重"""
    seen = set(); out = []
    for tc, created, completed, model, prov, tok in _query(db, _OC_SQL):
        key = (created, completed, model, prov, tok); t = _ts(created, tc)
        if key in seen or t is None: continue
        seen.add(key)
        try: out.append((t, model or "unknown", str(prov or "").lower(), json.loads(tok)))
        except (TypeError, ValueError): continue
    return out


def _oc_total(tk):
    # input 是没命中缓存的部分，cache 读写单列，reasoning 不在 output 里，全部相加
    ca = tk.get("cache") or {}
    return sum(_n(x) for x in (tk.get("input"), tk.get("output"), tk.get("reasoning"), ca.get("read"), ca.get("write")))


def read_opencode(H, y0, y1):
    c = collections.Counter()
    for t, model, _, tk in _opencode_rows(f"{H}/.local/share/opencode/opencode.db"):
        if y0 <= t < y1: c[model, _day(t, y0)] += _oc_total(tk)
    return c


def read_mimo(H, y0, y1):
    # MiMo Code 的库里还镜像了 Claude Code 的历史（厂商 anthropic），那些从 ~/.claude 已经算过，只取小米自己的
    c = collections.Counter()
    for t, model, prov, tk in _opencode_rows(f"{H}/.local/share/mimocode/mimocode.db"):
        if prov in ("xiaomi", "mimo") and y0 <= t < y1: c[model, _day(t, y0)] += _oc_total(tk)
    return c


def read_zcode(H, y0, y1):
    """ZCode 的数字是包含式的：input 已含缓存，output 已含推理，总量 = input + output。
    新版另有 model_usage 表（每次请求一行），从它第一条起以它为准，之前的用 message 表补，免得重复"""
    db = f"{H}/.zcode/cli/db/db.sqlite"
    native = _query(db, "SELECT started_at, model_id, input_tokens + output_tokens FROM model_usage WHERE status='completed' AND trim(model_id) != ''")
    start = _ts(min((r[0] for r in native), default=None)) or datetime.datetime.max.replace(tzinfo=UTC)
    c = collections.Counter()
    for t, model, _, tk in _opencode_rows(db):
        if t < start and y0 <= t < y1: c[model, _day(t, y0)] += _n(tk.get("input")) + _n(tk.get("output"))
    for ms, model, n in native:
        t = _ts(ms)
        if t and y0 <= t < y1: c[model, _day(t, y0)] += _n(n)
    return c


def read_gemini(H, y0, y1):
    """Gemini CLI：~/.gemini/tmp/<项目>/chats/session-*.jsonl，模型回复带 tokens，total = input（含缓存）+ output + thoughts + tool。
    同一条回复会重写好几行，按 id 只算一次"""
    msgs = {}
    for d in _records(glob.glob(f"{H}/.gemini/tmp/*/chats/session-*.jsonl"), '"tokens"'):
        if isinstance(d.get("tokens"), dict) and d.get("id") and d.get("timestamp"): msgs[d["id"]] = d
    c = collections.Counter()
    for d in msgs.values():
        t = _ts(d["timestamp"]); tk = d["tokens"]
        if t and y0 <= t < y1: c[d.get("model") or "unknown", _day(t, y0)] += _n(tk.get("total")) or sum(_n(tk.get(k)) for k in ("input", "output", "thoughts", "tool"))
    return c


_EFFORT = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")


def read_antigravity(H, y0, y1):
    """Antigravity：~/.gemini/antigravity*/brain/<会话>/.system_generated/logs/transcript.jsonl，每次模型调用一行，
    input 不含缓存读，output 已含思考。同目录的 transcript_full.jsonl 是同一份记录，不读。模型名去掉档位后缀（-xhigh）"""
    c = collections.Counter(); seen = set()
    for f in glob.glob(f"{H}/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl"):
        sid = f.split("/brain/")[1].split("/")[0]; model = "unknown"
        for d in _records([f], '"input_tokens"'):
            model = _EFFORT.sub("", d.get("model") or "") or model  # 上下文压缩那几行没写模型，记到前一个模型头上
            key = (sid, d.get("step_index")); t = _ts(d.get("created_at"))
            if key in seen or t is None: continue
            seen.add(key)
            if y0 <= t < y1: c[model, _day(t, y0)] += sum(_n(d.get(k)) for k in ("input_tokens", "cache_read_tokens", "output_tokens"))
    return c


def _buddy(homes, y0, y1):
    """WorkBuddy / CodeBuddy：projects/**/*.jsonl 每次请求带 providerData.rawUsage；prompt 已含缓存，completion 已含思考。
    并行工具调用会把一次请求拆成几条，按 messageId 去重"""
    c = collections.Counter(); seen = set()
    for home in homes:
        for d in _records(glob.glob(f"{home}/projects/**/*.jsonl", recursive=True), "rawUsage"):
            p = d.get("providerData"); u = p.get("rawUsage") if isinstance(p, dict) else None
            if not isinstance(u, dict): continue
            k = p.get("messageId") or d.get("id") or d.get("uuid"); t = _ts(d.get("timestamp"))
            if not k or k in seen or t is None or not y0 <= t < y1: continue
            seen.add(k)
            n = _n(u.get("prompt_tokens")) + _n(u.get("completion_tokens"))
            if n: c[p.get("model") or p.get("requestModelId") or d.get("model") or "auto", _day(t, y0)] += n
    return c


def read_workbuddy(H, y0, y1): return _buddy([f"{H}/.workbuddy", f"{H}/.workbuddy-ai"], y0, y1)


def read_codebuddy(H, y0, y1): return _buddy([f"{H}/.codebuddy"], y0, y1)


READERS = {"DSH": read_dsh, "Command Code": read_commandcode, "ZCode": read_zcode, "Pi": read_pi, "Antigravity": read_antigravity,
           "OpenCode": read_opencode, "OMP": read_omp, "Kimi": read_kimi, "WorkBuddy": read_workbuddy, "MiMo": read_mimo,
           "OpenClaw": read_openclaw, "Gemini CLI": read_gemini, "CodeBuddy": read_codebuddy}


def read_all(H, y0, y1):
    """→ ({工具名: Counter{模型: token}}, Counter{日期: token})，只留有用量的；某个工具读崩了就跳过它，不影响别的"""
    out = {}; days = collections.Counter()
    for name, fn in READERS.items():
        try: raw = fn(H, y0, y1)  # 键是 (模型, 日期)
        except Exception as e:  # ponytail: 第三方格式随时会变，坏一个不该拖垮整张卡
            print(f"读 {name} 出错，跳过：{e}", file=__import__("sys").stderr); continue
        models = collections.Counter()
        for (m, d), v in raw.items(): models[m] += v; days[d] += v
        c = merge_models(models)
        if c: out[name] = c
    return out, days
