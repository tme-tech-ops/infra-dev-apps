"""proxy_endpoint.py: the IoT Factory proxy lookup, with the platform's services faked."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import requests


SCRIPT = Path(__file__).resolve().parents[1] / "iot_factory/scripts/proxy_endpoint.py"
ENDPOINTS = {"TAG1": "id-1", "TAG2": "id-2"}


class NonRecoverableError(Exception):
    pass


def vm(tag, state="running", ref="vm_ref1"):
    return {"state": state, "extra": {"ece_ref_name": ref, "parent_id": tag}}


def run(inputs, vms=(), compute_down=False, proxy=None):
    """Runs the script; returns (runtime properties, the log)."""
    log = []
    ctx = mock.Mock()
    ctx.instance.runtime_properties = {}
    ctx.logger.info.side_effect = ctx.logger.warning.side_effect = log.append

    def get(url, params=None, timeout=None):
        if "/compute/" in url and compute_down:
            raise requests.ConnectionError("down")
        response = mock.Mock()
        if "/compute/" in url:
            response.json.return_value = {"results": list(vms)}
        elif "/connection" in url:
            node = url.split("/endpoints/")[1].split("/")[0]
            response.json.return_value = {"host": f"proxy-{node}", "port": "10022"} if proxy is None else proxy
        else:
            tag = url.split("external_id=")[1].split("&")[0]
            response.json.return_value = [{"id": ENDPOINTS[tag]}] if tag in ENDPOINTS else []
        return response

    modules = {"dell": types.SimpleNamespace(ctx=ctx),
               "dell.exceptions": types.SimpleNamespace(NonRecoverableError=NonRecoverableError),
               "dell.state": types.SimpleNamespace(ctx_parameters=inputs)}
    with mock.patch.dict(sys.modules, modules), mock.patch("requests.get", get), mock.patch("time.sleep"):
        exec(compile(SCRIPT.read_text(), SCRIPT, "exec"), {"__name__": "__main__"})
    return ctx.instance.runtime_properties, "\n".join(log)


class ProxyEndpointTests(unittest.TestCase):
    def test_vm_on_its_first_node(self):
        props, log = run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, vms=[vm("TAG1")])
        self.assertEqual({"proxy_host": "proxy-id-1", "proxy_port": 10022, "proxy_target_id": "id-1"}, props)
        self.assertNotIn("has moved", log)

    def test_moved_vm_uses_the_new_node(self):
        props, log = run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, vms=[vm("TAG2")])
        self.assertEqual("id-2", props["proxy_target_id"])
        self.assertEqual("proxy-id-2", props["proxy_host"])
        self.assertIn("has moved", log)

    def test_running_record_wins(self):
        props, _ = run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, vms=[vm("TAG1", "stopped"), vm("TAG2")])
        self.assertEqual("id-2", props["proxy_target_id"])

    def test_other_vms_are_ignored(self):
        props, _ = run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, vms=[vm("TAG2", ref="vm_ref10"), vm("TAG1")])
        self.assertEqual("id-1", props["proxy_target_id"])

    def test_lookup_down_falls_back_to_the_service_tag(self):
        props, log = run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, compute_down=True)
        self.assertEqual("id-1", props["proxy_target_id"])
        self.assertIn("if the VM has moved", log)

    def test_lookup_down_without_a_service_tag_fails(self):
        with self.assertRaisesRegex(NonRecoverableError, "Could not look up the node"):
            run({"vm_name": "vm_ref1"}, compute_down=True)

    def test_no_address_returned_fails(self):
        with self.assertRaisesRegex(NonRecoverableError, "No proxy address"):
            run({"service_tag": "TAG1", "vm_name": "vm_ref1"}, vms=[vm("TAG1")], proxy={})


if __name__ == "__main__":
    unittest.main()
