"""IPv4 domain regressions using the real CLI, parser and rule engine.

Run on Linux with sh and dash. Only the final main invocation is removed from
a private source copy, then the wrapper calls the real main after isolating
administration. Real text tools are allowlisted; PATH never exposes host DNS,
firewall, package, service, or privilege-management commands.

The iptables fixture deliberately records a hostname verbatim instead of
resolving it: the expected RED is a numeric-rule assertion, not a mock error.
No changes to the existing uninstall harness or its mocks are required.
"""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from test_uninstall import REPO, SCRATCH, shells


HOST = "edge.example.test"
IPV4 = "203.0.113.17"
NEXT_IPV4 = "203.0.113.29"


def mapping_rules(remote, local_port="10888"):
    """Exact firewall boundary for one allowed local-port -> remote:443 map."""
    rules = []
    for proto in ("tcp", "udp"):
        destination = remote + ":443"
        forward_tag = f"portfwd:fwd:{proto}:{local_port}:{destination}"
        for table, chain, match, tag, jump in (
            ("nat", "PREROUTING", ["-p", proto, "--dport", local_port],
             f"portfwd:dnat:{proto}:{local_port}:{destination}",
             ["DNAT", "--to-destination", destination]),
            ("nat", "POSTROUTING",
             ["-p", proto, "-d", remote, "--dport", "443"],
             f"portfwd:masq:{proto}:{remote}:443", ["MASQUERADE"]),
            ("filter", "FORWARD",
             ["-d", remote, "-p", proto, "--dport", "443"],
             forward_tag, ["ACCEPT"]),
            ("filter", "FORWARD",
             ["-s", remote, "-p", proto, "--sport", "443"],
             forward_tag, ["ACCEPT"]),
        ):
            body = match + ["-m", "comment", "--comment", tag, "-j"] + jump
            rules.append([table, chain, body])
    return rules


def fixture_tool():
    """Closed, nondelegating DNS/iptables/temp-cleanup shims."""
    root = Path(os.environ["PF_DOMAIN_ROOT"]).resolve()
    if root == SCRATCH.resolve() or not root.is_relative_to(SCRATCH.resolve()):
        raise RuntimeError("Domain fixture must be beneath tests/.sandbox")
    name, *args = sys.argv[2:]
    try:
        with (root / "commands.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps([name, *args]) + "\n")
        if name == "rm":
            if len(args) != 2 or args[0] != "-f":
                raise RuntimeError("Unexpected rm arguments: " + repr(args))
            target = Path(args[1])
            temp_dir = root / "tmp"
            if (not target.is_absolute() or ".." in target.parts
                    or target.parent != temp_dir or temp_dir.resolve() != temp_dir
                    or not stat.S_ISREG(target.lstat().st_mode)):
                raise RuntimeError("rm target is not this instance's regular temp file")
            target.unlink()
            return 0
        if name == "getent":
            if len(args) != 2 or args[0] not in ("ahostsv4", "hosts") or args[1].lower() not in (HOST, "missing.example.test"):
                raise RuntimeError("Unexpected getent arguments: " + repr(args))
            if args[1] == "missing.example.test":
                return 2
            scenario = json.loads((root / "dns.json").read_text(encoding="utf-8"))
            if scenario.get("delay"):
                __import__("time").sleep(scenario["delay"])
            if scenario.get("failure"):
                return 2
            if "output" in scenario:
                sys.stdout.write(scenario["output"])
                return scenario.get("exit", 0)
            for kind in ("STREAM", "DGRAM", "RAW"):
                address = IPV4 if args[1] == HOST else NEXT_IPV4
                print(f"{address} {kind} {args[1]}")
            return 0
        if name == "nslookup":
            if args != [HOST]:
                if args == ["missing.example.test"]:
                    return 1
                raise RuntimeError("Unexpected nslookup arguments: " + repr(args))
            scenario = json.loads((root / "dns.json").read_text(encoding="utf-8"))
            sys.stdout.write(scenario.get("lookup_output", ""))
            return scenario.get("lookup_exit", 0)
        if name != "iptables":
            raise RuntimeError("Unexpected fixture command: " + name)
        if args == ["-S", "FORWARD"]:
            print("-P FORWARD ACCEPT")
            return 0
        if len(args) < 4 or args[0] != "-t":
            raise RuntimeError("Unexpected iptables arguments: " + repr(args))
        _, table, operation, chain, *body = args
        if (table, chain) not in (("nat", "PREROUTING"),
                                  ("nat", "POSTROUTING"),
                                  ("filter", "FORWARD")):
            raise RuntimeError("Unexpected table/chain")
        state_path = root / "rules.json"
        rules = json.loads(state_path.read_text(encoding="utf-8"))
        if operation == "-S" and not body:
            print(f"-P {chain} ACCEPT")
            for saved_table, saved_chain, saved_body in rules:
                if (saved_table, saved_chain) == (table, chain):
                    print(shlex.join(["-A", chain, *saved_body]))
            return 0
        if operation == "-D" and len(body) == 1 and body[0].isdigit():
            selected = [i for i, rule in enumerate(rules) if rule[:2] == [table, chain]]
            position = int(body[0]) - 1
            if not 0 <= position < len(selected):
                return 1
            rules.pop(selected[position])
            state_path.write_text(json.dumps(rules), encoding="utf-8")
            return 0
        allowed = [r for host in (HOST, IPV4, NEXT_IPV4, "missing.example.test")
                   for local in ("10888", "10889") for r in mapping_rules(host, local)]
        # rule_del_plain checks untagged NAT rules before adding tagged ones.
        if operation == "-C":
            allowed += [[t, c, b[:b.index("-m")] + b[b.index("-j"):]]
                        for t, c, b in allowed if t == "nat"]
        candidate = [table, chain, body]
        if operation not in ("-C", "-A") or candidate not in allowed:
            raise RuntimeError("Unexpected iptables arguments: " + repr(args))
        if operation == "-C":
            return 0 if candidate in rules else 1
        rules.append(candidate)
        state_path.write_text(json.dumps(rules), encoding="utf-8")
        return 0
    except Exception as exc:
        with (root / "mock-errors.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(str(exc)) + "\n")
        print("DOMAIN MOCK BLOCKED: " + str(exc), file=sys.stderr)
        return 97


class DomainSandbox:
    def __init__(self, shell):
        SCRATCH.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="domains-", dir=SCRATCH)
        self.root = Path(self.temp.name).resolve()
        self.shell = Path(shell).absolute()
        self.bin = self.root / "bin"
        for directory in (self.bin, self.root / "etc", self.root / "tmp",
                          self.root / "home"):
            directory.mkdir()
        # Discover only these text tools before constructing the closed PATH.
        for name in ("awk", "grep", "head", "cut", "readlink", "sort", "tr", "timeout", "cat", "chmod", "mktemp", "mv", "mkdir"):
            executable = shutil.which(name)
            if not executable:
                raise RuntimeError("Need existing Linux text tool: " + name)
            (self.bin / name).symlink_to(Path(executable).resolve())
        for name in ("getent", "nslookup", "iptables", "rm"):
            shim = self.bin / name
            shim.write_text(
                "#!/bin/sh\nexec " + shlex.quote(Path(sys.executable).resolve().as_posix())
                + " " + shlex.quote(Path(__file__).resolve().as_posix())
                + " --fixture-tool " + name + ' "$@"\n',
                encoding="utf-8", newline="\n")
            shim.chmod(0o755)

        source = (REPO / "portfwd.sh").read_text(encoding="utf-8")
        entry = '\nmain "$@"\n'
        if not source.endswith(entry) or source.count(entry) != 1:
            raise RuntimeError("Cannot safely isolate the final main invocation")
        # Single-pass relocation also works when the checkout is under /tmp.
        source = re.sub(r"/(?:etc|usr|proc|run|tmp)\b",
                        lambda match: self.root.as_posix() + match.group(),
                        source[:-len(entry)] + "\n")
        (self.root / "source.sh").write_text(source, encoding="utf-8", newline="\n")
        self.conf = self.root / "etc/portfwd.conf"
        self.conf.write_text(f"10888 {HOST} 443\n", encoding="utf-8", newline="\n")
        (self.root / "rules.json").write_text("[]", encoding="utf-8")
        (self.root / "dns.json").write_text("{}", encoding="utf-8")
        self.wrapper = self.root / "apply.sh"
        wrapper = r'''
. "$PF_DOMAIN_ROOT/source.sh"
fixture_forbidden() {
    printf '%s\n' "$*" >>"$PF_DOMAIN_ROOT/blocked-admin.log"
    printf 'DOMAIN ADMIN BLOCKED: %s\n' "$*" >&2
    exit 97
}
fixture_no_args() {
    [ "$#" -eq 0 ] || fixture_forbidden unexpected-arguments "$@"
}
escalate_if_needed() {
    case "${1:-}" in apply | boot | test | add | -y | 10888) ;; *) fixture_forbidden escalation "$@" ;; esac
}
need_root() { fixture_no_args "$@"; }
ensure_iptables() { fixture_no_args "$@"; }
enable_forward() { fixture_no_args "$@"; }
probe_comment() { fixture_no_args "$@"; COMMENT_OK=1; }
'''
        for name in ("bootstrap", "pkg_update", "pkg_install", "pkg_ensure",
                     "load_modules", "ensure_tools", "copy_self",
                     "write_boot_hook", "write_systemd_unit", "persist"):
            wrapper += name + '() { fixture_forbidden ' + name + ' "$@"; }\n'
        wrapper += r'''
bootstrap() {
    fixture_no_args "$@"
    [ "${PF_ALLOW_ADD:-}" = 1 ] || fixture_forbidden bootstrap
    COMMENT_OK=1
}
persist() {
    fixture_no_args "$@"
    [ "${PF_ALLOW_ADD:-}" = 1 ] || fixture_forbidden persist
    printf 'persist\n' >>"$PF_DOMAIN_ROOT/persist.log"
}
open_port_now() {
    [ "$#" -eq 1 ] && [ "$1" = 10888 ] || fixture_forbidden open-port "$@"
    printf 'open-port\n' >>"$PF_DOMAIN_ROOT/open-port.log"
}
case "${PF_FUNCTION:-}" in
write_systemd_unit | check_target | resolve_ipv4)
    . "$PF_DOMAIN_ROOT/source.sh"
    "$PF_FUNCTION" "$@"
    ;;
*) main "$@" ;;
esac
'''
        self.wrapper.write_text(wrapper, encoding="utf-8", newline="\n")
        # No inherited PATH, shell startup files, resolver settings, or CONF/IPT.
        self.env = {
            "PATH": self.bin.as_posix(), "HOME": (self.root / "home").as_posix(),
            "TMPDIR": (self.root / "tmp").as_posix(), "LC_ALL": "C",
            "PF_DOMAIN_ROOT": self.root.as_posix(), "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run(self, *args):
        return subprocess.run(
            [str(self.shell), str(self.wrapper), *args], cwd=self.root,
            env=self.env, input="", encoding="utf-8", errors="replace",
            capture_output=True, timeout=20)

    def apply(self):
        return self.run("apply")

    def close(self):
        self.temp.cleanup()


class DomainTests(unittest.TestCase):
    def assert_sandbox_clean(self, box):
        for filename in ("mock-errors.jsonl", "blocked-admin.log"):
            error = box.root / filename
            self.assertFalse(error.exists(), error.read_text() if error.exists() else "")

    def test_systemd_waits_for_network_online_without_ordering_cycle(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                (box.root / "etc/systemd/system").mkdir(parents=True)
                box.env["PF_FUNCTION"] = "write_systemd_unit"
                result = box.run("apply")
                self.assertEqual(result.returncode, 0, result.stderr)
                unit = (box.root / "etc/systemd/system/portfwd.service").read_text()
                self.assertRegex(unit, r"(?m)^After=.*\bnetwork-online\.target\b")
                self.assertRegex(unit, r"(?m)^Wants=.*\bnetwork-online\.target\b")
                self.assertNotIn("Before=network.target", unit)
                self.assert_sandbox_clean(box)

    def test_rejects_malformed_addresses_instead_of_treating_them_as_dns_names(self):
        invalid = ("256.1.1.1", "a.-b.test", "a.b-.test", "a" * 64 + ".test",
                   "https://edge.example.test/path", "edge.example.test/path", "::1",
                   "1.2.3.4\nnot-an-ip", "edge..example.test", "edge.example.test.")
        for shell in shells():
            box = DomainSandbox(shell)
            self.addCleanup(box.close)
            box.env["PF_FUNCTION"] = "check_target"
            for address in invalid:
                with self.subTest(shell=str(shell), address=address):
                    result = box.run(address)
                    self.assertNotEqual(result.returncode, 0, "Malformed address accepted: " + repr(address))
                    self.assert_sandbox_clean(box)

    def test_failed_domain_preserves_all_existing_rules(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text(f"10888 {IPV4} 443\n10889 missing.example.test 443\n", encoding="utf-8")
                state = box.root / "rules.json"
                state.write_text(json.dumps(mapping_rules(IPV4)), encoding="utf-8")
                before = state.read_bytes()
                result = box.apply()
                for filename in ("mock-errors.jsonl", "blocked-admin.log"):
                    error = box.root / filename
                    self.assertFalse(error.exists(), error.read_text() if error.exists() else "")
                self.assertNotEqual(result.returncode, 0, "An unresolvable domain must fail before deleting old rules")
                self.assertEqual(state.read_bytes(), before, "DNS failure must preserve every existing forwarding rule")
                self.assertIn("missing.example.test", result.stderr)

    def test_test_command_checks_installed_ipv4_without_fresh_dns(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                state = box.root / "rules.json"
                state.write_text(json.dumps(mapping_rules(IPV4)), encoding="utf-8")
                (box.root / "dns.json").write_text('{"failure": true}', encoding="utf-8")
                before = state.read_bytes()
                result = box.run("test")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(state.read_bytes(), before)
                calls = [json.loads(line) for line in (box.root / "commands.jsonl").read_text().splitlines()]
                self.assertFalse(any(call[0] in ("getent", "nslookup") for call in calls))
                self.assert_sandbox_clean(box)

    def test_failed_add_keeps_previous_config_and_runtime_rules(self):
        for shell in shells():
            for style in ("flags", "positional"):
                with self.subTest(shell=str(shell), style=style):
                    box = DomainSandbox(shell)
                    self.addCleanup(box.close)
                    box.env["PF_ALLOW_ADD"] = "1"
                    box.conf.write_text(f"10888 {IPV4} 443\n", encoding="utf-8")
                    state = box.root / "rules.json"
                    state.write_text(json.dumps(mapping_rules(IPV4)), encoding="utf-8")
                    before_conf, before_rules = box.conf.read_bytes(), state.read_bytes()
                    args = (["add", "-l", "10888", "-r", "missing.example.test", "-p", "443"]
                            if style == "flags" else ["10888", "missing.example.test", "443"])
                    result = box.run("-y", "--no-probe", *args)
                    self.assert_sandbox_clean(box)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(box.conf.read_bytes(), before_conf, "DNS failure must not save a broken replacement")
                    self.assertEqual(state.read_bytes(), before_rules)
                    self.assertFalse((box.root / "persist.log").exists())

    def test_boot_preflights_dns_before_replaying_open_ports(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text("10888 missing.example.test 443\n", encoding="utf-8")
                (box.root / "etc/portfwd.open").write_text("10888\n", encoding="utf-8")
                result = box.run("boot")
                self.assert_sandbox_clean(box)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((box.root / "open-port.log").exists(), "boot must not open ports before DNS preflight succeeds")

    def test_successful_add_keeps_original_hostname_in_config(self):
        for shell in shells():
            for style in ("flags", "positional"):
                with self.subTest(shell=str(shell), style=style):
                    box = DomainSandbox(shell)
                    self.addCleanup(box.close)
                    box.env["PF_ALLOW_ADD"] = "1"
                    box.conf.write_text("", encoding="utf-8")
                    args = (["add", "-l", "10888", "-r", HOST, "-p", "443"]
                            if style == "flags" else ["10888", HOST, "443"])
                    result = box.run("-y", "--no-probe", *args)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stderr, "", "Successful add must not conceal missing fixture commands")
                    self.assertIn(f"10888 {HOST} 443\n", box.conf.read_text())
                    self.assertEqual(json.loads((box.root / "rules.json").read_text()), mapping_rules(IPV4))
                    self.assertTrue((box.root / "persist.log").exists())
                    self.assert_sandbox_clean(box)

    def test_successful_boot_replays_numeric_rules_and_open_ports(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                (box.root / "etc/portfwd.open").write_text("10888\n", encoding="utf-8")
                result = box.run("boot")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads((box.root / "rules.json").read_text()), mapping_rules(IPV4))
                self.assertTrue((box.root / "open-port.log").exists())
                self.assert_sandbox_clean(box)

    def test_literal_ipv4_needs_neither_dns_tools_nor_timeout(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text(f"10888 {IPV4} 443\n", encoding="utf-8")
                for tool in ("getent", "nslookup", "timeout"):
                    (box.bin / tool).unlink()
                result = box.apply()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads((box.root / "rules.json").read_text()), mapping_rules(IPV4))
                self.assert_sandbox_clean(box)

    def test_new_apply_re_resolves_and_replaces_old_address_without_duplicates(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                self.assertEqual(box.apply().returncode, 0)
                (box.root / "dns.json").write_text(json.dumps({"output": f"{NEXT_IPV4} STREAM {HOST}\n{IPV4} STREAM {HOST}\n"}))
                for _ in range(2):
                    result = box.apply()
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(json.loads((box.root / "rules.json").read_text()), mapping_rules(NEXT_IPV4))
                self.assert_sandbox_clean(box)

    def test_shared_hostname_is_resolved_only_once_per_batch(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text(f"10888 {HOST} 443\n10889 {HOST} 443\n", encoding="utf-8")
                result = box.apply()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = [json.loads(line) for line in (box.root / "commands.jsonl").read_text().splitlines()]
                self.assertEqual([call for call in calls if call[0] in ("getent", "nslookup")], [["getent", "ahostsv4", HOST]])
                expected = mapping_rules(IPV4)
                expected += [r for r in mapping_rules(IPV4, "10889") if r not in expected]
                self.assertEqual(json.loads((box.root / "rules.json").read_text()), expected)
                self.assert_sandbox_clean(box)

    def test_nslookup_fallback_ignores_server_address_and_accepts_busybox_answers(self):
        for shell in shells():
            for answer in (f"Address: {IPV4}\n", f"Address 1: {IPV4} {HOST}\n"):
                with self.subTest(shell=str(shell), answer=answer):
                    box = DomainSandbox(shell)
                    self.addCleanup(box.close)
                    (box.bin / "getent").unlink()
                    output = f"Server: 192.0.2.53\nAddress: 192.0.2.53#53\n\nName: {HOST}\nAddress: 2001:db8::1\n" + answer
                    (box.root / "dns.json").write_text(json.dumps({"lookup_output": output}))
                    result = box.apply()
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(json.loads((box.root / "rules.json").read_text()), mapping_rules(IPV4))
                    self.assert_sandbox_clean(box)

    def test_ipv6_only_server_only_and_malformed_dns_answers_preserve_rules(self):
        for shell in shells():
            for output, lookup in ((f"2001:db8::1 {HOST}\n", ""),
                                   ("999.1.1.1 STREAM x\n", ""),
                                   ("", "Server: 192.0.2.53\nAddress: 192.0.2.53\n")):
                with self.subTest(shell=str(shell), output=output, lookup=lookup):
                    box = DomainSandbox(shell)
                    self.addCleanup(box.close)
                    state = box.root / "rules.json"
                    state.write_text(json.dumps(mapping_rules(IPV4)))
                    before = state.read_bytes()
                    (box.root / "dns.json").write_text(json.dumps({"output": output, "lookup_output": lookup}))
                    result = box.apply()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(state.read_bytes(), before)
                    self.assert_sandbox_clean(box)

    def test_malformed_config_fails_before_deleting_rules(self):
        for shell in shells():
            box = DomainSandbox(shell)
            self.addCleanup(box.close)
            state = box.root / "rules.json"
            state.write_text(json.dumps(mapping_rules(IPV4)))
            before = state.read_bytes()
            for line in (f"10888 {HOST}", f"0 {HOST} 443", f"10888 {HOST} 65536",
                         f"10888 {HOST} 443 extra", "10888 https://example.test/path 443"):
                with self.subTest(shell=str(shell), line=line):
                    box.conf.write_text(line + "\n", encoding="utf-8")
                    result = box.apply()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(state.read_bytes(), before)
                    self.assert_sandbox_clean(box)

    def test_missing_resolver_tools_fails_without_deleting_rules(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                state = box.root / "rules.json"
                state.write_text(json.dumps(mapping_rules(IPV4)))
                before = state.read_bytes()
                for tool in ("getent", "nslookup"):
                    (box.bin / tool).unlink()
                result = box.apply()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(state.read_bytes(), before)
                self.assertIn(HOST, result.stderr)
                self.assert_sandbox_clean(box)

    def test_hostname_cache_keys_are_case_insensitive(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text(f"10888 {HOST} 443\n10889 {HOST.upper()} 443\n", encoding="utf-8")
                original = box.conf.read_bytes()
                result = box.apply()
                self.assert_sandbox_clean(box)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = [json.loads(line) for line in (box.root / "commands.jsonl").read_text().splitlines()]
                self.assertEqual([call for call in calls if call[0] in ("getent", "nslookup")], [["getent", "ahostsv4", HOST]])
                expected = mapping_rules(IPV4)
                expected += [r for r in mapping_rules(IPV4, "10889") if r not in expected]
                self.assertEqual(json.loads((box.root / "rules.json").read_text()), expected)
                self.assertEqual(box.conf.read_bytes(), original)

    def test_test_command_rejects_invalid_config_target_even_with_healthy_old_rules(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                box.conf.write_text("10888 https://edge.example.test/path 443\n", encoding="utf-8")
                state = box.root / "rules.json"
                state.write_text(json.dumps(mapping_rules(IPV4)))
                before = state.read_bytes()
                result = box.run("test")
                self.assert_sandbox_clean(box)
                self.assertNotEqual(result.returncode, 0, "test must not report an invalid configured URL as healthy")
                self.assertEqual(state.read_bytes(), before)

    def test_shell_invocation_preserves_symlink_name(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                holder = DomainSandbox(shell)
                self.addCleanup(holder.close)
                link = holder.root / "tmp/sh"
                link.symlink_to(Path(shell).absolute())
                box = DomainSandbox(link)
                self.addCleanup(box.close)
                self.assertEqual(box.shell, link.absolute(), "Do not dereference argv[0]-sensitive sh/busybox symlinks")
                result = box.apply()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assert_sandbox_clean(box)

    def test_rm_mock_rejects_another_instances_temp_file(self):
        box = DomainSandbox(shells()[0])
        self.addCleanup(box.close)
        other = DomainSandbox(box.shell)
        self.addCleanup(other.close)
        target = other.root / "tmp/keep"
        target.write_text("keep", encoding="utf-8")
        result = subprocess.run(
            [str(box.shell), str(box.bin / "rm"), "-f", str(target)],
            cwd=box.root, env=box.env, capture_output=True,
            encoding="utf-8", errors="replace", timeout=20)
        self.assertEqual(result.returncode, 97, result.stdout + result.stderr)
        self.assertIn("DOMAIN MOCK BLOCKED", result.stderr)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_hung_resolver_is_bounded_and_preserves_existing_rules(self):
        import time
        box = DomainSandbox(shells()[0])
        self.addCleanup(box.close)
        state = box.root / "rules.json"
        state.write_text(json.dumps(mapping_rules(IPV4)))
        before = state.read_bytes()
        (box.root / "dns.json").write_text('{"delay": 30}')
        started = time.monotonic()
        result = box.apply()
        elapsed = time.monotonic() - started
        self.assertNotEqual(result.returncode, 0)
        self.assertLess(elapsed, 16, "A hung resolver must not block apply indefinitely")
        self.assertEqual(state.read_bytes(), before)
        self.assert_sandbox_clean(box)

    def test_apply_hostname_uses_resolved_ipv4_and_preserves_config(self):
        for shell in shells():
            with self.subTest(shell=str(shell)):
                box = DomainSandbox(shell)
                self.addCleanup(box.close)
                original_conf = box.conf.read_bytes()
                result = box.apply()
                for filename in ("mock-errors.jsonl", "blocked-admin.log"):
                    error = box.root / filename
                    self.assertFalse(error.exists(),
                                     error.read_text(encoding="utf-8") if error.exists() else "")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(box.conf.read_bytes(), original_conf,
                                 "apply must preserve the original hostname in portfwd.conf")
                installed = json.loads((box.root / "rules.json").read_text(encoding="utf-8"))
                expected = mapping_rules(IPV4)
                self.assertEqual(installed, expected,
                                 "Missing hostname resolution: all DNAT, MASQUERADE and both "
                                 "FORWARD rules must use the fixture's numeric IPv4")
                calls = [json.loads(line) for line in
                         (box.root / "commands.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertIn(["getent", "ahostsv4", HOST], calls)
                last_add = max(i for i, call in enumerate(calls)
                               if call[:1] == ["iptables"] and call[3:4] == ["-A"])
                verification = [call for call in calls[last_add + 1:]
                                if call[:1] == ["iptables"] and call[3:4] == ["-C"]]
                self.assertEqual(verification,
                                 [["iptables", "-t", t, "-C", c, *b] for t, c, b in expected],
                                 "Post-apply verification must use the same resolved IPv4")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixture-tool"]:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        sys.stderr.reconfigure(encoding="utf-8", newline="\n")
        sys.exit(fixture_tool())
    unittest.main(verbosity=2)
