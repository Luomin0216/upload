#!/usr/bin/env bash
# Ubuntu, single IPv4 server. Existing Caddy serves /usr/share/caddy on HTTP port 80.
set -euo pipefail
die() { echo "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "Use sudo bash deploy/public_workbench.sh PUBLIC_IPV4"
ip=$(python3 -c 'import sys,ipaddress; a=ipaddress.IPv4Address(sys.argv[1]); assert a.is_global; print(a)' "${1:-}")
root=/usr/share/caddy
dir=/etc/caddy/forge-public
unit=forge-public.service
cb=/snap/bin/certbot
[[ -x $cb ]] || cb=$(command -v certbot || true)
[[ -x $cb ]] || die 'Install Certbot 5.4+ first: sudo snap install --classic certbot'
dpkg --compare-versions "$("$cb" --version | awk '{print $2}')" ge 5.4.0 || die 'Certbot 5.4+ required'
[[ -x /usr/bin/caddy && -d $root ]] || die "Check Caddy installation and webroot"
getent group caddy >/dev/null
if ! systemctl is-active --quiet "$unit" && [[ -n $(ss -H -lnt 'sport = :8443') ]]; then die 'TCP 8443 is occupied'; fi
[[ $(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8005/workbench) == 200 ]] || die "Enable workbench and restart port 8005 first"
[[ $(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8005/workbench/api/state) == 401 ]] || die "Authorization check failed"
install -d -m 755 "$root/.well-known/acme-challenge"
probe=$(mktemp "$root/.well-known/acme-challenge/forge-XXXXXXXX")
trap 'rm -f "$probe"' EXIT
echo test > "$probe"
chmod 644 "$probe"
[[ $(curl -fsS -H "Host: $ip" "http://127.0.0.1/.well-known/acme-challenge/${probe##*/}") == test ]] || die "Port 80 webroot check failed"
name=forge-$ip
install -d -o root -g caddy -m 750 "$dir"
cat > "$dir/Caddyfile" <<CFG
{
    admin off
    auto_https off
    default_sni $ip
}
https://:8443 {
    tls $dir/fullchain.pem $dir/privkey.pem
    @forge {
        host $ip
        path /workbench /workbench/ /workbench/ui/work.js /workbench/ui/style.css /workbench/api/state /workbench/api/tasks/* /workbench/api/actions
    }
    handle @forge {
        reverse_proxy 127.0.0.1:8005 {
            header_up Host 127.0.0.1:8005
            header_up -X-Forwarded-For
            header_up -Forwarded
        }
    }
    handle {
        respond 404
    }
}
CFG
cat > "$dir/deploy" <<'HOOK'
#!/bin/bash
set -eu
d=/etc/caddy/forge-public
for f in fullchain.pem privkey.pem; do
    install -o root -g caddy -m 640 "$RENEWED_LINEAGE/$f" "$d/$f.new"
    mv "$d/$f.new" "$d/$f"
done
/usr/bin/caddy validate --config "$d/Caddyfile" --adapter caddyfile
if systemctl is-active --quiet forge-public.service; then systemctl restart forge-public.service; fi
HOOK
chmod 700 "$dir/deploy"
"$cb" certonly --cert-name "$name" --preferred-profile shortlived --webroot -w "$root" --ip-address "$ip" --deploy-hook "$dir/deploy" --keep-until-expiring
RENEWED_LINEAGE="/etc/letsencrypt/live/$name" "$dir/deploy"
cat > "/etc/systemd/system/$unit" <<'UNIT'
[Unit]
Description=Forge workbench HTTPS proxy
After=network-online.target
[Service]
User=caddy
Group=caddy
ExecStart=/usr/bin/caddy run --config /etc/caddy/forge-public/Caddyfile --adapter caddyfile
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/forge-renew.service <<UNIT
[Unit]
Description=Renew Forge IP certificate
[Service]
Type=oneshot
ExecStart=$cb renew --cert-name $name --quiet --deploy-hook $dir/deploy
UNIT
cat > /etc/systemd/system/forge-renew.timer <<'UNIT'
[Unit]
Description=Check Forge certificate twice per day
[Timer]
OnCalendar=*-*-* 03,15:00:00
RandomizedDelaySec=900
Persistent=true
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now forge-renew.timer "$unit"
sleep 2
base="https://$ip:8443/workbench"
check() { curl --noproxy '*' --connect-to "$ip:8443:127.0.0.1:8443" -sS -o /dev/null -w '%{http_code}' "$1"; }
[[ $(check "$base") == 200 && $(check "$base/api/state") == 401 && $(check "https://$ip:8443/health") == 404 ]] || die "Check sudo journalctl -u forge-public -n 40"
echo "Ready: $base"
