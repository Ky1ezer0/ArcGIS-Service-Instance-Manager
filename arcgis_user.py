"""Export ArcGIS Portal users and their group memberships."""

import argparse
import csv
import json
import logging
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import urlopen

import arcgis_token
from arcgis_token import (
    ArcGISTokenClient,
    ENVIRONMENTS,
    REQUEST_TIMEOUT_SECONDS,
    configure,
    get_config_summary,
)


CSV_FIELDS = ("username", "full_name", "user_type", "role", "groups")
ENVIRONMENT_CHOICES = ("dev", "uat", "prod", "DEV", "UAT", "PROD")
DEFAULT_OUTPUT = "USER_{ENV}.csv"
PAGE_SIZE = 100
DEFAULT_USER_TIMEOUT_SECONDS = 600

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")


def set_request_timeout(seconds):
    global REQUEST_TIMEOUT_SECONDS
    arcgis_token.set_request_timeout(seconds)
    REQUEST_TIMEOUT_SECONDS = seconds


def normalize_env(environment):
    environment = environment.upper()
    if environment not in ENVIRONMENTS:
        raise ValueError(f"Unknown environment '{environment}'. Use one of: {', '.join(ENVIRONMENTS)}")
    return environment


def request_json(url, params=None):
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    try:
        with urlopen(url, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise RuntimeError(f"ArcGIS request failed with HTTP {error.code}.") from error
    except URLError as error:
        raise RuntimeError(f"ArcGIS request failed: {error.reason}.") from error
    if "error" in data:
        raise ValueError(data["error"])
    return data


def _group_names(groups_data):
    names = []
    for group in groups_data.get("groups", []) or []:
        name = group.get("title") or group.get("id") if isinstance(group, dict) else str(group)
        if name and name not in names:
            names.append(name)
    return names


def _display_value(value, names):
    if not value:
        return ""
    value = str(value)
    return names.get(value.lower(), value)


def fetch_roles(sharing_url, token):
    """Return Portal role IDs mapped to their display names."""
    try:
        role_data = request_json(
            f"{sharing_url.rstrip('/')}/portals/self/roles",
            {"f": "json", "token": token},
        )
    except (RuntimeError, ValueError) as error:
        logging.warning(f"Failed to query Portal roles: {error}")
        return {}

    role_names = {}
    entries = role_data if isinstance(role_data, list) else (
        role_data.get("roles") or role_data.get("userRoles") or []
    )
    for role in entries:
        if not isinstance(role, dict):
            continue
        display_name = (
            role.get("name")
            or role.get("title")
            or role.get("roleName")
            or role.get("description")
        )
        for key in (role.get("id"), role.get("roleId"), role.get("roleID"), role.get("name")):
            if key and display_name:
                role_names[str(key).lower()] = display_name
    return role_names


def fetch_license_types(sharing_url, token):
    """Return Portal license IDs/codes mapped to server-provided display names."""
    try:
        license_data = request_json(
            f"{sharing_url.rstrip('/')}/portals/self/userLicenseTypes",
            {"f": "json", "token": token},
        )
    except (RuntimeError, ValueError) as error:
        logging.warning(f"Failed to query Portal user license types: {error}")
        return {}

    names = {}
    entries = license_data.get("userLicenseTypes") or license_data.get("licenseTypes") or []
    for license_type in entries:
        if not isinstance(license_type, dict):
            continue
        display_name = license_type.get("name") or license_type.get("title") or license_type.get("label")
        for key in (license_type.get("id"), license_type.get("type"), license_type.get("code"), display_name):
            if key and display_name:
                names[str(key).lower()] = display_name
    return names


def fetch_users(sharing_url, token):
    """Fetch all Portal users, following ArcGIS pagination."""
    users = []
    start = 1
    while start != -1:
        page = request_json(
            f"{sharing_url.rstrip('/')}/portals/self/users",
            {"f": "json", "token": token, "start": start, "num": PAGE_SIZE},
        )
        users.extend(page.get("users", []) or [])
        next_start = page.get("nextStart", -1)
        if not users and page.get("total", 0) == 0:
            break
        start = next_start if isinstance(next_start, int) and next_start > 0 else -1
    return users


def collect_user_rows(environment, token_mode="portal"):
    environment = normalize_env(environment)
    token_client = ArcGISTokenClient.from_prompt((environment,))
    sharing_url = token_client.get_sharing_url(environment)
    logging.info(f"Acquiring {environment} {token_mode} token...")
    token = token_client.get_token(environment, mode=token_mode)
    logging.info("Token acquired successfully.")
    users = fetch_users(sharing_url, token)
    role_names = fetch_roles(sharing_url, token)
    license_names = fetch_license_types(sharing_url, token)
    rows = []
    for user in users:
        username = user.get("username", "")
        groups = []
        if username:
            try:
                group_data = request_json(
                    f"{sharing_url.rstrip('/')}/community/users/{quote(username, safe='')}/groups",
                    {"f": "json", "token": token},
                )
                groups = _group_names(group_data)
            except (RuntimeError, ValueError) as error:
                logging.warning(f"Failed to query groups for {username}: {error}")
        rows.append({
            "username": username,
            "full_name": user.get("fullName") or "",
            "user_type": _display_value(user.get("userLicenseType") or user.get("userLicenseTypeId"), license_names),
            "role": _display_value(
                user.get("roleId") or user.get("roleID") or user.get("role"),
                role_names,
            ),
            "groups": "; ".join(groups) if groups else "None",
        })
    return rows


def write_rows(output_path, rows):
    with open(output_path, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="arcgis_user",
        description="Fetch ArcGIS Portal users and their group memberships.",
    )
    parser.add_argument("--show-config", action="store_true", help="Show configured URLs without credentials.")
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_USER_TIMEOUT_SECONDS,
        help=f"Network timeout in seconds (default: {DEFAULT_USER_TIMEOUT_SECONDS}).",
    )
    subparsers = parser.add_subparsers(dest="command")
    config_parser = subparsers.add_parser("config", help="Configure environment URLs and credentials.")
    config_parser.add_argument("--environments", nargs="+", choices=ENVIRONMENT_CHOICES, default=ENVIRONMENTS)
    get_parser = subparsers.add_parser("get", help="Fetch the Portal user list.")
    get_parser.add_argument("environment", choices=ENVIRONMENT_CHOICES)
    get_parser.add_argument("-o", "--output", help="Output CSV path (default: USER_{ENV}.csv).")
    get_parser.add_argument("--token-mode", choices=("portal",), default="portal",
                            help="Use a Portal token to access the organization user list.")
    return parser


def main():
    parser = build_parser()
    try:
        args = parser.parse_args()
        set_request_timeout(args.timeout)
        if args.show_config:
            print(json.dumps(get_config_summary(), indent=2))
        elif args.command == "config":
            print(json.dumps(configure(args.environments), indent=2))
        elif args.command == "get":
            environment = normalize_env(args.environment)
            output = args.output or DEFAULT_OUTPUT.format(ENV=environment)
            rows = collect_user_rows(environment, args.token_mode)
            write_rows(output, rows)
            print(f"Fetched {len(rows)} Portal users to {output}")
        else:
            parser.error("a command is required unless --show-config is used")
    except (OSError, RuntimeError, ValueError) as error:
        logging.error(error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
