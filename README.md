# ArcGIS Service Instance Manager and Portal User Exporter

Command-line tool for exporting, comparing, and applying ArcGIS Server service instance settings.
It also includes `arcgis_user.py` for exporting the ArcGIS Portal organization user list.

## Setup

Requires Python 3. No third-party packages are required.

Configure all environments before the first live command:

```
python arcgis_instance.py config
python arcgis_instance.py --show-config
```

`config` asks for each selected HTTPS base URL before prompting for credentials. To configure only selected environments, use `python arcgis_instance.py config --environments uat prod`. Press Enter to skip an unconfigured environment or keep an existing value. Enter a base URL such as `https://egis-uat.example.com`, not the full ArcGIS admin path. The tool derives these endpoints automatically:

```
https://host/arcgis/admin
https://host/portal/sharing/rest
```

The values are stored in `.env` beside the scripts, so later runs do not prompt again. `.env` is ignored by Git. It contains your password in plaintext; restrict its file permissions and do not share it. `--show-config` displays only configured URLs, the request timeout, and whether credentials exist; it never prints the username or password. You can also create `.env` from `.env.example` before the first run.

Network requests default to 300 seconds. Set `ARCGIS_REQUEST_TIMEOUT_SECONDS` in `.env` to change the saved default. The global `--timeout` option overrides it for one command.

## Commands

```
python arcgis_instance.py get uat all
python arcgis_instance.py get prod checklist --checklist checklist.txt
python arcgis_instance.py compare uat prod
python arcgis_instance.py compare prod prod
python arcgis_instance.py update prod uat --dry-run
python arcgis_instance.py update prod uat --dry-run --plan-output prod-update-plan.json
python arcgis_instance.py update prod uat --allow-prod
python arcgis_instance.py --timeout 600 update prod uat --allow-prod
python arcgis_user.py get uat
python arcgis_user.py get prod --output PROD-users.csv
```

`arcgis_user.py get ENV` writes `USER_{ENV}.csv` by default. The CSV contains
`username`, `full_name`, `user_type`, `role`, and `groups`; `user_type` and `role`
are resolved from the Portal's user-license and member-role resources, including
custom values. If Portal does not return a matching label, the raw user value is kept.
Group names are separated with `; ` and `None` means the user has no returned group
memberships. The command uses a Portal token and requires an account permitted to
list organization users. Its network timeout defaults to 600 seconds and can be
overridden with the global `--timeout` option before `get`.

`compare uat prod` uses local `UAT.csv` and `PROD.csv` and does not require credentials. `compare prod prod` fetches the live PROD configuration and therefore needs the PROD base URL and credentials.

The `get` CSV also includes Portal item metadata for each federated service: `item_id`, `item_type`, `item_owner`, `access_level`, and `shared_groups`. Group titles are separated with `; `, and `None` means the item is not shared to a group. `folder_name` is the ArcGIS Server service folder; root services use `ROOT`. If a service has no Portal item ID or its Portal metadata cannot be read, the command logs a warning and leaves the unavailable fields blank.

`update TARGET SOURCE` applies values from `SOURCE.csv` to the live target environment. Run it with `--dry-run` first. `--plan-output` writes the planned changes as CSV or JSON for review. Without `--yes`, the command requires typing `UPDATE <TARGET>` before making changes. A non-dry-run PROD update also requires `--allow-prod`.

For spreadsheet input, `Proposed Is Shared Instance` accepts `Y` for shared instances, `N` for dedicated instances, or `N/A` to preserve the live provider while still updating min/max instances. Any other non-empty value is rejected to prevent accidental updates.

## Tests

```
python -m unittest discover -s tests -v
```
