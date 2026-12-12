#!/usr/bin/env bash
# Build from a trusted release tag. Only the completed directory is published.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
out=$PWD
tag=
all=localhost/site-ee-all:1
windows=localhost/site-ee-windows:1
network=localhost/site-ee-network:1
mysql=docker.io/library/mysql:8.4
db=$mysql
nginx=docker.io/library/nginx:stable
api=docker.io/nuwcdivnpt/stig-manager:1.6.17
collections=yes
dry=no
usage() {
  echo "Usage: $0 [--tag TAG] [--out PARENT] [--ee-all IMAGE] [--ee-windows IMAGE]
  [--ee-network IMAGE] [--db-image IMAGE] [--nginx-image IMAGE] [--stigman-image IMAGE]
  [--stigman-db-image IMAGE] [--no-collections] [--dry-run]"
}
while (($#)); do
  case $1 in
    --tag) tag=${2:?}; shift ;;
    --out) out=${2:?}; shift ;;
    --ee-all) all=${2:?}; shift ;;
    --ee-windows) windows=${2:?}; shift ;;
    --ee-network) network=${2:?}; shift ;;
    --db-image) db=${2:?}; shift ;;
    --nginx-image) nginx=${2:?}; shift ;;
    --stigman-image) api=${2:?}; shift ;;
    --stigman-db-image) mysql=${2:?}; shift ;;
    --no-collections) collections=no ;;
    --dry-run) dry=yes ;;
    -h|--help) usage; exit ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done
cd "$root"
if [[ -z $tag ]]; then
  if [[ -s VERSION ]]; then tag=$(<VERSION)
  else tag=$(awk '/^## [0-9]/{print $2; exit}' CHANGELOG.md); fi
  tag=v${tag#v}
  if git show-ref --verify --quiet "refs/tags/${tag#v}" && ! git show-ref --verify --quiet "refs/tags/$tag"; then tag=${tag#v}; fi
fi
[[ $tag =~ ^[[:alnum:]][[:alnum:]_.-]*$ ]] || { echo "Invalid release tag" >&2; exit 2; }
dest=$out/site-automation-class-kit-${tag#v}
ref=refs/tags/$tag
req=collections/requirements.yml
if ! git cat-file -e "$ref:$req" 2>/dev/null; then req=ee/all-in-one/requirements.yml; fi
images=("$all" "$windows" "$network" "$db" "$nginx" "$api")
names=(all windows network report-db nginx stigman)
why=("all-in-one jobs, site portal and VMware Ask" "Windows, AD and SQL jobs" "network jobs"
     "report DB" "portal proxy and STIG Manager proxy" "STIG Manager API")
if [[ $mysql == "$db" ]]; then why[3]+=" and STIG Manager DB"
else images+=("$mysql"); names+=(stigman-db); why+=("STIG Manager DB"); fi
for img in "${images[@]}"; do
  [[ $img =~ ^[[:alnum:]][[:alnum:]_./:-]*:[[:alnum:]_.-]+$ ]] || { echo "Use a tagged image without credentials" >&2; exit 2; }
done
plan() {
  echo "Site Automation $tag -> $dest"
  echo "repo/ complete git archive of $tag including default settings (exclude only .site-local and logo images)"
  for i in "${!images[@]}"; do echo "images/${names[i]}.tar  ${images[i]}  ${why[i]}"; done
  if [[ $collections == yes ]]; then echo "collections/ ansible-galaxy collection download from $req"
  else echo "collections/ SKIPPED (--no-collections, offline)"; fi
  echo "guides/ release PDFs, README.txt, KIT-INDEX.txt and SHA256SUMS"
}
plan
[[ $dry == no ]] || exit 0
commit=$(git rev-parse --verify "$ref^{commit}") || { echo "Fetch the release tag $tag first" >&2; exit 1; }
[[ ! -e $dest && ! -L $dest ]] || { echo "Destination exists" >&2; exit 1; }
mkdir -p -- "$out"
stage=$(mktemp -d -- "$out/.class-kit.XXXXXXXX")
trap 'rm -rf -- "${stage:?}"' EXIT
mkdir "$stage"/{repo,images,collections,guides}
python3 -B - "$commit" "$stage/repo" <<'PY'
import re, subprocess, sys
from pathlib import Path
sys.path.insert(0, "tests")
import check_public as public

rev, target = sys.argv[1:]
exclude = re.compile(
    r"(^|/)\.site-local(/|$)|(^|/)(logos?/.*|[^/]*logo[^/]*)\.(png|svg|jpe?g|gif|ico|webp)$", re.I)
credential = re.compile(
    r"(^|/)(secrets?|credentials?)/|(^|/)(\.vault_pass.*|vault-password.*|"
    r"\.env([.-].*)?|\.netrc|\.pgpass|\.npmrc|\.docker/config\.json|auth\.json|"
    r"id_(rsa|ed25519|ecdsa|dsa).*|kubeconfig|.*\.pem|.*\.env|.*\.(key|p12|pfx|jks|kdbx)|"
    r"(?:.*[._-])?(credentials?|secrets?|passwords?|vault|tokens?)(\.(yml|yaml|txt|env|json|ini|cfg|conf|csv|xml|toml|bak|pem))?)$", re.I)
known = {"aap/credential_types/keystore_password.yml", "roles/vmware_vm/tasks/credential.yml", "docs/SECRETS.md"}
private = re.compile(rb"^[ \t]*-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|^\$ANSIBLE_VAULT;|(?:ghp_|github_pat_)[a-zA-Z0-9_]{30,}", re.M)
entries = subprocess.check_output(["git","ls-tree","-rz",rev]).decode().split("\0")
paths = []
for item in filter(None, entries):
    meta, name = item.split("\t", 1)
    if exclude.search(name):
        continue
    if not meta.startswith("100") or any(c in name for c in "\n\r\\") or "../" in name:
        sys.exit("Unsupported archive entry: " + name)
    paths.append(name)
if not paths:
    sys.exit("Empty release")
with subprocess.Popen(["git","--literal-pathspecs","archive",rev,"--",*paths], stdout=subprocess.PIPE) as archive:
    subprocess.run(["tar","-xf","-","-C",target],stdin=archive.stdout,check=True)
    if archive.wait():
        sys.exit("git archive failed")
files = {p.relative_to(target).as_posix():p for p in Path(target).rglob("*") if p.is_file()}
if set(paths) != set(files) or any(map(exclude.search, files)):
    sys.exit("Archive path/count mismatch")
words = public.private_words()
for name, path in files.items():
    data = path.read_bytes()
    cert = name.endswith(".pem") and data.lstrip().startswith(b"-----BEGIN CERTIFICATE-----")
    literal = path.suffix in (".yaml", ".yml", ".ini", ".conf", ".json") and re.search(
        rb"""^[ \t]*["']?(?:password|client_secret|api_key|access_token)["']?\s*[:=][ \t]*["']?(?!lookup[(])[A-Za-z0-9_+/-]{5,}""",
        data, re.I | re.M)
    if (credential.search(name) and name not in known and not cert) or private.search(data) or literal:
        sys.exit("Refusing potential credential: " + name)
    if name.startswith("vendor/") or name == "tests/check_public.py":
        continue  # same upstream boundary as tests/check_public.py
    if public.check(str(path), words):
        sys.exit("Public check failed: " + name)
print("Checked",len(files),"release files")
PY
cp "$stage"/repo/guides/*.pdf "$stage/guides/"
if [[ $collections == yes ]]; then
  ansible-galaxy collection download -r "$stage/repo/$req" -p "$stage/collections"
  compgen -G "$stage/collections/*.tar.gz" >/dev/null || { echo "No collection tarballs" >&2; exit 1; }
fi
for i in "${!images[@]}"; do
  img=${images[i]}
  podman image exists "$img" || podman pull "$img"
  podman save -o "$stage/images/${names[i]}.tar" "$img"
  test -s "$stage/images/${names[i]}.tar"
done
(
  cd "$stage"
  echo "for a new site only - never copy repo/ over an existing site's tree (it carries default settings files)" > README.txt
  plan > KIT-INDEX.txt
  echo "Commit $commit. Sizes in bytes" >> KIT-INDEX.txt
  du -sb --count-links repo images collections guides images/* >> KIT-INDEX.txt
  find repo images collections guides README.txt KIT-INDEX.txt -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS
)
mv -T -- "$stage" "$dest"
echo "Built $dest"
