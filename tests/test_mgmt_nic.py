"""keep_mgmt_nic.py and would_lose_mgmt_nic (vm_check_drift.py), without DAP."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "vm/scripts"
NIC = [{"vmInterface": {"name": "MGMT-VNIC"}}, {"vmInterface": {"name": "VNIC0"}}]


def load(name, package):
    """The script's namespace, with the DAP modules replaced."""
    ctx = mock.MagicMock()
    ctx.instance.runtime_properties = {}
    inputs = {}
    modules = {package: types.SimpleNamespace(ctx=ctx),
               package + ".state": types.SimpleNamespace(ctx_parameters=inputs),
               "requests": mock.MagicMock()}
    namespace = {"__name__": "under_test"}
    with mock.patch.dict(sys.modules, modules):
        exec(compile((SCRIPTS / name).read_text(), name, "exec"), namespace)
    return namespace, ctx, inputs


class KeepMgmtNicTests(unittest.TestCase):
    def setUp(self):
        self.script, self.ctx, self.inputs = load("keep_mgmt_nic.py", "nativeedge")
        self.script["time"] = mock.MagicMock(time=mock.MagicMock(return_value=0))
        self.inputs.update(vm_id="vm", deployment_id="dep", cloud_init_finished="yes")
        self.ctx.workflow_id = "install"
        self.record = {"extra": {"cluster_id": "c", "processors": 2, "tap_interfaces": NIC}}
        self.script["get"] = lambda kind, _id: self.record if kind == "vms" else {"status": "Completed"}
        self.patch = self.script["requests"].patch

    def test_sends_the_vcpus_the_vm_has(self):
        self.script["main"]()
        self.assertEqual(self.patch.call_args.kwargs["json"],
                         {"id": "dep", "resource_constraints": {"cpu": 2}})
        self.assertTrue(self.ctx.instance.runtime_properties["mgmt_nic_kept"])

    def test_only_at_install(self):
        for workflow in ("update", "heal", "execute_operation"):
            self.ctx.workflow_id = workflow
            self.script["main"]()
        self.patch.assert_not_called()

    def test_not_for_a_vm_that_cannot_move(self):
        self.record["extra"]["cluster_id"] = None
        self.script["main"]()
        self.patch.assert_not_called()

    def test_never_interrupts_cloud_init(self):
        self.inputs["cloud_init_finished"] = "no"
        self.script["main"]()
        self.patch.assert_not_called()

    def test_failed_update_is_not_recorded_as_kept(self):
        self.script["get"] = lambda kind, _id: self.record if kind == "vms" else {"status": "Failed"}
        with self.assertRaises(RuntimeError):
            self.script["main"]()
        self.assertNotIn("mgmt_nic_kept", self.ctx.instance.runtime_properties)


class WouldLoseMgmtNicTests(unittest.TestCase):
    def setUp(self):
        self.script, _, _ = load("vm_check_drift.py", "dell")
        self.client = mock.MagicMock()
        self.info = types.SimpleNamespace(runtime_properties={})
        self.client.node_instances.list.return_value = [self.info]
        self.extra = {"ece_ref_name": "ref", "cluster_id": "c", "parent_id": "NODE2", "tap_interfaces": NIC}
        self.script["requests"].get.return_value.json.return_value = {"results": [{"extra": self.extra}]}
        self.props = {"vm_details": {"name": "ref"}, "expected_configuration": {"location": "NODE1"}}

    def risk(self):
        return self.script["would_lose_mgmt_nic"](self.client, self.props)

    def test_moved_and_never_changed(self):
        self.assertIn("NODE1 to NODE2", self.risk())

    def test_not_moved(self):
        self.extra["parent_id"] = "NODE1"
        self.assertIsNone(self.risk())

    def test_changed_before(self):
        self.props["update_vm_config"] = {"id": "x"}
        self.assertIsNone(self.risk())

    def test_prepared_at_install(self):
        self.info.runtime_properties["mgmt_nic_kept"] = True
        self.assertIsNone(self.risk())

    def test_not_on_a_cluster_or_another_vm(self):
        self.extra["cluster_id"] = None
        self.assertIsNone(self.risk())
        self.extra.update(cluster_id="c", ece_ref_name="ref2")
        self.assertIsNone(self.risk())

    def test_without_a_management_nic_there_is_nothing_to_lose(self):
        self.extra["tap_interfaces"] = NIC[1:]
        self.assertIsNone(self.risk())


if __name__ == "__main__":
    unittest.main()
