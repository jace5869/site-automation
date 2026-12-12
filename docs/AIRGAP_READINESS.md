# Air-gap kit loading and site readiness check

Two offline tools prepare a new air-gapped enclave before running setup or deploy jobs:

1. **`scripts/airgap-kit-load.sh`** — verifies the unpacked kit's `SHA256SUMS` manifest (and pinned
   `freetds.tar.gz` checksum), loads container image tarballs with `podman load -i`, and checks
   that loaded image names and tags match your `playbooks/group_vars/all.yml` settings.
2. **`Site - readiness check` (`playbooks/site_readiness_check.yml`)** — strictly read-only AAP
   job verifying images, collections, DNS, NTP/chrony, host CA trust and certs, AD DNS/LDAPS 636,
   disk space, and offline trap settings.

## Sites without GenAI

Set `site_act_enabled: false` in `playbooks/group_vars/all.yml`. Run **AAP - set up job templates** and
**Site portal - deploy**. Readiness needs no model key or endpoint. Demands still syncs, with ACT reviews,
triage and Ask actions hidden. To enable ACT later, set `site_act_enabled: true`, configure the endpoint and
map the **ACT model key** credential. Rerun **AAP - set up job templates** with `aap_templates_match: [credentials]`
and **Site portal - deploy**. See [Enclaves](ENCLAVES.md#sites-without-genai) for optional services.

## Air-gap kit loader (`scripts/airgap-kit-load.sh`)

Run on each container host (AAP host, STIG Manager / Site portal host) where the kit was unpacked:

```bash
bash scripts/airgap-kit-load.sh \
  --kit /mnt/airgap-kit \
  --settings playbooks/group_vars/all.yml \
  --expect-image aap.example.mil/site-ee-all:1
```

Add `--verify-only` to check `SHA256SUMS` and local images without running `podman load`.

### Kit error codes (`SA-KIT-01` .. `SA-KIT-08`)

### SA-KIT-01
**Cause:** The `--kit` directory or `SHA256SUMS` manifest was missing.  
**Fix:** Pass `--kit <dir>` pointing to the unpacked kit directory containing `SHA256SUMS` (or pass `--manifest <file>`).

### SA-KIT-02
**Cause:** `SHA256SUMS` contained a malformed line, `..` path traversal, absolute path, or a symlink.  
**Fix:** Regenerate `SHA256SUMS` with clean relative paths and replace symlinks with regular files.

### SA-KIT-03
**Cause:** A file listed in `SHA256SUMS` was missing on disk or failed SHA-256 verification.  
**Fix:** Re-transfer the corrupted or missing file from the verified kit media and re-run `airgap-kit-load.sh`.

### SA-KIT-04
**Cause:** A required image tarball was missing from the kit directory.  
**Fix:** Export the missing image (`podman save -o <name>.tar <image>`) on the connected build host and add it to the kit.

### SA-KIT-05
**Cause:** `podman` is not installed or unavailable on `PATH`.  
**Fix:** Install `podman >= 4.4` on the target RHEL host before loading images.

### SA-KIT-06
**Cause:** `podman load -i <tar>` exited non-zero.  
**Fix:** Re-create the image archive on the build host (`podman save`) and verify free space in `/var/lib/containers` and `/tmp`.

### SA-KIT-07
**Cause:** An expected image name/tag from `--settings` or `--expect-image` is missing in Podman's local store.  
**Fix:** Tag the loaded image to the exact setting (`podman tag <loaded> <expected>`) or load the missing image tarball.

### SA-KIT-08
**Cause:** `freetds*.tar.gz` did not match the pinned SHA-256 (`2e4d2d50840c8d4423aa9df7ef5de8b5f1f1881f72d402ed70c4ea55a464e31e`).  
**Fix:** Replace with the verified `freetds-1.5.20.tar.gz` before building any EE inside the enclave.

## Site - readiness check

Run **`Site - readiness check`** (`playbooks/site_readiness_check.yml`) with **Site** / host limits.
It writes zero files to target hosts and prints failures first in plain text (`<= 100` columns).

### Readiness error codes (`SA-READY-01` .. `SA-READY-10`)

### SA-READY-01
**Cause:** One or more images in `readiness_required_images` / `readiness_extra_images` are not in Podman's local store.  
**Fix:** Run `scripts/airgap-kit-load.sh` or `podman load -i` / `podman tag` for each missing image.

### SA-READY-02
**Cause:** One or more required Ansible collections (`readiness_required_collections`) are missing from `ansible-galaxy collection list`.  
**Fix:** Upload the missing collection tarballs and dependencies to your private Automation Hub or rebuild the EE.

### SA-READY-03
**Cause:** One or more names in `readiness_dns_names` failed forward DNS resolution.  
**Fix:** Fix `/etc/resolv.conf` or enclave DNS records before deploying services.

### SA-READY-04
**Cause:** `chronyc tracking` / `timedatectl` reported unsynchronized time or clock offset above `readiness_ntp_max_offset_ms`.  
**Fix:** Configure `/etc/chrony.conf` with enclave NTP servers and restart `chronyd` (Kerberos and TLS fail with clock skew).

### SA-READY-05
**Cause:** `/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem` is missing or empty.  
**Fix:** Copy enclave Root, Intermediate, AAP, and DC CA certificates into `/etc/pki/ca-trust/source/anchors/` and run `sudo update-ca-trust extract`.

### SA-READY-06
**Cause:** A certificate in `readiness_cert_paths` is missing, invalid PEM, or expired.  
**Fix:** Stage valid, unexpired PEM certificates on the host before deploying TLS services.

### SA-READY-07
**Cause:** DNS SRV `_ldap._tcp.dc._msdcs.<domain>` lookup failed for `readiness_ad_domain`.  
**Fix:** Verify AD DNS SRV records or set `readiness_ad_servers` explicitly.

### SA-READY-08
**Cause:** TCP/TLS 636 handshake to the domain controller failed certificate verification or timed out.  
**Fix:** Trust the DC CA in `/etc/pki/ca-trust/source/anchors/` (`update-ca-trust extract`) and allow TCP 636.

### SA-READY-09
**Cause:** Free disk space under `/var/lib/containers` or `/tmp` is below 512 MiB.  
**Fix:** Extend the logical volume or free disk space before loading images or running containers.

### SA-READY-10
**Cause:** `portal_pull_images: true` is enabled while `readiness_offline_mode: true`.  
**Fix:** Set `portal_pull_images: false` in `playbooks/group_vars/all.yml` and pre-load images offline.
