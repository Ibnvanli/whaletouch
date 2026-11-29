#!/usr/bin/env python3
"""
DSH → AIQuota 状态桥

把 DeepSeek Harness 的会话状态写成 AIQuota 认识的 JSON，
这样 Touch Bar 上就能看到 DSH 在跑还是在等你。

用法:
    python3 dsh_watcher.py            # 常驻，每 3 秒检查一次
    python3 dsh_watcher.py --once     # 只跑一次（调试）
"""
import json, subprocess, sys, os, glob, time, re, hashlib, tempfile

SESS_ROOT = os.path.expanduser("~/.dsh/sessions")
OUT_DIR = os.path.expanduser("~/Library/Application Support/AIQuota/sessions")
POLL_SEC = 5
ACTIVE_WINDOW = 1800          # 30 分钟内动过的会话才算活跃

# ---------- DSH 会话 ----------

def find_sessions():
    """返回 [(path, mtime)]，按 mtime 新到旧"""
    now = time.time()
    rows = []
    for p in glob.glob(os.path.join(SESS_ROOT, "**", "session.v4.jsonl.zstd"), recursive=True):
        try:
            mt = os.path.getmtime(p)
            if abs(now - mt) <= ACTIVE_WINDOW:
                rows.append((p, mt))
        except OSError:
            pass
    rows.sort(key=lambda x: x[1], reverse=True)
    return rows


def find_zstd():
    """launchd 环境的 PATH 很干净，得自己找 zstd"""
    import shutil
    for c in ["/opt/homebrew/bin/zstd", "/usr/local/bin/zstd",
              "/opt/miniconda3/bin/zstd", shutil.which("zstd")]:
        if c and os.path.exists(c):
            return c
    return "zstd"


ZSTD = find_zstd()


## 解压策略
#
# 会话文件压缩后 37MB，压出来 100MB 以上。
# 早先是 capture_output=True 整份读进内存——每 5 秒一次，RSS 爬到 800MB。
# 现在让 zstd 直接写临时文件，只读尾部感兴趣的那一段。

TAIL_BYTES = 400 * 1024      # 尾部读多少字节（够 400 行）
HEAD_BYTES = 200 * 1024      # 头部读多少字节（标题在这边）


def decompress_tail(path, timeout=90):
    """解压到临时文件，只返回尾部一段

    返回 (tail_text, full_text)：
      tail_text  -- 尾部若干字节，用来解析状态
      full_text  -- 只有尾部里找不到标题时才重新回到文件里找
    """
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        with open(tmp, "wb") as out:
            r = subprocess.run([ZSTD, "-dc", path], stdout=out,
                               stderr=subprocess.DEVNULL, timeout=timeout)
        if r.returncode != 0:
            return "", ""

        size = os.path.getsize(tmp)
        with open(tmp, "rb") as f:
            # 尾部：状态都在这儿
            if size > TAIL_BYTES:
                f.seek(size - TAIL_BYTES)
                f.readline()          # 丢掉被截断的半行
            tail = f.read()

            # 头部：标题一般写在会话开头，补一小段
            head = b""
            if size > TAIL_BYTES:
                f.seek(0)
                head = f.read(HEAD_BYTES)

        text = head.decode("utf-8", errors="replace") + tail.decode("utf-8", errors="replace")
        return text, ""
    except Exception as e:
        if os.environ.get("DSH_DEBUG"):
            print(f"[debug] 解压失败: {e}", flush=True)
        return "", ""
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def decompress(path, timeout=90):
    """老接口，保留兼容"""
    text, _ = decompress_tail(path, timeout)
    return text


def parse(text):
    """从 jsonl 提取状态——只扫最后 N 行（整份解析太慢，103MB 十几万行）"""
    st = {
        "title": "", "state": "idle", "turn": 0,
        "last_tool": "", "cwd": "/Users/moalcaswes/Documents/SiQi",
        "last_time": 0,
    }
    lines = text.rstrip().split("\n")
    # 状态只看最近的；标题单独往下找
    recent = lines[-400:]
    for line in recent:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        t = d.get("type")
        tm = d.get("time", 0)
        da = d.get("data") or {}
        if t == "session/title":
            st["title"] = (da.get("title") or "")[:60]
        elif t == "turn/start":
            st["state"] = "running"
            st["turn"] = da.get("turn", 0)
            st["last_time"] = tm
        elif t == "tool/call":
            st["state"] = "running"
            st["last_tool"] = da.get("name", "")
            st["last_time"] = tm
        elif t == "approval/asked":
            st["state"] = "waiting"
            st["last_tool"] = da.get("toolName", "")
            st["last_time"] = tm
        elif t == "turn/end":
            reason = (da.get("reason") or {}).get("kind", "")
            st["state"] = "error" if reason and reason != "completed" else "done"
            st["last_time"] = tm
        elif t == "working-directory/change":
            st["cwd"] = da.get("path") or st["cwd"]

    # 标题只在最近 400 行里找不到时，才往前翻（标题一般写在会话开头）
    if not st["title"]:
        for line in reversed(lines[:-400]):
            if '"session/title"' not in line:
                continue
            try:
                d = json.loads(line)
                st["title"] = (d.get("data") or {}).get("title", "")[:60]
                break
            except Exception:
                continue
    return st


def session_id(path):
    m = re.search(r"session-([0-9a-f-]{36})", path)
    if m:
        return m.group(1)
    return hashlib.md5(path.encode()).hexdigest()[:36]


# ---------- 写 AIQuota ----------

def write_one(path, mt):
    text = decompress(path)
    if not text:
        return None
    st = parse(text)
    if not st["title"]:
        st["title"] = "DSH 会话"

    # 超过 90 秒没动静的 running，视为已经停下（DSH 不会因为空闲就写 turn/end）
    now_ms = int(time.time() * 1000)
    stale = (now_ms - st["last_time"]) > 90_000
    if stale and st["state"] == "running":
        st["state"] = "done"

    sid = session_id(path)
    rec = {
        "agent": "dsh",
        "id": sid,
        "state": st["state"],
        "since": mt,
        "updated": mt,
        "first": mt,
        "title": st["title"],
        "transcript": path,
        "cwd": st["cwd"],
        "bundle": "",
    }
    if st["state"] == "waiting":
        rec["waitReason"] = "question"

    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, f"dsh-{sid}.json")
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, out)
    return rec


def cleanup(keep_ids):
    """删掉已经不活跃的 dsh 会话"""
    if not os.path.isdir(OUT_DIR):
        return
    for f in glob.glob(os.path.join(OUT_DIR, "dsh-*.json")):
        sid = os.path.basename(f)[4:-5]
        if sid not in keep_ids:
            try:
                os.remove(f)
            except OSError:
                pass


def tick():
    rows = find_sessions()
    if os.environ.get("DSH_DEBUG"):
        print(f"[debug] 找到 {len(rows)} 个活跃会话", flush=True)
        for p, m in rows[:3]:
            print(f"[debug]   {p}  mtime={m}", flush=True)
        print(f"[debug] OUT_DIR={OUT_DIR}  exists={os.path.isdir(OUT_DIR)}", flush=True)
    keep = set()
    written = []
    for path, mt in rows[:5]:
        rec = write_one(path, mt)
        if rec:
            keep.add(rec["id"])
            written.append(rec)
    cleanup(keep)
    return written


def main():
    once = "--once" in sys.argv
    if once:
        for r in tick():
            print(f"[{r['state']:8s}] {r['title'][:40]}")
        return
    print(f"DSH → AIQuota 桥已启动（每 {POLL_SEC}s）", flush=True)
    print(f"HOME={os.path.expanduser('~')}", flush=True)
    print(f"ZSTD={ZSTD}", flush=True)
    print(f"输出: {OUT_DIR}", flush=True)
    while True:
        try:
            tick()
        except Exception as e:
            print(f"出错: {e}")
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
