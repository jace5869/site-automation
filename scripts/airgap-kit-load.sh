#!/usr/bin/env bash
# site-automation 1.143.0: Air-gap kit verifier & loader (per air-gap kit checklist).
# Verifies SHA256SUMS manifest (rejects symlinks & .. traversal), checks freetds.tar.gz SHA-256,
# loads OCI/Docker image tarballs via `podman load -i`, checks loaded image names/tags against
# site settings (e.g. group_vars/all.yml) or --expect-image, and logs coded SA-KIT-nn errors.
set -uo pipefail

VERSION="1.145.0"
FREETDS_SHA256="2e4d2d50840c8d4423aa9df7ef5de8b5f1f1881f72d402ed70c4ea55a464e31e"

KIT_DIR=""
MANIFEST=""
SETTINGS_FILE=""
LOG_FILE=""
VERIFY_ONLY=0
EXPECT_IMAGES=()

usage() {
  cat <<'EOF'
Usage: airgap-kit-load.sh --kit <dir> [options]
  --kit <dir>            Path to unpacked air-gap kit directory (required)
  --manifest <file>      SHA-256 manifest (default: <kit>/SHA256SUMS)
  --settings <file>      Site settings YAML (e.g. playbooks/group_vars/all.yml) to check names/tags
  --expect-image <img>   Expected image name:tag (repeatable)
  --verify-only          Verify manifest & check loaded images without running podman load
  --log <file>           Write plain-text summary log (default: /tmp/airgap-kit-load.log)
  -h, --help             Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --kit) KIT_DIR="${2:-}"; shift 2 ;;
    --manifest) MANIFEST="${2:-}"; shift 2 ;;
    --settings) SETTINGS_FILE="${2:-}"; shift 2 ;;
    --expect-image) EXPECT_IMAGES+=("${2:-}"); shift 2 ;;
    --verify-only) VERIFY_ONLY=1; shift ;;
    --log) LOG_FILE="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

[ -n "$LOG_FILE" ] || LOG_FILE="${TMPDIR:-/tmp}/airgap-kit-load-$(date -u +%Y%m%d-%H%M%S).log"
mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true

FAILURES=()
CAUSES=()
NOTES=()
LOADED=()
VERIFIED_FILES=()
VERIFIED_COUNT=0
KIT_REAL=""

redact() {
  printf '%s' "$1" | sed -E 's/(Bearer[[:space:]]+)[A-Za-z0-9._~+\/=-]{4,}/\1<REDACTED>/Ig; s/\b(password|passwd|token|secret|bind_pw)=[^[:space:],;]+/\1=<REDACTED>/Ig'
}

add_fail() {
  local code="$1" what="$2" fix="$3" cause="$4"
  local anchor
  anchor=$(printf '%s' "$code" | tr '[:upper:]' '[:lower:]')
  FAILURES+=("$code: $what - $fix. See docs/AIRGAP_READINESS.md#$anchor")
  CAUSES+=("$(redact "$cause")")
}

# 1. Check kit dir & manifest (SA-KIT-01)
if [ -z "$KIT_DIR" ] || [ ! -d "$KIT_DIR" ]; then
  add_fail "SA-KIT-01" "Air-gap kit directory missing" "pass --kit <dir> to unpacked kit" "kit_dir=${KIT_DIR:-<empty>} not a directory"
elif [ -L "$KIT_DIR" ]; then
  add_fail "SA-KIT-02" "Air-gap kit directory is a symlink" "pass a real unpacked directory to --kit" "symlinked kit_dir rejected: $KIT_DIR"
else
  KIT_REAL=$(realpath "$KIT_DIR" 2>/dev/null || (cd "$KIT_DIR" 2>/dev/null && pwd -P))
  [ -n "$MANIFEST" ] || MANIFEST="$KIT_DIR/SHA256SUMS"
  if [ ! -f "$MANIFEST" ] || [ -L "$MANIFEST" ]; then
    add_fail "SA-KIT-01" "SHA256SUMS manifest missing or symlink" "generate SHA256SUMS or pass --manifest" "manifest missing or symlink: $MANIFEST"
  fi
fi

# 2. Parse & verify SHA256SUMS safely (SA-KIT-02, SA-KIT-03)
if [ ${#FAILURES[@]} -eq 0 ]; then
  while IFS= read -r raw_line || [ -n "$raw_line" ]; do
    line="${raw_line%$'\r'}"
    [ -n "$line" ] || continue
    case "$line" in \#*) continue ;; esac
    hash=$(printf '%s' "$line" | awk '{print $1}')
    rel=$(printf '%s' "$line" | sed -E 's/^[0-9a-fA-F]+[[:space:]]+[* ]?//')
    if [ -z "$hash" ] || [ -z "$rel" ] || ! printf '%s' "$hash" | grep -Eq '^[0-9a-fA-F]{64}$'; then
      add_fail "SA-KIT-02" "Malformed manifest line" "regenerate SHA256SUMS cleanly" "invalid entry: $line"
      continue
    fi
    case "$rel" in
      /*|*../*|../*|*/..|..)
        add_fail "SA-KIT-02" "Unsafe manifest path rejected" "use clean relative paths in SHA256SUMS" "path traversal rejected: $rel"
        continue
        ;;
    esac
    while case "$rel" in ./*) rel="${rel#./}" ;; *) false ;; esac; do :; done
    if [ -z "$rel" ]; then
      add_fail "SA-KIT-02" "Malformed manifest path" "use clean relative paths in SHA256SUMS" "empty path after normalization"
      continue
    fi
    # Reject symlinks anywhere along the path (parent directories or target file)
    cur="$KIT_DIR"
    sym_hit=0
    IFS='/' read -r -a parts <<< "$rel"
    for part in "${parts[@]}"; do
      [ -n "$part" ] || continue
      cur="$cur/$part"
      if [ -L "$cur" ]; then
        sym_hit=1
        break
      fi
    done
    if [ $sym_hit -eq 1 ]; then
      add_fail "SA-KIT-02" "Symlink in kit rejected" "replace symlink with regular file" "symlink not allowed: $rel"
      continue
    fi
    target="$KIT_DIR/$rel"
    if [ ! -f "$target" ]; then
      add_fail "SA-KIT-03" "Kit file missing from disk" "re-transfer complete air-gap kit" "missing file listed in manifest: $rel"
      continue
    fi
    real_target=$(realpath "$target" 2>/dev/null || true)
    case "$real_target" in
      "$KIT_REAL"/*) ;;
      *)
        add_fail "SA-KIT-02" "Manifest path escapes kit directory" "use regular files contained inside kit dir" "path escapes kit: $rel -> ${real_target:-unresolved}"
        continue
        ;;
    esac
    actual=$(sha256sum "$real_target" | awk '{print $1}')
    hash_lc=$(printf '%s' "$hash" | tr 'A-F' 'a-f')
    if [ "$actual" != "$hash_lc" ]; then
      add_fail "SA-KIT-03" "SHA-256 mismatch on $rel" "re-transfer corrupted file" "$rel expected=$hash_lc actual=$actual"
      continue
    fi
    VERIFIED_COUNT=$((VERIFIED_COUNT + 1))
    VERIFIED_FILES+=("$real_target")
  done < "$MANIFEST"

  if [ ${#FAILURES[@]} -eq 0 ] && [ "$VERIFIED_COUNT" -lt 1 ]; then
    add_fail "SA-KIT-02" "SHA256SUMS manifest is empty" "generate SHA256SUMS with >=1 file entry" "0 verified entries in $MANIFEST"
  fi
fi

# 3. Check freetds.tar.gz pinned SHA-256 if present (SA-KIT-08)
if [ -n "$KIT_DIR" ] && [ -d "$KIT_DIR" ]; then
  while IFS= read -r ft; do
    [ -f "$ft" ] || continue
    ft_sha=$(sha256sum "$ft" | awk '{print $1}')
    if [ "$ft_sha" != "$FREETDS_SHA256" ]; then
      add_fail "SA-KIT-08" "freetds.tar.gz SHA-256 mismatch" "replace with pinned freetds-1.5.20.tar.gz" "$ft actual=$ft_sha expected=$FREETDS_SHA256"
    else
      NOTES+=("freetds.tar.gz sha256 verified ($ft)")
    fi
  done < <(find "$KIT_DIR" -maxdepth 3 -type f -name 'freetds*.tar.gz' 2>/dev/null)
fi

# 4. Identify manifest-verified OCI/Docker image tarballs and check podman (SA-KIT-04, SA-KIT-05, SA-KIT-06)
is_image_tarball() {
  local tb="$1"
  case "$tb" in
    *.tar|*.tar.gz|*.tgz)
      tar -tf "$tb" 2>/dev/null | awk '/^(\.\/)?(manifest\.json|oci-layout|index\.json)$/{found=1} END{exit !found}'
      return $?
      ;;
    *.tar.zst)
      command -v zstd >/dev/null 2>&1 || return 1
      zstd -dc "$tb" 2>/dev/null | tar -tf - 2>/dev/null | awk '/^(\.\/)?(manifest\.json|oci-layout|index\.json)$/{found=1} END{exit !found}'
      return $?
      ;;
    *)
      return 1
      ;;
  esac
}

TARBALLS=()
if [ ${#FAILURES[@]} -eq 0 ] && [ ${#VERIFIED_FILES[@]} -gt 0 ]; then
  for tb in "${VERIFIED_FILES[@]}"; do
    [ -f "$tb" ] || continue
    case "$(basename "$tb")" in
      freetds*.tar.gz) continue ;;
    esac
    if is_image_tarball "$tb"; then
      TARBALLS+=("$tb")
    fi
  done
fi

if [ $VERIFY_ONLY -eq 0 ] && [ ${#FAILURES[@]} -eq 0 ] && [ ${#TARBALLS[@]} -eq 0 ]; then
  add_fail "SA-KIT-04" "No container image tarballs found in kit" "export missing images with podman save and add to SHA256SUMS" "0 OCI/Docker image tarballs among ${#VERIFIED_FILES[@]} verified kit files"
fi

if [ $VERIFY_ONLY -eq 0 ] && [ ${#FAILURES[@]} -eq 0 ]; then
  if ! command -v podman >/dev/null 2>&1; then
    add_fail "SA-KIT-05" "Podman CLI not found" "install podman >= 4.4 on target host" "command -v podman failed (rc=127)"
  else
    for tb in "${TARBALLS[@]}"; do
      out_load=$(podman load -i "$tb" 2>&1)
      rc_load=$?
      if [ $rc_load -ne 0 ]; then
        add_fail "SA-KIT-06" "podman load failed for $(basename "$tb")" "re-save image archive with podman save" "podman load -i $tb (rc=$rc_load): $out_load"
      else
        LOADED+=("$(basename "$tb"): $(printf '%s' "$out_load" | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g')")
      fi
    done
  fi
fi

# 5. Extract expected image names/tags from settings file if provided (SA-KIT-07)
if [ -n "$SETTINGS_FILE" ]; then
  if [ ! -f "$SETTINGS_FILE" ]; then
    add_fail "SA-KIT-07" "Settings file not found" "pass valid --settings <all.yml>" "settings file missing: $SETTINGS_FILE"
  else
    while IFS= read -r img_val; do
      [ -n "$img_val" ] && EXPECT_IMAGES+=("$img_val")
    done < <(grep -E '^[[:space:]]*(portal_image|portal_nginx_image|vmware_ask_image|mysql|api|nginx):[[:space:]]+' "$SETTINGS_FILE" 2>/dev/null \
      | sed -E 's/#.*$//' | awk -F: '{val=$0; sub(/^[^:]+:[[:space:]]*/, "", val); gsub(/^["'\'' ]+|["'\'' ]+$/, "", val); if (val != "" && val !~ /\{\{/) print val}')
  fi
fi

if [ ${#EXPECT_IMAGES[@]} -gt 0 ]; then
  if ! command -v podman >/dev/null 2>&1; then
    add_fail "SA-KIT-05" "Podman CLI not found for image check" "install podman >= 4.4" "command -v podman failed"
  else
    for want_img in "${EXPECT_IMAGES[@]}"; do
      if ! podman image exists "$want_img" >/dev/null 2>&1; then
        add_fail "SA-KIT-07" "Expected image $want_img not present" "podman tag <loaded> $want_img or load missing tar" "podman image exists $want_img (rc=1): not found in local store"
      else
        NOTES+=("image present: $want_img")
      fi
    done
  fi
fi

# 6. Format plain-text summary (<= 100 cols, ANSI-free, failures first)
{
  printf '====================================================================================================\n'
  printf 'AIR-GAP KIT LOADER SUMMARY (site-automation %s)\n' "$VERSION"
  printf 'Kit: %s   Mode: %s   Run: %s UTC\n' "${KIT_DIR:-none}" "$([ $VERIFY_ONLY -eq 1 ] && echo verify-only || echo verify+load)" "$(date -u +%Y%m%d-%H%M%S)"
  printf '====================================================================================================\n\n'
  printf 'FAILURES (%d)\n' "${#FAILURES[@]}"
  if [ ${#FAILURES[@]} -eq 0 ]; then
    printf '  None.\n'
  else
    for i in "${!FAILURES[@]}"; do
      printf '  %s\n' "${FAILURES[$i]}"
      printf '    Cause: %s\n' "${CAUSES[$i]}"
    done
  fi
  printf '\nSUMMARY\n'
  printf '  Manifest files verified: %d\n' "$VERIFIED_COUNT"
  printf '  Image tarballs found:    %d\n' "${#TARBALLS[@]}"
  printf '  Images loaded:           %d\n' "${#LOADED[@]}"
  for n in "${NOTES[@]}"; do
    printf '  Note:   %s\n' "$n"
  done
  for l in "${LOADED[@]}"; do
    printf '  Loaded: %s\n' "$l"
  done
  printf '\n----------------------------------------------------------------------------------------------------\n'
  if [ ${#FAILURES[@]} -eq 0 ]; then
    printf 'RESULT:   PASS - Air-gap kit verified (%d files) and ready\n' "$VERIFIED_COUNT"
  else
    printf 'RESULT:   FAIL - %d issue(s) found; see FAILURES above\n' "${#FAILURES[@]}"
  fi
  printf 'FULL LOG: %s\n' "$LOG_FILE"
  printf '====================================================================================================\n'
} | tee "$LOG_FILE"

[ ${#FAILURES[@]} -eq 0 ]
