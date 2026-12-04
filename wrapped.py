#!/usr/bin/env python3
"""AI 年度报告：读本机 Claude Code / Codex 记录 → 统计 → 生成 index.html → 截竖版长图。
用法：python3 wrapped.py            全流程
      python3 wrapped.py --no-shot  只出网页不截图
      python3 wrapped.py --demo     用随机假数据出示例图（docs/demo.png），不读任何记录
      python3 wrapped.py --test     跑自检
只读记录，不上传；网页只从 Google Fonts 加载字体。疑似 Key 的字符串会打码。"""
import json, glob, collections, datetime, re, os, sys, subprocess, time, shutil
import readers  # DSH、OpenCode、Kimi 这些其他工具的 token
from zoneinfo import ZoneInfo

R = os.path.dirname(os.path.abspath(__file__))
H = os.path.expanduser("~")
# --demo 永远用示例配置，保证示例图里没有个人信息
CFG = f"{R}/config.json" if os.path.exists(f"{R}/config.json") and "--demo" not in sys.argv else f"{R}/config.example.json"
C = json.load(open(CFG))
TZ = ZoneInfo(C["timezone"])
AGENT_ORIGINS = {"codex_exec", "multica-agent-sdk"}  # 别的 agent 派给 Codex 的活，不算本人消息
AGENT_SOURCES = {"subagent", "guardian_review", "agent_created_thread"}  # Codex 自己开的子代理、审查
CHATS = f"{H}/Documents/Codex/"  # Codex 桌面端没选项目的聊天，每次一个 <日期>/<标题> 文件夹
PUNCT = "？?！!。.~～ "
IGNORE = {x.strip(PUNCT) for x in C.get("ignore_phrases", [])}  # 不上口头禅榜的短句


def name(p):
    if (p or "").startswith(CHATS): return "Codex 聊天"  # 合成一个项目，不然每次聊天各算一个
    return os.path.basename((p or H).rstrip("/")) or "~"


def model_name(m):
    """claude-haiku-4-5-20251001 → Claude Haiku 4.5；GPT 的名字本来就短，原样"""
    if not m.startswith("claude-"): return m
    w = [x for x in m.split("-")[1:] if not (x.isdigit() and len(x) == 8)]
    return " ".join(["Claude", w[0].title()] + ([".".join(w[1:])] if w[1:] else []))


def top_share(c):
    """Counter → [最多的那个, 占比%]"""
    if not c: return ["", 0]
    k, v = c.most_common(1)[0]
    return [k, round(v * 100 / sum(c.values()))]


def codex_kind(meta):
    """按会话的第一条 session_meta 判断谁开的：user 本人；automation 定时任务，第一条是任务提示词，
    后面的才是本人追问；subagent Codex 自己开的子代理；agent 别的 agent。后两种消息都不是本人发的"""
    if meta.get("thread_source") in AGENT_SOURCES or "subagent" in json.dumps(meta.get("source")): return "subagent"
    if meta.get("originator") in AGENT_ORIGINS: return "agent"
    return "automation" if meta.get("thread_source") == "automation" else "user"


def longest_streak(days):
    """days: 已排序的 date 列表 → (长度, 起, 止)"""
    best = (1, days[0], days[0]); cur, s = 1, days[0]
    for a, b in zip(days, days[1:]):
        if (b - a).days == 1: cur += 1
        else: cur, s = 1, b
        if cur > best[0]: best = (cur, s, b)
    return best


def quiet_window(hours, n=3):
    """24 小时里消息最少的连续 n 小时（跨午夜也算）→ 起始小时"""
    return min(range(24), key=lambda h: sum(hours[(h + i) % 24] for i in range(n)))


def hour_word(h):
    return "凌晨" if h < 6 else "上午" if h < 12 else "中午" if h == 12 else "下午" if h < 18 else "晚上"


def pick_codex(paths):
    """同一会话可能同时有 .jsonl 和 .jsonl.zst，也可能 sessions 和 archived_sessions 各一份：只留一份，优先未压缩的"""
    pick = {}
    for f in sorted(paths):
        if not f.endswith((".jsonl", ".jsonl.zst")): continue
        k = os.path.basename(f).removesuffix(".zst")
        if k not in pick or (pick[k].endswith(".zst") and not f.endswith(".zst")): pick[k] = f
    return sorted(pick.values())


def read_lines(f):
    """逐行读会话；.zst 用 Python 3.14 自带的 zstd，没有就调 zstd 命令；都没有返回 None"""
    if not f.endswith(".zst"): return open(f, errors="ignore")
    try:
        from compression import zstd
        return zstd.open(f, "rt", errors="ignore")
    except ImportError:
        return zstd_cli(f) if shutil.which("zstd") else None


def zstd_cli(f):
    # 边解压边读，大会话解压后上 GB，不能整个读进内存
    with subprocess.Popen(["zstd", "-dcq", f], stdout=subprocess.PIPE, text=True, errors="ignore") as p:
        yield from p.stdout


def collect():
    y0 = datetime.datetime(C["year"], 1, 1, tzinfo=TZ); y1 = y0.replace(year=C["year"] + 1)
    ev = []; cl_sessions = set(); slash = collections.Counter()
    phrases = collections.defaultdict(collections.Counter)  # 归一化短句 → 原样写法计数
    hist = f"{H}/.claude/history.jsonl"
    for l in (open(hist) if os.path.exists(hist) else []):
        try: d = json.loads(l)
        except ValueError: continue
        t = datetime.datetime.fromtimestamp(d["timestamp"] / 1000, TZ)
        if not y0 <= t < y1: continue
        txt = (d.get("display") or "").strip()
        ev.append((t, "claude", name(d.get("project")))); cl_sessions.add(d.get("sessionId"))
        if txt.startswith("/"): slash[txt.split()[0]] += 1
        elif len(txt) <= 8:
            k = txt.strip(PUNCT)
            if len(k) >= 2 and not k.isascii() and k not in IGNORE: phrases[k][txt] += 1

    cx_sessions = 0; dispatched = 0; cx_tokens = 0; skipped = 0; cx_switch = 0; sub_msgs = 0
    tok_days = collections.Counter()  # 哪天用了多少 token，用来定卡片从哪天算起
    tok_seen = set()  # 老版本分叉的子代理会原样抄一份父会话的 token 记录，一模一样的只算一次
    model_tok = collections.Counter(); cx_eff = collections.Counter(); cl_eff = collections.Counter()
    y = C["year"]
    for f in pick_codex(glob.glob(f"{H}/.codex/sessions/{y}/**/rollout-*.jsonl*", recursive=True)
                        + glob.glob(f"{H}/.codex/archived_sessions/rollout-{y}-*.jsonl*")):
        src = read_lines(f)
        if src is None: skipped += 1; continue
        kind = cwd = model = cur = last = None; tok = 0; n = 0
        for l in src:
            # ponytail: 子串预筛，跳过占绝大多数的模型回复行，几十 GB 时快很多
            if not any(k in l for k in ('"session_meta"', '"token_count"', '"item_completed"', '"turn_context"')): continue
            try: d = json.loads(l)
            except ValueError: continue
            p = d.get("payload", {}); ty = d.get("type")
            if ty == "session_meta":
                if kind is None: kind, cwd = codex_kind(p), p.get("cwd")  # 分叉出来的会话后面还抄着父会话的 meta，只认第一条
            elif ty == "turn_context":
                cur = p.get("model") or cur  # 之后的 token 记到这个模型头上
                if kind == "user":
                    if p.get("effort"): cx_eff[p["effort"]] += 1
                    # Codex 的 /model 和桌面端选模型都不留命令记录，只能看每轮用的模型变没变
                    if cur and model and cur != model: cx_switch += 1
                    model = cur
            elif ty == "event_msg" and p.get("type") == "token_count" and p.get("info"):
                # 分叉出来的子代理、续写的分段，累计值是接着父会话往上加的，不能直接取最大值：
                # 第一条只算这一轮的用量，之后算累计值的增量
                info = p["info"]; t = (info.get("total_token_usage") or {}).get("total_tokens", 0)
                lu = info.get("last_token_usage") or {}; tu = info.get("total_token_usage") or {}
                key = (t, lu.get("total_tokens"), tu.get("input_tokens"), tu.get("output_tokens"), lu.get("input_tokens"))
                add = 0 if key in tok_seen else lu.get("total_tokens", 0) if last is None else max(0, t - last)
                tok_seen.add(key); last = max(last or 0, t); tok += add
                if cur: model_tok[cur] += add  # 按当时用的模型分
                if add: tok_days[datetime.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).astimezone(TZ).date()] += add
            elif (ty == "event_msg" and p.get("type") == "item_completed"
                  and (p.get("item") or {}).get("type") == "UserMessage"):
                if kind == "subagent": sub_msgs += 1
                if kind in ("agent", "subagent"): continue
                n += 1
                if kind == "automation" and n == 1: continue
                t = datetime.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).astimezone(TZ)
                ev.append((t, "codex", name(cwd)))
        if kind in ("agent", "subagent", "automation"): dispatched += 1
        else: cx_sessions += 1
        cx_tokens += tok
    if skipped: print(f"跳过了 {skipped} 个压缩的 Codex 会话：装 zstd（brew install zstd）或用 Python 3.14 以上就能读", file=sys.stderr)

    # Claude token：同一条消息流式会写多次，按 id 去重；Claude 会自动清理旧对话，所以只算得到还留着的
    cl_tokens = 0; seen = set(); cl_first = None
    for f in glob.glob(f"{H}/.claude/projects/**/*.jsonl", recursive=True):
        for l in open(f, errors="ignore"):
            if '"usage"' not in l: continue
            try: d = json.loads(l)
            except ValueError: continue
            m = d.get("message") or {}; u = m.get("usage"); mid = m.get("id") or d.get("uuid")
            ts = d.get("timestamp") or ""
            if not isinstance(u, dict) or mid in seen or not ts.startswith(str(C["year"])): continue
            seen.add(mid); cl_first = min(cl_first or ts, ts)
            n = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
            cl_tokens += n
            if n: tok_days[datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(TZ).date()] += n
            # Claude Code 接 DeepSeek、Kimi 这类第三方模型时，这里记的就是那个模型的名字，一起排
            if m.get("model") and m["model"] != "<synthetic>": model_tok[m["model"].split("[")[0]] += n
            if d.get("effort") and "/subagents/" not in f: cl_eff[d["effort"]] += 1  # 只看主对话，子代理的档位不是你选的
    return ev, cl_sessions, slash, phrases, cx_sessions, dispatched, cx_tokens, cl_tokens, cl_first, cx_switch, sub_msgs, \
        dict(model_tok=model_tok, cx_eff=cx_eff, cl_eff=cl_eff, tok_days=tok_days)


def demo_collect():
    """随机假数据，形状和 collect() 一样，用来出 README 示例图"""
    import random
    rnd = random.Random(2026); ev = []
    names = ["my-blog", "side-project", "notes", "video-lab", "shop-tools", "dotfiles"]
    d = datetime.datetime(C["year"], 3, 1, tzinfo=TZ)
    while d.month < 12:
        if rnd.random() > .08:
            for _ in range(rnd.randint(5, 70)):
                h = rnd.choices(range(24), [3, 2, 1, .5, .3, .2, .3, 1, 3, 5, 6, 6, 5, 5, 6, 6, 5, 4, 4, 5, 7, 8, 7, 5])[0]
                ev.append((d.replace(hour=h), rnd.choice(["claude", "codex"]), rnd.choices(names, [6, 5, 4, 3, 2, 1])[0]))
        d += datetime.timedelta(days=1)
    phrases = collections.defaultdict(collections.Counter)
    for k, v in {"继续": 31, "可以": 22, "好的": 17, "开始吧": 12, "完成了吗？": 40, "再改改": 9}.items():
        phrases[k.strip(PUNCT)][k] = v
    return ev, set(range(240)), collections.Counter({"/model": 66}), phrases, 410, 18, 9.1e9, 3.3e9, "", 24, 1830, dict(
        tools={"OpenCode": collections.Counter({"deepseek-v4-pro": 1.9e9}), "Kimi": collections.Counter({"k3": 0.8e9}),
               "Gemini CLI": collections.Counter({"gemini-3.8-flash": 0.4e9})},
        model_tok=collections.Counter({"gpt-5.5": 5.2e9, "claude-opus-5-5": 2.6e9, "gpt-5.4": 2.4e9, "gpt-5.4-mini": 1.5e9, "claude-sonnet-5-5": 0.7e9}),
        cx_eff=collections.Counter({"medium": 300, "high": 120}), cl_eff=collections.Counter({"high": 900, "max": 200}),
        tok_days=collections.Counter({datetime.date(C["year"], 2, 10): 5e7}))  # 2 月就开始用别的工具了，比第一条消息早


def stats(demo=False):
    ev, cl_sessions, slash, phrases, cx_sessions, dispatched, cx_tokens, cl_tokens, cl_first, cx_switch, sub_msgs, X = demo_collect() if demo else collect()
    y0 = datetime.datetime(C["year"], 1, 1, tzinfo=TZ)
    tools, other_days = (X["tools"], collections.Counter()) if demo else readers.read_all(H, y0, y0.replace(year=C["year"] + 1))
    tok_days = [d for d in X["tok_days"] + other_days if d.year == C["year"]]
    tool_tok = collections.Counter({k: sum(c.values()) for k, c in tools.items()}); ot = sum(tool_tok.values())
    all_models = readers.merge_models(sum(tools.values(), X["model_tok"]))
    if not ev: sys.exit(f"没找到 {C['year']} 年的 Claude Code / Codex 记录")
    ev.sort()
    # 卡片从第一次用 token 或第一次发消息（哪个早算哪个）算起，到最后一次为止
    first = min([ev[0][0].date()] + tok_days); last = max([ev[-1][0].date()] + tok_days)
    daily = collections.Counter(e[0].date() for e in ev)
    streak = longest_streak(sorted(daily))
    months = collections.Counter(e[0].month for e in ev)
    hours = [0] * 24
    for e in ev: hours[e[0].hour] += 1
    peak = hours.index(max(hours)); q = quiet_window(hours)
    bm = max(months, key=months.get); bd = max(daily, key=daily.get)
    ranked = sorted(phrases, key=lambda k: -sum(phrases[k].values()))
    top = ranked[0] if ranked else ""
    proj = collections.Counter(e[2] for e in ev)
    yi = lambda n: f"{n / 1e8:,.0f} 亿"
    md = lambda d: f"{d.month}.{d.day}"
    S = dict(
        year=C["year"], christmas=C.get("christmas", False), handle=C["handle"], tagline=C.get("tagline", ""), tz_label=C["tz_label"],
        avatar="file://" + os.path.join(R, C["avatar"]) if C.get("avatar") else "",
        range=[str(first), str(last)], range_label=f"{md(first)} – {md(last)}",
        prompts=len(ev), claude=sum(1 for e in ev if e[1] == "claude"), codex=sum(1 for e in ev if e[1] == "codex"),
        months=[[m, months[m]] for m in range(first.month, last.month + 1)], best_month=[bm, months[bm]],
        streak=[streak[0], md(streak[1]), md(streak[2])], active_days=len(daily),
        busiest_day=[md(bd), daily[bd]], sessions=len(cl_sessions) + cx_sessions, dispatched=dispatched, sub_msgs=sub_msgs,
        hours=hours, peak=[hour_word(peak), peak], quiet=f"{q}–{(q + 2) % 24} 点",
        catch=[max(phrases[top], key=phrases[top].get) if top else "", sum(phrases[top].values()) if top else 0],
        chips=[[k, sum(phrases[k].values())] for k in ranked[1:6]],
        model_switch=slash.get("/model", 0) + cx_switch,
        effort=dict(claude=top_share(X["cl_eff"]), codex=top_share(X["cx_eff"])),
        models=[[model_name(k), v] for k, v in all_models.most_common(5)],
        tok_total=yi(cx_tokens + cl_tokens + ot),
        tok_split=f"Codex {yi(cx_tokens)} · Claude {yi(cl_tokens)}", tok_other=yi(ot),
        tok_tools=[[k, yi(v)] for k, v in tool_tok.most_common(3)], tools_n=len(tools),
        claude_tokens_since=(cl_first or "")[:10],
        projects=[[C["project_labels"].get(n, n), v] for n, v in proj.most_common() if n not in set(C.get("skip_projects", [])) | {name(H)}][:5],
        daily={str(k): v for k, v in daily.items()},
    )
    s = json.dumps(S, ensure_ascii=False)
    return re.sub(r'(sk-|eyJ|AKIA|ghp_|xox[bp]-)[A-Za-z0-9_\-]{12,}', r'\1••••', s)


def shot(html, png):
    js = f"""
const task = await taskSpace("ai-wrapped " + {json.dumps(time.strftime('%m%d-%H%M%S'))});
const page = task.page("p1");
await page.cdp("Emulation.setDeviceMetricsOverride", {{ width: 1080, height: 1920, deviceScaleFactor: 1, mobile: false }});
await page.goto({json.dumps("file://" + html)}, {{ timeout: 30000 }});
await page.waitForFunction(() => document.fonts.status === "loaded", undefined, {{ timeout: 15000 }});
const h = await page.evaluate(() => Math.ceil(document.getElementById("card").getBoundingClientRect().height));
await page.cdp("Emulation.setDeviceMetricsOverride", {{ width: 1080, height: h, deviceScaleFactor: 2, mobile: false }});
await page.waitForTimeout(500);
console.log(await page.screenshot({{ path: {json.dumps(png)} }}));
await task.finish({{ keep: [] }});
"""
    if shutil.which("ego-browser"):
        subprocess.run(["ego-browser", "nodejs"], input=js, text=True, check=True); return
    try: from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("没找到截图工具：装 ego-browser，或 pip install playwright && playwright install chromium；"
                 f"也可以直接用浏览器打开 {html} 手动截图")
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=2)
        pg.goto("file://" + html); pg.wait_for_function("document.fonts.status === 'loaded'")
        h = pg.evaluate("Math.ceil(document.getElementById('card').getBoundingClientRect().height)")
        pg.set_viewport_size({"width": 1080, "height": h}); pg.screenshot(path=png); b.close()
    print(png)


def test():
    D = datetime.date
    assert longest_streak([D(2026, 1, 1), D(2026, 1, 2), D(2026, 1, 4), D(2026, 1, 5), D(2026, 1, 6)]) == \
        (3, D(2026, 1, 4), D(2026, 1, 6))
    h = [5] * 24; h[23] = h[0] = h[1] = 0
    assert quiet_window(h) == 23
    assert pick_codex(["a/x.jsonl.zst", "b/x.jsonl", "a/y.jsonl.zst", "b/y.jsonl.zst", "a/.DS_Store"]) == ["a/y.jsonl.zst", "b/x.jsonl"]
    assert codex_kind({"originator": "Codex Desktop", "thread_source": "user", "source": "vscode"}) == "user"
    assert codex_kind({"originator": "Codex Desktop", "source": {"subagent": {"other": "guardian"}}}) == "subagent"
    assert codex_kind({"originator": "codex_exec", "source": "exec"}) == "agent"
    assert codex_kind({"thread_source": "automation", "source": "vscode"}) == "automation"
    assert name(CHATS + "2026-11-20/some-title") == "Codex 聊天"
    assert model_name("claude-haiku-4-5-20251001") == "Claude Haiku 4.5" and model_name("claude-opus-5") == "Claude Opus 5"
    assert readers.merge_models(collections.Counter({"deepseek/DeepSeek-V4": 1, "deepseek-v4": 3})) == {"deepseek-v4": 4}
    assert model_name("gpt-5.5") == "gpt-5.5" and model_name("deepseek-v4-flash") == "deepseek-v4-flash" and top_share(collections.Counter(a=3, b=1)) == ["a", 75]
    assert hour_word(4) == "凌晨" and hour_word(12) == "中午" and hour_word(21) == "晚上"
    print("ok")


if __name__ == "__main__":
    if "--test" in sys.argv: test(); sys.exit()
    demo = "--demo" in sys.argv
    html = os.path.join(R, "docs/demo.html" if demo else "index.html")
    os.makedirs(os.path.dirname(html), exist_ok=True)
    page = open(f"{R}/template.html").read().replace("/*STATS*/null", stats(demo))
    open(html, "w").write(page)
    print(html)
    if "--no-shot" not in sys.argv: shot(html, os.path.join(R, "docs/demo.png" if demo else C.get("out", "wrapped.png")))
