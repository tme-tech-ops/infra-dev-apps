"""Finds the Endpoint the proxy must use to reach the VM.

Runs as vm_info's create and preupdate (vm/definitions.yaml), and as the
layered iot_factory entry's vm_info create.

- With vm_ref (the VM's name): on a cluster the VM may have moved to another
  node since it was created. The compute service knows where it runs now (the
  same lookup the edge-plugin uses). If that lookup fails, a stored Endpoint is
  kept, with a warning; otherwise service_tag is used.
- Without vm_ref, or with no record yet: the Endpoint the VM was deployed on
  (service_tag).

Sets the runtime properties _proxy_target_id (the proxy_target_id capability)
and connection_proxy_settings.
"""
import os
import time

import requests

from nativeedge import ctx
from nativeedge.exceptions import NonRecoverableError
from nativeedge.state import ctx_parameters as inputs

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://hzp-inventory-svc:80")
GATEWAY = os.getenv("EO_URL", "internal-ingress-gateway.istio-system.svc.cluster.local")
VMS_URL = "http://{0}/compute/api/v2/vms?search=extra.ece_ref_name:{1}"
TIMEOUT = 30
ATTEMPTS = 3
RETRY_SECONDS = 5


def get_results(url):
    """The result list of a GET, with retries. Raises when it can't be read."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            body = response.json()
            return (body.get("results") or []) if isinstance(body, dict) else (body or [])
        except (requests.RequestException, ValueError) as err:
            if attempt == ATTEMPTS:
                raise
            ctx.logger.info(f"Request failed ({err}), trying again")
            time.sleep(RETRY_SECONDS)


def endpoint_id(service_tag):
    """The inventory ID of an Endpoint, from its service tag."""
    url = (f"{INVENTORY_URL.rstrip('/')}/api/v2/endpoints?"
           f"search=external_id={service_tag}&only=id")
    found = get_results(url)
    if not found or not found[0].get("id"):
        raise ValueError(f"no Endpoint with service tag '{service_tag}' in the inventory")
    return found[0]["id"]


def current_service_tag(vm_ref):
    """The service tag of the Endpoint the VM runs on now."""
    vms = [vm for vm in get_results(VMS_URL.format(GATEWAY, vm_ref))
           if (vm.get("extra") or {}).get("ece_ref_name") == vm_ref]
    # More than one record only while a VM is being replaced: prefer the running one.
    vms.sort(key=lambda vm: vm.get("state") != "running")
    tag = (vms[0]["extra"].get("parent_id") or vms[0].get("service_tag")) if vms else None
    if not tag:
        raise ValueError(f"no node recorded for VM '{vm_ref}'")
    return tag


def save(target_id):
    props = ctx.instance.runtime_properties
    props["_proxy_target_id"] = target_id
    props["connection_proxy_settings"] = (
        {"auto_resolve": False, "target_id": target_id} if target_id else {"auto_resolve": True})
    ctx.instance.update()


def main():
    service_tag = inputs.get("service_tag") or ""
    vm_ref = inputs.get("vm_ref") or ""
    stored = ctx.instance.runtime_properties.get("_proxy_target_id")

    if vm_ref:
        try:
            tag = current_service_tag(vm_ref)
            target_id = endpoint_id(tag)
            ctx.logger.info(f"The VM runs on {tag}"
                            + (" (it has moved)" if stored and stored != target_id else ""))
            save(target_id)
            return
        except Exception as err:
            ctx.logger.warning(f"Could not look up the VM's current node ({err})")
            if stored:
                ctx.logger.warning("Using the stored node. If the VM has moved, it can't be reached.")
                return

    if not service_tag:
        ctx.logger.info("No service_tag provided. Auto resolving.")
        save("")
        return
    try:
        target_id = endpoint_id(service_tag)
    except Exception as err:
        raise NonRecoverableError(f"Could not resolve the Endpoint '{service_tag}': {err}")
    ctx.logger.info(f"Endpoint {service_tag} is proxy target {target_id}")
    save(target_id)


if __name__ == "__main__":
    main()
