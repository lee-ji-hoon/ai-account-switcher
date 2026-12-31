"""scripts/check-binary.sh 가 CI 가 만들지 않은 실행 파일을 막는지 본다. gh, lipo, codesign 은 가짜다."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FAKE_GH = """#!/bin/sh
echo "$*" >"$FAKES/gh-arguments"
exit "${GH_STATUS:-0}"
"""


class BinaryCheckTests(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        root = Path(temporary_directory.name)
        self.repo = root / "repo"
        self.fakes = root / "fakes"
        self.fakes.mkdir()
        self.write_program(self.fakes / "gh", FAKE_GH)
        self.write_program(self.fakes / "lipo", '#!/bin/sh\necho "${ARCHITECTURES:-x86_64 arm64}"\n')
        self.write_program(self.fakes / "codesign", "#!/bin/sh\nexit 0\n")

        for folder in ("scripts", "cli", "bin", ".claude-plugin"):
            (self.repo / folder).mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/check-binary.sh", self.repo / "scripts/check-binary.sh")
        (self.repo / "cli/main.rs").write_text("v1\n", encoding="utf-8")
        (self.repo / ".claude-plugin/plugin.json").write_text(
            json.dumps({"version": "1.2.3"}), encoding="utf-8"
        )
        self.git("init", "-q")
        self.source_sha = self.commit("source")
        self.put_binary("switchboard 1.2.3")
        self.commit("binary")

    def write_program(self, path, text):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def git(self, *arguments):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        return subprocess.run(
            ["git", "-C", str(self.repo)] + identity + list(arguments),
            check=True, stdout=subprocess.PIPE, text=True,
        ).stdout.strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def put_binary(self, version_line):
        binary = self.repo / "bin/switchboard"
        self.write_program(binary, '#!/bin/sh\ntouch "$FAKES/was-run"\necho "%s"\n' % version_line)
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        (self.repo / "bin/switchboard.sha256").write_text(
            "%s  switchboard\n" % digest, encoding="utf-8"
        )

    def check(self, **environment):
        return subprocess.run(
            ["bash", str(self.repo / "scripts/check-binary.sh")],
            env=dict(
                os.environ,
                PATH="%s:%s" % (self.fakes, os.environ["PATH"]),
                FAKES=str(self.fakes),
                **environment
            ),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def assert_rejected(self, result, reason):
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn(reason, result.stderr)

    def test_binary_built_from_the_last_source_commit_passes(self):
        result = self.check()

        self.assertEqual(0, result.returncode, result.stderr)
        arguments = (self.fakes / "gh-arguments").read_text(encoding="utf-8")
        self.assertIn("--source-digest %s" % self.source_sha, arguments)
        self.assertIn("--source-ref refs/heads/develop", arguments)
        self.assertIn(
            "--signer-workflow lee-ji-hoon/ai-account-switcher/.github/workflows/binary.yml",
            arguments,
        )
        self.assertIn("--deny-self-hosted-runners", arguments)

    def test_binary_without_an_attestation_is_never_run(self):
        self.assert_rejected(self.check(GH_STATUS="1"), "was not built by CI")
        self.assertFalse((self.fakes / "was-run").exists())

    def test_binary_that_differs_from_its_recorded_hash_is_rejected(self):
        with (self.repo / "bin/switchboard").open("a", encoding="utf-8") as binary:
            binary.write("# changed\n")
        self.assert_rejected(self.check(), "recorded SHA-256")

    def test_binary_of_another_version_is_rejected(self):
        self.put_binary("switchboard 1.2.2")
        self.assert_rejected(self.check(), "expected 'switchboard 1.2.3'")

    def test_binary_for_one_architecture_is_rejected(self):
        self.assert_rejected(self.check(ARCHITECTURES="arm64"), "arm64 and x86_64")

    def test_binary_that_lost_its_executable_bit_is_rejected(self):
        (self.repo / "bin/switchboard").chmod(0o644)
        self.assert_rejected(self.check(), "not executable")

    def test_source_change_requires_a_new_build(self):
        (self.repo / "cli/main.rs").write_text("v2\n", encoding="utf-8")
        self.assert_rejected(self.check(), "commit the command line source")

        changed_sha = self.commit("change")
        self.assertEqual(0, self.check().returncode)
        arguments = (self.fakes / "gh-arguments").read_text(encoding="utf-8")
        self.assertIn("--source-digest %s" % changed_sha, arguments)


if __name__ == "__main__":
    unittest.main()
