#!/usr/bin/env bash
# Create the Tuulivahti collector VM in Azure.
#
# Purpose: an always-on Linux machine for `vahti update` (rolling-forecast snapshots cannot be
# recovered once missed) and, later, the monitoring UI and API.
# Inputs: an authenticated Azure CLI (`az login`), an existing resource group; settings below,
# overridable from the environment.
# Outputs: NSG (SSH only from your IP), VM, public IP and disk in the resource group.
# Explained in: docs/operations.md ("Virtual machine").
#
# Default is a dry run that prints the plan. Run with --apply to create resources.
set -euo pipefail

RG="${RG:-rg-evgenii.kazmiruk}"
VM="${VM:-vm-tuulivahti}"
SIZE="${SIZE:-Standard_B2als_v2}" # 2 vCPU, 4 GB: enough for the collector alone; resize for M2-M3
DISK_GB="${DISK_GB:-64}"         # the store is small; the disk can be grown later
ADMIN_USER="${ADMIN_USER:-vahti}"
IMAGE="${IMAGE:-Canonical:ubuntu-24_04-lts:server:latest}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CLOUD_INIT="${CLOUD_INIT:-$HERE/../vm/cloud-init.yaml}"

LOCATION="${LOCATION:-$(az group show -n "$RG" --query location -o tsv)}"
SSH_SOURCE="${SSH_SOURCE:-$(curl -fsS https://api.ipify.org)/32}"
NSG="nsg-$VM"

echo "resource group : $RG ($LOCATION)"
echo "vm             : $VM  size=$SIZE  disk=${DISK_GB} GB  image=$IMAGE"
echo "ssh allowed    : $SSH_SOURCE (no other inbound port is opened)"
echo "subscription   : $(az account show --query name -o tsv)"

available="$(az vm list-skus -l "$LOCATION" --size "$SIZE" --resource-type virtualMachines \
  --query "[?length(restrictions)==\`0\`] | length(@)" -o tsv)"
if [[ "$available" == "0" ]]; then
  echo "size $SIZE is not available in $LOCATION for this subscription; set SIZE=..." >&2
  exit 1
fi

if [[ "${1:-}" != "--apply" ]]; then
  echo "dry run: nothing created. Re-run with --apply."
  exit 0
fi

az network nsg create -g "$RG" -n "$NSG" -l "$LOCATION" -o none
az network nsg rule create -g "$RG" --nsg-name "$NSG" -n ssh-from-admin --priority 100 \
  --access Allow --direction Inbound --protocol Tcp --destination-port-ranges 22 \
  --source-address-prefixes "$SSH_SOURCE" -o none

az vm create -g "$RG" -n "$VM" -l "$LOCATION" --image "$IMAGE" --size "$SIZE" \
  --admin-username "$ADMIN_USER" --generate-ssh-keys \
  --os-disk-size-gb "$DISK_GB" --storage-sku Premium_LRS \
  --nsg "$NSG" --nsg-rule NONE --public-ip-sku Standard \
  --custom-data "$CLOUD_INIT" --tags project=tuulivahti \
  --query '{ip:publicIpAddress,state:powerState}' -o json

echo "next: deploy/vm/deploy.sh <ip> (copies the code and .env, installs the timer)"
