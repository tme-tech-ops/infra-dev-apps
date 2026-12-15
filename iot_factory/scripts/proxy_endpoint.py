"""Resolves the Endpoint proxy (eo-proxy) address of the VM's SSH port.

Runs right before each Ansible run on a DDPC VM (precreate before start at
install, preupdate before update, prestop before stop) and stores in runtime
properties:

- proxy_host / proxy_port: the address the run's inventory reads;
- proxy_target_id: the inventory ID of the node the VM runs on now. Each
  playbook looks the address up again at its start (playbooks/resolve_proxy.yaml),
  so a retry gets a live address even if DAP removed this one meanwhile.

On a cluster the VM can move to another node, so the node is looked up in the
compute service by the VM's name (the same lookup the edge-plugin uses). If that
lookup fails, the node given in service_tag (the one it was deployed on) is used,
with a warning.

Why not the ansible-plugin's inventory_proxy_settings: the plugin resolves a
new address at the start of every run, after the run's inventory has already
been evaluated from the previous address. When the new lookup returns a
different proxy service, the old one is released and the run can't connect
(seen on deployment updates).
"""
import os
import time

import requests

from dell import ctx
from dell.exceptions import NonRecoverableError
from dell.state import ctx_parameters as inputs

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://hzp-inventory-svc:80").rstrip("/")
GATEWAY = os.getenv("EO_URL", "internal-ingress-gateway.istio-system.svc.cluster.local")
VMS_URL = "http://{0}/compute/api/v2/vms?search=extra.ece_ref_name:{1}"
ATTEMPTS = 3
RETRY_SECONDS = 5


def get_json(url, params=None):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.get(url, params=params, timeout=60)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as err:
            if attempt == ATTEMPTS:
                raise NonRecoverableError(f"Request to {url} failed: {err}")
            ctx.logger.info(f"Request failed ({err}), trying again")
            time.sleep(RETRY_SECONDS)


def results(data):
    return data if isinstance(data, list) else (data or {}).get("results") or []


def target_id(service_tag):
    found = results(get_json(f"{INVENTORY_URL}/api/v2/endpoints?search=external_id={service_tag}&only=id"))
    if not found or not found[0].get("id"):
        raise NonRecoverableError(f"No Endpoint found for service tag '{service_tag}'")
    return found[0]["id"]


def current_service_tag(vm_name):
    """The service tag of the node the VM runs on now."""
    vms = [vm for vm in results(get_json(VMS_URL.format(GATEWAY, vm_name)))
           if (vm.get("extra") or {}).get("ece_ref_name") == vm_name]
    # More than one record only while a VM is being replaced: prefer the running one.
    vms.sort(key=lambda vm: vm.get("state") != "running")
    tag = (vms[0]["extra"].get("parent_id") or vms[0].get("service_tag")) if vms else None
    if not tag:
        raise ValueError(f"no node recorded for VM '{vm_name}'")
    return tag


def node_tag(service_tag, vm_name):
    try:
        tag = current_service_tag(vm_name)
    except Exception as err:
        if not service_tag:
            raise NonRecoverableError(f"Could not look up the node VM {vm_name} runs on: {err}")
        ctx.logger.warning(f"Could not look up the VM's current node ({err}). Using {service_tag}; "
                           "if the VM has moved, it can't be reached.")
        return service_tag
    if service_tag and tag != service_tag:
        ctx.logger.info(f"The VM runs on {tag}, not on {service_tag} (it has moved)")
    return tag


def main():
    service_tag = inputs.get("service_tag") or ""
    vm_name = inputs.get("vm_name")
    port = inputs.get("port", 22)
    if not vm_name:
        raise NonRecoverableError("vm_name is required")
    node = target_id(node_tag(service_tag, vm_name))
    data = get_json(f"{INVENTORY_URL}/api/i1/endpoints/{node}/connection"
                    "?type=direct&interfaceType=OOB", params={"ip": vm_name, "port": port})
    host, resolved_port = data.get("host"), data.get("port")
    if not host or not resolved_port:
        raise NonRecoverableError(f"No proxy address returned for {vm_name}:{port}")
    # Top-level keys: nested runtime-property writes are lost in update operations.
    props = ctx.instance.runtime_properties
    props["proxy_host"] = host
    props["proxy_port"] = int(resolved_port)
    props["proxy_target_id"] = node
    ctx.instance.update()
    ctx.logger.info(f"Endpoint proxy address for {vm_name}:{port}: {host}:{resolved_port}")


if __name__ == "__main__":
    main()
