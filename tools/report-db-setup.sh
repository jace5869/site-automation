#!/usr/bin/env bash
# report-db-setup.sh - the report history database (MySQL 8.4 or 8.0, or MariaDB 10.5 or newer) for site-automation, in its
# own rootful podman container on this host. Separate from any other database on the host (STIG Manager's stays untouched).
#
# What it does, in order (safe to run again: each step checks first and skips what is already there):
#   1. checks: root, podman, the port is free
#   2. the image is on this host (never pulled unless PULL=1): a missing one stops here, nothing changed, with the steps
#   3. makes the data folder and the passwords file (/root/report-db.env, readable by root only)
#   4. starts the container, waits until the database answers and prints its engine and version
#   5. creates the database and two accounts: report_writer (AAP writes) and report_reader (read only)
#   6. makes it start at boot (a Quadlet unit on podman 4.4+, else a generated systemd unit)
#   7. opens the port in firewalld to the AAP execution nodes only
#   8. prints what to put in AAP's "Report database" credential
#
# Usage, as root:
#   AAP_SOURCES="192.0.2.21 192.0.2.22" bash report-db-setup.sh
# Settings (environment variables, all optional except AAP_SOURCES for the firewall):
#   IMAGE        the MySQL image, on this host (default localhost/mysql:8.4; one setting per enclave)
#                MariaDB instead (1.159.1): IMAGE=localhost/mariadb:10.11 (any 10.5 or newer; found from the name or the image)
#   ENGINE       mysql or mariadb, when the image's name and labels do not say it (default: found from the image)
#   UPSTREAM     where it comes from         (default docker.io/library/mysql:8.4, MariaDB: docker.io/library/mariadb:<tag>;
#                said in the steps when IMAGE is missing)
#   PULL=1       pull IMAGE when it is missing: only for an enclave whose registry this host reaches
#   TLS_VERIFY   with PULL=1: false for a registry whose certificate podman does not trust (default true)
#   NAME         the container's name        (default report-db)
#   PORT         the port on this host       (default 3309; 3306 and 3307 may already be used by other databases)
#   DATA_DIR     where the data lives        (default /var/lib/report-db)
#   DB_NAME      the database                (default site_reports)
#   AAP_SOURCES  the AAP execution nodes' addresses (or names, looked up), space separated: only they may reach the port
#   AAP_HOSTS    which client hosts the accounts accept, MySQL style (default '%'; e.g. '192.0.2.%')
#   SKIP_SYSTEMD=1 / SKIP_FIREWALL=1   leave those steps out
set -euo pipefail

IMAGE="${IMAGE:-localhost/mysql:8.4}"
ENGINE="${ENGINE:-}"
PULL="${PULL:-0}"
TLS_VERIFY="${TLS_VERIFY:-true}"
# MariaDB or MySQL: ENGINE when given, else the image's name, else (an image on this host) its labels and environment
# (a renamed image); once the server answers, its own VERSION() decides
case "$ENGINE" in
  ""|mysql|mariadb) ;;
  *) printf '\nSTOPPED: ENGINE=%s - mysql or mariadb\n' "$ENGINE" >&2; exit 1 ;;
esac
ENGINE_GIVEN="$ENGINE"
engine_of() {
  case "$1" in *[Mm][Aa][Rr][Ii][Aa][Dd][Bb]*) echo mariadb; return ;; esac
  if [ "${2:-}" = inspect ] && podman image inspect --format '{{json .Config.Labels}} {{json .Config.Env}}' "$1" 2>/dev/null \
       | grep -qi 'mariadb'; then
    echo mariadb
  else
    echo mysql
  fi
}
[ -n "$ENGINE" ] || ENGINE=$(engine_of "$IMAGE")
# Red Hat's (sclorg) MySQL / MariaDB images run as UID 27 with their data in /var/lib/mysql/data: not supported here
# (1.159.1 gate) - found by its Red Hat registry (registry.redhat.io, registry.access.redhat.com, quay.io/sclorg), its labels
# (com.redhat.component) or user 27 - never by a local name alone. Only the official docker.io/library/mysql and mariadb images (or copies of them under another name).
unsupported() {
  local what
  what=$(podman image inspect --format '{{.Config.User}} {{range $k, $v := .Config.Labels}}{{$k}} {{end}}' "$1" 2>/dev/null || true)
  case "$1" in
    registry.redhat.io/*|registry.access.redhat.com/*|quay.io/sclorg/*) return 0 ;;
  esac
  case "$what" in
    "27 "*|"27:"*|*" com.redhat.component "*) return 0 ;;     # the image's user and its label keys (never values, never its name)
  esac
  return 1
}
stop_unsupported() {
  die "SA-REPORTDB-01: $1 is a Red Hat (sclorg) database image (user 27, data in /var/lib/mysql/data) - not supported. Nothing was changed. Use the official image: docker.io/library/mysql:8.4, mysql:8.0 or mariadb:10.5 or newer (docs/REPORT_DATABASE.md)"
}
if [ "$ENGINE" = mariadb ]; then
  tag="${IMAGE##*/}"
  case "$tag" in *:*) tag="${tag##*:}" ;; *) tag=11.4 ;; esac
  UPSTREAM="${UPSTREAM:-docker.io/library/mariadb:$tag}"
elif [[ "${IMAGE##*/}" == mysql:* ]]; then
  UPSTREAM="${UPSTREAM:-docker.io/library/${IMAGE##*/}}"     # mysql:8.0 or mysql:8.4 - its own tag
else
  UPSTREAM="${UPSTREAM:-docker.io/library/mysql:8.4}"
fi
NAME="${NAME:-report-db}"
PORT="${PORT:-3309}"
DATA_DIR="${DATA_DIR:-/var/lib/report-db}"
DB_NAME="${DB_NAME:-site_reports}"
AAP_SOURCES="${AAP_SOURCES:-}"
AAP_HOSTS="${AAP_HOSTS:-%}"
ENV_FILE="${ENV_FILE:-/root/report-db.env}"
SKIP_SYSTEMD="${SKIP_SYSTEMD:-0}"
SKIP_FIREWALL="${SKIP_FIREWALL:-0}"

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok: %s\n' "$*"; }
die()  { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }
# the image is not here: how to bring it in (an air-gapped host pulls nothing)
no_image() {
  local tar
  tar="$(basename "${UPSTREAM%%:*}")-${UPSTREAM##*:}.tar"
  printf '\nSTOPPED: the image %s is not on this host. Nothing was changed.\n' "$IMAGE" >&2
  printf 'Its upstream image: %s. Bring it in:\n' "$UPSTREAM" >&2
  printf '  On a connected machine:\n    podman pull %s\n    podman save -o %s %s\n' "$UPSTREAM" "$tar" "$UPSTREAM" >&2
  printf '  Copy %s to this host, then as root:\n    podman load -i %s\n' "$tar" "$tar" >&2
  [ "$UPSTREAM" = "$IMAGE" ] || printf '    podman tag %s %s\n' "$UPSTREAM" "$IMAGE" >&2
  printf 'Then run this script again. (A host that reaches a registry with it: IMAGE=<its name> PULL=1.)\n' >&2
  exit 1
}

# ---- 1. checks --------------------------------------------------------------
say "1. Checks"
[ "$(id -u)" -eq 0 ] || [ "${ALLOW_NON_ROOT:-0}" = 1 ] || die "run as root (sudo -i), the container is rootful"
command -v podman >/dev/null || die "podman is not installed (dnf install podman)"
ok "podman $(podman --version | awk '{print $3}')"
if podman container exists "$NAME"; then
  ok "container $NAME already exists - steps 2 to 4 skipped"
  EXISTS=1
else
  EXISTS=0
  if ss -ltnH "( sport = :$PORT )" | grep -q .; then
    die "port $PORT is already in use on this host - pick another: PORT=3310 bash $0"
  fi
  ok "port $PORT is free"
fi

# ---- 2. the image -----------------------------------------------------------
# before anything is changed. An existing container keeps the image it runs (the start-at-boot unit gets that one).
UNIT_IMAGE="$IMAGE"
if [ "$EXISTS" = 1 ]; then
  UNIT_IMAGE=$(podman ps -a --filter "name=^${NAME}\$" --format '{{.Image}}' | head -n 1)
  [ "$UNIT_IMAGE" = "$IMAGE" ] || ok "$NAME runs $UNIT_IMAGE - kept (IMAGE is $IMAGE; see step 6)"
  [ -n "$ENGINE_GIVEN" ] || ENGINE=$(engine_of "$UNIT_IMAGE" inspect)
  ! unsupported "$UNIT_IMAGE" || stop_unsupported "$UNIT_IMAGE"
else
  say "2. The image $IMAGE"
  if podman image exists "$IMAGE"; then
    ok "on this host"
    [ -n "$ENGINE_GIVEN" ] || ENGINE=$(engine_of "$IMAGE" inspect)
  elif [ "$PULL" = 1 ]; then
    podman pull --tls-verify="$TLS_VERIFY" "$IMAGE" || no_image
    ok "pulled (PULL=1)"
    [ -n "$ENGINE_GIVEN" ] || ENGINE=$(engine_of "$IMAGE" inspect)
  else
    no_image
  fi
  ! unsupported "$IMAGE" || stop_unsupported "$IMAGE"
fi

# ---- 3. data folder and passwords ---------------------------------------------
say "3. Data folder and passwords"
mkdir -p "$DATA_DIR"
# once the container runs, MySQL owns the folder (rootless: as a sub-uid we may not chmod) - its mode is left as it is
if [ "$EXISTS" = 0 ]; then
  chmod 700 "$DATA_DIR"
elif ! chmod 700 "$DATA_DIR" 2>/dev/null; then
  ok "$DATA_DIR is the container's now - its mode left as it is"
fi
ok "$DATA_DIR"
if [ -f "$ENV_FILE" ]; then
  ok "$ENV_FILE exists - its passwords are kept"
else
  umask 077
  gen() { head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24; }
  {
    echo "MYSQL_ROOT_PASSWORD=$(gen)"
    echo "REPORT_WRITER_PASSWORD=$(gen)"
    echo "REPORT_READER_PASSWORD=$(gen)"
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  ok "$ENV_FILE written (root only)"
fi
# shellcheck disable=SC1090
. "$ENV_FILE"
# the container gets only the root password (the accounts' passwords stay in $ENV_FILE). MariaDB: both names - newer
# images read MARIADB_ROOT_PASSWORD, older 10.5.x tags only MYSQL_ROOT_PASSWORD.
CT_ENV="${ENV_FILE%.env}.container.env"
ct_env() {
  if [ "$ENGINE" = mariadb ]; then
    ( umask 077; printf 'MARIADB_ROOT_PASSWORD=%s\nMYSQL_ROOT_PASSWORD=%s\n' "$MYSQL_ROOT_PASSWORD" "$MYSQL_ROOT_PASSWORD" > "$CT_ENV" )
  else
    ( umask 077; echo "MYSQL_ROOT_PASSWORD=$MYSQL_ROOT_PASSWORD" > "$CT_ENV" )
  fi
}
ct_env
# the health check: a ping, no login needed - MySQL's mysqladmin, MariaDB's mariadb-admin (11.x images have no
# mysqladmin; healthcheck.sh needs its own login, which a restored data folder may lack)
health() {
  if [ "$ENGINE" = mariadb ]; then
    echo 'mariadb-admin ping -h 127.0.0.1 --silent'
  else
    echo 'mysqladmin ping -h 127.0.0.1 --silent'
  fi
}
# the client in the container, whatever the engine guess: mariadb (MariaDB 11.x images have no mysql), else mysql
CLIENT=mysql
client() {
  podman exec "$NAME" sh -c 'command -v mariadb || command -v mysql' 2>/dev/null | head -n 1
}

# ---- 4. the container -----------------------------------------------------------
if [ "$EXISTS" = 0 ]; then
  say "4. Start $NAME on port $PORT"
  podman run -d --name "$NAME" --pull=never \
    -p "$PORT:3306" \
    -v "$DATA_DIR:/var/lib/mysql:Z" \
    --env-file "$CT_ENV" \
    --health-cmd "$(health)" --health-interval 30s \
    "$IMAGE" >/dev/null
  ok "started"
fi
podman start "$NAME" >/dev/null 2>&1 || true
# The root password reaches the client by name only (-e MYSQL_PWD): never on a command line a process listing shows.
export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"
printf '   waiting for the database'
for _ in $(seq 1 60); do
  c=$(client) || true
  [ -z "$c" ] || CLIENT="$c"
  if podman exec -e MYSQL_PWD "$NAME" "$CLIENT" -uroot -h 127.0.0.1 -e "SELECT 1" >/dev/null 2>&1; then
    echo " - answering"
    break
  fi
  printf '.'
  sleep 3
done
podman exec -e MYSQL_PWD "$NAME" "$CLIENT" -uroot -h 127.0.0.1 -e "SELECT 1" >/dev/null 2>&1 \
  || die "the database did not answer in 3 minutes - look at: podman logs $NAME"
# the engine and version the server itself says (it wins over the image's name)
VERSION=$(podman exec -e MYSQL_PWD "$NAME" "$CLIENT" -uroot -h 127.0.0.1 -N -B -e "SELECT VERSION()" 2>/dev/null | head -n 1)
case "$VERSION" in *[Mm]aria[Dd][Bb]*) SERVER=mariadb ;; *) SERVER=mysql ;; esac
if [ "$SERVER" != "$ENGINE" ]; then
  ok "the server is $SERVER, not $ENGINE as the image's name said - $SERVER from here on (ENGINE=$SERVER says it next time)"
  ENGINE=$SERVER
  ct_env
fi
if [ "$ENGINE" = mariadb ]; then
  ok "MariaDB ${VERSION%%-*} (client $CLIENT)"
  mv="${VERSION%%-*}"
  printf '%s\n10.5.0\n' "$mv" | sort -V -C -r 2>/dev/null \
    || die "MariaDB $mv is older than 10.5, the oldest the report database supports - use a 10.5 or newer image"
else
  ok "MySQL ${VERSION%%-*}"
fi

# ---- 5. database and accounts -----------------------------------------------------
say "5. Database $DB_NAME and the two accounts"
# MariaDB: utf8mb4_unicode_ci (utf8mb4_0900_ai_ci only from 11.4.5) and mysql_native_password, which PyMySQL logs in
# with; MySQL 8.4: its own defaults (caching_sha2_password)
if [ "$ENGINE" = mariadb ]; then
  COLLATION=utf8mb4_unicode_ci
  W_AUTH="IDENTIFIED VIA mysql_native_password USING PASSWORD('$REPORT_WRITER_PASSWORD')"
  R_AUTH="IDENTIFIED VIA mysql_native_password USING PASSWORD('$REPORT_READER_PASSWORD')"
else
  COLLATION=utf8mb4_0900_ai_ci
  W_AUTH="IDENTIFIED BY '$REPORT_WRITER_PASSWORD'"
  R_AUTH="IDENTIFIED BY '$REPORT_READER_PASSWORD'"
fi
# The password is set when the account is made. An existing account (1.159.1 gate: never the same password again,
# which a password-history policy refuses): MariaDB - set again only when its login or password differs from
# $ENV_FILE; MySQL - kept as it is (its stored password cannot be compared), said.
account() {   # account <user> <password> -> new | same | diff | kept
  local q st
  if [ "$ENGINE" = mariadb ]; then
    q="SELECT CONCAT(plugin, IF(authentication_string = PASSWORD('$2'), ' same', ' diff')) FROM mysql.user WHERE user = '$1' AND host = '$AAP_HOSTS'"
  else
    q="SELECT plugin FROM mysql.user WHERE user = '$1' AND host = '$AAP_HOSTS'"
  fi
  # The query (it holds the password on MariaDB) goes in on stdin. A lookup that fails stops here: never taken as "new".
  st=$(printf '%s;\n' "$q" | podman exec -i -e MYSQL_PWD "$NAME" "$CLIENT" -uroot -h 127.0.0.1 -N -B 2>/dev/null) \
    || die "SA-REPORTDB-02: could not read the account $1 in $NAME (mysql.user). Nothing was changed for it. Check: podman logs $NAME"
  st=${st%%$'\n'*}
  case "$st" in
    "") echo new ;;
    "mysql_native_password same") echo same ;;
    *" same"|*" diff") echo diff ;;
    *) echo kept ;;
  esac
}
ALTERS=""
for a in "report_writer W" "report_reader R"; do
  set -- $a
  st=$(account "$1" "$([ "$2" = W ] && echo "$REPORT_WRITER_PASSWORD" || echo "$REPORT_READER_PASSWORD")") || exit 1
  auth="$([ "$2" = W ] && echo "$W_AUTH" || echo "$R_AUTH")"
  case "$st" in
    new)  ok "$1: made" ;;
    same) ok "$1: there, its login and password as in $ENV_FILE - unchanged" ;;
    diff) ALTERS="$ALTERS ALTER USER '$1'@'$AAP_HOSTS' $auth;"; ok "$1: there - its login/password set again from $ENV_FILE" ;;
    kept) ok "$1: there - its password kept as it is (to set it from $ENV_FILE: docs/REPORT_DATABASE.md, ALTER USER)" ;;
  esac
done
podman exec -i -e MYSQL_PWD "$NAME" "$CLIENT" -uroot <<SQL
CREATE DATABASE IF NOT EXISTS \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE $COLLATION;
CREATE USER IF NOT EXISTS 'report_writer'@'$AAP_HOSTS' $W_AUTH;
CREATE USER IF NOT EXISTS 'report_reader'@'$AAP_HOSTS' $R_AUTH;
$ALTERS
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW
  ON \`$DB_NAME\`.* TO 'report_writer'@'$AAP_HOSTS';
GRANT SELECT, SHOW VIEW ON \`$DB_NAME\`.* TO 'report_reader'@'$AAP_HOSTS';
FLUSH PRIVILEGES;
SQL
ok "database $DB_NAME ($COLLATION), accounts report_writer and report_reader (from hosts '$AAP_HOSTS')"

# ---- 6. start at boot -------------------------------------------------------------
if [ "$SKIP_SYSTEMD" = 1 ]; then
  say "6. Start at boot - skipped (SKIP_SYSTEMD=1)"
elif [ -f "/etc/containers/systemd/$NAME.container" ] || [ -f "/etc/systemd/system/container-$NAME.service" ]; then
  say "6. Start at boot - already set up"
  # a unit from before 1.50.0 names the pulled image: it keeps working while that image is here. Never restarted here.
  q="/etc/containers/systemd/$NAME.container"
  if [ -f "$q" ] && ! grep -qx "Image=$IMAGE" "$q"; then
    old=$(sed -n 's/^Image=//p' "$q")
    ok "the unit names $old, not $IMAGE - kept, nothing restarted. To switch, at a quiet time:"
    printf '     podman tag %s %s\n' "$old" "$IMAGE"
    printf '     in %s: Image=%s (podman 4.6 or newer: Pull=never under it)\n' "$q" "$IMAGE"
    printf '     systemctl daemon-reload; systemctl restart %s   (the database is down a few seconds)\n' "$NAME"
  fi
else
  say "6. Start at boot"
  podver=$(podman --version | awk '{print $3}')
  LABEL=MySQL
  [ "$ENGINE" = mysql ] || LABEL=MariaDB
  if [ -d /etc/containers/systemd ] && printf '%s\n4.4.0\n' "$podver" | sort -V -C -r 2>/dev/null; then
    # Pull=never: podman 4.6 and newer know it (4.4 and 4.5 refuse the unit); the container runs --pull=never anyway
    PULL_LINE=""
    if printf '%s\n4.6.0\n' "$podver" | sort -V -C -r 2>/dev/null; then PULL_LINE=$'Pull=never\n'; fi
    cat > "/etc/containers/systemd/$NAME.container" <<UNIT
[Unit]
Description=Report history database ($LABEL) for site-automation

[Container]
ContainerName=$NAME
Image=$UNIT_IMAGE
${PULL_LINE}PublishPort=$PORT:3306
Volume=$DATA_DIR:/var/lib/mysql:Z
EnvironmentFile=$CT_ENV
HealthCmd=$(health)
HealthInterval=30s

[Service]
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
    podman stop "$NAME" >/dev/null && podman rm "$NAME" >/dev/null
    systemctl daemon-reload
    systemctl start "$NAME.service"
    ok "Quadlet unit /etc/containers/systemd/$NAME.container (systemctl status $NAME)"
  else
    podman generate systemd --new --name "$NAME" > "/etc/systemd/system/container-$NAME.service"
    systemctl daemon-reload
    podman stop "$NAME" >/dev/null && podman rm "$NAME" >/dev/null
    systemctl enable --now "container-$NAME.service"
    ok "systemd unit container-$NAME.service (systemctl status container-$NAME)"
  fi
fi

# ---- 7. firewall -------------------------------------------------------------------
if [ "$SKIP_FIREWALL" = 1 ]; then
  say "7. Firewall - skipped (SKIP_FIREWALL=1)"
elif ! systemctl is-active --quiet firewalld; then
  say "7. Firewall - firewalld is not running: limit port $PORT to the AAP nodes another way"
elif [ -z "$AAP_SOURCES" ]; then
  say "7. Firewall - AAP_SOURCES not given: port $PORT stays closed; run again with AAP_SOURCES=\"<addresses>\""
else
  say "7. Firewall: port $PORT for $AAP_SOURCES only"
  added=0
  for src in $AAP_SOURCES; do
    # firewalld takes addresses only: a host name is looked up first
    addr="$src"
    if ! [[ "$src" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(/[0-9]+)?$ ]]; then
      addr=$(getent ahostsv4 "$src" | awk 'NR==1 {print $1}')
      [ -n "$addr" ] || die "AAP_SOURCES: $src is not an IPv4 address and no address was found for it (getent hosts $src)"
    fi
    rule="rule family=ipv4 source address=$addr port port=$PORT protocol=tcp accept"
    if firewall-cmd --permanent --query-rich-rule="$rule" >/dev/null 2>&1; then
      ok "$src${addr:+ ($addr)} - already allowed"
    else
      firewall-cmd --permanent --add-rich-rule="$rule" >/dev/null
      added=1
      ok "$src ($addr)"
    fi
  done
  if [ "$added" = 1 ]; then
    firewall-cmd --reload >/dev/null
    # a firewalld reload can drop the rules podman made for its containers' networks (every container on this
    # host, not only this one): podman puts them back, nothing is stopped or restarted
    podman network reload --all >/dev/null 2>&1 \
      && ok "firewall reloaded; podman's network rules put back (podman network reload --all)" \
      || echo "   NOTE: run 'podman network reload --all' now - the firewall reload may have cut the containers' networks"
  else
    ok "nothing new - firewall not reloaded"
  fi
fi

# ---- 8. what AAP needs -------------------------------------------------------------
say "8. Done. In AAP, a \"Report database\" credential with:"
cat <<INFO
   host:      $(hostname -f)
   port:      $PORT
   database:  $DB_NAME
   user:      report_writer
   password:  the REPORT_WRITER_PASSWORD line of $ENV_FILE  (sudo grep WRITER $ENV_FILE)
   (report_reader / REPORT_READER_PASSWORD is for read-only use, e.g. a dashboard later)
   engine:    $([ "$ENGINE" = mariadb ] && echo MariaDB || echo MySQL) ${VERSION%%-*}

   Check from an AAP node:  nc -zv $(hostname -f) $PORT
   Logs:                    podman logs $NAME
INFO
