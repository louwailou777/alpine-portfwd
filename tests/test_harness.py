"""Check the harness without requiring a shell or any host utilities."""
from pathlib import Path
import shlex
import subprocess
import sys
import unittest

from test_uninstall import REPO, Sandbox


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(Path(sys.executable))  # This suite never starts a shell.
        self.addCleanup(self.box.close)

    def mock(self, name, *args, stdin=""):
        return subprocess.run(
            [sys.executable, str(REPO / "tests/mock_system.py"), name, *args],
            input=stdin, encoding="utf-8", capture_output=True,
            env=self.box.env, cwd=self.box.root, timeout=10,
        )

    def test_wrapper_uses_native_paths_for_native_python(self):
        command = (self.box.bin / "id").read_text(encoding="utf-8").splitlines()[1]
        tokens = shlex.split(command)
        self.assertEqual(tokens[1], Path(sys.executable).resolve().as_posix())
        self.assertEqual(tokens[2], (REPO / "tests/mock_system.py").as_posix())

    def test_mock_stdout_uses_lf_bytes(self):
        result = subprocess.run(
            [sys.executable, str(REPO / "tests/mock_system.py"), "id", "-u"],
            input=b"", capture_output=True, env=self.box.env,
            cwd=self.box.root, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"0\n")

    def test_mock_error_stderr_uses_lf_bytes(self):
        result = subprocess.run(
            [sys.executable, str(REPO / "tests/mock_system.py"), "id", "--unsupported"],
            input=b"", capture_output=True, env=self.box.env,
            cwd=self.box.root, timeout=10,
        )
        self.assertEqual(result.returncode, 97)
        self.assertIn(b"MOCK BLOCKED:", result.stderr)
        self.assertTrue(result.stderr.endswith(b"\n"))
        self.assertNotIn(b"\r", result.stderr)
        self.assertTrue((self.box.root / "mock-errors.jsonl").exists())

    def test_mock_sudo_blocks_nonfixture_paths_before_any_execution(self):
        self.box.configure(uid=1000, allow_sudo=True)
        original = self.box.state.read_bytes()
        result = self.mock("sudo", "sh", str(self.box.root.parent / "foreign.sh"))
        self.assertEqual(result.returncode, 97)
        self.assertIn("Blocked path outside sandbox", result.stderr)
        self.assertEqual(self.box.state.read_bytes(), original)

    def test_fixture_snapshot_detects_changes_but_ignores_command_log(self):
        before = self.box.snapshot()
        self.box.log.write_text('["id", "-u"]\n', encoding="utf-8")
        self.assertEqual(self.box.snapshot(), before)
        self.box.write("etc/portfwd.conf", "changed mapping\n")
        after = self.box.snapshot()
        changed = sorted(key for key in before.keys() | after.keys()
                         if before.get(key) != after.get(key))
        self.assertEqual(changed, ["etc/portfwd.conf"])

    def test_missing_iptables_flag_hides_only_fixture_command(self):
        self.assertTrue((self.box.bin / "iptables").is_file())
        self.box.configure(iptables_missing=True)
        self.assertFalse((self.box.bin / "iptables").exists())
        self.assertTrue((self.box.bin / "iptables-save").is_file())
        self.assertTrue((self.box.bin / "systemctl").is_file())

    def test_nat_read_failure_leaves_rules_unchanged_and_filter_readable(self):
        self.box.configure(nat_read_failure=True)
        before = self.box.state.read_bytes()
        failed = self.mock("iptables", "-t", "nat", "-S", "PREROUTING")
        self.assertEqual(failed.returncode, 4, failed.stderr)
        self.assertIn("nat", failed.stderr)
        self.assertEqual(self.box.state.read_bytes(), before)
        self.assertFalse((self.box.root / "mock-errors.jsonl").exists())
        available = self.mock("iptables", "-t", "filter", "-S", "INPUT")
        self.assertEqual(available.returncode, 0, available.stderr)
        self.assertIn("ufw-before-input", available.stdout)
        self.assertEqual(self.box.state.read_bytes(), before)

    def test_delete_failure_keeps_mock_rules_intact(self):
        self.box.configure(delete_failure="nat:PREROUTING")
        before = self.box.state.read_bytes()
        result = self.mock("iptables", "-t", "nat", "-D", "PREROUTING", "2")
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("delete", result.stderr)
        self.assertEqual(self.box.state.read_bytes(), before)
        self.assertFalse((self.box.root / "mock-errors.jsonl").exists())

    def test_openrc_save_uses_only_rooted_snapshot(self):
        self.box.add_command("openrc-iptables", relative_path="etc/init.d/iptables")
        self.assertTrue((self.box.root / "etc/init.d/iptables").is_file())
        result = self.mock("openrc-iptables", "save")
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = (self.box.root / "etc/iptables/rules-save").read_text(encoding="utf-8")
        self.assertIn("ufw-before-input", saved)
        self.assertIn("portfwd:dnat:", saved)

    def test_netfilter_save_uses_only_rooted_snapshot(self):
        result = self.mock("netfilter-persistent", "save")
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.box.root / "etc/iptables/rules.v4"
        self.assertTrue(path.is_file())
        saved = path.read_text(encoding="utf-8")
        self.assertIn("ufw-before-input", saved)
        self.assertIn("portfwd:dnat:", saved)

    def test_snapshot_producer_can_fail_after_partial_output(self):
        self.box.configure(snapshot_save_failure=True)
        result = self.mock("iptables-save")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "# SIMULATED PARTIAL SNAPSHOT\n")
        self.assertFalse((self.box.root / "mock-errors.jsonl").exists())

    def test_mktemp_creates_unique_same_directory_files(self):
        template = str(self.box.root / "etc/iptables/.portfwd-uninstall.XXXXXX")
        created = []
        for _ in range(2):
            result = self.mock("mktemp", template)
            self.assertEqual(result.returncode, 0, result.stderr)
            path = Path(result.stdout.strip())
            self.assertEqual(path.parent, self.box.root / "etc/iptables")
            self.assertTrue(path.name.startswith(".portfwd-uninstall."))
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), b"")
            created.append(path)
        self.assertNotEqual(*created)
        created[0].write_bytes(b"complete snapshot\n")
        destination = self.box.write("etc/iptables/rules-save", "old snapshot\n")
        result = self.mock("mv", str(created[0]), str(destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(destination.read_bytes(), b"complete snapshot\n")
        self.assertFalse(created[0].exists())

    def test_mktemp_rejects_outside_root_before_creation(self):
        before = self.box.snapshot()
        result = self.mock("mktemp", str(self.box.root.parent / "outside.XXXXXX"))
        self.assertEqual(result.returncode, 97, result.stderr)
        self.assertIn("Blocked path outside sandbox", result.stderr)
        self.assertEqual(self.box.snapshot(), before)

    def test_grep_selects_and_numbers_matching_rules(self):
        result = self.mock("grep", "^-A", stdin="-P INPUT ACCEPT\n-A INPUT -j ufw\n-A INPUT --comment portfwd:ct -j ACCEPT\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "-A INPUT -j ufw\n-A INPUT --comment portfwd:ct -j ACCEPT\n")
        result = self.mock("grep", "-nF", "portfwd:", stdin=result.stdout)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "2:-A INPUT --comment portfwd:ct -j ACCEPT\n")
        self.assertEqual(self.mock("grep", "portfwd:", stdin="unrelated\n").returncode, 1)

    def test_head_keeps_only_first_line(self):
        result = self.mock("head", "-n", "1", stdin="2:tagged\n4:tagged\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "2:tagged\n")

    def test_cut_extracts_rule_number(self):
        result = self.mock("cut", "-d:", "-f1", stdin="2:-A INPUT --comment portfwd:ct\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "2\n")

    def test_awk_reads_only_rooted_configuration(self):
        conf = self.box.write("etc/portfwd.conf", "# comment\n\n10888 1.2.3.4 443\nincomplete row\n")
        program = '$1 ~ /^#/ || NF < 3 { next } { print $1, $2, $3 }'
        result = self.mock("awk", program, str(conf))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "10888 1.2.3.4 443\n")
        blocked = self.mock("awk", program, str(self.box.root.parent / "outside"))
        self.assertEqual(blocked.returncode, 97)
        self.assertIn("Blocked path outside sandbox", blocked.stderr)
        blocked = self.mock("awk", 'BEGIN { system("anything") }')
        self.assertEqual(blocked.returncode, 97)

    def test_text_pipeline_has_no_filesystem_or_rule_side_effects(self):
        original = self.box.state.read_bytes()
        data = "-P INPUT ACCEPT\n-A INPUT -j ufw\n-A INPUT --comment portfwd:ct -j ACCEPT\n"
        for name, args in (("grep", ["^-A"]), ("grep", ["-nF", "portfwd:"]),
                           ("head", ["-n", "1"]), ("cut", ["-d:", "-f1"])):
            result = self.mock(name, *args, stdin=data)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = result.stdout
        self.assertEqual(data, "2\n")
        self.assertEqual(self.box.state.read_bytes(), original)
        self.assertTrue((self.box.root / "etc/portfwd.conf").exists())
        self.assertEqual(len(self.box.calls()), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
