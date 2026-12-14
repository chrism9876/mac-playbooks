#!/usr/bin/env python3
import os
import re
import sys
import json
import argparse
import urllib.request
import urllib.parse
import http.cookiejar

MR_URL = os.environ.get("MUNKIREPORT_URL", "").rstrip("/")
MR_USER = os.environ.get("MUNKIREPORT_USER", "")
MR_PASS = os.environ.get("MUNKIREPORT_PASS", "")
MR_GROUPS_RAW = os.environ.get("MUNKIREPORT_GROUPS", "").strip()

def get_csrf_token(cookie_jar):
    for cookie in cookie_jar:
        if cookie.name in ("CSRF-TOKEN", "XSRF-TOKEN"):
            return cookie.value
    return ""

def sanitize_group_name(name):
    clean = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    clean = re.sub(r"_+", "_", clean).strip("_")
    return clean or "ungrouped"

def parse_group_mapping(raw_value):
    """Parse MUNKIREPORT_GROUPS from JSON or '1:group_a,2:group_b' format."""
    if not raw_value:
        return {}

    # Try JSON format first: {"1": "design_team", "2": "engineering"}
    if raw_value.startswith("{"):
        try:
            data = json.loads(raw_value)
            return {str(k): sanitize_group_name(str(v)) for k, v in data.items() if v}
        except json.JSONDecodeError as e:
            sys.stderr.write(f"Invalid JSON in MUNKIREPORT_GROUPS: {e}\n")
            sys.exit(1)

    # Fallback to comma-separated format: 1:design_team,2:engineering
    mapping = {}
    for item in raw_value.split(","):
        if ":" in item:
            gid, name = item.split(":", 1)
            gid, name = gid.strip(), name.strip()
            if gid and name:
                mapping[gid] = sanitize_group_name(name)
    return mapping

def query_datatables(opener, csrf_token, params):
    data_url = f"{MR_URL}/index.php?/datatables/data"
    payload = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        data_url,
        data=payload,
        headers={
            "X-CSRF-TOKEN": csrf_token,
            "X-Requested-With": "XMLHttpRequest"
        }
    )
    resp = opener.open(req).read().decode("utf-8")
    return json.loads(resp).get("data", [])

def get_munkireport_hosts():
    if not all([MR_URL, MR_USER, MR_PASS]):
        sys.stderr.write("Missing MUNKIREPORT_URL, MUNKIREPORT_USER, or MUNKIREPORT_PASS\n")
        sys.exit(1)

    group_names = parse_group_mapping(MR_GROUPS_RAW)

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", "Ansible-Dynamic-Inventory/1.0")]

    # 1. Initial GET to receive CSRF cookie
    login_url = f"{MR_URL}/index.php?/auth/login"
    opener.open(login_url).read()
    csrf_token = get_csrf_token(cj)

    # 2. Authenticate
    login_data = urllib.parse.urlencode({"login": MR_USER, "password": MR_PASS}).encode("utf-8")
    login_req = urllib.request.Request(
        login_url,
        data=login_data,
        headers={"X-CSRF-TOKEN": csrf_token}
    )
    opener.open(login_req).read()
    csrf_token = get_csrf_token(cj)

    # 3. Query machines via DataTables API
    machine_rows = query_datatables(opener, csrf_token, {
        "columns[0][name]": "machine.serial_number",
        "columns[1][name]": "machine.hostname",
        "columns[2][name]": "reportdata.remote_ip",
        "columns[3][name]": "machine.os_version",
        "columns[4][name]": "reportdata.machine_group",
        "draw": 1,
        "length": -1,
        "start": 0
    })

    inventory = {
        "_meta": {"hostvars": {}},
        "all": {"children": ["ungrouped"]},
        "ungrouped": {"hosts": []}
    }

    for row in machine_rows:
        serial, hostname, ip_addr, os_ver, group_id = row[0], row[1], row[2], row[3], str(row[4] or "")
        host_key = hostname or serial
        if not host_key:
            continue

        if group_id in group_names:
            group_name = group_names[group_id]
        elif group_id and group_id != "0":
            group_name = f"mr_group_{group_id}"
        else:
            group_name = "ungrouped"

        if group_name not in inventory:
            inventory[group_name] = {"hosts": []}
            inventory["all"]["children"].append(group_name)

        inventory[group_name]["hosts"].append(host_key)
        inventory["_meta"]["hostvars"][host_key] = {
            "ansible_host": ip_addr,
            "serial_number": serial,
            "os_version": os_ver,
            "munkireport_group_id": group_id
        }

    return inventory

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--host", type=str)
    args = parser.parse_args()

    if args.list:
        print(json.dumps(get_munkireport_hosts(), indent=2))
    elif args.host:
        print(json.dumps({}))
    else:
        print(json.dumps({"_meta": {"hostvars": {}}}))

if __name__ == "__main__":
    main()
