"""consumer-local-mode L2: the read-only Proxmox reader, against the recorded live shape. Offline."""
from __future__ import annotations
import json
from pathlib import Path

import pytest

import proxmox_read as pr

SHAPE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "live-shapes" / "proxmox-read.json").read_text(encoding="utf-8"))
ENV = {"PROXMOX_ENDPOINT": "https://192.0.2.1:8006/api2/json/", "PROXMOX_API_TOKEN": "terraform@pve!t=SENTINEL-secret"}


class FakeApi:
    def __init__(self, shapes=SHAPE, status=200):
        self.calls, self.shapes, self.status = [], shapes, status

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        for key in ("version", "vnets", "guests"):
            if url.endswith(self.shapes[key]["path"]):
                return self.status, {"data": self.shapes[key]["data"]}
        return 404, None


def test_the_three_reads_parse_the_recorded_shapes():
    api = FakeApi()
    reader = pr.ProxmoxRead(ENV, api)
    assert reader.version() == "9.2.5"
    assert reader.vnets() == ["p103", "p20"]
    assert [g.vmid for g in reader.guests()] == [1102, 1103, 103001]
    assert all(url.startswith("https://192.0.2.1:8006/api2/json/") for url, _ in api.calls), "the endpoint is canonicalised once"


def test_only_get_and_the_token_only_in_the_header():
    api = FakeApi()
    pr.ProxmoxRead(ENV, api).guests()
    url, headers = api.calls[0]
    assert headers == {"Authorization": "PVEAPIToken=terraform@pve!t=SENTINEL-secret"} and "SENTINEL" not in url


def test_project_vlans_and_the_guests_of_a_vlan():
    assert pr.project_vlans(["p20", "p99", "p100", "p103", "p254", "p255", "x104"]) == [100, 103, 254]
    guests = pr.ProxmoxRead(ENV, FakeApi()).guests()
    assert [g.vmid for g in pr.guests_on_vlan(guests, 103)] == [103001]
    assert pr.guests_on_vlan(guests, 104) == []


def test_foreign_guests_match_the_slug_as_a_prefix():
    g = pr.Guest
    on = [g(103000, "a", ("proj-e2e-notes-svc01",)), g(103001, "b", ("proj-e2e-notes-workload",)), g(103002, "c", ()),
          g(103003, "d", ("proj-e2e-workload",))]
    assert [x.vmid for x in pr.foreign_guests(on, "e2e-notes")] == [103002, 103003], "untagged is foreign; proj-e2e- is another slug"
    assert pr.foreign_guests([g(1102, "z", ("proj-shared-zitadel-postgres",))], "shared") == []


def test_semicolon_separated_tags_are_split():
    shapes = json.loads(json.dumps(SHAPE))
    shapes["guests"]["data"] = [{"vmid": 105001, "tags": "proj-a-workload;backup"}]
    assert pr.ProxmoxRead(ENV, FakeApi(shapes)).guests()[0].tags == ("proj-a-workload", "backup")


@pytest.mark.parametrize("env", [{"PROXMOX_ENDPOINT": "https://h:8006"}, {"PROXMOX_API_TOKEN": "t"}])
def test_a_missing_token_or_endpoint_is_an_error_without_a_call(env):
    api = FakeApi()
    reader = pr.ProxmoxRead(env, api)
    with pytest.raises(pr.ProxmoxReadError):
        reader.vnets()
    assert api.calls == []


def test_a_refusal_is_an_error_that_does_not_hold_the_token():
    with pytest.raises(pr.ProxmoxReadError) as info:
        pr.ProxmoxRead(ENV, FakeApi(status=401)).vnets()
    assert "401" in str(info.value) and "SENTINEL" not in str(info.value)
