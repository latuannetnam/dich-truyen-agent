from __future__ import annotations

from tools.check_privacy_hygiene import ROOT, is_forbidden_path, scan_repo, scan_text


def test_repo_privacy_hygiene_passes() -> None:
    assert scan_repo(ROOT) == []


def test_scan_text_detects_personal_paths_cloud_ids_emails_and_secrets() -> None:
    sample = "\n".join(
        [
            "bin=C:\\Us" + "ers\\alice\\.local\\llama-server.exe",
            "home=/ho" + "me/alice/.config/tool",
            "uri=file:/" + "//D:/alice/repo/README.md",
            "billing=0123AB-" + "4567CD-89EF01",
            "email=alice.dev@" + "gmail.com",
            "gh=ghp_" + "a" * 36,
            "gapi=AIza" + "B" * 35,
            "sk=sk-proj-" + "c" * 24,
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        ]
    )
    findings = scan_text(sample, source="sample.md", include_host_env=False)
    labels = {item.split("[", 1)[1].split("]", 1)[0] for item in findings}
    assert "windows_user_path" in labels
    assert "unix_home_path" in labels
    assert "file_drive_uri" in labels
    assert "gcp_billing_account_id" in labels
    assert "personal_email" in labels
    assert "github_classic_token" in labels
    assert "google_api_key" in labels
    assert "cloud_llm_api_key" in labels
    assert "private_key_block" in labels


def test_scan_text_allows_portable_placeholders_and_safe_examples() -> None:
    safe = "\n".join(
        [
            r"bin=%USERPROFILE%\.local\llama-server\bin\llama-server.exe",
            r"example=C:\Users\<user>\.local\tool.exe",
            r"calibre=C:\Program Files\Calibre2\ebook-convert.exe",
            "email=user@example.com",
            "noreply=12345+dev@users.noreply.github.com",
            "ci=/home/runner/work/repo",
            "fake_test_key=Bearer sk-secret1234567890123456",
        ]
    )
    assert scan_text(safe, source="safe.md", include_host_env=False) == []


def test_forbidden_sensitive_filenames() -> None:
    assert is_forbidden_path(".env") is True
    assert is_forbidden_path(".env.local") is True
    assert is_forbidden_path(".env.example") is False
    assert is_forbidden_path("gcp-service-account.json") is True
    assert is_forbidden_path("secrets/client-credentials.json") is True
    assert is_forbidden_path("certs/id_rsa.pem") is True
    assert is_forbidden_path("src/app.py") is False


def test_githooks_invoke_privacy_hygiene_scanner() -> None:
    pre_commit = (ROOT / ".githooks" / "pre-commit").read_text(encoding="utf-8")
    pre_push = (ROOT / ".githooks" / "pre-push").read_text(encoding="utf-8")
    assert "tools/check_privacy_hygiene.py --staged" in pre_commit
    assert "tools/check_privacy_hygiene.py --commit-range" in pre_push
