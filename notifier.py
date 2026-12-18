#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🐱 猫粮守护一号 · 微信全通道免依赖消息推送模块 (notifier.py)
零第三方依赖，纯 Python 标准库实现，自动识别环境变量中的任一微信推送凭证：
1. PUSHPLUS_TOKEN      -> PushPlus 个人微信直推 (https://www.pushplus.plus 微信扫码即取，支持富文本 Markdown)
2. SERVERCHAN_KEY      -> Server酱 个人微信直推 (https://sct.ftqq.com 微信扫码即取 SendKey)
3. WECHAT_WEBHOOK_URL  -> 企业微信群机器人 Webhook (可在个人微信「我的企业」直接免装 App 接收通知)
4. WXPUSHER_APP_TOKEN + WXPUSHER_UID -> WxPusher 个人微信直推
同时自动写入 GitHub Actions 运行摘要页 ($GITHUB_STEP_SUMMARY)。
"""

import json
import os
import sys
import urllib.parse
import urllib.request
from typing import Dict, List

sys.stdout.reconfigure(encoding="utf-8")


def _post_json(url: str, payload: Dict, timeout: int = 15) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "NekoCapital-Bot/2.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _post_form(url: str, form_dict: Dict, timeout: int = 15) -> str:
    data = urllib.parse.urlencode(form_dict).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8", "User-Agent": "NekoCapital-Bot/2.0"},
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


def send_wechat_notification(title: str, markdown_body: str) -> Dict[str, str]:
    results: Dict[str, str] = {}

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
    pushplus_token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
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
    sc_key = os.environ.get("SERVERCHAN_KEY", "").strip()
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

    # 3. 企业微信群机器人 Webhook (自动按 3800 字节分段防截断)
    wecom_url = os.environ.get("WECHAT_WEBHOOK_URL", "").strip()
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
    wxp_token = os.environ.get("WXPUSHER_APP_TOKEN", "").strip()
    wxp_uid = os.environ.get("WXPUSHER_UID", "").strip()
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

    if not any(k in results for k in ("pushplus", "serverchan", "wechat_webhook", "wxpusher")):
        results["notice"] = "未检测到微信环境变量 (PUSHPLUS_TOKEN / SERVERCHAN_KEY / WECHAT_WEBHOOK_URL / WXPUSHER_APP_TOKEN)，仅输出控制台与 GitHub 摘要。"

    return results
