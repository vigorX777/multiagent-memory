#!/usr/bin/env python3
"""Extract role-preserving text from a selected DSH session.

Runtime injections, reasoning and tools are
excluded; eligible user and assistant messages retain their full text.
"""
import json, re, shutil, subprocess

ZSTD = shutil.which("zstd", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin") or "zstd"
from digest_redact import redact as redact_credentials


def redact(text):
    return redact_credentials(text)[0]


def is_injected(text):
    head = text.lstrip()[:400]
    return (head.startswith("<system-reminder>")
            or head.startswith("Current runtime context")
            or head.startswith("Time sampled while")
            or "The following workspace instructions may be relevant" in head
            or "<available_skills>" in head)


def read_records(path):
    p = subprocess.run([ZSTD, "-dc", path], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("DSH 会话解压失败，未导出空正文")
    out = []
    for line in p.stdout.decode("utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(json.loads(line))
    return out


def extract(path):
    recs = read_records(path)
    meta = {}
    msgs = []  # (role, text)
    for r in recs:
        t = r.get("type")
        if t == "session":
            meta = dict(r)
        elif t == "session/title":
            d = r.get("data") or {}
            if d.get("title"):
                meta["title"] = d["title"]
        elif t == "user/message":
            d = r.get("data") or {}
            src = (d.get("source") or {}).get("kind")
            if src != "user":
                continue
            for c in (d.get("content") or []):
                if c.get("type") != "text":
                    continue
                txt = (c.get("text") or "").strip()
                if not txt or is_injected(txt):
                    continue
                msgs.append(("user", txt))
        elif t == "assistant/message":
            d = r.get("data") or {}
            m = d.get("message") or {}
            for c in (m.get("content") or []):
                if c.get("type") != "text":
                    continue
                txt = (c.get("text") or "").strip()
                if txt:
                    msgs.append(("assistant", txt))
    # 合并同角色相邻
    merged = []
    for role, txt in msgs:
        if merged and merged[-1][0] == role:
            merged[-1] = (role, merged[-1][1] + "\n\n" + txt)
        else:
            merged.append((role, txt))
    return meta, merged


def build_text(merged):
    parts, total = [], 0
    for role, txt in merged:
        block = f"【{role}】{txt}"
        total += len(block) + 1
        parts.append(block)
    body = "\n\n".join(parts)
    return body
