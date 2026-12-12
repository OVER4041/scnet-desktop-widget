"""Read-only SSH support: path/job-id checks, bounded transport and here-doc parsing."""
import asyncio
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest

from scnet_widget import backend
from scnet_widget.backend import Bridge, _heredocs, job_id, remote_path
from scnet_widget.config import BridgeError, Cluster, Settings
from scnet_widget.transport import SSH, Result


class FakeSSH:
    def __init__(self, results=None):
        self.results = list(results or [Result("ok\n", "", 0)])
        self.calls = []

    async def run(self, cluster, script, **kwargs):
        self.calls.append((cluster, script, kwargs))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class LocalProcessSSH(SSH):
    def arguments(self, cluster, script):
        return [sys.executable, "-c", script]


class BackendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.settings = Settings(
            local_root=self.root, state_dir=self.root / "state",
            clusters={"scnet": Cluster("scnet", "test-host")},
            max_output_bytes=1024,
        )

    def test_package_has_no_job_changing_interface(self):
        for name in ("submit_job", "cancel_job", "write_file", "upload_file", "run_command"):
            self.assertFalse(hasattr(Bridge, name), name)
        source = Path(backend.__file__).read_text("utf8")
        self.assertNotIn("sbatch", source)
        self.assertNotIn("scancel", source)

    async def test_ssh_error_is_not_misreported_as_success(self):
        bridge = Bridge(self.settings, FakeSSH([Result("", "Permission denied", 255)]))
        with self.assertRaisesRegex(BridgeError, "key expiry"):
            await bridge.run("scnet", "squeue --me\n")

    def test_invalid_paths_and_job_ids_are_rejected(self):
        for path in ["../private", "/etc/passwd", "~/.ssh/key", "bad\nname", r"folder\file", ""]:
            with self.subTest(path=path), self.assertRaises(BridgeError):
                remote_path(path)
        for identifier in ["1; rm -rf /", "-1", "ALL", "", "1_2;id"]:
            with self.subTest(identifier=identifier), self.assertRaises(BridgeError):
                job_id(identifier)

    def test_shell_metacharacters_are_accepted_as_filename_data(self):
        value = "dir/file ' $literal; data.txt"
        self.assertEqual(remote_path(value), value)
        self.assertEqual(job_id("123_4"), "123_4")

    async def test_bounded_stdout_and_stderr_are_drained(self):
        transport = LocalProcessSSH(self.settings)
        result = await transport.run(self.settings.clusters["scnet"],
            "import sys; sys.stdout.write('x'*200000); sys.stderr.write('e'*200000)")
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(len(result.stderr), 1024)
        self.assertTrue(result.truncated)
        self.assertEqual(result.returncode, 0)

    async def test_streaming_limit(self):
        limited = replace(self.settings, max_transfer_bytes=100)
        with self.assertRaisesRegex(BridgeError, "exceeded"):
            await LocalProcessSSH(limited).run(
                limited.clusters["scnet"],
                "import sys; sys.stdout.buffer.write(b'x'*1000)",
                output_path=self.root / "too-large",
            )

    async def test_timeout_terminates_local_ssh_process(self):
        with self.assertRaisesRegex(BridgeError, "may still have completed"):
            await LocalProcessSSH(self.settings).run(
                self.settings.clusters["scnet"],
                "import time; time.sleep(10)",
                timeout=0.2,
            )

    def test_invalid_configuration_is_rejected(self):
        path = self.root / "config.toml"
        path.write_text('[clusters.scnet]\nssh_host = "-oProxyCommand=bad"\n', encoding="utf-8")
        with self.assertRaisesRegex(BridgeError, "concrete alias"):
            Settings.load(path)


class HeredocTests(unittest.TestCase):
    """Log discovery skips here-doc bodies when following redirects in job scripts."""

    def test_quoted_and_tab_stripped_delimiters(self):
        self.assertEqual(_heredocs("python3 - <<'PY'"), [("PY", False)])
        self.assertEqual(_heredocs('cat <<"DATA" > out'), [("DATA", False)])
        self.assertEqual(_heredocs("cat <<-FIRST <<'SECOND'"), [("FIRST", True), ("SECOND", False)])

    def test_quoted_operator_here_string_and_comment_are_not_heredocs(self):
        for line in ['printf "%s" "<<DATA"', 'cat <<< "payload"', 'echo hello # <<DATA']:
            with self.subTest(line=line):
                self.assertEqual(_heredocs(line), [])


if __name__ == "__main__":
    unittest.main()
