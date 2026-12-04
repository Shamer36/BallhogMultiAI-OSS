#!/usr/bin/env bash
# Install the optional, isolated Google adapter on a systemd Linux host.
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "$0")" && pwd)
repo=$(cd -- "$here/../.." && pwd)
base=/opt/messenger-google
home_dir=/var/lib/messenger-google
jail=$base/jail
status=/var/lib/messenger-google-status
user=messenger-google
[[ $EUID -eq 0 ]] || { echo 'запусти от root' >&2; exit 1; }
getent group messenger-gateway >/dev/null || { echo 'создай группу messenger-gateway и добавь в неё процесс шлюза' >&2; exit 1; }

cli_path=${1:-}
[[ $# -eq 1 && -f "$cli_path" && -r "$cli_path" ]] || { echo 'передай путь к официальному исполняемому файлу agy' >&2; exit 1; }
case "$(uname -sm)" in
  'Linux x86_64'|'Linux aarch64') ;;
  *) echo 'поддерживаются linux amd64 и arm64'; exit 1 ;;
esac
test -x /usr/bin/python3
for file in "$repo/personal_google.py" "$here"/{worker.py,acp_session.py,settings.json,messenger-text.md,messenger-google-login,messenger-google.socket,messenger-google@.service}; do
  test -s "$file"
done
install -d -m 0755 "$base"
stage=$(mktemp -d "$base/.install.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
install -m 0755 "$cli_path" "$stage/agy"

if ! id "$user" >/dev/null 2>&1; then
  useradd --system --user-group --home-dir "$home_dir" --no-create-home --shell /usr/sbin/nologin "$user"
fi
uid=$(id -u "$user")
gid=$(id -g "$user")
[[ "$uid" -ne 0 && "$(id -Gn "$user")" == "$user" && "$(getent passwd "$user" | cut -d: -f6-7)" == "$home_dir:/usr/sbin/nologin" ]] || {
  echo 'проверь отдельную системную учётную запись messenger-google' >&2; exit 1;
}
install -d -m 0700 -o "$user" -g "$user" "$home_dir"
# Make the immutable agent file's mount parents writable by the OAuth CLI
# without performing privileged writes below a service-owned home.
runuser -u "$user" -- mkdir -p -- "$home_dir/.gemini/config/agents"
install -d -m 0755 "$status" "$base/workspace" "$jail" "$jail/etc" "$jail/usr/bin" "$jail/dev" "$jail/proc" "$jail/sys" "$jail/run" "$jail/tmp" "$jail/var/lib" "$jail/opt/messenger-google/workspace"
# Minimal jail. Never bind host /etc, /home, /run, /opt or /var into it.
ln -sfn usr/lib "$jail/lib"
ln -sfn usr/lib64 "$jail/lib64"
ln -sfn usr/bin "$jail/bin"
# The host entry point is normally a python3.x symlink. Install the actual
# executable in the jail; its packaged stdlib and loader are mounted read-only.
install -m 0755 "$(readlink -e /usr/bin/python3)" "$jail/usr/bin/python3"
printf 'root:x:0:0:root:/root:/bin/false\n%s:x:%s:%s::%s:/bin/false\n' "$user" "$uid" "$gid" "$home_dir" > "$jail/etc/passwd"
printf 'root:x:0:\n%s:x:%s:\n' "$user" "$gid" > "$jail/etc/group"
chmod 0644 "$jail/etc/passwd" "$jail/etc/group"
rm -f -- "$status/ready"
install -m 0644 "$repo/personal_google.py" "$here"/{worker.py,acp_session.py,settings.json,messenger-text.md} "$base/"
install -m 0755 "$here/messenger-google-login" "$base/messenger-google-login"
ln -sfn "$base/messenger-google-login" /usr/local/bin/messenger-google-login
mv -f -- "$stage/agy" "$base/agy"
install -m 0644 "$here"/{messenger-google.socket,messenger-google@.service} /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/messenger-google.socket /etc/systemd/system/messenger-google@.service
systemctl daemon-reload
systemctl enable --now messenger-google.socket
/usr/bin/python3 -I "$base/personal_google.py" --check-isolation
echo 'клиент установлен. для входа запусти messenger-google-login в интерактивной консоли.'
