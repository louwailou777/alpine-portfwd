"""Run the real CLI with a private filesystem and fail-closed command mocks.

No installer is run. Only literal Linux filesystem prefixes in a COPY of the
script are relocated; CLI dispatch and function bodies otherwise stay intact.
PATH contains only our shims. Nothing delegates to host administration tools.
Set PORTFWD_TEST_SHELLS to os.pathsep-separated sh/dash executable paths.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
SCRATCH = REPO / "tests" / ".sandbox"


def posix_path(path):
    value = Path(path).resolve().as_posix()
    if os.name == "nt" and len(value) > 2 and value[1] == ":":
        return "/" + value[0].lower() + value[2:]
    return value


def shells():
    configured = os.environ.get("PORTFWD_TEST_SHELLS")
    if configured:
        result = [Path(p) for p in configured.split(os.pathsep) if p]
    else:
        result = [Path(p) for name in ("sh", "dash")
                  if (p := shutil.which(name))]
    if not result or any(not p.is_file() for p in result):
        raise RuntimeError("Need existing sh and dash; set PORTFWD_TEST_SHELLS")
    if not all(any(p.stem == name for p in result) for name in ("sh", "dash")):
        raise RuntimeError("Both sh and dash are required (no silent skips)")
    return result


class Sandbox:
    def __init__(self, shell):
        SCRATCH.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="cli-", dir=SCRATCH)
        self.root = Path(self.temp.name).resolve()
        self.shell = shell
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("tmp", "home", "etc/systemd/system", "etc/local.d",
                     "etc/sysctl.d", "etc/iptables", "usr/local/sbin"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.state = self.root / "state.json"
        self.log = self.root / "commands.jsonl"
        self.state.write_text(json.dumps({"rules": {
            "nat:PREROUTING": [
                '-A PREROUTING -p tcp --dport 80 -m comment --comment docker -j ACCEPT',
                '-A PREROUTING -p tcp --dport 10888 -m comment --comment portfwd:dnat:tcp:10888:1.2.3.4:443 -j DNAT --to-destination 1.2.3.4:443',
            ],
            "nat:POSTROUTING": [
                '-A POSTROUTING -m comment --comment portfwd:masq:tcp:1.2.3.4:443 -j MASQUERADE',
            ],
            "filter:FORWARD": [
                '-A FORWARD -j DOCKER-USER',
                '-A FORWARD -m comment --comment portfwd:fwd:tcp:10888:1.2.3.4:443 -j ACCEPT',
            ],
            "filter:INPUT": [
                '-A INPUT -j ufw-before-input',
                '-A INPUT -m comment --comment portfwd:open:10888 -j ACCEPT',
            ],
        }}), encoding="utf-8")
        self.script = self.root / "download/portfwd.sh"
        self.script.parent.mkdir()
        source = (REPO / "portfwd.sh").read_text(encoding="utf-8")
        # Relocate every occurrence, including quoted heredoc paths. Never write
        # the original script or rely on elevated host filesystem permissions.
        for prefix in ("/usr/local/sbin", "/etc", "/proc", "/run", "/tmp"):
            source = source.replace(prefix, posix_path(self.root) + prefix)
        self.script.write_text(source, encoding="utf-8", newline="\n")
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC")
                    if k in os.environ}
        self.env.update({
            "PATH": posix_path(self.bin), "HOME": posix_path(self.root / "home"),
            "TMPDIR": posix_path(self.root / "tmp"),
            "TMP": str(self.root / "tmp"), "TEMP": str(self.root / "tmp"),
            "PF_TEST_ROOT": str(self.root), "LC_ALL": "C.UTF-8",
            "PF_TEST_SHELL": self.shell.resolve().as_posix(),
            "PYTHONUTF8": "1", "MSYS_NO_PATHCONV": "1",
        })
        commands = ("id readlink iptables iptables-save modprobe apk apt-get dnf yum"
                    " microdnf opkg sudo su systemctl rc-update netfilter-persistent"
                    " sysctl rm mkdir chmod cp mv cat grep head cut awk sed sort tr"
                    " mktemp date sh").split()
        for command in commands:
            self.add_command(command)
        self.write("etc/portfwd.conf", "10888 1.2.3.4 443\n")
        self.write("etc/portfwd.open", "10888\n")
        self.write("usr/local/sbin/portfwd", source)
        self.write("etc/systemd/system/portfwd.service",
                   "[Unit]\nDescription=portfwd NAT forwarding rules\n"
                   "[Service]\nExecStart=/usr/local/sbin/portfwd boot\n")

    def add_command(self, name, *, relative_path=None):
        path = ((self.root / relative_path) if relative_path is not None
                else self.bin / name).resolve()
        if not path.is_relative_to(self.root):
            raise RuntimeError("Command shim path outside fixture")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Interpreter and mock are explicit: PATH never contains host tools.
        # MSYS_NO_PATHCONV=1 deliberately disables conversion for native Python.
        # Both the executable and its script argument must use native paths.
        text = ("#!/bin/sh\nexec " + shlex.quote(Path(sys.executable).resolve().as_posix()) + " "
                + shlex.quote((REPO / "tests/mock_system.py").as_posix()) + " "
                + shlex.quote(name) + ' "$@"\n')
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        return target

    def run(self, *args, stdin=""):
        return subprocess.run([str(self.shell), posix_path(self.script), *args],
                              input=stdin, encoding="utf-8", errors="replace",
                              capture_output=True, env=self.env, cwd=self.root,
                              timeout=30)

    def calls(self):
        return ([json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
                if self.log.exists() else [])

    def configure(self, **flags):
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state.update(flags)
        self.state.write_text(json.dumps(state), encoding="utf-8")
        if flags.get("iptables_missing"):
            # A genuinely absent command inside our closed PATH, not a stub
            # pretending to be absent while command -v still succeeds.
            (self.bin / "iptables").unlink(missing_ok=True)

    def snapshot(self):
        """Record fixture inventory, bytes, modes and mtimes, excluding logs."""
        result = {}
        for path in sorted(self.root.rglob("*")):
            relative = path.relative_to(self.root).as_posix()
            if relative in ("commands.jsonl", "mock-errors.jsonl"):
                continue
            if path.is_file():
                metadata = path.stat()
                result[relative] = (metadata.st_mode, metadata.st_mtime_ns, path.read_bytes())
            elif path.is_dir():
                result[relative] = ("directory",)
            else:
                raise RuntimeError("Unexpected fixture object: " + relative)
        return result

    def close(self):
        self.temp.cleanup()


class UninstallTests(unittest.TestCase):
    def assert_no_mock_errors(self, box):
        errors = box.root / "mock-errors.jsonl"
        self.assertFalse(errors.exists(),
                         errors.read_text(encoding="utf-8") if errors.exists() else "")

    def test_uninstall_yes_reaches_cleanup(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                original_rules = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((box.root / "etc/portfwd.conf").exists())
                expected = {chain: [rule for rule in rules if "portfwd:" not in rule]
                            for chain, rules in original_rules.items()}
                self.assertEqual(json.loads(box.state.read_text(encoding="utf-8"))["rules"], expected)

    def test_global_yes_survives_mock_sudo(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                box.configure(uid=1000, allow_sudo=True)
                result = box.run("-y", "uninstall")
                self.assert_no_mock_errors(box)
                sudo_calls = [call for call in box.calls() if call[0] == "sudo"]
                self.assertEqual(len(sudo_calls), 1, box.calls())
                self.assertEqual(json.loads(box.state.read_text(encoding="utf-8"))["uid"], 0)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("确定卸载？", result.stdout)
                self.assertFalse((box.root / "etc/portfwd.conf").exists())

    def assert_aborted_without_side_effects(self, args, stdin, diagnostic):
        for shell in shells():
            with self.subTest(shell=str(shell), args=args, stdin=repr(stdin)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                # Exercise cancellation with all important uninstall artifacts
                # present, including shared snapshots that must remain intact.
                for path, content in {
                    "etc/local.d/portfwd.start": "#!/bin/sh\n# portfwd fixture hook\n",
                    "etc/sysctl.d/99-portfwd.conf": "net.ipv4.ip_forward = 1\n",
                    "etc/sysctl.conf": "# shared config\nnet.ipv4.ip_forward = 1\n",
                    "proc/sys/net/ipv4/ip_forward": "1\n",
                    "etc/iptables/rules-save": "# OpenRC snapshot: owned and unrelated rules\n",
                    "etc/iptables/rules.v4": "# netfilter-persistent snapshot: keep exactly\n",
                }.items():
                    box.write(path, content)
                before = box.snapshot()
                result = box.run(*args, stdin=stdin)
                self.assert_no_mock_errors(box)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(diagnostic, result.stderr)
                after = box.snapshot()
                changed = sorted(key for key in before.keys() | after.keys()
                                 if before.get(key) != after.get(key))
                unexpected = [call for call in box.calls()
                              if call[0] not in ("id", "readlink")]
                self.assertFalse(unexpected or changed,
                                 f"Unexpected system calls: {unexpected}; changed fixture paths: {changed}")

    def test_cancel_or_eof_has_no_side_effects(self):
        for stdin in ("n\n", ""):
            self.assert_aborted_without_side_effects(("uninstall",), stdin, "已取消")

    def test_unknown_uninstall_args_have_no_side_effects(self):
        for args in (("uninstall", "--unknown"), ("remove", "--yes", "--unknown")):
            self.assert_aborted_without_side_effects(args, "y\n", "未知卸载参数")

    def assert_partial_rule_failure_still_cleans_owned_files(self, flags, diagnostic):
        for shell in shells():
            with self.subTest(shell=str(shell), flags=flags):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                box.configure(**flags)
                (box.root / "run/systemd/system").mkdir(parents=True)
                box.write("etc/local.d/portfwd.start",
                          "#!/bin/sh\n# 由 portfwd.sh 生成：开机重放 /etc/portfwd.conf 与 /etc/portfwd.open\n"
                          "/usr/local/sbin/portfwd boot\n")
                box.write("etc/sysctl.d/99-portfwd.conf", "net.ipv4.ip_forward = 1\n")
                protected_paths = {
                    "etc/sysctl.conf": "# shared settings\nnet.ipv4.ip_forward = 1\n",
                    "proc/sys/net/ipv4/ip_forward": "1\n",
                    "etc/local.d/unrelated.start": "#!/bin/sh\n# unrelated hook\n",
                    "etc/systemd/system/unrelated.service": "[Unit]\nDescription=unrelated\n",
                    "usr/local/sbin/unrelated": "#!/bin/sh\n# unrelated tool\n",
                }
                for path, content in protected_paths.items():
                    box.write(path, content)
                before = box.snapshot()
                original_rules = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                for path in ("etc/portfwd.conf", "etc/portfwd.open",
                             "etc/systemd/system/portfwd.service",
                             "etc/local.d/portfwd.start", "usr/local/sbin/portfwd",
                             "etc/sysctl.d/99-portfwd.conf"):
                    self.assertFalse((box.root / path).exists(), "Owned file remains: " + path)
                after = box.snapshot()
                for path in protected_paths:
                    self.assertEqual(after.get(path), before[path], "Shared file changed: " + path)
                rules = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                if flags.get("iptables_missing"):
                    self.assertEqual(rules, original_rules)
                else:
                    for chain, original in original_rules.items():
                        unrelated = [rule for rule in original if "portfwd:" not in rule]
                        self.assertEqual([rule for rule in rules[chain] if "portfwd:" not in rule],
                                         unrelated, "Unrelated rules changed: " + chain)
                        if chain.startswith("nat:"):
                            self.assertEqual(rules[chain], original)
                        else:
                            self.assertEqual(rules[chain], unrelated)
                calls = box.calls()
                self.assertIn(["systemctl", "disable", "portfwd.service"], calls)
                self.assertFalse([call for call in calls if call[0] in
                                  ("iptables-save", "openrc-iptables", "netfilter-persistent")], calls)
                forbidden = {"apk", "apt-get", "dnf", "yum", "microdnf", "opkg",
                             "modprobe", "sysctl", "sudo", "su"}
                for call in calls:
                    self.assertNotIn(call[0], forbidden, call)
                    if call[0] == "iptables":
                        self.assertFalse(set(call[1:]) & {"-N", "-A", "-I", "-F", "-X", "-R", "-P"}, call)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertRegex(result.stderr, "残留|未完成|不完整|无法|失败|未清理")
                self.assertNotIn("[OK] 已卸载", result.stdout)

    def test_missing_iptables_reports_partial_cleanup(self):
        self.assert_partial_rule_failure_still_cleans_owned_files(
            {"iptables_missing": True}, "iptables")

    def test_nat_read_failure_reports_partial_cleanup(self):
        self.assert_partial_rule_failure_still_cleans_owned_files(
            {"nat_read_failure": True}, "nat")

    def assert_no_reinstall_or_shared_service_changes(self, box):
        self.assert_no_mock_errors(box)
        for path in ("usr/local/sbin/portfwd", "etc/local.d/portfwd.start",
                     "etc/systemd/system/portfwd.service"):
            self.assertFalse((box.root / path).exists(), path)
        forbidden = {"modprobe", "sysctl", "apk", "apt-get", "dnf", "yum", "microdnf", "opkg"}
        for call in box.calls():
            self.assertNotIn(call[0], forbidden, call)
            if call[0] == "systemctl":
                self.assertNotIn(call[1], ("enable", "start", "restart"), call)
                if call[1] in ("disable", "stop"):
                    self.assertEqual(call[2:], ["portfwd.service"], call)
            if call[0] == "rc-update":
                self.assertNotIn(call[1], ("add", "del", "delete"), call)
            if call[0] == "cp":
                self.assertFalse(call[-1].endswith("/usr/local/sbin/portfwd"), call)

    def test_only_owned_comments_are_removed(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                rules = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                expected = {chain: [rule for rule in entries if "portfwd:" not in rule]
                            for chain, entries in rules.items()}
                unrelated = {
                    "nat:PREROUTING": [
                        '-A PREROUTING -m comment --comment "owner:portfwd:fake" -j ACCEPT',
                        '-A PREROUTING -p tcp --dport 10888 -j DNAT --to-destination 1.2.3.4:443',
                    ],
                    "filter:INPUT": [
                        '-A INPUT -m comment --comment "unrelated portfwd:fake" -j ACCEPT',
                        '-A INPUT -m comment --comment "owner --comment portfwd:fake" -j ACCEPT',
                        r'-A INPUT -m comment --comment "owner \" --comment portfwd:fake" -j ACCEPT',
                        '-A INPUT -j LOG --log-prefix "portfwd:fake"',
                        '-A INPUT -m comment --comment portfwd-other:fake -j ACCEPT',
                    ],
                }
                for chain, entries in unrelated.items():
                    rules[chain].extend(entries)
                    expected[chain].extend(entries)
                rules["filter:INPUT"].append('-A INPUT -m comment --comment "portfwd:ct" -j ACCEPT')
                rules["filter:INPUT"].append("-A INPUT -m comment --comment 'portfwd:ct' -j ACCEPT")
                box.configure(rules=rules)
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(box.state.read_text(encoding="utf-8"))["rules"], expected)

    def test_delete_failure_is_partial_and_does_not_save_residual_rules(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                box.configure(delete_failure="nat:PREROUTING")
                original = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                rules = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                for chain, entries in original.items():
                    expected = entries if chain == "nat:PREROUTING" else [
                        rule for rule in entries if "portfwd:" not in rule]
                    self.assertEqual(rules[chain], expected, chain)
                self.assertFalse((box.root / "etc/portfwd.conf").exists())
                self.assert_no_reinstall_or_shared_service_changes(box)
                self.assertFalse([call for call in box.calls() if call[0] in
                                  ("iptables-save", "openrc-iptables", "netfilter-persistent")])
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("nat/PREROUTING", result.stderr)
                self.assertIn("删除", result.stderr)
                self.assertRegex(result.stderr, "残留|未完成")
                self.assertNotIn("[OK] 已卸载", result.stdout)

    def assert_persistence_refreshed(self, mechanism):
        for shell in shells():
            with self.subTest(shell=str(shell), mechanism=mechanism):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                box.write("etc/local.d/portfwd.start",
                          "#!/bin/sh\n# 由 portfwd.sh 生成：开机重放 /etc/portfwd.conf 与 /etc/portfwd.open\n"
                          "/usr/local/sbin/portfwd boot\n")
                if mechanism == "openrc-iptables":
                    (box.root / "etc/systemd/system/portfwd.service").unlink()
                    (box.root / "run/openrc").mkdir(parents=True)
                    box.add_command("openrc-iptables", relative_path="etc/init.d/iptables")
                    relative = "etc/iptables/rules-save"
                else:
                    (box.root / "run/systemd/system").mkdir(parents=True)
                    relative = "etc/iptables/rules.v4"
                snapshot = box.write(relative, "# stale portfwd: snapshot\n")
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = box.calls()
                self.assertIn([mechanism, "save"], calls)
                last_delete = max(i for i, call in enumerate(calls)
                                  if call[0] == "iptables" and "-D" in call)
                self.assertGreater(calls.index([mechanism, "save"]), last_delete)
                saved = snapshot.read_text(encoding="utf-8")
                self.assertNotIn("portfwd:", saved)
                self.assertIn("ufw-before-input", saved)
                self.assertIn("DOCKER-USER", saved)
                self.assert_no_reinstall_or_shared_service_changes(box)

    def test_openrc_persistence_is_refreshed_without_reinstall(self):
        self.assert_persistence_refreshed("openrc-iptables")

    def test_netfilter_persistence_is_refreshed_without_reinstall(self):
        self.assert_persistence_refreshed("netfilter-persistent")

    def test_snapshot_failure_preserves_previous_snapshot(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                (box.bin / "netfilter-persistent").unlink()  # Isolate raw snapshot saving.
                box.configure(snapshot_save_failure=True)
                relative = "etc/iptables/rules-save"
                box.write(relative, "# intact previous snapshot\n-A INPUT -j ufw-before-input\n")
                before = box.snapshot()[relative]
                result = box.run("uninstall", "-y")
                self.assert_no_mock_errors(box)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stderr, "保存|快照")
                self.assertNotIn("[OK] 已卸载", result.stdout)
                self.assertEqual(box.snapshot().get(relative), before, "Old snapshot was modified on save failure")

    def test_remove_yes_is_idempotent(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = Sandbox(shell)
                self.addCleanup(box.close)
                original = json.loads(box.state.read_text(encoding="utf-8"))["rules"]
                expected = {chain: [rule for rule in entries if "portfwd:" not in rule]
                            for chain, entries in original.items()}
                first = box.run("remove", "--yes")
                self.assert_no_mock_errors(box)
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                snapshot = (box.root / "etc/iptables/rules-save").read_bytes()
                second = box.run("remove", "--yes")
                self.assert_no_mock_errors(box)
                self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
                self.assertEqual(json.loads(box.state.read_text(encoding="utf-8"))["rules"], expected)
                self.assertEqual((box.root / "etc/iptables/rules-save").read_bytes(), snapshot)
                self.assertFalse((box.root / "etc/portfwd.conf").exists())
                self.assert_no_reinstall_or_shared_service_changes(box)


if __name__ == "__main__":
    unittest.main(verbosity=2)
