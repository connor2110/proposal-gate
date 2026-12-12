import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_public", ROOT / "scripts" / "check_public.py")
check_public = importlib.util.module_from_spec(_spec)
sys.modules["check_public"] = check_public
_spec.loader.exec_module(check_public)

# Built from parts, so this file itself stays clean.
AT = "@"
EMAIL = "someone" + AT + "example.org"
PRIVATE_IPS = ["192.168." + "1.20", "10." + "0.0.7", "172.16." + "4.1", "100.100." + "1.1"]


def kinds(text, words=()):
    return [f.kind for f in check_public.scan_text("f", text, words)]


def test_flags_emails_private_ips_and_words():
    assert kinds(f"mail {EMAIL} now") == ["email address"]
    for ip in PRIVATE_IPS:
        assert kinds(f"host {ip}") == ["private IPv4 address"], ip
    assert kinds("Acme rules", ["acme"]) == ["private word"]
    assert kinds("ACME-corp", ["Acme"]) == ["private word"]


def test_does_not_flag_ordinary_text():
    assert kinds("version 1.2.3, loopback 127.0.0.1, public 8.8.8.8, bind 0.0.0.0") == []
    assert kinds("strangers and einsteins", ["ran" + "gers", "ste" + "in"]) == []  # whole words only
    assert kinds("python>=3.10 and decorators like @app.get") == []


def test_scan_of_a_git_repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text(".private-words\nignored.txt\n")
    (tmp_path / ".private-words").write_text("# comment\nacme\n")
    (tmp_path / "clean.txt").write_text("nothing here\n")
    (tmp_path / "ignored.txt").write_text(f"{EMAIL}\n")
    assert check_public.main(tmp_path) == 0  # ignored files and the word list itself are skipped
    (tmp_path / "leak.md").write_text("made for ACME\n")
    assert check_public.main(tmp_path) == 1


def test_this_repository_is_clean():
    assert check_public.main(ROOT) == 0
