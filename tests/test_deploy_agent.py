"""deploy-agent.sh verifies the staged token file before replacing the live one."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_deploy_agent_verifies_staged_token_before_moving_it_into_place() -> None:
    text = (ROOT / "scripts" / "deploy" / "deploy-agent.sh").read_text(encoding="utf-8")
    pattern = re.compile(
        r'if ! docker run [^\n]*\\\n\s*sh -c \'test -r "\$1" && \[ "\$\(stat -c %u:%a "\$1"\)" = "0:600" \]\' _ "/token/\$\(basename "\$next"\)"\s*;\s*then\n'
        r"(?P<body>.*?)^\s*fi\n"
        r'\s*mv -f "\$next" "\$file"',
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    assert match is not None, (
        "expected test -r and 0:600 stat check inside an if ! ...; then ... fi block immediately gating mv -f"
    )
    body = match.group("body")
    assert 'rm -f "$next"' in body
    assert "exit 1" in body


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_deploy_agent_rollback_restores_previous_token_before_restarting_old_agent(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir(mode=0o700)
    token_file = secrets_dir / "token"
    token_file.write_text("old-token\n", encoding="utf-8")
    token_file.chmod(0o600)
    seen_on_start = tmp_path / "token-at-start.txt"

    docker = f"""#!/usr/bin/env bash
case "$*" in
  "inspect --type container vramstoker-agent") exit 1 ;;
  "inspect --type container iris-agent") exit 0 ;;
  "inspect iris-agent --format"*) echo "vramstoker"; exit 0 ;;
  "compose "*" up -d "*) exit 1 ;;
  "start iris-agent")
    cat "{token_file}" >"{seen_on_start}"
    exit 0
    ;;
  *) exit 0 ;;
esac
"""
    (bin_dir / "docker").write_text(docker, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)

    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "REPO_DIR": str(ROOT),
        "VRAMSTOKER_TAG": "0.9.0",
        "VRAMSTOKER_AGENT_NODE": "gpu0",
        "VRAMSTOKER_AGENT_TOKEN": "new-token",
        "VRAMSTOKER_AGENT_SECRETS_DIR": str(secrets_dir),
    }
    res = subprocess.run(
        ["bash", str(ROOT / "scripts/deploy/deploy-agent.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 1
    assert seen_on_start.read_text(encoding="utf-8") == "old-token\n"
    assert token_file.read_text(encoding="utf-8") == "old-token\n"
    # Backup temp file must be cleaned up.
    assert [p.name for p in secrets_dir.iterdir()] == ["token"]
