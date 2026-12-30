#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · 微信双通道免依赖消息推送模块 (notifier.py)
支持两种零门槛推送路径：
A. 本机直推：从系统环境变量或本机私有 local_config.json (已加入 .gitignore 绝不上传) 读取任一微信凭证秒级直推：
   1. PUSHPLUS_TOKEN      -> PushPlus 个人微信直推 (https://www.pushplus.plus)
   2. SERVERCHAN_KEY      -> Server酱 个人微信直推 (https://sct.ftqq.com)
   3. WECHAT_WEBHOOK_URL  -> 企业微信群机器人 Webhook
   4. WXPUSHER_APP_TOKEN + WXPUSHER_UID -> WxPusher 个人微信直推
B. 云端 Secret 零配置桥接：若本机未填写 Token，自动写入 latest_notification.json；
   本机守护进程 git push 后 5 秒内自动触发 GitHub Actions 读取仓库已配好的 Secrets 完成微信推送！
"""

import argparse
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request
from typing import Dict, List

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CONFIG_PATH = os.path.join(BASE_DIR, "local_config.json")
RELAY_OUTBOX_PATH = os.path.join(BASE_DIR, "latest_notification.json")


def _load_local_cfg() -> Dict[str, str]:
    if not os.path.exists(LOCAL_CONFIG_PATH):
        return {}
    try:
        with open(LOCAL_CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {str(k): str(v).strip() for k, v in raw.items() if v}
    except Exception:
        return {}


def _get_cred(key: str, local_cfg: Dict[str, str]) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    return local_cfg.get(key, "").strip()


def _post_json(url: str, payload: Dict, timeout: int = 15) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "NekoCapital-Bot/3.5"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _post_form(url: str, form_dict: Dict, timeout: int = 15) -> str:
    data = urllib.parse.urlencode(form_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8", "User-Agent": "NekoCapital-Bot/3.5"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _chunk_text_utf8(text: str, max_bytes: int = 3800) -> List[str]:
    lines = text.splitlines(keepends=True)
    chunks, cur, cur_len = [], [], 0
    for ln in lines:
        b_len = len(ln.encode("utf-8"))
        if cur and (cur_len + b_len > max_bytes):
            chunks.append("".join(cur))
            cur, cur_len = [ln], b_len
        else:
            cur.append(ln)
            cur_len += b_len
    if cur:
        chunks.append("".join(cur))
    return chunks or [text]


def send_wechat_notification(title: str, markdown_body: str, allow_cloud_relay: bool = True) -> Dict[str, str]:
    results: Dict[str, str] = {}
    local_cfg = _load_local_cfg()

    # 0. 同步写入 GitHub Actions Web 摘要面板
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write(f"## {title}\n\n{markdown_body}\n\n---\n")
            results["github_summary"] = "ok"
        except Exception as e:
            results["github_summary"] = f"err: {e}"

    # 1. PushPlus 个人微信直推
    pushplus_token = _get_cred("PUSHPLUS_TOKEN", local_cfg)
    if pushplus_token:
        try:
            resp = _post_json(
                "https://www.pushplus.plus/send",
                {
                    "token": pushplus_token,
                    "title": title[:95],
                    "content": markdown_body,
                    "template": "markdown",
                },
            )
            results["pushplus"] = resp[:200]
        except Exception as e:
            results["pushplus"] = f"err: {e}"

    # 2. Server酱 (Turbo) 个人微信直推
    sc_key = _get_cred("SERVERCHAN_KEY", local_cfg)
    if sc_key:
        try:
            resp = _post_form(
                f"https://sctapi.ftqq.com/{sc_key}.send",
                {
                    "title": title[:95],
                    "desp": markdown_body,
                },
            )
            results["serverchan"] = resp[:200]
        except Exception as e:
            results["serverchan"] = f"err: {e}"

    # 3. 企业微信群机器人 Webhook
    wecom_url = _get_cred("WECHAT_WEBHOOK_URL", local_cfg)
    if wecom_url:
        try:
            full_md = f"### {title}\n{markdown_body}"
            parts = _chunk_text_utf8(full_md, 3800)
            res_list = []
            for idx, part in enumerate(parts):
                prefix = f"*({idx+1}/{len(parts)})*\n" if len(parts) > 1 else ""
                r = _post_json(
                    wecom_url,
                    {"msgtype": "markdown", "markdown": {"content": prefix + part}},
                )
                res_list.append(r[:80])
            results["wechat_webhook"] = " | ".join(res_list)
        except Exception as e:
            results["wechat_webhook"] = f"err: {e}"

    # 4. WxPusher 个人微信直推
    wxp_token = _get_cred("WXPUSHER_APP_TOKEN", local_cfg)
    wxp_uid = _get_cred("WXPUSHER_UID", local_cfg)
    if wxp_token and wxp_uid:
        try:
            resp = _post_json(
                "https://wxpusher.zjiecode.com/api/send/message",
                {
                    "appToken": wxp_token,
                    "content": f"# {title}\n\n{markdown_body}",
                    "summary": title[:95],
                    "contentType": 3,
                    "uids": [u.strip() for u in wxp_uid.split(",") if u.strip()],
                },
            )
            results["wxpusher"] = resp[:200]
        except Exception as e:
            results["wxpusher"] = f"err: {e}"

    sent_direct = any(k in results for k in ("pushplus", "serverchan", "wechat_webhook", "wxpusher"))
    in_gh_actions = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"

    # 若本机未配凭证且不在 GitHub 容器内，自动写入云桥接信箱 latest_notification.json，随 git push 触发云端 Secret 推送微信
    if (not sent_direct) and (not in_gh_actions) and allow_cloud_relay:
        now_bj = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")
        relay_payload = {
            "notify_id": f"NEKO-{int(datetime.datetime.now().timestamp() * 1000)}",
            "created_at": now_bj,
            "title": title,
            "markdown_body": markdown_body,
            "sent_locally": False,
        }
        try:
            with open(RELAY_OUTBOX_PATH, "w", encoding="utf-8") as rf:
                json.dump(relay_payload, rf, indent=2, ensure_ascii=False)
            results["cloud_relay_queued"] = relay_payload["notify_id"]
        except Exception as e:
            results["cloud_relay_err"] = str(e)
    elif not sent_direct:
        results["notice"] = "未检测到微信环境变量 (PUSHPLUS_TOKEN / SERVERCHAN_KEY / WECHAT_WEBHOOK_URL / WXPUSHER_APP_TOKEN)。"

    return results


def deliver_relay_outbox() -> None:
    if not os.path.exists(RELAY_OUTBOX_PATH):
        print("[RELAY] latest_notification.json 不存在，跳过。")
        return
    with open(RELAY_OUTBOX_PATH, "r", encoding="utf-8") as rf:
        payload = json.load(rf)
    if payload.get("sent_locally"):
        print("[RELAY] 本机已直推微信，跳过云端重复推送。")
        return
    title = payload.get("title", "🐱 猫粮守护一号实盘通知")
    body = payload.get("markdown_body", "")
    res = send_wechat_notification(title, body, allow_cloud_relay=False)
    print("[RELAY_DELIVERED]", json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NekoCapital WeChat Notifier & Cloud Secret Relay")
    parser.add_argument("--deliver-relay", action="store_true", help="Deliver latest_notification.json via GitHub Secrets")
    args = parser.parse_args()
    if args.deliver_relay:
        deliver_relay_outbox()
