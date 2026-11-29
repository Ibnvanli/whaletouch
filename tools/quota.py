#!/usr/bin/env python3
"""DeepSeek 余额 + 峰谷状态，从 DSH 的本地账本读取"""
import json, os, time
from datetime import datetime, timezone, timedelta

USAGE_FILE = os.path.expanduser("~/.dsh/.dshw-usage.json")

# 峰时：北京时间 9-12, 14-18（工作日）
PEAK_HOURS = [(9, 12), (14, 18)]

# 2026 年法定节假日（放假日期，全天谷价）
HOLIDAYS_2026 = {
    "2026-01-01", "2026-01-02", "2026-01-03",
    "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
    "2026-02-20", "2026-02-21", "2026-02-22", "2026-02-23",
    "2026-04-04", "2026-04-05", "2026-04-06",
    "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
    "2026-06-19", "2026-06-20", "2026-06-21",
    "2026-09-25", "2026-09-26", "2026-09-27",
    "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04",
    "2026-10-05", "2026-10-06", "2026-10-07",
}

BJ = timezone(timedelta(hours=8))


def now_bj():
    return datetime.now(BJ)


def is_peak(dt=None):
    """是否处于峰时"""
    dt = dt or now_bj()
    # 周末全天谷价
    if dt.weekday() >= 5:
        return False
    # 法定节假日全天谷价
    if dt.strftime("%Y-%m-%d") in HOLIDAYS_2026:
        return False
    h = dt.hour
    for s, e in PEAK_HOURS:
        if s <= h < e:
            return True
    return False


def next_switch(dt=None):
    """距离下一个峰谷切换还有多久（分钟）"""
    dt = dt or now_bj()
    for step in range(0, 60 * 24 * 3):
        t = dt + timedelta(minutes=step)
        if is_peak(t) != is_peak(dt):
            return step
    return None


def read_usage():
    """读 DSH 的账本"""
    try:
        d = json.load(open(USAGE_FILE, encoding="utf-8"))
    except Exception:
        return None

    today = now_bj().strftime("%Y-%m-%d")
    day_start = d.get("dayStart")
    last_bal = d.get("lastBalance")
    today_use = d.get("todayUsage", 0)

    # 账本的 date 字段可能是旧日期，以 dayStart 为准
    if day_start is None:
        return None

    balance = day_start - today_use if day_start and today_use else last_bal
    return {
        "balance": round(balance, 4) if balance else None,
        "today": round(today_use, 4),
        "dayStart": round(day_start, 4) if day_start else None,
        "currency": d.get("lastCurrency") or "CNY",
        "date": d.get("date"),
    }


def status():
    u = read_usage() or {}
    peak = is_peak()
    mins = next_switch()
    return {
        "balance": u.get("balance"),
        "today": u.get("today"),
        "peak": peak,
        "nextSwitchMin": mins,
        "currency": u.get("currency", "CNY"),
    }


if __name__ == "__main__":
    s = status()
    bj = now_bj()
    print(f"现在      {bj.strftime('%Y-%m-%d %H:%M')} 周{'一二三四五六日'[bj.weekday()]}")
    print(f"时段      {'⚡ 峰时' if s['peak'] else '🌙 谷时'}")
    if s["nextSwitchMin"] is not None:
        m = s["nextSwitchMin"]
        print(f"下次切换  {m // 60}h{m % 60}m 后")
    print(f"余额      ¥{s['balance']}" if s["balance"] else "余额      —")
    print(f"今日已用  ¥{s['today']}")
