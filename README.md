# ArcGIS Administration CLI

Python command-line tools for ArcGIS Server instances and Portal users.

| Tool | Purpose |
| --- | --- |
| `arcgis_instance.py` | Export, compare, and update service instance settings |
| `arcgis_user.py` | Export Portal users, licenses, roles, and groups |

Python 3 is required. No third-party packages are needed.

## Setup

Configure the ArcGIS URLs and credentials:

```powershell
python arcgis_instance.py config
python arcgis_instance.py --show-config
```

To configure selected environments only:

```powershell
python arcgis_instance.py config --environments uat prod
```

Enter an HTTPS origin such as `https://egis-uat.example.com`. The scripts derive
the ArcGIS Server and Portal endpoints automatically.

Configuration is stored in `.env`. The password is stored as plaintext, so do not
share this file and restrict access to it.

## Service Instances

### Export

```powershell
python arcgis_instance.py get uat all
python arcgis_instance.py get prod checklist --checklist checklist.txt
```

Default output files are `DEV.csv`, `UAT.csv`, and `PROD.csv`.

| Scope | Result |
| --- | --- |
| `all` | Export every discovered service |
| `checklist` | Export only services listed in the checklist file |

The export includes instance settings and Portal item metadata such as owner,
access level, and shared groups. Recycling settings are exported as
`recycleStartTime` (the configured starting time) and `recycleInterval` (the
Server-reported recycle interval, in minutes).

The exported `service_name` omits the final ArcGIS service-type suffix. For
example, `AGIS/HML_ASSET.MapServer` is written as `AGIS/HML_ASSET`; the `type`
column retains `MapServer` so compare and update commands can reconstruct the
full service identifier.

### Compare

```powershell
python arcgis_instance.py compare uat prod
python arcgis_instance.py compare prod prod
```

`compare uat prod` compares the local `UAT.csv` and `PROD.csv`. Comparing the same
environment, such as `compare prod prod`, compares its local CSV with live ArcGIS.

### Update

```powershell
python arcgis_instance.py update prod uat --dry-run
python arcgis_instance.py update prod uat --dry-run --plan-output prod-plan.json
python arcgis_instance.py update prod uat --allow-prod
```

`update TARGET SOURCE` applies values from the source CSV to the live target.
For example, `update prod uat` updates PROD using `UAT.csv`.

Always review a `--dry-run` first. A live update requires confirmation, and PROD
also requires `--allow-prod`. Use `--yes` to skip the typed confirmation.

Provider mapping:

| CSV/provider value | Instance type |
| --- | --- |
| `DMaps` or `Y` | Shared |
| `ArcObjects11` or `N` | Dedicated |
| `N/A` | Keep the current provider |

## Portal Users

```powershell
python arcgis_user.py get uat
python arcgis_user.py get prod --output portal-users.csv
```

The default output is `USER_{ENV}.csv`, for example `USER_UAT.csv`.

| CSV column | Value |
| --- | --- |
| `username` | Portal username |
| `full_name` | User's full name |
| `user_type` | License name fetched from Portal |
| `role` | Built-in or custom role name fetched from Portal |
| `groups` | Group names separated by `; ` |

The account must have permission to list organization users. The default timeout
is 600 seconds. Override it by placing the global option before the command:

```powershell
python arcgis_user.py --timeout 900 get prod
```

If Portal does not return a license or role label, the CSV keeps its raw ID.

## Help

```powershell
python arcgis_instance.py --help
python arcgis_instance.py get --help
python arcgis_user.py --help
python arcgis_user.py get --help
```
