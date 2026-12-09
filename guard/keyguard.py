"""guard.keyguard — API-key stripping before sandbox/remote/subagent execution.

EH 0.4.2 refinement #1 (hardening series):
  Any command / arguments destined for a sandbox, remote agent or subagent
  passes through `strip_secrets()` first. Every replacement is audited.

Design (from industry practice):
  "API keys are stripped from what it runs."
  - patterns are regex, easily extended
  - replace with a fixed mask, keep length fingerprint in audit only
  - never log the actual secret
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ──────────────────────────── patterns ────────────────────────────
#: ordered; first match wins per-pattern, all patterns applied
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("openai_sk",    re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("deepseek_sk",  re.compile(r"sk-[a-f0-9]{32}")),
    ("zai_key",      re.compile(r"[0-9a-f]{16}\.[A-Za-z0-9]{16}")),
    ("anthropic_sk", re.compile(r"sk-ant-[A-Za-z0-9_-]{30,}")),
    ("bearer",       re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{16,}")),
    ("generic_api",  re.compile(r"(?i)(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|secret)[\s=:\"']+[A-Za-z0-9._-]{12,}")),
    ("aws_ak",       re.compile(r"AKIA[0-9A-Z]{16}")),
    ("feishu_tok",   re.compile(r"(?i)(u-|t-|ou_)[a-z0-9]{20,}")),
    ("private_key",  re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC )?PRIVATE KEY-----")),
]

MASK = "***"

# audit file (append-only JSONL)
_AUDIT_DEFAULT = Path("var/keyguard.jsonl")


@dataclass
class StripReport:
    """What was found and masked in one call."""
    findings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.findings


def _mask_value(match: re.Match) -> str:
    text = match.group(0)
    # keep prefix hints so audit stays readable, hide the body
    if text.startswith(("-----BEGIN", "Bearer ", "bearer ")):
        head = text.split(" ", 1)[0] if " " in text else text[:11]
        return f"{head} {MASK}"
    if "=" in text or ":" in text or "key" in text.lower():
        # key=value form → keep key name, mask value
        parts = re.split(r"([=:\"'])", text, maxsplit=1)
        return f"{parts[0]}{parts[1] if len(parts) > 1 else ''}{MASK}"
    return MASK


def strip_secrets(payload: str, audit_path: str | Path | None = None,
                  source: str = "") -> tuple[str, StripReport]:
    """Strip API keys/secrets from `payload`.

    Returns (clean_payload, report). Findings are appended to the audit
    JSONL (append-only) — never the raw secret.
    """
    report = StripReport()
    clean = payload

    for name, pat in PATTERNS:
        def _sub(m: re.Match, _name: str = name) -> str:
            masked = _mask_value(m)
            report.findings.append({
                "pattern": _name,
                "masked": masked,
                "len": len(m.group(0)),
            })
            return masked
        clean = pat.sub(_sub, clean)

    if report.findings:
        _audit(report, source, audit_path)
    return clean, report


def strip_dict(data: dict[str, Any], source: str = "",
               audit_path: str | Path | None = None) -> tuple[dict[str, Any], StripReport]:
    """Strip secrets in every string value of a dict (tool arguments)."""
    report = StripReport()
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, str):
            clean, rep = strip_secrets(v, audit_path, f"{source}:{k}" if source else k)
            out[k] = clean
            report.findings.extend(rep.findings)
        elif isinstance(v, dict):
            sub, rep = strip_dict(v, source, audit_path)
            out[k] = sub
            report.findings.extend(rep.findings)
        else:
            out[k] = v
    if report.findings:
        _audit(report, source, audit_path)
    return out, report


def _audit(report: StripReport, source: str, audit_path: str | Path | None) -> None:
    import json, time
    path = Path(audit_path) if audit_path else _AUDIT_DEFAULT
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": source,
        "count": len(report.findings),
        "findings": report.findings,
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
