from __future__ import annotations


LINUX_BASIC_COLLECT = {
    "id": "linux_basic_collect",
    "target_asset_types": ["host_linux"],
    "commands": [
        {
            "id": "collect_syslog",
            "command": "if [ -r /var/log/syslog ]; then tail -n 1000 /var/log/syslog; elif [ -r /var/log/messages ]; then tail -n 1000 /var/log/messages; elif command -v journalctl >/dev/null 2>&1; then journalctl -n 1000 --no-pager 2>/dev/null || echo 'SMARTOPS_NO_LOG_SOURCE: system journal is not readable'; else echo 'SMARTOPS_NO_LOG_SOURCE: no readable system log'; fi",
            "source_type": "system_log",
            "timeout": 15,
        },
        {
            "id": "collect_auth_log",
            "command": "if [ -r /var/log/auth.log ]; then tail -n 1000 /var/log/auth.log; elif [ -r /var/log/secure ]; then tail -n 1000 /var/log/secure; elif command -v journalctl >/dev/null 2>&1; then journalctl -u ssh -u sshd -n 1000 --no-pager 2>/dev/null || echo 'SMARTOPS_NO_LOG_SOURCE: authentication journal is not readable'; else echo 'SMARTOPS_NO_LOG_SOURCE: no readable authentication log'; fi",
            "source_type": "auth_log",
            "timeout": 15,
        },
        {
            "id": "collect_resource_snapshot",
            "command": "uptime; df -h; free -m; ss -s",
            "source_type": "host_status",
            "timeout": 10,
        },
    ],
}

NGINX_BASIC_COLLECT = {
    "id": "nginx_basic_collect",
    "target_asset_types": ["nginx"],
    "commands": [
        {"id": "collect_nginx_error", "command": "tail -n 1000 /var/log/nginx/error.log 2>/dev/null", "source_type": "nginx_error_log", "timeout": 15},
        {
            "id": "collect_nginx_access_5xx",
            "command": "tail -n 5000 /var/log/nginx/access.log 2>/dev/null | awk '$9 >= 500 {print}' | tail -n 500",
            "source_type": "nginx_access_5xx",
            "timeout": 20,
        },
        {
            "id": "check_nginx_service_status",
            "command": "systemctl is-active nginx 2>&1; status=$?; echo SMARTOPS_EXIT_CODE=$status; exit $status",
            "source_type": "nginx_service_status",
            "timeout": 10,
        },
        {
            "id": "check_nginx_config_status",
            "command": "nginx -t 2>&1; status=$?; echo SMARTOPS_EXIT_CODE=$status; exit $status",
            "source_type": "nginx_config_status",
            "timeout": 20,
        },
    ],
}


CADDY_BASIC_COLLECT = {
    "id": "caddy_basic_collect",
    "target_asset_types": ["caddy"],
    "commands": [
        {
            "id": "collect_caddy_journal",
            "command": "journalctl -u caddy -n 1000 --no-pager 2>/dev/null",
            "source_type": "caddy_journal",
            "timeout": 20,
        },
        {
            "id": "collect_caddy_access_5xx",
            "command": "tail -n 5000 /var/log/caddy/access.log 2>/dev/null | grep -E '\"status\"[[:space:]]*:[[:space:]]*5[0-9][0-9]|[[:space:]]5[0-9][0-9][[:space:]]' | tail -n 500",
            "source_type": "caddy_access_5xx",
            "timeout": 20,
        },
        {
            "id": "collect_caddy_error",
            "command": "tail -n 1000 /var/log/caddy/error.log 2>/dev/null",
            "source_type": "caddy_error_log",
            "timeout": 15,
        },
        {
            "id": "check_caddy_service_status",
            "command": "systemctl is-active caddy 2>&1; status=$?; echo SMARTOPS_EXIT_CODE=$status; exit $status",
            "source_type": "caddy_service_status",
            "timeout": 10,
        },
        {
            "id": "check_caddy_config_status",
            "command": "caddy validate --config /etc/caddy/Caddyfile 2>&1; status=$?; echo SMARTOPS_EXIT_CODE=$status; exit $status",
            "source_type": "caddy_config_status",
            "timeout": 20,
        },
    ],
}


def default_collection_templates() -> list[dict[str, object]]:
    return [LINUX_BASIC_COLLECT, NGINX_BASIC_COLLECT, CADDY_BASIC_COLLECT]
