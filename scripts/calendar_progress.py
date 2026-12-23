"""Local auto-refreshing dashboard. Reads counters only, never private decisions or labels."""

import argparse
from collections import Counter
import contextlib
import fcntl
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import time

NAMES = {"internet": "互联网", "finance": "金融", "ai": "AI 公司"}
ACCENTS = {"internet": "#007e71", "finance": "#4260b9", "ai": "#9a5c17"}
STATES = {
    "verifying": "核对日程",
    "generating": "生成中",
    "draining": "断线后等待并行活动结束",
    "validating": "核对完整性",
    "completed": "已完成",
    "paused": "已暂停",
    "failed": "遇到错误",
    "waiting": "等待启动",
    "recovering": "恢复中",
    "lag": "等待响应",
}
WHY = {
    "storage": "可用磁盘空间不足",
    "budget": "已触发本地费用保护",
    "manual": "已请求暂停",
    "gateway_401": "网关认证未通过",
    "gateway_402": "网关报告额度不足",
    "gateway_403": "网关拒绝了请求，请核查余额或授权",
    "model_or_usage": "模型回复未通过校验，旧记录未细分原因",
    "relay_model": "返回的模型标识与配置不符",
    "relay_identity": "同一次回复的流式响应编号不一致",
    "relay_missing_usage": "网关未返回有效用量记录",
    "relay_usage": "网关的 token 计数不一致",
    "relay_cache_usage": "缓存用量与输入不符",
    "relay_usage_conflict": "流式回复中的两份用量记录冲突",
    "relay_output_limit": "网关报告的输出超过请求上限",
    "relay_error_event": "网关在回复中返回错误事件",
    "relay_incomplete": "流式回复缺少模型标识或有效结束标记",
    "relay_missing_choice": "网关没有返回可用的决策",
    "relay_encoding": "回复的 JSON 或字符编码无效",
    "relay_format": "网关回复格式未通过校验",
}


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def write(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def stamp(t, fmt="%H:%M:%S"):
    return time.strftime(fmt, time.localtime(t)) if t else "—"


def duration(t):
    minutes = int(max(t, 0) // 60)
    if minutes >= 1440:
        return f"{minutes // 1440} 天 {minutes % 1440 // 60} 小时"
    if minutes >= 60:
        return f"{minutes // 60} 小时 {minutes % 60} 分"
    return f"{minutes} 分 {int(t) % 60:02d} 秒"


def fraction(n, total):
    return f"{100 * n / max(total, 1):.2f}%"


def bar(n, total):
    return f'<div class="track"><i style="width:{min(100, 100 * n / max(total, 1)):.4f}%"></i></div>'


def dashboard_server(root, port):
    """Expose only the two public progress files on this computer."""
    pages = {
        "/": ("progress.html", "text/html"),
        "/progress.html": ("progress.html", "text/html"),
        "/progress.json": ("progress.json", "application/json"),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") not in (
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            ):
                return self.send_error(403)
            page = pages.get(self.path.partition("?")[0])
            if not page:
                return self.send_error(404)
            name, content_type = page
            try:
                with os.fdopen(
                    os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW), "rb"
                ) as f:
                    body = f.read()
            except OSError:
                return self.send_error(503)
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(body)

        do_HEAD = do_GET

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def collect(root):
    settings = read(root / "settings.json")
    now = time.time()
    control = read(root / "controller.json")
    reason = (
        read(root / "PAUSED").get("reason") if (root / "PAUSED").is_file() else None
    )
    if (root / "STOP").exists():
        reason = "manual"
    stats = {}
    with contextlib.closing(
        sqlite3.connect(
            (root / "meter.sqlite").as_uri() + "?mode=ro", uri=True, timeout=10
        )
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for row in db.execute("SELECT * FROM totals"):
            org = row["company"]
            stats[org] = dict(row)
        edge = int(now // 60)
        recent = list(
            db.execute(
                "SELECT cast(finished/60 as integer) minute,count(*) n FROM calls WHERE finished>=? AND http=200 AND error IS NULL AND input>0 GROUP BY 1",
                ((edge - 29) * 60,),
            )
        )
        buckets = {r["minute"]: r["n"] for r in recent}
        trend = [buckets.get(j, 0) for j in range(edge - 29, edge + 1)]
        # Integrate the input/output intervals, including requests still open
        # and those crossing the window start. This is not a sampled peak.
        load = dict(
            db.execute(
                """SELECT company, sum(min(coalesce(finished, ?), ?) - max(started, ?)) / 60.0
               FROM calls WHERE started < ? AND (finished IS NULL OR finished > ?)
               GROUP BY company""",
                (now, now, now - 60, now, now - 60),
            )
        )
    for org, info in stats.items():
        data = read(root / org / "state.json")
        check = read(root / org / "checkpoints/progress.json")
        state = data.get("status", "waiting")
        active = state not in ("completed", "failed", "paused") and alive(
            data.get("pid")
        )
        if state in ("verifying", "generating", "validating", "draining"):
            if not active:
                state = "failed"
            elif reason:
                state = "paused"
            elif state == "generating" and check.get("committed", 0) < check.get(
                "recover_until", 0
            ):
                state = "recovering"
            elif state != "draining" and now - max(
                info["latest"] or 0, data.get("updated", now)
            ) > 185:
                state = "lag"
        if not active:
            info["inflight"] = 0
        meta = settings["calendars"][org]
        info.update(
            status=state,
            active=active,
            capacity=settings["workers"],
            activities=meta["activities"],
            target=meta["person_days"],
            mean_inflight_60s=load.get(org, 0.0),
        )
        for field in (
            "committed",
            "reused_activities",
            "recover_until",
            "complete_employees",
            "written_days",
            "invalidated",
            "ordinal",
            "queued",
        ):
            info[field] = check.get(field, 0)
        info["clock"] = check.get("clock")
        info["last_commit"] = check.get("updated")
        info["run"] = Path(check["run"]).name if check.get("run") else None
        info["error"] = data.get("error")
    totals = Counter()
    for item in stats.values():
        totals.update(
            {
                k: v
                for k, v in item.items()
                if k
                in (
                    "inflight",
                    "attempts",
                    "responses",
                    "errors",
                    "input",
                    "output",
                    "cached",
                    "estimate",
                    "charged",
                    "reserved",
                    "committed",
                    "complete_employees",
                    "written_days",
                    "invalidated",
                    "activities",
                    "target",
                    "capacity",
                    "peak",
                )
            }
        )
    sample = read(root / "verified-prefix.json")
    projection = None
    if all(
        sample.get(org, {}).get("committed", 0) > 0
        and sample[org].get("estimated_usd", 0) > 0
        for org in stats
    ):
        projection = {
            "sample": sum(sample[org]["committed"] for org in stats),
            "usd": sum(
                stats[org]["activities"]
                * sample[org]["estimated_usd"]
                / sample[org]["committed"]
                for org in stats
            ),
        }
    return dict(
        updated=now,
        created=settings["created"],
        model=settings["model"],
        backend=settings["backend"],
        effort=settings["reasoning_effort"],
        work_context=settings.get("work_context"),
        cap=read(root / "budget.json").get("usd"),
        why=reason,
        scenes=stats,
        totals=dict(totals),
        projection=projection,
        trend=trend,
        running=any(s["active"] for s in stats.values())
        or (control.get("running", False) and alive(control.get("pid"))),
    )


CSS = """
:root{--ink:#102f37;--muted:#567079;--paper:#f3f6f7;--line:#d9e4e6;--accent:#037d6d;--bad:#a53e26}*{box-sizing:border-box}body{margin:0;color:var(--ink);font:15px/1.55 -apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums;background:var(--paper)}
main{max-width:1210px;padding:28px 30px 50px;margin:auto}nav,header,.between,.hrow,.numbers,footer{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}nav{font-size:13px;color:var(--muted)}.brand{font-size:13px;font-weight:750;letter-spacing:.16em;color:var(--accent);display:flex;align-items:center;gap:10px}.mark{display:flex;gap:3px;align-items:center}.mark i{height:15px;width:5px;background:#108575;border-radius:4px;transform:skew(-18deg)}.mark i:nth-child(2){height:23px}.mark i:last-child{background:#5dbba7}header{padding:18px 0 20px}h1,h2,h3,p{margin:0}h1{font-size:31px;letter-spacing:-.03em}h2{font-size:18px}h3{font-size:19px}.sub,.note,small,footer{color:var(--muted);font-size:13px}header .sub{margin-top:4px}.badge{display:inline-flex;align-items:center;gap:6px;border-radius:22px;padding:5px 11px;font-size:13px;background:#dcf2eb;color:#116955;font-weight:600}.badge:before{content:'';width:7px;height:7px;background:currentColor;border-radius:50%}.bad{background:#ffe7db;color:var(--bad)}.hero{border-radius:18px;color:#f6fffd;background:#113844;padding:23px 29px;margin-bottom:22px}.hero .sub,.hero small{color:#b9d3da}.big{font-size:40px;line-height:1.4;letter-spacing:-.025em;font-weight:650}.big span{font-size:20px;color:#bad4d8;font-weight:400}.pct{color:#7ee1c8;font-size:30px;font-weight:600}.track{height:8px;overflow:hidden;background:#e7eeef;border-radius:9px;margin:11px 0 8px}.track i{display:block;height:100%;background:var(--accent);border-radius:9px}.hero .track{background:#315560;margin:13px 0 10px}.hero .track i{background:#61d5b7}.hero-grid,.cards,.detail,.four{display:grid;gap:16px}.hero-grid{grid-template-columns:1.25fr 1fr;align-items:center;gap:42px}.four{grid-template-columns:1fr 1fr;gap:14px 24px}.hero .four{padding-left:30px;border-left:1px solid #42616b}.four b{display:block;font-size:21px}.cards{grid-template-columns:repeat(3,minmax(0,1fr));margin:12px 0 19px}.box{background:white;border:1px solid var(--line);border-radius:16px;padding:19px 21px;min-width:0}.scene h3{display:flex;gap:10px;align-items:center}.scene h3:before{content:'';background:var(--accent);border-radius:2px;width:5px;height:18px}.step{display:flex;gap:3px;margin:11px 0 15px}.step i{background:#e8eef0;height:15px;flex:1;border-radius:2px}.step i.done{background:var(--accent)}.step i.now{box-shadow:inset 0 0 0 1px var(--accent);background:#fff}.metric{display:flex;align-items:baseline;justify-content:space-between;margin-top:15px}.metric strong{font-size:26px;letter-spacing:-.025em}.metric strong em{font-size:15px;color:var(--muted);font-style:normal;font-weight:450}.metric b{color:var(--accent)}.item{display:flex;justify-content:space-between;align-items:baseline;color:var(--muted);font-size:13px;gap:10px;margin-top:7px}.item strong{color:var(--ink);font-size:14px;font-weight:550}.gridline{margin:14px 0 10px;height:1px;background:var(--line)}.detail{grid-template-columns:1.1fr 1fr;align-items:stretch}.chart{display:flex;align-items:flex-end;gap:4px;height:88px;border-bottom:1px solid var(--line);margin-top:13px;background:repeating-linear-gradient(to top,#fff 0,#fff 28px,#eef3f4 28px,#eef3f4 29px)}.chart i{flex:1;background:#359987;border-radius:3px 3px 0 0}.chart i:last-child{background:#7acdb6}.chart-labels{margin:5px 0 14px}.notice{padding:12px 16px;border:1px solid #ebd9b1;background:#fffaed;color:#785415;border-radius:12px;margin:12px 0;font-size:14px}.money{font-size:27px;font-weight:650}footer{margin-top:15px}a{color:#076b60;text-underline-offset:3px}footer a{margin-right:15px}details{margin-top:14px;color:var(--muted);font-size:13px}summary{cursor:pointer;font-weight:600}details p{margin-top:7px}.dot{color:#819297;padding:0 6px}#stale[hidden]{display:none}
@media(max-width:910px){main{padding:21px 16px}.cards{grid-template-columns:1fr}.hero-grid{grid-template-columns:1fr;gap:18px}.hero .four{border:0;border-top:1px solid #42616b;padding-left:0;padding-top:12px}.detail{grid-template-columns:1fr}.four b{font-size:19px}.hero,.box{padding:18px 17px}.big{font-size:33px}.pct{font-size:22px}h1{font-size:26px}.step i{height:12px}}
"""


def render(data):
    t = data["totals"]
    work_context = escape(data.get("work_context") or "未记录")
    src = data["scenes"]
    when = data["updated"]
    cap = data["cap"]
    reason = data["why"]
    done = all(s["status"] == "completed" for s in src.values())
    failed = any(s["status"] == "failed" for s in src.values())
    draining = any(s["status"] == "draining" for s in src.values())
    status = (
        "已完成"
        if done
        else "已暂停"
        if reason
        else "部分任务中断"
        if failed
        else STATES["draining"]
        if draining
        else "正在生成"
        if data["running"]
        else "等待恢复" if t["attempts"] else "等待启动"
    )
    badge = (
        "badge bad" if failed or reason or not data["running"] and not done else "badge"
    )
    limit = f"${cap:,.2f}" if cap is not None else "无本地上限"
    cards = []
    for org, s in src.items():
        name = NAMES[org]
        d = s["written_days"] // 100
        task = s["committed"]
        total = s["activities"]
        now = f"第 {min(d + 1, 50)} / 50 个工作日"
        if d >= 50:
            now = "50 个工作日已写入"
        clock = ("模拟时间 " + s["clock"]) if s["clock"] else "等待首项提交"
        track = "".join(
            '<i class="' + ("done" if i < d else "now" if i == d else "") + '"></i>'
            for i in range(50)
        )
        style = "badge bad" if s["status"] in ("failed", "paused", "lag") else "badge"
        cards.append(f"""<article class="box scene" style="--accent:{ACCENTS[org]}">
<div class="between"><h3>{name}</h3><span class="{style}">{STATES.get(s["status"], "等待")}</span></div>
<div class="metric"><strong>{task:,}<em> / {total:,} 项</em></strong><b>{fraction(task, total)}</b></div>
{bar(task, total)}
<div class="item"><span>已写入员工日</span><strong>{s["written_days"]:,} / 5,000</strong></div>
<div class="step" title="每格代表一个工作日，实心为已写入，描边为当前工作日">{track}</div>
<div class="between sub"><span>{now}</span><span>{clock}</span></div><div class="gridline"></div>
<div class="item"><span>当前请求并发</span><strong>{s["inflight"]} / {s["capacity"]}</strong></div>
<div class="item"><span>近 60 秒平均并发</span><strong>{s["mean_inflight_60s"]:.2f} / {s["capacity"]}</strong></div>
<div class="item"><span>已复用活动</span><strong>{s["reused_activities"]:,} 项</strong></div>
<div class="item"><span>模型返回 · 请求异常</span><strong>{s["responses"]:,} · {s["errors"]:,}</strong></div>
<div class="item"><span>估算费用</span><strong>${s["estimate"]:,.3f}</strong></div>
<div class="item"><span>最近一次响应</span><strong>{stamp(s["latest"])}</strong></div></article>""")
    trend = data["trend"]
    peak = max(1, *trend)
    columns = "".join(
        f'<i title="{stamp((int(when // 60) - 29 + i) * 60, "%H:%M")} · {v} 次" style="height:{v * 100 / peak:.2f}%"></i>'
        for i, v in enumerate(trend)
    )
    warning = (
        f'<div class="notice">{WHY.get(reason, "批次已暂停")}。已完成活动的检查点保留。</div>'
        if reason
        else ""
    )
    if failed:
        warning += '<div class="notice">有场景中断。保留已核对的检查点，其他场景单独显示。</div>'
    if draining and not reason:
        warning += '<div class="notice">当前活动的网络重试次数已用完。正在等待其他并行活动结束并保存草稿，进程退出前不会启动第二个批次。</div>'
    used = t["charged"] + t["reserved"]
    pct = bar(used, cap) if cap else ""
    estimate = data.get("projection")
    note = ""
    if estimate and not done:
        short = "预计会在全量完成前暂停。" if cap and estimate["usd"] > cap else ""
        note = (
            f'<p class="notice">按首批 {estimate["sample"]:,} 项已核对活动的'
            f"平均费用分别外推，全量约 ${estimate['usd']:,.0f}。{short}"
            "仅作预算参考，后续任务复杂度和缓存命中率会变化。</p>"
        )
    last = stamp(when, "%Y-%m-%d %H:%M:%S")
    refresh = '<meta http-equiv="refresh" content="6">' if not done else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{refresh}<title>{fraction(t["committed"], t["activities"])} · Morpheus 生成进度</title><style>{CSS}</style></head>
<body><main><nav><span class="brand"><span class="mark"><i></i><i></i><i></i></span>MORPHEUS</span><span>{last}　北京时间　·　{"每 6 秒刷新" if not done else "最终记录"}</span></nav>
<header><div><h1>{"三场景" if len(src) == 3 else "互联网"}数据集生成进度</h1><p class="sub">完整人机轨迹　/　{escape(data["model"])} · {escape(data["effort"])}　/　每场景 100 人 × 50 个工作日</p></div><span class="{badge}" id="state">{status}</span></header>
<div id="stale" class="notice" hidden>页面数据已超过 45 秒未更新，请以最后更新时间为准。</div>{warning}
<div class="hero"><div class="hero-grid"><div><div class="sub">按日程顺序核对并写入的活动</div><div class="between"><div class="big">{t["committed"]:,} <span>/ {t["activities"]:,}</span></div><span class="pct">{fraction(t["committed"], t["activities"])}</span></div>
{bar(t["committed"], t["activities"])}<div class="between"><small>剩余 {t["activities"] - t["committed"]:,} 项</small><small>批次已启动 {duration(when - data["created"])}</small></div></div>
<div class="four"><div><small>已写入员工日</small><b>{t["written_days"]:,} / {t["target"]:,}</b></div><div><small>当前请求并发</small><b>{t["inflight"]} / {t["capacity"]}</b></div><div><small>已完成全部活动的员工日</small><b>{t["complete_employees"]:,}</b></div><div><small>累计模型响应</small><b>{t["responses"]:,}</b></div></div></div></div>
<div class="between"><h2>分场景进度</h2><small>每格为全公司 1 个工作日，实心表示已写入</small></div><section class="cards">{"".join(cards)}</section>
<section class="detail"><article class="box"><div class="between"><h2>模型响应</h2><small>最近 30 分钟 · 次 / 分钟</small></div>
<div class="chart">{columns}</div><div class="between chart-labels sub"><span>{stamp((int(when // 60) - 29) * 60, "%H:%M")}</span><span>峰值 {max(trend):,} 次</span><span>当前分钟 {trend[-1]:,} 次</span></div>
<div class="item"><span>累计输入 / 输出 tokens</span><strong>{t["input"]:,} / {t["output"]:,}</strong></div><div class="item"><span>上下文变化后重新生成</span><strong>{t["invalidated"]:,} 项</strong></div></article>
<article class="box"><div class="between"><h2>本轮费用估算</h2><div class="money">${t["estimate"]:,.3f}</div></div>
<div class="item"><span>本地保护额度</span><strong>{limit}</strong></div>{pct}
<div class="item"><span>按未缓存价格计入</span><strong>${t["charged"]:,.3f}</strong></div>
<div class="item"><span>在途请求预留</span><strong>${t["reserved"]:,.3f}</strong></div>
<p class="note" style="margin-top:9px">估算按历史费率计入缓存折扣。保护额度按未缓存成本与在途预留控制，实际扣费以网关账单为准。</p>{note}</article></section>
<details><summary>如何理解活动、员工日和检查点</summary><p>每家公司有一条共享时间线。不同项目可以同时请求模型，结果按日程顺序核对后再提交。出现跨项目状态变化时会丢弃过时结果，再按最新状态生成。</p><p>每个员工日包含多项活动。该员工当天的活动都提交后记为完成，全公司当天的工作结束后，100 个员工日一起写入正式文件。待核对的并发结果没有计入正式进度。</p><p>服务返回版本为 {escape(data["backend"])}。每家公司预排 1,000 个干预日，实际后果另行核验。本页只展示生成进度。</p></details>
<footer><span><a download href="progress.json">下载进度 JSON</a> · 工作环境 {work_context}</span><span>任务启动于 {stamp(data["created"], "%m-%d %H:%M:%S")}</span></footer></main>
<script>if({str(not done and data["running"]).lower()} && Date.now()-{int(when * 1000)}>45000){{document.querySelector('#stale').hidden=false;document.querySelector('#state').textContent='状态待核实';}}</script></body></html>"""


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true")
    mode.add_argument(
        "--serve",
        type=int,
        metavar="PORT",
        help="Serve existing progress files on 127.0.0.1 only",
    )
    a = p.parse_args()
    root = a.root.resolve()
    if a.serve is not None:
        with dashboard_server(root, a.serve) as server:
            print(f"http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
        return
    with (root / "dashboard.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                data = collect(root)
                write(
                    root / "progress.json",
                    json.dumps(data, indent=2, ensure_ascii=False),
                )
                write(root / "progress.html", render(data))
                if not a.watch or not data["running"]:
                    break
            except (sqlite3.Error, OSError, json.JSONDecodeError) as error:
                if not a.watch:
                    raise
                print(type(error).__name__, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
