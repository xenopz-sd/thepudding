"""A fake `docker` for offline Ansible tests: it answers the `docker exec ... bao ...` calls of the consumer roles.

``make_fake_docker(tmp_path)`` writes an executable ``docker`` into ``tmp_path/bin`` and returns a handle with:
* ``env``     the environment to run ansible-playbook with (the fake ``docker`` first on PATH),
* ``store``   the state: KV records by logical path, plus ``_policies``, ``_roles`` and ``_tokens``,
* ``calls``   every call as a dict ``{argv, stdin, token_in_env, token}`` (``token`` is "admin", a token name, or "other"),
* ``seed()``  to preload records, ``deny(prefix)`` to make the admin token get 403 on a path prefix (an old admin policy).

The fake refuses a call whose argv carries a token value, so a task that puts a token on a command line fails the test
(HT-95, AT-SEC03). Logical paths are the ones the tasks use (``secret/<slug>/s3``).

``unmount(name)`` marks an auth method (``approle``) as never enabled, as on a platform where no project got as far as the workload
AppRole: ``delete`` and ``write`` below ``auth/<name>/`` then answer what OpenBao 2.4 answers (404 ``no handler for route``, exit 2,
measured live on the throwaway host 2026-12-15) and ``read`` finds nothing. A delete of an absent object on a mounted path succeeds, as
on the real thing (role, policy, KV metadata, token role).
Supported: ``kv get|put|list|patch``, ``kv metadata get|delete``, ``policy write|read|delete``, ``read``, ``write``, ``delete``,
``token create|lookup|renew|revoke -self``, and ``sh -c <script> ...`` (an in-container script, such as the project KV-tree
purge: it runs under the real ``sh`` with a ``bao`` that calls back into this fake, and ``kv list`` then answers in the table
format with ``/`` on subtrees). A refresh token may only ``write auth/approle/role/<role>/secret-id`` when its policy
allows that path, and ``lookup``, ``renew`` and ``revoke -self`` itself.
"""
from __future__ import annotations
import json
import os
import stat
import sys
from pathlib import Path

TOKEN = "SENTINEL-admin-token-7c1d"

SCRIPT = r'''#!__PYTHON__
import json, os, re, sys
state = os.environ["FAKE_BAO_STATE"]
log = os.environ["FAKE_BAO_LOG"]
admin = os.environ.get("FAKE_BAO_TOKEN", "")
argv = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
store = json.load(open(state))
tokens = store.setdefault("_tokens", {})
caller = os.environ.get("BAO_TOKEN", "")
who = "admin" if caller == admin and admin else (tokens[caller]["name"] if caller in tokens else "other")
entry = {"argv": argv, "stdin": stdin, "token_in_env": bool(caller), "token": who}
with open(log, "a") as handle:
    handle.write(json.dumps(entry) + "\n")
known = [admin] + list(tokens)
if any(t and t in a for t in known for a in argv):
    sys.stderr.write("a token value is on the argv\n")
    sys.exit(97)
def save():
    json.dump(store, open(state, "w"))
def deny():
    sys.stderr.write("Error making API request.\nCode: 403. Errors:\n* permission denied\n")
    sys.exit(2)
if not argv or argv[0] != "exec" or not caller:
    sys.stderr.write("unexpected call or missing BAO_TOKEN in the environment\n")
    sys.exit(98)
i = 1
while i < len(argv) and argv[i].startswith("-"):
    i += 2 if argv[i] == "-e" else 1
only = os.environ.get("FAKE_BAO_ONLY_CONTAINER")
if only and argv[i] != only:
    sys.stderr.write("Error response from daemon: No such container: " + argv[i] + "\n"); sys.exit(1)
rest = [a for a in argv[i + 1:] if not a.startswith("-tls-skip") and not a.startswith("-format")]
if rest[0] == "sh":  # an in-container script (the project KV-tree purge): run it with a `bao` that comes back here
    import subprocess, tempfile
    shim_dir = tempfile.mkdtemp(prefix="fake-bao-shim-")
    shim = os.path.join(shim_dir, "bao")
    with open(shim, "w") as handle:
        handle.write('#!/bin/sh\nFAKE_BAO_TABLE=1 exec "%s" exec -e BAO_TOKEN "%s" bao "$@"\n' % (sys.argv[0], argv[i]))
    os.chmod(shim, 0o755)
    env = {**os.environ, "PATH": shim_dir + os.pathsep + os.environ["PATH"]}
    sys.exit(subprocess.run(argv[i + 1:], env=env).returncode)
assert rest[0] == "bao", rest
cmd = rest[1:]
if who == "other":
    deny()
def denied_for_admin(path):
    return any(path.startswith(p) for p in store.get("_deny", []))
if who != "admin":  # a refresh token: only its own narrow paths
    t = tokens[caller]
    if cmd[:2] == ["token", "lookup"]:
        print(json.dumps({"data": {"policies": [t["policy"]]}})); sys.exit(0)
    if cmd[:2] == ["token", "renew"]:
        t["renewals"] = t.get("renewals", 0) + 1; save(); sys.exit(0)
    if cmd[:3] == ["token", "revoke", "-self"]:
        del tokens[caller]; save(); sys.exit(0)
    target = next((a for a in cmd[1:] if not a.startswith("-")), "")
    if cmd[0] == "write" and target and ('"' + target + '"') in store.get("_policies", {}).get(t["policy"], ""):
        n = store.setdefault("_minted", 0) + 1
        store["_minted"] = n; save()
        if "-field=secret_id" in cmd:
            print(f"SENTINEL-secret-id-{n}")
        else:
            print(json.dumps({"data": {"secret_id": f"SENTINEL-secret-id-{n}"}}))
        sys.exit(0)
    deny()
sub = cmd[0]
if sub == "kv":
    op = cmd[1]
    if op == "metadata":
        mop, path = cmd[2], cmd[3]
        if mop == "get":
            sys.exit(0) if path in store else (sys.stderr.write("No value found at " + path + "\n"), sys.exit(2))
        store.pop(path, None); save(); sys.exit(0)
    if op == "patch":
        flags_free = [a for a in cmd[2:] if not a.startswith("-")]
        path, assignment = flags_free[0], flags_free[1]
        if path not in store:
            sys.stderr.write("No value found at " + path.replace("secret/", "secret/data/", 1) + "\n"); sys.exit(2)
        field = assignment.split("=", 1)[0]
        store[path][field] = stdin.strip(); save(); sys.exit(0)
    path = cmd[2]
    if op == "get":
        if path not in store:
            sys.stderr.write("No value found at " + path + "\n"); sys.exit(2)
        print(json.dumps({"data": {"data": store[path]}})); sys.exit(0)
    if op == "put":
        assert cmd[3] == "-", "values must come through stdin"
        store[path] = json.loads(stdin); save(); sys.exit(0)
    if op == "list":
        prefix = path.rstrip("/") + "/"
        if os.environ.get("FAKE_BAO_TABLE"):  # the table format a script parses: subtrees end in "/"
            keys = sorted({p[len(prefix):].split("/")[0] + ("/" if "/" in p[len(prefix):] else "")
                           for p in store if p.startswith(prefix) and not p.startswith("_")})
            if not keys:
                sys.stderr.write("No value found at " + prefix.replace("secret/", "secret/metadata/", 1) + "\n"); sys.exit(2)
            print("Keys\n----\n" + "\n".join(keys)); sys.exit(0)
        names = sorted({p[len(prefix):].split("/")[0] for p in store if p.startswith(prefix)})
        if not names:
            sys.exit(2)
        print(json.dumps(names)); sys.exit(0)
if sub == "policy":
    op, name = cmd[1], cmd[2]
    if denied_for_admin("sys/policies/acl/" + name):
        deny()
    policies = store.setdefault("_policies", {})
    if op == "write":
        assert cmd[3] == "-", "the policy comes through stdin"
        policies[name] = stdin; save(); sys.exit(0)
    if op == "read":
        sys.exit(0) if name in policies else (sys.stderr.write("No policy named: " + name + "\n"), sys.exit(2))
    if op == "delete":
        policies.pop(name, None); save(); sys.exit(0)
if sub in ("write", "read", "delete"):
    path = cmd[1]
    if denied_for_admin(path):
        deny()
    parts = path.split("/")
    if parts[0] == "auth" and len(parts) > 1 and parts[1] in store.get("_unmounted", []):
        if sub == "read":
            sys.stderr.write("No value found at " + path + "\n"); sys.exit(2)
        sys.stderr.write("Error %s %s: Error making API request.\n\nURL: %s https://127.0.0.1:8200/v1/%s\nCode: 404. Errors:\n\n"
                         "* no handler for route \"%s\". route entry not found.\n"
                         % ("deleting" if sub == "delete" else "writing to", path, "DELETE" if sub == "delete" else "PUT", path, path))
        sys.exit(2)
    roles = store.setdefault("_roles", {})
    if sub == "write":
        roles[path] = dict(a.split("=", 1) for a in cmd[2:] if "=" in a); save(); sys.exit(0)
    if sub == "read":
        sys.exit(0) if path in roles else sys.exit(2)
    roles.pop(path, None); save(); sys.exit(0)
if sub == "token" and cmd[1] == "create":
    role = next(a.split("=", 1)[1] for a in cmd if a.startswith("-role="))
    if denied_for_admin("auth/token/create/" + role):
        deny()
    spec = store.get("_roles", {}).get("auth/token/roles/" + role)
    if spec is None or spec.get("orphan") != "true":
        sys.stderr.write("role not found or not orphan\n"); sys.exit(2)
    n = len(tokens) + 1
    value = f"SENTINEL-refresh-token-{n}"
    tokens[value] = {"name": role, "policy": spec["allowed_policies"], "period": spec.get("token_period")}
    save(); print(value); sys.exit(0)
sys.stderr.write("unsupported: " + " ".join(cmd) + "\n")
sys.exit(99)
'''


class FakeDocker:
    def __init__(self, root: Path):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.state = root / "store.json"
        self.log = root / "calls.jsonl"
        self.state.write_text("{}", encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        script = self.bin / "docker"
        script.write_text(SCRIPT.replace("__PYTHON__", sys.executable), encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    @property
    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_BAO_STATE": str(self.state),
            "FAKE_BAO_LOG": str(self.log),
            "FAKE_BAO_TOKEN": TOKEN,
        }

    @property
    def store(self) -> dict:
        return json.loads(self.state.read_text(encoding="utf-8"))

    def seed(self, records: dict) -> None:
        data = self.store
        data.update(records)
        self.state.write_text(json.dumps(data), encoding="utf-8")

    def unmount(self, name: str) -> None:
        data = self.store
        data.setdefault("_unmounted", []).append(name)
        self.state.write_text(json.dumps(data), encoding="utf-8")
    def deny(self, prefix: str) -> None:
        data = self.store
        data.setdefault("_deny", []).append(prefix)
        self.state.write_text(json.dumps(data), encoding="utf-8")

    @property
    def calls(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line]

    def puts(self) -> list[dict]:
        return [c for c in self.calls if "put" in c["argv"]]


def make_fake_docker(tmp_path: Path) -> FakeDocker:
    return FakeDocker(tmp_path / "fake-docker")
