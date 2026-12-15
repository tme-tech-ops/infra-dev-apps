"""Makes sure the VM keeps its management NIC when it is changed after a move.

On a DDPC 4.4 cluster, a VM whose first change (CPU, memory, disks, NICs) comes
after a move to another node loses its management NIC for good: the Endpoint
proxy, and so every blueprint, can't reach it any more. A VM that was changed
once before its first move keeps the NIC. So this sends one update that changes
nothing (the vCPU count the VM has), right after the install.

That update restarts the guest, so it only runs:
- in the install workflow, never in an update or heal of a running deployment;
- for a VM that can move: on a cluster, with its disks on the shared datastore;
- after cloud-init has finished (vm_info's start waits for it).

Never fails the install. Without it the VM works the same; vm_check_drift.py
refuses to change the VM if it has moved by then.

Runs as vm_info's poststart. Sets vm_info's runtime property mgmt_nic_kept.
"""
import os
import time

import requests

from nativeedge import ctx
from nativeedge.state import ctx_parameters as inputs

GATEWAY = os.getenv("EO_URL", "internal-ingress-gateway.istio-system.svc.cluster.local")
API = "http://{0}/compute/api/v2/{1}/{2}"
TIMEOUT = 30
UPDATE_SECONDS = 300
# The update is complete when the VM runs again; this lets its SSH server start.
BOOT_SECONDS = 30


def headers():
    return {
        "x-edge-estate-auth": getattr(ctx, "edge_estate_token", None) or "",
        "x-edge-estate-initiator": getattr(ctx, "edge_estate_initiator_token", None) or "",
    }


def get(kind, vm_id):
    response = requests.get(API.format(GATEWAY, kind, vm_id), headers=headers(), timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def has_mgmt_nic(record):
    taps = (record.get("extra") or {}).get("tap_interfaces") or []
    return any((tap.get("vmInterface") or {}).get("name") == "MGMT-VNIC" for tap in taps)


def skip_reason(record):
    """Why the update isn't needed or not safe to send, or None."""
    extra = record.get("extra") or {}
    if not extra.get("cluster_id"):
        return "it can't move (a standalone Endpoint, or a disk on a node's own datastore)"
    if not has_mgmt_nic(record):
        return "the VM has no management NIC"
    if inputs.get("cloud_init_finished") != "yes":
        return "cloud-init has not finished, and the update restarts the VM"
    if not extra.get("processors"):
        return "the VM record has no vCPU count"
    return None


def wait_for_update(deployment_id):
    deadline = time.time() + UPDATE_SECONDS
    while time.time() < deadline:
        time.sleep(10)
        status = str(get("deployments", deployment_id).get("status") or "").lower()
        if status == "completed":
            return
        if status in ("failed", "error"):
            raise RuntimeError("the platform reports that the update failed")
    raise RuntimeError(f"the update did not finish in {UPDATE_SECONDS} seconds")


def main():
    if ctx.workflow_id != "install":
        ctx.logger.info(f"Not an install ({ctx.workflow_id}): the VM is left alone")
        return
    # The compute API reads a VM by its own ID and changes it by its deployment's.
    vm_id, deployment_id = inputs.get("vm_id"), inputs.get("deployment_id")
    record = get("vms", vm_id)
    reason = skip_reason(record)
    if reason:
        ctx.logger.info(f"No update sent to keep the management NIC: {reason}")
        return
    ctx.logger.info("Sending the VM one update that changes nothing, so that it keeps its "
                    "management NIC when it is changed after a move. This restarts the VM.")
    response = requests.patch(
        API.format(GATEWAY, "vms", deployment_id), headers=headers(), timeout=60,
        json={"id": deployment_id, "resource_constraints": {"cpu": record["extra"]["processors"]}})
    if not response.ok:
        raise RuntimeError(f"the platform refused it (HTTP {response.status_code})")
    wait_for_update(deployment_id)
    if not has_mgmt_nic(get("vms", vm_id)):
        raise RuntimeError("the VM has no management NIC after it")
    ctx.instance.runtime_properties["mgmt_nic_kept"] = True
    ctx.instance.update()
    time.sleep(BOOT_SECONDS)
    ctx.logger.info("The VM is running again and keeps its management NIC after a move")


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        ctx.logger.warning(
            f"Could not prepare the VM for changes after a move ({err}). The VM works. If it moves to "
            "another node before its first change, the blueprint will refuse to change it.")
