"""Strip common secret patterns from text before it is stored (CLAUDE.md rule 8).

Used for window titles now; Phase 4 reuses it for shell history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

REDACTED = "[REDACTED]"

# (pattern, replacement). Order matters: specific token formats first.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # JSON Web Tokens
    (re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}"), REDACTED),
    # Provider API keys: OpenAI/Anthropic, GitHub, Slack, AWS access key ids
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    # Authorization: Bearer <token>
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9\-._~+/]{8,}=*"), rf"\1 {REDACTED}"),
    # URL query parameters that carry secrets
    (
        re.compile(
            r"(?i)([?&](?:access_token|refresh_token|id_token|token|api_?key|key|password|"
            r"secret|sig|signature|code)=)[^&#\s]+"
        ),
        rf"\1{REDACTED}",
    ),
    # Basic-auth credentials inside URLs: scheme://user:secret@host
    (re.compile(r"(://[^/\s:@]+):[^@\s/]+@"), rf"\1:{REDACTED}@"),
    # Variables named like secrets: GITHUB_TOKEN=..., $env:API_KEY = "...", set DB_PASSWORD=...
    (
        re.compile(
            r"(?i)(\b[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|"
            r"PRIVATE_?KEY)[A-Z0-9_]*\s*=\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        rf"\1{REDACTED}",
    ),
    # PowerShell: ConvertTo-SecureString (before the option rule, which would
    # otherwise take the parenthesis as -Password's value) "plain" -AsPlainText
    (
        re.compile(
            r"(?i)(ConvertTo-SecureString\s+(?:-String\s+)?)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        rf"\1{REDACTED}",
    ),
    # Command-line options carrying secrets: --password x, -Password x, --token=x
    (
        re.compile(
            r"(?i)((?:^|\s)--?(?:password|passwd|pwd|token|secret|api[-_]?key|access[-_]?key|"
            r"client[-_]?secret|auth[-_]?token)(?:=|\s+))(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        rf"\1{REDACTED}",
    ),
    # key=value / key: value assignments
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|client_secret|token|api[_-]?key|"
            r"access[_-]?key|private[_-]?key)(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        rf"\1\2{REDACTED}",
    ),
]


def redact(text: str | None) -> str | None:
    if not text:
        return text
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# ---------- URLs (browser tabs) ----------

_WEB_SCHEMES = {"http", "https"}
_MAX_PATH_CHARS = 512
# A path segment that looks like an opaque secret (reset links, signed paths):
# long, URL-safe, and mixing letters and digits.
_SECRETISH_SEGMENT = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9_\-=.~]{24,}$")


@dataclass(frozen=True)
class SafeUrl:
    url: str  # scheme://host[:port]/path, never a query, fragment or credentials
    domain: str  # host without a leading "www.", or "" for non-web schemes


def _redact_path(path: str) -> str:
    segments = [
        REDACTED if _SECRETISH_SEGMENT.match(seg) else seg for seg in path.split("/")
    ]
    cleaned = redact("/".join(segments)) or ""
    return cleaned[:_MAX_PATH_CHARS]


def redact_url(raw: str | None) -> SafeUrl | None:
    """Reduce a tab URL to what's safe to store.

    - http(s): scheme, host, port and path. The query string and fragment are
      dropped (that's where tokens, codes and search terms live). user:pass@ is
      dropped. Secret-looking path segments are replaced.
    - Anything else (file:, chrome:, data:, ...): only the scheme, plus the host
      for browser pages like chrome://settings. Local file paths are never kept.
    """
    if not raw:
        return None
    try:
        parts = urlsplit(raw.strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme in _WEB_SCHEMES and host:
        netloc = f"{host}:{port}" if port else host
        domain = host.removeprefix("www.")
        return SafeUrl(f"{scheme}://{netloc}{_redact_path(parts.path or '/')}", domain)
    if not scheme:
        return None
    if scheme == "file" or not host:
        return SafeUrl(f"{scheme}:", "")
    return SafeUrl(f"{scheme}://{host}", "")
