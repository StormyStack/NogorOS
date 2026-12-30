#!/usr/bin/env bash
# ============================================================================
# NOGOROS (v5.0 PYTHON) — AZURE VM PROVISIONING SCRIPT
# Target: Ubuntu 24.04 LTS (8 vCPU, 16 GB RAM) + 160 GiB Data Disk + Public IP
# ============================================================================
set -euo pipefail

DATA_ROOT="/mnt/babel-data"
HABITAT_ROOT="${DATA_ROOT}/habitat"
SPARSE_IMAGES_DIR="${DATA_ROOT}/sparse-images"
LINUX_AGENTS=("diya" "jannat" "shuvo" "rifat" "masfi" "durjoy" "prodipti" "prity" "borsha" "sourav" "riya" "rafi")

echo "[1/5] Installing Docker Engine and firewall utilities..."
apt-get update -y
apt-get install -y ca-certificates curl gnupg lsb-release iptables-persistent

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker

echo "[1B/7] Ensuring 8 GB swapfile OOM safeguard for 16 GB RAM VM (idempotent)..."
if [ -z "$(swapon --show --noheadings)" ] && [ ! -f /swapfile ]; then
  fallocate -l 8G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=8192 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
sysctl -w vm.swappiness=15 >/dev/null 2>&1 || true
grep -q '^vm.swappiness=' /etc/sysctl.conf || echo 'vm.swappiness=15' >> /etc/sysctl.conf

echo "[2/6] Preparing /mnt/babel-data (mount attached 160 GiB Azure Managed SSD here)..."
mkdir -p "${DATA_ROOT}/pg19" "${DATA_ROOT}/backups" "${DATA_ROOT}/backups/windows_server" "${HABITAT_ROOT}/shared" "${HABITAT_ROOT}/windows_server" "${SPARSE_IMAGES_DIR}"

echo "[3/6] Provisioning 2 GB thin-provisioned ext4 personal drives for all 12 Linux AI agents (2 Kali + 10 Ubuntu)..."
for agent in "${LINUX_AGENTS[@]}"; do
  IMG="${SPARSE_IMAGES_DIR}/${agent}_2g.img"
  OLD_IMG="${SPARSE_IMAGES_DIR}/${agent}_30g.img"
  MNT="${HABITAT_ROOT}/agents/${agent}"
  mkdir -p "${MNT}"
  # Safely migrate legacy 30 GB image to 2 GB when unmounted / stoppable without losing agent files
  if [ ! -f "${IMG}" ] && [ -f "${OLD_IMG}" ]; then
    TMP_MIG="${SPARSE_IMAGES_DIR}/.mig_${agent}"
    rm -rf "${TMP_MIG}" && mkdir -p "${TMP_MIG}"
    if mountpoint -q "${MNT}"; then
      cp -a "${MNT}/." "${TMP_MIG}/" 2>/dev/null || true
      if umount "${MNT}" 2>/dev/null; then
        truncate -s 2G "${IMG}"
        mkfs.ext4 -F "${IMG}" >/dev/null
        mount -o loop "${IMG}" "${MNT}"
        cp -a "${TMP_MIG}/." "${MNT}/" 2>/dev/null || true
        rm -f "${OLD_IMG}"
      fi
    else
      TMP_OLD_MNT="${SPARSE_IMAGES_DIR}/.old_mnt_${agent}"
      mkdir -p "${TMP_OLD_MNT}"
      if mount -o loop "${OLD_IMG}" "${TMP_OLD_MNT}" 2>/dev/null; then
        cp -a "${TMP_OLD_MNT}/." "${TMP_MIG}/" 2>/dev/null || true
        umount "${TMP_OLD_MNT}" 2>/dev/null || true
      fi
      rmdir "${TMP_OLD_MNT}" 2>/dev/null || true
      truncate -s 2G "${IMG}"
      mkfs.ext4 -F "${IMG}" >/dev/null
      mount -o loop "${IMG}" "${MNT}"
      cp -a "${TMP_MIG}/." "${MNT}/" 2>/dev/null || true
      rm -f "${OLD_IMG}"
    fi
    rm -rf "${TMP_MIG}"
  fi
  if [ ! -f "${IMG}" ] && [ ! -f "${OLD_IMG}" ]; then
    truncate -s 2G "${IMG}"
    mkfs.ext4 -F "${IMG}" >/dev/null
  fi
  if ! mountpoint -q "${MNT}"; then
    if [ -f "${IMG}" ]; then
      mount -o loop "${IMG}" "${MNT}"
    elif [ -f "${OLD_IMG}" ]; then
      mount -o loop "${OLD_IMG}" "${MNT}"
    fi
  fi
  mkdir -p "${MNT}/workspace" "${MNT}/downloads" "${MNT}/notes"
done

echo "[4/6] Provisioning 5 GB Shared LAN Commons volume..."
SHARED_IMG="${SPARSE_IMAGES_DIR}/shared_5g.img"
OLD_SHARED_IMG="${SPARSE_IMAGES_DIR}/shared_20g.img"
SHARED_MNT="${HABITAT_ROOT}/shared"
if [ ! -f "${SHARED_IMG}" ] && [ -f "${OLD_SHARED_IMG}" ]; then
  TMP_SH="${SPARSE_IMAGES_DIR}/.mig_shared"
  rm -rf "${TMP_SH}" && mkdir -p "${TMP_SH}"
  if mountpoint -q "${SHARED_MNT}"; then
    cp -a "${SHARED_MNT}/." "${TMP_SH}/" 2>/dev/null || true
    if umount "${SHARED_MNT}" 2>/dev/null; then
      truncate -s 5G "${SHARED_IMG}"
      mkfs.ext4 -F "${SHARED_IMG}" >/dev/null
      mount -o loop "${SHARED_IMG}" "${SHARED_MNT}"
      cp -a "${TMP_SH}/." "${SHARED_MNT}/" 2>/dev/null || true
      rm -f "${OLD_SHARED_IMG}"
    fi
  else
    TMP_OLD_SH="${SPARSE_IMAGES_DIR}/.old_mnt_shared"
    mkdir -p "${TMP_OLD_SH}"
    if mount -o loop "${OLD_SHARED_IMG}" "${TMP_OLD_SH}" 2>/dev/null; then
      cp -a "${TMP_OLD_SH}/." "${TMP_SH}/" 2>/dev/null || true
      umount "${TMP_OLD_SH}" 2>/dev/null || true
    fi
    rmdir "${TMP_OLD_SH}" 2>/dev/null || true
    truncate -s 5G "${SHARED_IMG}"
    mkfs.ext4 -F "${SHARED_IMG}" >/dev/null
    mount -o loop "${SHARED_IMG}" "${SHARED_MNT}"
    cp -a "${TMP_SH}/." "${SHARED_MNT}/" 2>/dev/null || true
    rm -f "${OLD_SHARED_IMG}"
  fi
  rm -rf "${TMP_SH}"
fi
if [ ! -f "${SHARED_IMG}" ] && [ ! -f "${OLD_SHARED_IMG}" ]; then
  truncate -s 5G "${SHARED_IMG}"
  mkfs.ext4 -F "${SHARED_IMG}" >/dev/null
fi
if ! mountpoint -q "${SHARED_MNT}"; then
  if [ -f "${SHARED_IMG}" ]; then
    mount -o loop "${SHARED_IMG}" "${SHARED_MNT}"
  elif [ -f "${OLD_SHARED_IMG}" ]; then
    mount -o loop "${OLD_SHARED_IMG}" "${SHARED_MNT}"
  fi
fi

echo "[5/7] Provisioning 80 GB thin-provisioned storage for headless Windows Server 2025 Datacenter Core lab..."
WIN_IMG="${SPARSE_IMAGES_DIR}/windows_server_80g.img"
OLD_WIN_IMG="${SPARSE_IMAGES_DIR}/windows_server_140g.img"
WIN_MNT="${HABITAT_ROOT}/windows_server"
mkdir -p "${WIN_MNT}"
if [ ! -f "${WIN_IMG}" ] && [ ! -f "${OLD_WIN_IMG}" ]; then
  truncate -s 80G "${WIN_IMG}"
  mkfs.ext4 -F "${WIN_IMG}" >/dev/null
fi
if ! mountpoint -q "${WIN_MNT}"; then
  if [ -f "${WIN_IMG}" ]; then
    mount -o loop "${WIN_IMG}" "${WIN_MNT}"
  elif [ -f "${OLD_WIN_IMG}" ]; then
    mount -o loop "${OLD_WIN_IMG}" "${WIN_MNT}"
  fi
fi
mkdir -p "${WIN_MNT}/lab" "${WIN_MNT}/scripts" "${WIN_MNT}/exports" "${WIN_MNT}/logs"

echo "[6/7] Generating SSH keypair for nogoros-core -> winserver (public key only exposed to Windows OEM)..."
SSH_PRIV_DIR="${DATA_ROOT}/ssh"
SSH_PUB_DIR="${DATA_ROOT}/ssh_pub"
mkdir -p "${SSH_PRIV_DIR}" "${SSH_PUB_DIR}"
if [ ! -f "${SSH_PRIV_DIR}/win2025_key" ]; then
  ssh-keygen -t ed25519 -f "${SSH_PRIV_DIR}/win2025_key" -N "" -C "nogoros-core-winserver" >/dev/null
fi
chmod 700 "${SSH_PRIV_DIR}"
chmod 600 "${SSH_PRIV_DIR}/win2025_key"
cp -f "${SSH_PRIV_DIR}/win2025_key.pub" "${SSH_PUB_DIR}/win2025_key.pub"
chmod 644 "${SSH_PUB_DIR}/win2025_key.pub"
SCRIPT_REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
if [ -d "${SCRIPT_REPO_ROOT}/infra/windows-server" ]; then
  cp -f "${SSH_PRIV_DIR}/win2025_key.pub" "${SCRIPT_REPO_ROOT}/infra/windows-server/win2025_key.pub"
  chmod 644 "${SCRIPT_REPO_ROOT}/infra/windows-server/win2025_key.pub"
fi

echo "[7/7] Applying DOCKER-USER Air-Gap Firewall (Full Internet ON, Azure IMDS & PG19 BLOCKED from Habitat & winserver)..."
# Block all 12 AI agents + winserver (172.29.0.0/16) from querying Azure Instance Metadata Service (169.254.169.254)
iptables -C DOCKER-USER -s 172.29.0.0/16 -d 169.254.169.254 -j DROP 2>/dev/null || \
  iptables -I DOCKER-USER 1 -s 172.29.0.0/16 -d 169.254.169.254 -j DROP

# Block all habitat containers (including winserver) from reaching PostgreSQL 19.0 port 5432 directly
iptables -C DOCKER-USER -s 172.29.0.0/16 -p tcp --dport 5432 -j DROP 2>/dev/null || \
  iptables -I DOCKER-USER 2 -s 172.29.0.0/16 -p tcp --dport 5432 -j DROP

# Explicitly allow internal lab communication inside habitat_lan_net (172.29.0.0/16 -> 172.29.0.0/16)
iptables -C DOCKER-USER -s 172.29.0.0/16 -d 172.29.0.0/16 -j ACCEPT 2>/dev/null || \
  iptables -I DOCKER-USER 3 -s 172.29.0.0/16 -d 172.29.0.0/16 -j ACCEPT

netfilter-persistent save || true

echo "============================================================================"
echo "Azure VM Ready! Next steps:"
echo "  1. Place your verified .env file in the project root (set strong ADMIN_DASHBOARD_TOKEN)"
echo "  2. Run: docker compose up -d --build"
echo "  3. Open http://<YOUR_AZURE_PUBLIC_IP> in your browser!"
echo "============================================================================"
