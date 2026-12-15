"""get_proxy.py: which Endpoint the proxy uses, with the platform's services faked."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import requests


SCRIPT = Path(__file__).resolve().parents[1] / "vm/scripts/get_proxy.py"
ENDPOINTS = {"TAG1": "id-1", "TAG2": "id-2"}


class NonRecoverableError(Exception):
    pass


def vm(tag, state="running", ref="vm_ref1"):
    return {"state": state, "extra": {"ece_ref_name": ref, "parent_id": tag}}


def run(inputs, stored=None, vms=(), compute_down=False, inventory_down=False):
    """Runs the script; returns (runtime properties, the log)."""
    log = []
    ctx = mock.Mock()
    ctx.instance.runtime_properties = {} if stored is None else {"_proxy_target_id": stored}
    ctx.logger.info.side_effect = ctx.logger.warning.side_effect = log.append

    def get(url, timeout):
        if ("/compute/" in url and compute_down) or ("/endpoints" in url and inventory_down):
            raise requests.ConnectionError("down")
        response = mock.Mock()
        if "/compute/" in url:
            response.json.return_value = {"results": list(vms)}
        else:
            tag = url.split("external_id=")[1].split("&")[0]
            response.json.return_value = [{"id": ENDPOINTS[tag]}] if tag in ENDPOINTS else []
        return response

    modules = {"nativeedge": types.SimpleNamespace(ctx=ctx),
               "nativeedge.exceptions": types.SimpleNamespace(NonRecoverableError=NonRecoverableError),
               "nativeedge.state": types.SimpleNamespace(ctx_parameters=inputs)}
    with mock.patch.dict(sys.modules, modules), mock.patch("requests.get", get), mock.patch("time.sleep"):
        exec(compile(SCRIPT.read_text(), SCRIPT, "exec"), {"__name__": "__main__"})
    return ctx.instance.runtime_properties, "\n".join(log)


class InstallTests(unittest.TestCase):
    def test_uses_the_service_tag(self):
        props, _ = run({"service_tag": "TAG1"})
        self.assertEqual("id-1", props["_proxy_target_id"])
        self.assertEqual({"auto_resolve": False, "target_id": "id-1"}, props["connection_proxy_settings"])

    def test_no_service_tag(self):
        props, _ = run({"service_tag": ""})
        self.assertEqual("", props["_proxy_target_id"])
        self.assertEqual({"auto_resolve": True}, props["connection_proxy_settings"])

    def test_unknown_endpoint_fails(self):
        with self.assertRaisesRegex(NonRecoverableError, "TAG9"):
            run({"service_tag": "TAG9"})


class UpdateTests(unittest.TestCase):
    inputs = {"service_tag": "TAG1", "vm_ref": "vm_ref1"}

    def test_moved(self):
        props, log = run(self.inputs, stored="id-1", vms=[vm("TAG2")])
        self.assertEqual("id-2", props["_proxy_target_id"])
        self.assertEqual("id-2", props["connection_proxy_settings"]["target_id"])
        self.assertIn("it has moved", log)

    def test_not_moved(self):
        props, log = run(self.inputs, stored="id-1", vms=[vm("TAG1")])
        self.assertEqual("id-1", props["_proxy_target_id"])
        self.assertNotIn("moved", log)

    def test_prefers_the_running_record_and_ignores_other_vms(self):
        props, _ = run(self.inputs, stored="id-1",
                       vms=[vm("TAG9", ref="vm_ref10"), vm("TAG1", state="stopped"), vm("TAG2")])
        self.assertEqual("id-2", props["_proxy_target_id"])

    def test_keeps_the_stored_node_when_the_lookup_fails(self):
        for failure in ({"compute_down": True}, {"vms": []}, {"vms": [vm(None)]},
                        {"vms": [vm("TAG2")], "inventory_down": True}, {"vms": [vm("TAG9")]}):
            with self.subTest(**failure):
                props, log = run(self.inputs, stored="id-2", **failure)
                self.assertEqual("id-2", props["_proxy_target_id"])
                self.assertIn("Using the stored node", log)

    def test_nothing_stored_falls_back_to_the_service_tag(self):
        props, _ = run(self.inputs, compute_down=True)
        self.assertEqual("id-1", props["_proxy_target_id"])


if __name__ == "__main__":
    unittest.main()
