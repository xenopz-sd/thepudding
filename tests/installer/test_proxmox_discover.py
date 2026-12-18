"""quick-start-simplification Q2: `cluster_env_wizard.py --discover` (QS-WIZ-01 to 07). Offline: a fake runner answers ssh, ssh-copy-id,
pvesh, pveam and ip from the shapes recorded read-only on the throwaway cluster."""
from __future__ import annotations
import io
import json
import os
from pathlib import Path

import pytest

import cluster_env
import cluster_env_wizard as wiz
import proxmox_discover as pd

SHAPE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "live-shapes" / "proxmox-discover.json").read_text(encoding="utf-8"))
HOST = "192.0.2.10"


class FakeHost:
    """The workstation's commands against one Proxmox host. ``key_installed`` flips when ssh-copy-id gets the right password."""

    def __init__(self, key_installed=True, password="SENTINEL-root-pw", templates=None, download_ok=True):
        self.key_installed, self.password, self.download_ok = key_installed, password, download_ok
        self.templates = SHAPE["vztmpl_content"] if templates is None else templates
        self.calls: list[tuple[list[str], dict | None]] = []

    def __call__(self, argv, env=None):
        argv = list(argv)
        self.calls.append((argv, None if env is None else dict(env)))
        if argv[0] == "ip":
            return 0, json.dumps(SHAPE["route_get"])
        if argv[0] == "ssh-copy-id":
            helper = env["SSH_ASKPASS"]
            assert env["SSH_ASKPASS_REQUIRE"] == "force" and Path(helper).is_file()
            if env.get("PUDDING_ASKPASS_VALUE") == self.password:
                self.key_installed = True
                return 0, ""
            return 1, ""
        assert argv[0] == "ssh"
        if not self.key_installed:
            return 255, ""
        command = argv[-1]
        if command == "true":
            return 0, ""
        if command == pd.PREREQUISITE_CHECK:  # host-prerequisites: both present on the recorded host
            return 0, "sudo=ok\narping=iputils\n"
        if command.startswith("pvesh get /cluster/status"):
            return 0, json.dumps(SHAPE["cluster_status"])
        if command.startswith("pvesh get /nodes/node1/storage --"):
            return 0, json.dumps(SHAPE["storage"])
        if "/content --content vztmpl" in command:
            return 0, json.dumps(self.templates)
        if command.startswith("pvesh get /nodes/node1/aplinfo"):
            return 0, json.dumps(SHAPE["aplinfo"])
        if command.startswith("pveam download"):
            return (0, "") if self.download_ok else (1, "")
        raise AssertionError(command)

    def commands(self):
        return [a[-1] for a, _ in self.calls if a[0] == "ssh"]


@pytest.fixture()
def home(tmp_path):
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "id_ed25519.pub").write_text("ssh-ed25519 AAAA test\n")
    (ssh / "id_ed25519").write_text("PRIVATE\n")
    return tmp_path


def run(home, fake, env_file=None, **kw):
    out = io.StringIO()
    env_file = env_file or home / "cluster.dev.env"
    values = pd.discover(host=HOST, domain="lab.example.test", env_file=env_file, runner=fake, ssh_dir=home / ".ssh", out=out,
                         ask_password=kw.pop("ask_password", lambda _p: pytest.fail("no password needed")), **kw)
    return values, env_file, out.getvalue()


def test_the_choosers_pick_from_the_recorded_shapes():
    assert pd.choose_node(SHAPE["cluster_status"], HOST) == "node1"
    assert pd.choose_datastore(SHAPE["storage"]) == "local-lvm"
    assert pd.choose_template_storage(SHAPE["storage"]) == "local"
    assert pd.choose_template(SHAPE["vztmpl_content"]) == "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst", "not the docker-host one"
    assert pd.newest_default(SHAPE["aplinfo"]) == "debian-12-standard_12.12-1_amd64.tar.zst"
    assert pd.admin_source_cidr(SHAPE["route_get"]) == "192.0.2.219/32"


def test_newer_versions_win_and_zfs_is_preferred():
    content = [{"volid": "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"}, {"volid": "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst"}]
    assert pd.choose_template(content).endswith("12.12-1_amd64.tar.zst")
    storage = SHAPE["storage"] + [{"storage": "local-zfs", "content": "images,rootdir", "active": 1, "enabled": 1}]
    assert pd.choose_datastore(storage) == "local-zfs"


def test_a_complete_local_mode_file_without_questions(home):  # QS-WIZ-01, 03, 05, 06
    fake = FakeHost()
    values, path, text = run(home, fake)
    env = cluster_env.load_env_file(str(path))
    assert env["PROXMOX_ENDPOINT"] == f"https://{HOST}:8006" and env["PROXMOX_NODE_NAME"] == "node1"
    assert env["PROXMOX_LXC_TEMPLATE"] == "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst"
    assert env["REGISTRATION_MODE"] == "local" and env["PLATFORM_ENVIRONMENT"] == "dev" and env["ADMIN_SOURCE_CIDR"] == "192.0.2.219/32"
    assert env["PROXMOX_SSH_PUBLIC_KEY_FILE"].endswith("id_ed25519.pub") and "PROXMOX_API_TOKEN" not in env
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert not any("pveam download" in c for c in fake.commands())
    ssh_argv = next(a for a, _ in fake.calls if a[0] == "ssh")
    assert "BatchMode=yes" in ssh_argv and ssh_argv[ssh_argv.index("-i") + 1].endswith("id_ed25519"), "the private key, not the .pub"
    cluster_env.validate({**env, "PROXMOX_API_TOKEN": "minted-later"})


def test_the_password_is_used_once_through_askpass_only(home):  # QS-WIZ-02
    fake = FakeHost(key_installed=False)
    asked = []
    values, path, text = run(home, fake, ask_password=lambda p: asked.append(p) or "SENTINEL-root-pw")
    assert len(asked) == 1 and values["PROXMOX_NODE_NAME"] == "node1"
    for argv, env in fake.calls:
        assert "SENTINEL" not in " ".join(argv)
    assert "SENTINEL" not in path.read_text() and "SENTINEL" not in text
    copy = next(env for argv, env in fake.calls if argv[0] == "ssh-copy-id")
    assert not Path(copy["SSH_ASKPASS"]).exists(), "the helper is removed after use"


def test_a_wrong_password_stops_with_the_manual_command(home):
    fake = FakeHost(key_installed=False)
    with pytest.raises(pd.DiscoverError) as info:
        run(home, fake, ask_password=lambda _p: "wrong")
    assert info.value.command.startswith("ssh-copy-id -i ") and not (home / "cluster.dev.env").exists()


def test_the_default_template_is_downloaded_when_none_is_there(home):  # QS-WIZ-04
    fake = FakeHost(templates=[{"volid": "local:vztmpl/debian-12-docker-host.tar.zst"}])
    values, _, text = run(home, fake)
    assert "pveam download local debian-12-standard_12.12-1_amd64.tar.zst" in fake.commands()
    assert values["PROXMOX_LXC_TEMPLATE"] == "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst" and "Downloading" in text


def test_the_download_can_be_refused(home):  # QS-WIZ-04
    fake = FakeHost(templates=[])
    with pytest.raises(pd.DiscoverError) as info:
        run(home, fake, download=False)
    assert "pveam download local debian-12-standard_12.12-1_amd64.tar.zst" in info.value.command
    assert not any("pveam download" in c for c in fake.commands())


def test_every_other_key_in_the_file_is_kept(home):  # QS-WIZ-06
    path = home / "cluster.dev.env"
    path.write_text("# my notes\nPROXMOX_API_TOKEN=terraform@pve!t=keep\nOPENBAO_ADMIN_TOKEN=keep2\nPROXMOX_NODE_NAME=old\n")
    run(home, FakeHost(), env_file=path)
    text = path.read_text()
    assert "# my notes" in text and "PROXMOX_API_TOKEN=terraform@pve!t=keep" in text and "OPENBAO_ADMIN_TOKEN=keep2" in text
    assert "PROXMOX_NODE_NAME=node1" in text and "PROXMOX_NODE_NAME=old" not in text and text.count("PROXMOX_NODE_NAME=") == 1


def test_the_ssh_key_choice(home):  # QS-WIZ-05
    ssh = home / ".ssh"
    assert pd.choose_ssh_key(None, ssh).endswith("id_ed25519.pub")
    (ssh / "id_ed25519.pub").unlink()
    (ssh / "a.pub").write_text("x")
    (ssh / "b.pub").write_text("y")
    with pytest.raises(pd.DiscoverError, match="--ssh-key"):
        pd.choose_ssh_key(None, ssh)
    assert pd.choose_ssh_key(str(ssh / "b.pub"), ssh).endswith("b.pub")


def test_the_cli_needs_host_and_domain_and_keeps_the_interactive_mode(monkeypatch, tmp_path):  # QS-WIZ-07
    with pytest.raises(SystemExit):
        wiz.main(["--discover", "--env-file", str(tmp_path / "x.env")])
    called = []
    monkeypatch.setattr(wiz, "run_wizard", lambda f: called.append(f) or 0)
    assert wiz.main(["--env-file", str(tmp_path / "y.env")]) == 0 and called == [str(tmp_path / "y.env")]
