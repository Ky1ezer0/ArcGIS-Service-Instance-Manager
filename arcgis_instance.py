import argparse
import csv
import json
import logging
import os
import socket
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import arcgis_token
from arcgis_token import ArcGISTokenClient, REQUEST_TIMEOUT_SECONDS, configure, get_config_summary, get_request_timeout


CSV_FIELDS = [
    "service_name",
    "item_id",
    "item_owner",
    "folder_name",
    "access_level",
    "shared_groups",
    "type",
    "minInstancesPerNode",
    "maxInstancesPerNode",
    "reportInstanceMax",
    "recycleStartTime",
    "recycleInterval",
    "provider",
    "instanceType",
    "isCached",
    "serviceRuntime",
]
ENVIRONMENTS = ("DEV", "UAT", "PROD")
ENVIRONMENT_CHOICES = ("dev", "uat", "prod", "DEV", "UAT", "PROD")
DEFAULT_CHECKLIST = "checklist.txt"
DEFAULT_TOKEN_MODE = "portal"
SERVICE_NAME_FIELDS = ("service_name", "Service")
MIN_INSTANCE_FIELDS = ("minInstancesPerNode", "Proposed Min Instance")
MAX_INSTANCE_FIELDS = ("maxInstancesPerNode", "Proposed Max Instance")
PROVIDER_TO_INSTANCE_TYPE = {
    "dmaps": "Shared",
    "arcobjects11": "Dedicated",
}
INSTANCE_TYPE_TO_PROVIDER = {
    "shared": "DMaps",
    "dedicated": "ArcObjects11",
}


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


def default_csv_path(environment):
    return f"{normalize_env(environment)}.csv"


def is_environment(value):
    return value.upper() in ENVIRONMENTS


def get_compare_source(source):
    if is_environment(source):
        environment = normalize_env(source)
        return {
            "environment": environment,
            "csv_path": default_csv_path(environment),
            "label": environment.lower(),
        }

    label = os.path.splitext(os.path.basename(source))[0]
    label = label.replace(" ", "_").replace("(", "").replace(")", "").replace("-", "_")
    return {
        "environment": None,
        "csv_path": source,
        "label": label or "file",
    }


def normalize_provider(provider):
    if provider is None:
        return None
    provider_key = str(provider).strip().lower()
    if provider_key == "dmaps":
        return "DMaps"
    if provider_key == "arcobjects11":
        return "ArcObjects11"
    return None


def get_instance_type(provider):
    provider_key = str(provider or "").strip().lower()
    if provider_key in PROVIDER_TO_INSTANCE_TYPE:
        return PROVIDER_TO_INSTANCE_TYPE[provider_key]
    return "unknown"


def build_service_id(service_name, service_type, folder_name=None):
    if folder_name and folder_name != "ROOT":
        return f"{folder_name}/{service_name}.{service_type}"
    return f"{service_name}.{service_type}"


def remove_service_type_suffix(service_id):
    return service_id.rsplit(".", 1)[0] if "." in service_id else service_id


def parse_int(value, field_name, service_name):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {field_name} value for {service_name}: {value}")


def parse_optional_int(value, field_name, service_name):
    if value is None or value == "":
        return None
    return parse_int(value, field_name, service_name)


def get_csv_value(row, *field_names):
    for field_name in field_names:
        value = row.get(field_name)
        if value is None:
            continue
        value = str(value).strip()
        if value != "":
            return value
    return None


def load_checklist(checklist_path):
    checklist = set()
    with open(checklist_path, mode="r", encoding="utf-8") as checklist_file:
        for line in checklist_file:
            service_id = line.strip()
            if not service_id or service_id.startswith("#"):
                continue
            checklist.add(service_id)
    return checklist


def normalize_csv_service_name(row):
    service_name = get_csv_value(row, *SERVICE_NAME_FIELDS)
    if not service_name:
        return None
    if "." in service_name:
        return service_name

    service_type = get_csv_value(row, "type")
    if not service_type:
        return service_name

    # Exported names may include their folder path while omitting only the
    # final service-type suffix (for example, AGIS/HML_ASSET). In that form,
    # the path is already complete and must not be prefixed again.
    if "/" in service_name:
        return f"{service_name}.{service_type}"

    folder_name = get_csv_value(row, "folder_name")
    if folder_name == "ROOT":
        folder_name = None
    return build_service_id(service_name, service_type, folder_name)


def read_services(csv_path, require_instance_fields=True):
    services = {}
    duplicate_services = set()

    with open(csv_path, mode="r", newline="", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        headers = set(reader.fieldnames or [])
        required_field_groups = [SERVICE_NAME_FIELDS]
        if require_instance_fields:
            required_field_groups.extend([
                MIN_INSTANCE_FIELDS,
                MAX_INSTANCE_FIELDS,
            ])
        missing_fields = [
            "/".join(field_group)
            for field_group in required_field_groups
            if not any(field_name in headers for field_name in field_group)
        ]
        if missing_fields:
            missing = ", ".join(sorted(missing_fields))
            raise ValueError(f"{csv_path} is missing required columns: {missing}")

        for row in reader:
            service_name = normalize_csv_service_name(row)
            if not service_name:
                continue
            row["service_name"] = service_name
            if service_name in services:
                duplicate_services.add(service_name)
            services[service_name] = row

    return services, duplicate_services


def get_token_client(*environments):
    return ArcGISTokenClient.from_prompt(environments or ENVIRONMENTS)


def get_environment_context(environment, token_mode=DEFAULT_TOKEN_MODE):
    environment = normalize_env(environment)
    token_client = get_token_client(environment)
    admin_url = token_client.get_admin_url(environment)
    services_url = f"{admin_url.rstrip('/')}/services"
    logging.info(f"Acquiring {environment} {token_mode} token...")
    token = token_client.get_token(environment, mode=token_mode)
    logging.info("Token acquired successfully.")
    return admin_url, services_url, token


def request_json(url, params=None):
    if params:
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{urlencode(params)}"
    try:
        with urlopen(url, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            response_text = response.read().decode("utf-8")
    except HTTPError as error:
        raise RuntimeError(f"ArcGIS request failed with HTTP {error.code}.") from error
    except URLError as error:
        raise RuntimeError(f"ArcGIS request failed: {error.reason}.") from error
    data = json.loads(response_text)
    if "error" in data:
        raise ValueError(data["error"])
    return data


def post_json(url, data=None, headers=None):
    encoded_data = urlencode(data or {}).encode("utf-8")
    request = Request(url, data=encoded_data, headers=headers or {})
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            response_text = response.read().decode("utf-8")
    except HTTPError as error:
        raise RuntimeError(f"ArcGIS request failed with HTTP {error.code}.") from error
    except URLError as error:
        raise RuntimeError(f"ArcGIS request failed: {error.reason}.") from error
    result = json.loads(response_text)
    if "error" in result:
        raise ValueError(result["error"])
    return result


def resolve_url_ips(url):
    hostname = urlparse(url).hostname
    if not hostname:
        return []

    addresses = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    return sorted({address[4][0] for address in addresses})


def get_services_root(services_url, token):
    try:
        resolved_ips = ", ".join(resolve_url_ips(services_url))
    except OSError as error:
        resolved_ips = f"unresolved ({error})"
    logging.info(f"Fetching services list from {services_url} [IP: {resolved_ips or 'unknown'}]")
    return request_json(services_url, params={"f": "pjson", "token": token})


def query_service_instances(service_url, token):
    service_data = request_json(service_url, params={"f": "json", "token": token})
    provider = service_data.get("provider")
    return {
        "item_id": get_portal_item_id(service_data),
        "minInstancesPerNode": service_data.get("minInstancesPerNode"),
        "maxInstancesPerNode": service_data.get("maxInstancesPerNode"),
        "recycleStartTime": service_data.get("recycleStartTime"),
        "recycleInterval": service_data.get("recycleInterval"),
        "provider": provider,
        "instanceType": get_instance_type(provider),
        "isCached": service_data.get("properties", {}).get("isCached"),
        "serviceRuntime": get_service_runtime(service_url, token, service_data),
        "type": service_data.get("type"),
    }


def get_portal_item_id(service_data):
    """Return the Portal service item ID exposed by a federated service."""
    direct_candidates = (
        service_data.get("serviceItemId"),
        service_data.get("itemId"),
        service_data.get("itemID"),
    )
    for item_id in direct_candidates:
        if item_id:
            return item_id

    portal_properties = service_data.get("portalProperties") or {}
    portal_items = portal_properties.get("portalItems") or []
    for portal_item in portal_items:
        if not isinstance(portal_item, dict):
            continue
        item_id = portal_item.get("itemID") or portal_item.get("itemId") or portal_item.get("id")
        if item_id:
            return item_id

    return None


def query_portal_item_metadata(sharing_url, item_id, token):
    if not item_id:
        return {}

    item_url = f"{sharing_url.rstrip('/')}/content/items/{item_id}"
    item_data = request_json(item_url, params={"f": "json", "token": token})
    shared_groups = None
    try:
        groups_data = request_json(f"{item_url}/groups", params={"f": "json", "token": token})
        group_names = []
        group_lists = [groups_data.get("groups", [])]
        group_lists.extend(groups_data.get(group_type, []) for group_type in ("admin", "member", "other"))
        for groups in group_lists:
            for group in groups or []:
                if isinstance(group, dict):
                    group_name = group.get("title") or group.get("id")
                else:
                    group_name = str(group)
                if group_name and group_name not in group_names:
                    group_names.append(group_name)
        shared_groups = "; ".join(group_names) if group_names else "None"
    except Exception as error:
        logging.warning(f"Failed to query sharing groups for Portal item {item_id}: {error}")

    return {
        "item_id": item_data.get("id") or item_id,
        "item_owner": item_data.get("owner"),
        "access_level": item_data.get("access"),
        "shared_groups": shared_groups,
    }


def get_service_runtime(service_url, token, service_data):
    runtime = get_service_runtime_from_data(service_data)
    if runtime:
        return runtime

    for metadata_url in (
        f"{service_url}/iteminfo/manifest/manifest.json",
        f"{service_url}/iteminfo",
    ):
        try:
            metadata = request_json(metadata_url, params={"f": "json", "token": token})
        except Exception as error:
            logging.debug(f"Failed to query service runtime metadata from {metadata_url}: {error}")
            continue

        runtime = get_service_runtime_from_data(metadata)
        if runtime:
            return runtime

    return None


def get_service_runtime_from_data(data):
    runtime_keys = (
        "serviceRuntime",
        "runtime",
        "serviceRuntimeType",
        "serviceRuntimeVersion",
    )
    containers = find_dicts(data)

    for container in containers:
        for key in runtime_keys:
            value = container.get(key)
            if value not in (None, ""):
                return normalize_service_runtime(value)

    return infer_service_runtime_from_paths(data)


def find_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from find_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from find_dicts(child)


def normalize_service_runtime(value):
    value_text = str(value).strip()
    value_key = value_text.lower().replace(" ", "")
    if value_key in ("arcmap", "arcobjects"):
        return "ArcMap"
    if value_key in ("arcgispro", "pro"):
        return "ArcGIS Pro"
    return value_text


def infer_service_runtime_from_paths(value):
    if isinstance(value, dict):
        for child in value.values():
            runtime = infer_service_runtime_from_paths(child)
            if runtime:
                return runtime
    elif isinstance(value, list):
        for child in value:
            runtime = infer_service_runtime_from_paths(child)
            if runtime:
                return runtime
    elif isinstance(value, str):
        value_lower = value.lower()
        if ".mxd" in value_lower:
            return "ArcMap"
        if ".aprx" in value_lower:
            return "ArcGIS Pro"

    return None


def query_folder_report(services_url, folder_name, token):
    report_url = f"{services_url}/{folder_name}/report"
    report_data = request_json(report_url, params={"f": "pjson", "token": token})
    report_instances = {}

    for report in report_data.get("reports", []):
        service_name = report.get("serviceName")
        instances = report.get("instances", {})
        report_instances[service_name] = instances.get("max")

    return report_instances


def write_rows(csv_path, rows):
    with open(csv_path, mode="w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def create_output_row(service_id, folder_name, instance_data, report_max):
    return {
        "service_name": remove_service_type_suffix(service_id),
        "item_id": instance_data.get("item_id"),
        "item_owner": instance_data.get("item_owner"),
        "folder_name": folder_name,
        "access_level": instance_data.get("access_level"),
        "shared_groups": instance_data.get("shared_groups"),
        "type": instance_data.get("type"),
        "minInstancesPerNode": instance_data.get("minInstancesPerNode"),
        "maxInstancesPerNode": instance_data.get("maxInstancesPerNode"),
        "reportInstanceMax": report_max,
        "recycleStartTime": instance_data.get("recycleStartTime"),
        "recycleInterval": instance_data.get("recycleInterval"),
        "provider": instance_data.get("provider"),
        "instanceType": instance_data.get("instanceType"),
        "isCached": instance_data.get("isCached"),
        "serviceRuntime": instance_data.get("serviceRuntime"),
    }


def should_include_service(service_id, checklist):
    return checklist is None or service_id in checklist


def add_portal_item_metadata(instance_data, sharing_url, token, service_id):
    item_id = instance_data.get("item_id")
    if not item_id:
        logging.warning(f"No Portal item ID found for {service_id}.")
        return instance_data

    try:
        instance_data.update(query_portal_item_metadata(sharing_url, item_id, token))
    except Exception as error:
        logging.warning(f"Failed to query Portal item metadata for {service_id} ({item_id}): {error}")
    return instance_data


def collect_service_rows(environment, token_mode, checklist=None):
    environment = normalize_env(environment)
    token_client = get_token_client(environment)
    admin_url = token_client.get_admin_url(environment)
    services_url = f"{admin_url.rstrip('/')}/services"
    sharing_url = token_client.get_sharing_url(environment)
    logging.info(f"Acquiring {environment} {token_mode} token...")
    token = token_client.get_token(environment, mode=token_mode)
    logging.info("Token acquired successfully.")
    portal_token = token
    if token_mode != "portal":
        try:
            portal_token = token_client.get_token(environment, mode="portal")
        except Exception as error:
            portal_token = None
            logging.warning(f"Failed to acquire {environment} Portal token for item metadata: {error}")
    services_data = get_services_root(services_url, token)
    services = services_data.get("services", [])
    folders = services_data.get("folders", [])
    rows = []
    found_checklist_services = set()

    for service in services:
        service_name = service["serviceName"]
        service_type = service["type"]
        service_id = build_service_id(service_name, service_type)
        if not should_include_service(service_id, checklist):
            continue

        found_checklist_services.add(service_id)
        service_url = f"{services_url}/{service_name}.{service_type}"
        try:
            instance_data = query_service_instances(service_url, token)
            if portal_token:
                add_portal_item_metadata(instance_data, sharing_url, portal_token, service_id)
            rows.append(create_output_row(service_id, "ROOT", instance_data, None))
        except Exception as e:
            logging.error(f"Failed to query {service_id}: {e}")

    for folder in folders:
        if checklist is not None and not any(service_id.startswith(f"{folder}/") for service_id in checklist):
            continue

        folder_data = request_json(f"{services_url}/{folder}", params={"f": "pjson", "token": token})
        folder_services = folder_data.get("services", [])
        matching_services = []

        for service in folder_services:
            service_name = service["serviceName"]
            service_type = service["type"]
            service_id = build_service_id(service_name, service_type, folder)
            if should_include_service(service_id, checklist):
                matching_services.append(service)
                found_checklist_services.add(service_id)

        if not matching_services:
            continue

        try:
            folder_report = query_folder_report(services_url, folder, token)
        except Exception as e:
            logging.error(f"Failed to query folder report for {folder}: {e}")
            folder_report = {}

        for service in matching_services:
            service_name = service["serviceName"]
            service_type = service["type"]
            service_id = build_service_id(service_name, service_type, folder)
            service_url = f"{services_url}/{folder}/{service_name}.{service_type}"
            try:
                instance_data = query_service_instances(service_url, token)
                if portal_token:
                    add_portal_item_metadata(instance_data, sharing_url, portal_token, service_id)
                rows.append(create_output_row(service_id, folder, instance_data, folder_report.get(service_name)))
            except Exception as e:
                logging.error(f"Failed to query {service_id}: {e}")

    if checklist is not None:
        missing = sorted(checklist - found_checklist_services)
        if missing:
            logging.warning(f"{len(missing)} checklist services were not found.")
            for service_id in missing:
                logging.warning(f"Missing: {service_id}")

    return rows


def fetch_services(environment, scope, checklist_path, output_path, token_mode):
    checklist = None
    if scope == "checklist":
        checklist = load_checklist(checklist_path)
        logging.info(f"Loaded {len(checklist)} services from {checklist_path}.")

    rows = collect_service_rows(environment, token_mode, checklist=checklist)
    write_rows(output_path, rows)
    logging.info(f"Wrote {len(rows)} services to {output_path}.")


def determine_desired_provider(row, target_min_instances, target_max_instances):
    proposed_shared = get_csv_value(row, "Proposed Is Shared Instance")
    if proposed_shared:
        value = proposed_shared.upper()
        if value == "Y":
            return "DMaps"
        if value == "N":
            return "ArcObjects11"
        if value == "N/A":
            return None
        raise ValueError(
            "Proposed Is Shared Instance must be Y, N, or N/A "
            f"(received {proposed_shared!r})."
        )

    provider = normalize_provider(get_csv_value(row, "provider"))
    if provider:
        return provider

    instance_type = get_csv_value(row, "instanceType")
    if instance_type:
        instance_type = instance_type.lower()
        if instance_type in INSTANCE_TYPE_TO_PROVIDER:
            return INSTANCE_TYPE_TO_PROVIDER[instance_type]

    return "DMaps" if target_min_instances == 0 and target_max_instances == 0 else "ArcObjects11"


def normalize_compare_value(value):
    if value is None:
        return ""
    return str(value).strip()


def build_difference_rows(
    left_services,
    right_services,
    left_label,
    right_label,
    include_unchanged=False,
    service_runtime_only=False,
):
    rows = []
    common_service_names = sorted(set(left_services) & set(right_services))

    for service_name in common_service_names:
        left_row = left_services[service_name]
        right_row = right_services[service_name]
        left_service_runtime = normalize_compare_value(get_csv_value(left_row, "serviceRuntime", "servicesRuntime"))
        right_service_runtime = normalize_compare_value(get_csv_value(right_row, "serviceRuntime", "servicesRuntime"))
        if service_runtime_only:
            is_changed = left_service_runtime != right_service_runtime
        else:
            left_min = get_csv_value(left_row, *MIN_INSTANCE_FIELDS)
            left_max = get_csv_value(left_row, *MAX_INSTANCE_FIELDS)
            right_min = get_csv_value(right_row, *MIN_INSTANCE_FIELDS)
            right_max = get_csv_value(right_row, *MAX_INSTANCE_FIELDS)
            left_provider = determine_desired_provider(left_row, parse_int(left_min, "minInstancesPerNode", service_name), parse_int(left_max, "maxInstancesPerNode", service_name))
            right_provider = determine_desired_provider(right_row, parse_int(right_min, "minInstancesPerNode", service_name), parse_int(right_max, "maxInstancesPerNode", service_name))
            providers_differ = (
                left_provider is not None
                and right_provider is not None
                and left_provider != right_provider
            )
            is_changed = left_min != right_min or left_max != right_max or providers_differ

        if include_unchanged or is_changed:
            if service_runtime_only:
                row = {
                    "service_name": service_name,
                    f"{left_label}_serviceRuntime": left_service_runtime,
                    f"{right_label}_serviceRuntime": right_service_runtime,
                }
            else:
                row = {
                    "service_name": service_name,
                    f"{left_label}_min": left_min,
                    f"{left_label}_max": left_max,
                    f"{left_label}_instanceType": get_instance_type(left_provider) if left_provider else "N/A",
                    f"{right_label}_min": right_min,
                    f"{right_label}_max": right_max,
                    f"{right_label}_instanceType": get_instance_type(right_provider) if right_provider else "N/A",
                }
            row["changed"] = "Y" if is_changed else "N"
            rows.append(row)

    return rows


def print_table(rows):
    if not rows:
        print("No differences found for services that exist in both files.")
        return

    headers = list(rows[0].keys())
    widths = {
        header: max(len(header), *(len(str(row.get(header, ""))) for row in rows))
        for header in headers
    }
    print(" | ".join(header.ljust(widths[header]) for header in headers))
    print("-+-".join("-" * widths[header] for header in headers))
    for row in rows:
        print(" | ".join(str(row.get(header, "")).ljust(widths[header]) for header in headers))


def write_update_plan(path, plan, output_format=None):
    output_format = output_format or ("json" if path.lower().endswith(".json") else "csv")
    if output_format == "json":
        with open(path, mode="w", encoding="utf-8") as output_file:
            json.dump(plan, output_file, indent=2)
            output_file.write("\n")
    else:
        fields = list(plan[0].keys()) if plan else ["service_name"]
        with open(path, mode="w", newline="", encoding="utf-8") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(plan)
    logging.info(f"Update plan written to {path}.")


def count_changed_rows(rows):
    return sum(1 for row in rows if row.get("changed") == "Y")


def compare_sources(
    left_source,
    right_source,
    output_path=None,
    token_mode=DEFAULT_TOKEN_MODE,
    include_unchanged=False,
    service_runtime_only=False,
):
    left = get_compare_source(left_source)
    right = get_compare_source(right_source)
    left_csv = left["csv_path"]
    right_csv = right["csv_path"]
    left_services, left_duplicates = read_services(left_csv, require_instance_fields=not service_runtime_only)

    if left["environment"] and left["environment"] == right["environment"]:
        live_rows = collect_service_rows(left["environment"], token_mode, checklist=set(left_services))
        live_services = {row["service_name"]: row for row in live_rows}
        rows = build_difference_rows(
            live_services,
            left_services,
            "live",
            left["label"],
            include_unchanged=include_unchanged,
            service_runtime_only=service_runtime_only,
        )
        changed_count = count_changed_rows(rows)
        print(f"Live environment: {left['environment']} ({len(live_services)} services fetched)")
        print(f"CSV file: {left_csv} ({len(left_services)} services)")
        print(f"Compared services existing in both live data and CSV: {len(set(live_services) & set(left_services))}")
        compared_values = "serviceRuntime" if service_runtime_only else "instance/provider"
        print(f"Services with different {compared_values} values: {changed_count}")
        if include_unchanged:
            print(f"Rows included in output: {len(rows)}")
        if left_duplicates:
            print(f"Warning: {left_csv} has duplicate service_name values; last row was used.")
        print()
        print_table(rows)

        if output_path:
            with open(output_path, mode="w", newline="", encoding="utf-8") as output_file:
                writer = csv.DictWriter(output_file, fieldnames=list(rows[0].keys()) if rows else ["service_name"])
                writer.writeheader()
                writer.writerows(rows)
            logging.info(f"Output written to {output_path}.")
        return

    right_services, right_duplicates = read_services(right_csv, require_instance_fields=not service_runtime_only)
    rows = build_difference_rows(
        left_services,
        right_services,
        left["label"],
        right["label"],
        include_unchanged=include_unchanged,
        service_runtime_only=service_runtime_only,
    )
    changed_count = count_changed_rows(rows)

    print(f"Left CSV: {left_csv} ({len(left_services)} services)")
    print(f"Right CSV: {right_csv} ({len(right_services)} services)")
    print(f"Compared services existing in both files: {len(set(left_services) & set(right_services))}")
    compared_values = "serviceRuntime" if service_runtime_only else "instance/provider"
    print(f"Services with different {compared_values} values: {changed_count}")
    if include_unchanged:
        print(f"Rows included in output: {len(rows)}")
    if left_duplicates:
        print(f"Warning: {left_csv} has duplicate service_name values; last row was used.")
    if right_duplicates:
        print(f"Warning: {right_csv} has duplicate service_name values; last row was used.")
    print()
    print_table(rows)

    if output_path:
        with open(output_path, mode="w", newline="", encoding="utf-8") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=list(rows[0].keys()) if rows else ["service_name"])
            writer.writeheader()
            writer.writerows(rows)
        logging.info(f"Output written to {output_path}.")


def get_service_config(admin_url, service_name, token):
    service_url = f"{admin_url.rstrip('/')}/services/{service_name}"
    return request_json(service_url, params={"f": "pjson", "token": token})


def update_provider(admin_url, service_name, token, desired_provider, current_provider):
    if current_provider == desired_provider:
        logging.info(f"Provider for {service_name} is already {desired_provider}.")
        return

    change_provider_url = f"{admin_url.rstrip('/')}/services/{service_name}/changeProvider"
    payload = {
        "provider": desired_provider,
        "f": "json",
        "token": token,
    }
    result = post_json(change_provider_url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
    if result.get("status") != "success":
        raise RuntimeError(f"Failed to update provider for {service_name}: {result}")
    logging.info(f"Provider for {service_name} updated to {desired_provider}.")


def edit_service_config(admin_url, service_name, token, service_config):
    edit_url = f"{admin_url.rstrip('/')}/services/{service_name}/edit"
    payload = {
        "service": json.dumps(service_config),
        "f": "json",
        "token": token,
    }
    result = post_json(edit_url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
    if result.get("status") != "success":
        raise RuntimeError(f"Failed to update {service_name}: {result}")


def update_service(admin_url, service_name, token, min_instances, max_instances, desired_provider):
    target_min = parse_int(min_instances, "minInstancesPerNode", service_name)
    target_max = parse_int(max_instances, "maxInstancesPerNode", service_name)
    current_config = get_service_config(admin_url, service_name, token)
    current_min = parse_optional_int(current_config.get("minInstancesPerNode"), "current minInstancesPerNode", service_name)
    current_max = parse_optional_int(current_config.get("maxInstancesPerNode"), "current maxInstancesPerNode", service_name)
    current_provider = current_config.get("provider")

    provider_changed = desired_provider is not None and current_provider != desired_provider
    if current_min == target_min and current_max == target_max and not provider_changed:
        logging.info(f"{service_name} is already up-to-date.")
        return

    original_config = current_config.copy()
    instance_settings_changed = current_min != target_min or current_max != target_max
    provider_applied = False
    try:
        if instance_settings_changed:
            current_config["minInstancesPerNode"] = target_min
            current_config["maxInstancesPerNode"] = target_max
            # ArcGIS changes provider through its own endpoint.
            current_config["provider"] = current_provider
            edit_service_config(admin_url, service_name, token, current_config)
        if provider_changed:
            update_provider(admin_url, service_name, token, desired_provider, current_provider)
            provider_applied = True
    except Exception:
        logging.error(f"Update failed for {service_name}; attempting rollback.")
        try:
            if provider_applied:
                update_provider(admin_url, service_name, token, current_provider, desired_provider)
            if instance_settings_changed:
                edit_service_config(admin_url, service_name, token, original_config)
        except Exception as rollback_error:
            logging.critical(f"Rollback failed for {service_name}: {rollback_error}")
        raise

    logging.info(
        f"Updated {service_name}: min/max/provider "
        f"{current_min}/{current_max}/{current_provider} -> "
        f"{target_min}/{target_max}/{desired_provider or current_provider}"
    )


def build_update_plan(target_env, source_env):
    target_env = normalize_env(target_env)
    source_env = normalize_env(source_env)
    source_services, _ = read_services(default_csv_path(source_env))
    plan = []

    if target_env == source_env:
        for service_name in sorted(source_services):
            source_row = source_services[service_name]
            source_min = get_csv_value(source_row, *MIN_INSTANCE_FIELDS)
            source_max = get_csv_value(source_row, *MAX_INSTANCE_FIELDS)
            desired_provider = determine_desired_provider(
                source_row,
                parse_int(source_min, "minInstancesPerNode", service_name),
                parse_int(source_max, "maxInstancesPerNode", service_name),
            )
            plan.append({
                "service_name": service_name,
                "target_min": "live",
                "target_max": "live",
                "target_provider": "live",
                "source_min": source_min,
                "source_max": source_max,
                "source_provider": desired_provider,
            })
        return plan

    target_services, _ = read_services(default_csv_path(target_env))

    for service_name in sorted(set(target_services) & set(source_services)):
        target_row = target_services[service_name]
        source_row = source_services[service_name]
        source_min = get_csv_value(source_row, *MIN_INSTANCE_FIELDS)
        source_max = get_csv_value(source_row, *MAX_INSTANCE_FIELDS)
        target_min = get_csv_value(target_row, *MIN_INSTANCE_FIELDS)
        target_max = get_csv_value(target_row, *MAX_INSTANCE_FIELDS)
        desired_provider = determine_desired_provider(
            source_row,
            parse_int(source_min, "minInstancesPerNode", service_name),
            parse_int(source_max, "maxInstancesPerNode", service_name),
        )
        target_provider = determine_desired_provider(
            target_row,
            parse_int(target_min, "minInstancesPerNode", service_name),
            parse_int(target_max, "maxInstancesPerNode", service_name),
        )

        providers_differ = (
            desired_provider is not None
            and target_provider is not None
            and desired_provider != target_provider
        )
        if source_min != target_min or source_max != target_max or providers_differ:
            plan.append({
                "service_name": service_name,
                "target_min": target_min,
                "target_max": target_max,
                "target_provider": target_provider,
                "source_min": source_min,
                "source_max": source_max,
                "source_provider": desired_provider,
            })

    return plan


def update_environment(
    target_env,
    source_env,
    dry_run=False,
    yes=False,
    token_mode=DEFAULT_TOKEN_MODE,
    allow_prod=False,
    plan_output=None,
    plan_format=None,
):
    target_env = normalize_env(target_env)
    source_env = normalize_env(source_env)
    plan = build_update_plan(target_env, source_env)

    print(f"Update target: {target_env}")
    print(f"Source values: {source_env}")
    print(f"Planned service updates: {len(plan)}")
    print()
    print_table(plan)

    if plan_output:
        write_update_plan(plan_output, plan, plan_format)

    if dry_run or not plan:
        logging.info(f"Update summary: planned={len(plan)}, applied=0, failed=0.")
        return

    if target_env == "PROD" and not allow_prod:
        raise ValueError("Updating PROD requires --allow-prod in addition to confirmation.")

    if not yes:
        expected = f"UPDATE {target_env}"
        confirmation = input(f"Type '{expected}' to continue: ").strip()
        if confirmation != expected:
            logging.info("Update cancelled.")
            return

    token_client = get_token_client(target_env)
    admin_url = token_client.get_admin_url(target_env)
    logging.info(f"Acquiring {target_env} {token_mode} token...")
    token = token_client.get_token(target_env, mode=token_mode)
    logging.info("Token acquired successfully.")

    failed_services = []
    succeeded_services = []
    for row in plan:
        service_name = row["service_name"]
        try:
            update_service(
                admin_url,
                service_name,
                token,
                row["source_min"],
                row["source_max"],
                row["source_provider"],
            )
            succeeded_services.append(service_name)
        except Exception as e:
            logging.error(f"Failed to update {service_name}: {e}")
            failed_services.append(service_name)

    logging.info(
        f"Update summary: planned={len(plan)}, applied={len(succeeded_services)}, "
        f"failed={len(failed_services)}."
    )
    if failed_services:
        raise RuntimeError(f"Failed to update {len(failed_services)} service(s): {', '.join(failed_services)}")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="arcgis_instance",
        description=(
            "Manage ArcGIS Server service instance settings. "
            "Use get to export service settings, compare to diff two exported CSVs, "
            "and update to apply one environment CSV to another environment."
        ),
        epilog=(
            "Examples:\n"
            "  python arcgis_instance.py get prod checklist\n"
            "  python arcgis_instance.py get uat all\n"
            "  python arcgis_instance.py compare prod uat\n"
            "  python arcgis_instance.py update prod uat --dry-run\n"
            "  python arcgis_instance.py update prod uat --allow-prod\n\n"
            "CSV defaults:\n"
            "  DEV  -> DEV.csv\n"
            "  UAT  -> UAT.csv\n"
            "  PROD -> PROD.csv\n\n"
            "Update direction:\n"
            "  update prod uat means update PROD using values from UAT.\n\n"
            "Instance provider mapping:\n"
            "  DMaps        -> Shared instance\n"
            "  ArcObjects11 -> Dedicated instance"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--show-config", action="store_true", help="Show configured URLs without printing credentials.")
    parser.add_argument(
        "--timeout",
        type=int,
        default=get_request_timeout(),
        help="Network timeout in seconds (default: .env value or 300).",
    )
    subparsers = parser.add_subparsers(dest="command")

    config_parser = subparsers.add_parser("config", help="Configure environment URLs and credentials.")
    config_parser.add_argument(
        "--environments",
        nargs="+",
        choices=ENVIRONMENT_CHOICES,
        default=ENVIRONMENTS,
        help="Environment URLs to configure. Defaults to DEV, UAT, and PROD.",
    )

    get_parser = subparsers.add_parser(
        "get",
        help="Fetch service instance settings.",
        description=(
            "Fetch service instance settings from one ArcGIS environment and write an "
            "{ENV}.csv file. The command always requires an environment."
        ),
        epilog=(
            "Examples:\n"
            "  python arcgis_instance.py get prod checklist\n"
            "  python arcgis_instance.py get prod all\n"
            "  python arcgis_instance.py get uat checklist --checklist checklist.txt\n"
            "  python arcgis_instance.py get dev all --output DEV-current.csv\n\n"
            "Scopes:\n"
            "  checklist -> only services listed in checklist.txt, or --checklist path\n"
            "  all       -> all services discovered in the environment"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    get_parser.add_argument("environment", choices=ENVIRONMENT_CHOICES)
    get_parser.add_argument("scope", choices=("checklist", "all"))
    get_parser.add_argument("--checklist", default=DEFAULT_CHECKLIST, help="Checklist file path for checklist scope.")
    get_parser.add_argument("-o", "--output", help="Output CSV path. Default is {ENV}.csv.")
    get_parser.add_argument(
        "--token-mode",
        choices=("portal", "server"),
        default=DEFAULT_TOKEN_MODE,
        help="Token source. Use portal for federated ArcGIS Server; server for standalone ArcGIS Server.",
    )

    compare_parser = subparsers.add_parser(
        "compare",
        help="Compare two environment CSVs or CSV paths.",
        description=(
            "Compare two exported environment CSV files or explicit CSV paths. Only "
            "services present in both files are compared. Differences include "
            "minInstancesPerNode, maxInstancesPerNode, and provider by default. Add "
            "-r/--compare-service-runtime to compare only serviceRuntime. If both inputs are "
            "the same environment name, the command fetches live config from ArcGIS "
            "and compares it with the local {ENV}.csv."
        ),
        epilog=(
            "Examples:\n"
            "  python arcgis_instance.py compare prod uat\n"
            "  python arcgis_instance.py compare prod prod\n"
            "  python arcgis_instance.py compare prod \".\\from sum\\services_to_update-staging (UAT).csv\"\n"
            "  python arcgis_instance.py compare \".\\from sum\\services_to_update-staging-fallback (PROD).csv\" \".\\from sum\\services_to_update-staging (UAT).csv\"\n"
            "  python arcgis_instance.py compare dev uat -o DEV-UAT-diff.csv\n"
            "  python arcgis_instance.py compare prod uat --include-unchanged -o PROD-UAT-all.csv\n\n"
            "Supported CSV headers:\n"
            "  service_name, minInstancesPerNode, maxInstancesPerNode, provider, serviceRuntime\n"
            "  Service, Proposed Min Instance, Proposed Max Instance, Proposed Is Shared Instance"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    compare_parser.add_argument("left", help="Environment name (dev/uat/prod) or CSV path.")
    compare_parser.add_argument("right", help="Environment name (dev/uat/prod) or CSV path.")
    compare_parser.add_argument("-o", "--output", help="Optional CSV file for the comparison result.")
    compare_parser.add_argument(
        "--include-unchanged",
        action="store_true",
        help="Include services whose compared values are the same.",
    )
    compare_parser.add_argument(
        "-r",
        "--compare-service-runtime",
        action="store_true",
        help="Only compare serviceRuntime/servicesRuntime values.",
    )
    compare_parser.add_argument(
        "--token-mode",
        choices=("portal", "server"),
        default=DEFAULT_TOKEN_MODE,
        help="Token source for same-environment live comparison.",
    )

    update_parser = subparsers.add_parser(
        "update",
        help="Update target environment from source CSV values.",
        description=(
            "Update the first environment using values from the second environment's CSV. "
            "Only services present in both CSV files are considered. The command updates "
            "minInstancesPerNode, maxInstancesPerNode, and provider."
        ),
        epilog=(
            "Examples:\n"
            "  python arcgis_instance.py update prod uat --dry-run\n"
            "  python arcgis_instance.py update prod uat --allow-prod\n"
            "  python arcgis_instance.py update uat prod --yes\n\n"
            "Safety:\n"
            "  Without --yes, the command asks you to type UPDATE <ENV> before editing.\n"
            "  --dry-run prints planned changes and does not call ArcGIS edit endpoints."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    update_parser.add_argument("target_environment", choices=ENVIRONMENT_CHOICES)
    update_parser.add_argument("source_environment", choices=ENVIRONMENT_CHOICES)
    update_parser.add_argument("--dry-run", action="store_true", help="Print planned changes without editing ArcGIS.")
    update_parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt.")
    update_parser.add_argument("--allow-prod", action="store_true", help="Allow a non-dry-run update to PROD.")
    update_parser.add_argument("--plan-output", help="Write the update plan to a CSV or JSON file.")
    update_parser.add_argument(
        "--plan-format",
        choices=("csv", "json"),
        help="Plan output format. Defaults to the --plan-output file extension.",
    )
    update_parser.add_argument(
        "--token-mode",
        choices=("portal", "server"),
        default=DEFAULT_TOKEN_MODE,
        help="Token source. Use portal for federated ArcGIS Server; server for standalone ArcGIS Server.",
    )

    return parser


def main():
    parser = build_parser()
    try:
        args = parser.parse_args()
        set_request_timeout(args.timeout)

        if args.show_config:
            print(json.dumps(get_config_summary(), indent=2))
        elif args.command == "config":
            configure(args.environments)
            print(json.dumps(get_config_summary(), indent=2))
        elif args.command == "get":
            environment = normalize_env(args.environment)
            output_path = args.output or default_csv_path(environment)
            fetch_services(environment, args.scope, args.checklist, output_path, args.token_mode)
        elif args.command == "compare":
            compare_sources(
                args.left,
                args.right,
                output_path=args.output,
                token_mode=args.token_mode,
                include_unchanged=args.include_unchanged,
                service_runtime_only=args.compare_service_runtime,
            )
        elif args.command == "update":
            update_environment(
                args.target_environment,
                args.source_environment,
                dry_run=args.dry_run,
                yes=args.yes,
                token_mode=args.token_mode,
                allow_prod=args.allow_prod,
                plan_output=args.plan_output,
                plan_format=args.plan_format,
            )
        else:
            parser.error("a command is required unless --show-config is used")
    except (OSError, RuntimeError, ValueError) as error:
        logging.error(error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
