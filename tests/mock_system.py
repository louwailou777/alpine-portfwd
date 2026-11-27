"""Fail-closed mocks: never run any host command or access outside PF_TEST_ROOT."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(os.environ["PF_TEST_ROOT"]).resolve()


def guarded(value):
    if os.name == "nt" and value.startswith("/") and len(value) > 2 and value[2] == "/":
        value = value[1] + ":" + value[2:]
    path = Path(value).resolve()
    if not path.is_relative_to(ROOT):
        raise RuntimeError("Blocked path outside sandbox: " + str(path))
    return path


def input_text(files):
    if not files:
        return sys.stdin.read()
    return "".join(sys.stdin.read() if name == "-" else
                   guarded(name).read_text(encoding="utf-8") for name in files)


def snapshot_text(state):
    return "".join("# " + key + "\n" + "\n".join(rules) + "\n"
                   for key, rules in state["rules"].items())


def text_command(name, args):
    """Implement only documented text operations; unknown forms fail closed."""
    if name == "grep":
        flags = set()
        while args and args[0].startswith("-") and args[0] != "-":
            option, *args = args
            if option == "--":
                break
            if not set(option[1:]) <= set("FnqvxcE") or option == "-":
                raise RuntimeError("Unsupported grep option: " + option)
            flags.update(option[1:])
        if not args:
            raise RuntimeError("grep requires a pattern")
        pattern, *files = args
        regex = None if "F" in flags else re.compile(pattern)
        count = 0
        for index, line in enumerate(input_text(files).splitlines(), 1):
            if regex is None:
                match = (line == pattern) if "x" in flags else (pattern in line)
            else:
                match = bool(regex.fullmatch(line) if "x" in flags else regex.search(line))
            if "v" in flags:
                match = not match
            if match:
                count += 1
                if "q" in flags:
                    return 0
                if "c" not in flags:
                    print((str(index) + ":" if "n" in flags else "") + line)
        if "c" in flags:
            print(count)
        return 0 if count else 1
    if name == "head":
        count = 10
        if args[:1] == ["-n"] and len(args) >= 2:
            count, args = int(args[1]), args[2:]
        elif args and args[0].startswith("-n"):
            count, args = int(args[0][2:]), args[1:]
        if count < 0 or any(arg.startswith("-") and arg != "-" for arg in args):
            raise RuntimeError("Unsupported head arguments")
        sys.stdout.write("".join(input_text(args).splitlines(keepends=True)[:count]))
        return 0
    if name == "cut":
        delimiter = "\t"
        fields = None
        while args and args[0].startswith("-") and args[0] != "-":
            option, *args = args
            if option[:2] not in ("-d", "-f"):
                raise RuntimeError("Unsupported cut option: " + option)
            if len(option) > 2:
                value = option[2:]
            elif args:
                value, *args = args
            else:
                raise RuntimeError("Missing cut option value")
            if option[:2] == "-d":
                delimiter = value
            else:
                fields = sorted(set(int(n) for n in value.split(",")))
        if len(delimiter) != 1 or not fields or min(fields) < 1:
            raise RuntimeError("Unsupported cut delimiter/fields")
        for line in input_text(args).splitlines():
            parts = line.split(delimiter)
            print(line if delimiter not in line else
                  delimiter.join(parts[n - 1] for n in fields if n <= len(parts)))
        return 0
    if name == "awk":
        # Current configuration reader. Never evaluate arbitrary awk code,
        # execute system(), or silently accept a new unsupported program.
        program = '$1 ~ /^#/ || NF < 3 { next } { print $1, $2, $3 }'
        if not args or " ".join(args[0].split()) != program:
            raise RuntimeError("Unsupported awk program")
        for line in input_text(args[1:]).splitlines():
            fields = line.split()
            if len(fields) >= 3 and not fields[0].startswith("#"):
                print(" ".join(fields[:3]))
        return 0
    raise RuntimeError("Unsupported text command: " + name)


def main():
    name, *args = sys.argv[1:]
    with (ROOT / "commands.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps([name, *args]) + "\n")
    if name in ("grep", "head", "cut", "awk"):
        return text_command(name, args)
    state_path = ROOT / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if name == "id":
        if args != ["-u"]:
            raise RuntimeError("Unsupported id arguments")
        print(state.get("uid", 0))
        return 0
    if name == "readlink":
        if len(args) != 2 or args[0] != "-f":
            raise RuntimeError("Unsupported readlink arguments")
        guarded(args[1])
        print(args[-1])
        return 0
    if name == "sudo":
        # Simulate identity only. Never invoke host sudo, change OS identity,
        # or execute a command selected by the script. Only our fixture is run
        # by the explicitly supplied sh/dash used by the manager/test driver.
        if len(args) < 2 or args[0] != "sh":
            raise RuntimeError("Unsupported sudo arguments")
        target = guarded(args[1])
        if target != ROOT / "download/portfwd.sh":
            raise RuntimeError("sudo target must be the isolated CLI fixture")
        if not state.get("allow_sudo") or state.get("uid") != 1000:
            raise RuntimeError("Unexpected mock sudo escalation")
        shell = Path(os.environ["PF_TEST_SHELL"])
        if shell.stem not in ("sh", "dash") or not shell.is_file():
            raise RuntimeError("Mock sudo requires the configured sh/dash")
        state["uid"] = 0
        state_path.write_text(json.dumps(state), encoding="utf-8")
        return subprocess.run([str(shell), target.as_posix(), *args[2:]],
                              stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                              env=dict(os.environ), cwd=ROOT, timeout=25).returncode
    if name == "iptables":
        table = "filter"
        if args[:1] == ["-t"]:
            table, args = args[1], args[2:]
        op = args[0]
        if table == "nat" and op in ("-L", "-S") and state.get("nat_read_failure"):
            print("SIMULATED: cannot read nat table", file=sys.stderr)
            return 4
        if op == "-L":
            return 0
        chain = args[1]
        rules = state["rules"].setdefault(table + ":" + chain, [])
        if op == "-S":
            print("\n".join(["-P " + chain + " ACCEPT", *rules]))
            return 0
        if op == "-D":
            if state.get("delete_failure") == table + ":" + chain:
                print("SIMULATED: cannot delete rule", file=sys.stderr)
                return 4
            rules.pop(int(args[2]) - 1)
        elif op == "-A" and chain == "PFWD_PROBE":
            rules.append(" ".join(args))
        elif op == "-F" and chain == "PFWD_PROBE":
            rules.clear()
        elif op == "-X" and chain == "PFWD_PROBE":
            del state["rules"][table + ":" + chain]
        elif op != "-N" or chain != "PFWD_PROBE":
            raise RuntimeError("Unexpected iptables operation")
        state_path.write_text(json.dumps(state), encoding="utf-8")
        return 0
    if name == "iptables-save":
        if state.get("snapshot_save_failure"):
            print("# SIMULATED PARTIAL SNAPSHOT")
            print("SIMULATED: snapshot output failed", file=sys.stderr)
            return 1
        sys.stdout.write(snapshot_text(state))
        return 0
    if name in ("openrc-iptables", "netfilter-persistent"):
        if args != ["save"]:
            raise RuntimeError("Only the persistence save operation is allowed")
        relative = ("etc/iptables/rules-save" if name == "openrc-iptables"
                    else "etc/iptables/rules.v4")
        guarded(str(ROOT / relative)).write_text(snapshot_text(state), encoding="utf-8", newline="\n")
        return 0
    if name in ("modprobe", "systemctl", "rc-update"):
        return 0
    if name == "mktemp":
        if len(args) != 1:
            raise RuntimeError("mktemp requires one rooted template")
        template = guarded(args[0])
        if not template.name.endswith("XXXXXX"):
            raise RuntimeError("mktemp requires a six-X template")
        descriptor, path = tempfile.mkstemp(prefix=template.name[:-6], dir=template.parent)
        os.close(descriptor)
        print(Path(path).as_posix())
        return 0
    if name == "rm":
        for arg in args:
            if not arg.startswith("-"):
                guarded(arg).unlink(missing_ok=True)
        return 0
    if name == "mkdir":
        for arg in args:
            if not arg.startswith("-"):
                guarded(arg).mkdir(parents=True, exist_ok=True)
        return 0
    if name == "chmod":
        for arg in args[1:]:
            guarded(arg).chmod(int(args[0], 8))
        return 0
    if name in ("cp", "mv"):
        source, dest = map(guarded, args)
        if name == "cp":
            shutil.copyfile(source, dest)
        else:
            source.replace(dest)
        return 0
    if name == "cat":
        if not args:
            sys.stdout.write(sys.stdin.read())
        else:
            for arg in args:
                sys.stdout.write(guarded(arg).read_text(encoding="utf-8"))
        return 0
    raise RuntimeError("Blocked unimplemented command: " + name)


if __name__ == "__main__":
    # Shell command substitutions see raw bytes; native Windows CRLF would
    # turn the mocked uid into '0\r' and create a false need_root failure.
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")
    try:
        sys.exit(main())
    except Exception as exc:
        # Persist errors even when the real script redirects stderr, so a
        # broken mock can never masquerade as a product regression or green.
        with (ROOT / "mock-errors.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"command": sys.argv[1:], "error": str(exc)}) + "\n")
        print("MOCK BLOCKED: " + str(exc), file=sys.stderr)
        sys.exit(97)
