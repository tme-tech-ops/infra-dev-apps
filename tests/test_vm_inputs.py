"""The VM's extra-disk paths and its drift check, without DAP."""
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import jmespath
import yaml

ROOT = Path(__file__).resolve().parents[1]


def disks_expression(os_disk):
    vm = yaml.safe_load((ROOT / "vm/definitions.yaml").read_text())["node_templates"]["vm"]
    parts = vm["properties"]["vm_config"]["additional_disks"]["jmespath"][0]["concat"]
    return "".join(p if isinstance(p, str) else os_disk for p in parts)


class DiskPathTests(unittest.TestCase):
    expression = disks_expression("/Shared_DataStore")

    def disks(self, disks):
        return jmespath.search(self.expression, [disks])

    def test_empty_missing_and_null_path_use_the_os_disk_store(self):
        for disk in ({"disk": ""}, {}, {"disk": None}):
            with self.subTest(disk=disk):
                self.assertEqual([{"name": "a", "storage": 16, "storage_unit": "GB", "disk": "/Shared_DataStore"}],
                                 self.disks([{"name": "a", "storage": 16, "storage_unit": "GB", **disk}]))

    def test_named_path_is_kept(self):
        # A running deployment keeps the paths it has, so its next update changes nothing.
        disks = [{"name": "a", "disk": "/DataStore0", "storage": 16, "storage_unit": "GB"},
                 {"name": "b", "disk": "/DataStore1", "storage": 1}]
        self.assertEqual(disks, self.disks(disks))

    def test_no_disks(self):
        for disks in ([], None):
            with self.subTest(disks=disks):
                self.assertEqual([], self.disks(disks))

    def test_form_suggests_no_path(self):
        types_ = yaml.safe_load((ROOT / "vm/inputs.yaml").read_text())["data_types"]
        self.assertEqual("", types_["additional_disk"]["properties"]["disk"]["default"])


def drift_check():
    ctx = mock.MagicMock()
    namespace = {"__name__": "under_test"}
    modules = {"dell": types.SimpleNamespace(ctx=ctx), "requests": mock.MagicMock()}
    with mock.patch.dict(sys.modules, modules):
        path = ROOT / "vm/scripts/vm_check_drift.py"
        exec(compile(path.read_text(), str(path), "exec"), namespace)
    return namespace


class DriftCheckTests(unittest.TestCase):
    """A VM with a NAT rule or an extra disk compares equal to what the edge-plugin stored."""

    def test_nat_rule_ports_and_disk_sizes(self):
        canonical = drift_check()["canonical"]
        rule = {"host_ip": "10.0.0.1", "vm_port": "22", "protocol": "TCP", "host_port": "2222", "service_type": "SSH"}
        desired = {"network_settings": [{"name": "VNIC0", "segment_name": "s", "model_type": "VIRTIO",
                                         "port_fwd_rules": [rule]}],
                   "additional_disks": [{"name": "d1", "disk": "/Shared_DataStore", "storage": 16, "storage_unit": "GB"}]}
        stored = json.loads(json.dumps(desired))
        stored["network_settings"][0]["port_fwd_rules"][0].update(vm_port=22, host_port=2222)
        stored["additional_disks"][0] = {"name": "d1", "disk": "/Shared_DataStore", "storage": 16 * 2**30}
        self.assertEqual(canonical(desired), canonical(stored))

    def test_a_real_change_is_seen(self):
        canonical = drift_check()["canonical"]
        a = {"resource_constraints": {"cpu": 2, "memory": "4GB"}}
        b = {"resource_constraints": {"cpu": 4, "memory": "4GB"}}
        self.assertNotEqual(canonical(a), canonical(b))


class PlaybookTests(unittest.TestCase):
    def test_every_playbook_looks_up_the_proxy_first(self):
        for path in sorted((ROOT / "iot_factory/playbooks").glob("*.yaml")):
            if path.name in ("resolve_proxy.yaml", "update_stack.yaml"):
                continue
            with self.subTest(playbook=path.name):
                plays = yaml.safe_load(path.read_text())
                self.assertEqual("resolve_proxy.yaml", plays[0].get("ansible.builtin.import_playbook"))

    def test_inventories_carry_the_lookup(self):
        for path in ("iot_factory/ddpc_vm/definitions.yaml", "iot_factory/ddpc_layered/definitions.yaml"):
            with self.subTest(path=path):
                text = (ROOT / path).read_text()
                self.assertIn("proxy_lookup:", text)
                self.assertIn("target_id: { get_attribute: [SELF, proxy_target_id] }", text)


if __name__ == "__main__":
    unittest.main()
