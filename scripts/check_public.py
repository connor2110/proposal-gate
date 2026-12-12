"""Refuse to publish what should stay private.

    python scripts/check_public.py

Fails (exit 1) if any file git would commit (tracked, or untracked and not
ignored) contains an email address, a private or shared-address IPv4 address,
or any word listed in `.private-words`: a local, gitignored file with one word
or phrase per line (# starts a comment). Words match case-insensitively, as
whole words. Run it before every commit; CI runs it too, without the word list.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORDS_FILE = ".private-words"

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
# The carrier-grade NAT block (RFC 6598, a /10), which some VPN overlays use for their hosts.
SHARED = ipaddress.IPv4Network((0x64400000, 10))
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".woff", ".woff2"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}: {self.text}"


def load_words(path: Path) -> list[str]:
    if not path.exists():
        return []
    words = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        word = raw.strip()
        if word and not word.startswith("#"):
            words.append(word)
    return words


def _word_pattern(words: Iterable[str]) -> re.Pattern[str] | None:
    words = sorted(set(words), key=len, reverse=True)
    if not words:
        return None
    alternatives = "|".join(re.escape(w) for w in words)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alternatives})(?![A-Za-z0-9])", re.IGNORECASE)


def _private_ip(text: str) -> bool:
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    if address.is_loopback or address.is_unspecified or str(address).startswith("0."):
        return False
    return address.is_private or address in SHARED


def scan_text(path: str, text: str, words: Iterable[str]) -> list[Finding]:
    findings = []
    word_re = _word_pattern(words)
    for number, line in enumerate(text.splitlines(), 1):
        for match in EMAIL.finditer(line):
            findings.append(Finding(path, number, "email address", match.group(0)))
        for match in IPV4.finditer(line):
            if _private_ip(match.group(1)):
                findings.append(Finding(path, number, "private IPv4 address", match.group(1)))
        if word_re:
            for match in word_re.finditer(line):
                findings.append(Finding(path, number, "private word", match.group(0)))
    return findings


def git_files(root: Path) -> list[str]:
    """Every file git would commit: tracked, plus untracked files not ignored."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         cwd=root, check=True, capture_output=True).stdout
    return sorted({p for p in out.decode("utf-8").split("\0") if p})


def scan(root: Path, files: Iterable[str], words: Iterable[str]) -> list[Finding]:
    words = list(words)
    findings: list[Finding] = []
    for rel in files:
        path = root / rel
        if rel == WORDS_FILE or path.suffix.lower() in SKIP_SUFFIXES or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:4096]:
            continue
        findings.extend(scan_text(rel, data.decode("utf-8", errors="replace"), words))
    return findings


def main(root: Path = ROOT) -> int:
    words = load_words(root / WORDS_FILE)
    files = git_files(root)
    findings = scan(root, files, words)
    for finding in findings:
        print(finding)
    note = f"{len(words)} private word(s)" if words else f"no {WORDS_FILE} file, so no word check"
    if findings:
        print(f"check_public: {len(findings)} finding(s) in {len(files)} file(s) ({note})")
        return 1
    print(f"check_public: clean, {len(files)} file(s) ({note})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
