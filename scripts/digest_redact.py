"""Credential redaction shared by exports and every model request.

Keep credential types and surrounding decisions, never the literal values.
"""
import re

PATTERNS = [
    (re.compile(r'(?<![A-Za-z0-9_])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}'), 'sk-***'),
    (re.compile(r'(?<![A-Za-z0-9_])tp-[A-Za-z0-9_-]{20,}'), 'tp-***'),
    (re.compile(r'(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9_]{20,}'), 'ghp_***'),
    (re.compile(r'(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}'), 'github_pat_***'),
    (re.compile(r'(?<![A-Za-z0-9_])AIza[A-Za-z0-9_-]{30,}'), 'AIza***'),
    (re.compile(r'(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}'), 'AKIA***'),
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'), '[PRIVATE KEY REDACTED]'),
    (re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._-]{16,}'), r'\1***'),
]
ASSIGNMENT = re.compile(r'''(?i)((?:["']?(?:api[_-]?key|anthropic_auth_token|openai_api_key|access_token|refresh_token)["']?)\s*[:=]\s*["']?)([A-Za-z0-9_-]{16,})''')


def redact(text):
    hits = 0
    for pattern, replacement in PATTERNS:
        text, count = pattern.subn(replacement, text)
        hits += count
    def assignment(match):
        nonlocal hits
        value = match.group(2)
        if value.isdigit() or re.fullmatch(r'[A-Z_][A-Z0-9_]+', value):
            return match.group()
        hits += 1
        return match.group(1) + '***'
    return ASSIGNMENT.sub(assignment, text), hits


def clean(value):
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value
