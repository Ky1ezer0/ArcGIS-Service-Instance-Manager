import argparse
import getpass
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


DEFAULT_EXPIRATION = 60
DEFAULT_REQUEST_TIMEOUT_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = DEFAULT_REQUEST_TIMEOUT_SECONDS
ENVIRONMENTS = ("DEV", "UAT", "PROD")
ENV_FILE = Path(__file__).with_name(".env")


def load_env(path=ENV_FILE):
    """Load simple KEY=VALUE entries without overriding process environment."""
    values = {}
    if not path.exists():
        return values

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def save_env(values, path=ENV_FILE):
    lines = [f"{key}={value}" for key, value in sorted(values.items()) if value]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_request_timeout(seconds):
    global REQUEST_TIMEOUT_SECONDS
    if seconds <= 0:
        raise ValueError("Timeout must be greater than zero.")
    REQUEST_TIMEOUT_SECONDS = seconds


def get_request_timeout(path=ENV_FILE):
    value = load_env(path).get("ARCGIS_REQUEST_TIMEOUT_SECONDS")
    if not value:
        return DEFAULT_REQUEST_TIMEOUT_SECONDS
    try:
        timeout = int(value)
    except ValueError as error:
        raise ValueError("ARCGIS_REQUEST_TIMEOUT_SECONDS must be a positive integer.") from error
    if timeout <= 0:
        raise ValueError("ARCGIS_REQUEST_TIMEOUT_SECONDS must be a positive integer.")
    return timeout


def get_config_summary(path=ENV_FILE):
    settings = load_env(path)
    return {
        "username_configured": bool(settings.get("ARCGIS_USERNAME")),
        "password_configured": bool(settings.get("ARCGIS_PASSWORD")),
        "referer": settings.get("ARCGIS_REFERER") or "default per environment",
        "request_timeout_seconds": get_request_timeout(path),
        "environments": {
            environment: settings.get(f"ARCGIS_{environment}_BASE_URL") or "not configured"
            for environment in ENVIRONMENTS
        },
    }


def configure(environments=ENVIRONMENTS, path=ENV_FILE):
    """Interactively update local configuration without printing secret values."""
    settings = load_env(path)
    requested_environments = tuple(dict.fromkeys(environment.upper() for environment in environments))
    invalid = set(requested_environments) - set(ENVIRONMENTS)
    if invalid:
        raise ValueError(f"Unknown environment(s): {', '.join(sorted(invalid))}")

    for environment in requested_environments:
        key = f"ARCGIS_{environment}_BASE_URL"
        current = settings.get(key, "")
        prompt = f"{environment} ArcGIS base URL"
        value = input(f"{prompt} [{current}]: ").strip() or current
        if value:
            settings[key] = normalize_base_url(value)

    username = input(f"ArcGIS username [{settings.get('ARCGIS_USERNAME', '')}]: ").strip()
    if username:
        settings["ARCGIS_USERNAME"] = username
    password = getpass.getpass("ArcGIS password [press Enter to keep current]: ")
    if password:
        settings["ARCGIS_PASSWORD"] = password
    current_timeout = settings.get("ARCGIS_REQUEST_TIMEOUT_SECONDS", str(DEFAULT_REQUEST_TIMEOUT_SECONDS))
    timeout = input(f"ArcGIS request timeout in seconds [{current_timeout}]: ").strip() or current_timeout
    try:
        timeout_value = int(timeout)
    except ValueError as error:
        raise ValueError("ArcGIS request timeout must be a positive integer.") from error
    if timeout_value <= 0:
        raise ValueError("ArcGIS request timeout must be a positive integer.")
    settings["ARCGIS_REQUEST_TIMEOUT_SECONDS"] = str(timeout_value)
    save_env(settings, path)
    return get_config_summary(path)


def normalize_base_url(value):
    base_url = value.strip().rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.path not in ("", "/"):
        raise ValueError("Base URL must be an HTTPS origin, for example https://egis-uat.example.com")
    return base_url


def post_form_json(url, payload, timeout=None):
    encoded_payload = urlencode(payload).encode("utf-8")
    request = Request(
        url,
        data=encoded_payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(request, timeout=timeout or REQUEST_TIMEOUT_SECONDS) as response:
            response_text = response.read().decode("utf-8")
    except HTTPError as error:
        raise RuntimeError(f"ArcGIS request failed with HTTP {error.code}.") from error
    except URLError as error:
        raise RuntimeError(f"ArcGIS request failed: {error.reason}.") from error
    return json.loads(response_text)


class ArcGISTokenClient:
    """Fetch ArcGIS Portal or Server tokens from user-configured environments."""

    def __init__(self, username, password, base_urls, referer=None, expiration=DEFAULT_EXPIRATION):
        self.username = username
        self.password = password
        self.base_urls = {environment.upper(): normalize_base_url(url) for environment, url in base_urls.items()}
        self.referer = referer
        self.expiration = expiration

    @classmethod
    def from_prompt(cls, environments=ENVIRONMENTS, expiration=DEFAULT_EXPIRATION):
        """Load saved settings and prompt only for values not already in .env."""
        settings = load_env()
        requested_environments = tuple(dict.fromkeys(environment.upper() for environment in environments))
        invalid = set(requested_environments) - set(ENVIRONMENTS)
        if invalid:
            raise ValueError(f"Unknown environment(s): {', '.join(sorted(invalid))}")

        for environment in requested_environments:
            key = f"ARCGIS_{environment}_BASE_URL"
            if not settings.get(key):
                settings[key] = normalize_base_url(input(f"{environment} ArcGIS base URL: "))

        if not settings.get("ARCGIS_USERNAME"):
            settings["ARCGIS_USERNAME"] = input("ArcGIS username: ").strip()
        if not settings.get("ARCGIS_PASSWORD"):
            settings["ARCGIS_PASSWORD"] = getpass.getpass("ArcGIS password: ")
        if not settings["ARCGIS_USERNAME"] or not settings["ARCGIS_PASSWORD"]:
            raise ValueError("ArcGIS username and password are required.")

        save_env(settings)
        base_urls = {
            environment: settings[f"ARCGIS_{environment}_BASE_URL"]
            for environment in requested_environments
        }
        return cls(
            settings["ARCGIS_USERNAME"],
            settings["ARCGIS_PASSWORD"],
            base_urls,
            referer=settings.get("ARCGIS_REFERER") or None,
            expiration=expiration,
        )

    def get_environment_config(self, environment):
        environment = environment.upper()
        if environment not in self.base_urls:
            raise ValueError(f"No base URL is configured for {environment}.")
        base_url = self.base_urls[environment]
        return {
            "admin_url": f"{base_url}/arcgis/admin",
            "sharing_url": f"{base_url}/portal/sharing/rest",
        }

    def get_admin_url(self, environment):
        return self.get_environment_config(environment)["admin_url"]

    def get_sharing_url(self, environment):
        return self.get_environment_config(environment)["sharing_url"]

    def get_portal_token(self, environment):
        sharing_url = self.get_sharing_url(environment)
        token_url = f"{sharing_url}/generateToken"
        payload = {
            "username": self.username,
            "password": self.password,
            "client": "referer",
            "referer": self.referer or self.get_admin_url(environment),
            "expiration": self.expiration,
            "f": "json",
        }
        token_data = post_form_json(token_url, payload)
        if "token" not in token_data:
            message = token_data.get("error", {}).get("message", "unknown error")
            raise RuntimeError(f"Failed to acquire {environment.upper()} Portal token: {message}")
        return token_data["token"]

    def get_server_admin_token(self, environment):
        admin_url = self.get_admin_url(environment)
        payload = {
            "username": self.username,
            "password": self.password,
            "client": "requestip",
            "expiration": self.expiration,
            "f": "json",
        }
        token_data = post_form_json(f"{admin_url}/generateToken", payload)
        if "token" not in token_data:
            message = token_data.get("error", {}).get("message", "unknown error")
            raise RuntimeError(f"Failed to acquire {environment.upper()} Server token: {message}")
        return token_data["token"]

    def get_token(self, environment, mode="portal"):
        mode = mode.lower()
        if mode == "portal":
            return self.get_portal_token(environment)
        if mode == "server":
            return self.get_server_admin_token(environment)
        raise ValueError("mode must be 'portal' or 'server'")


def parse_args():
    parser = argparse.ArgumentParser(description="Fetch an ArcGIS token using credentials stored in .env.")
    parser.add_argument("--expiration", type=int, default=DEFAULT_EXPIRATION)
    parser.add_argument("--env", choices=("DEV", "UAT", "PROD"), default="DEV")
    parser.add_argument("--mode", choices=("portal", "server"), default="portal")
    parser.add_argument("--timeout", type=int, default=get_request_timeout())
    parser.add_argument("--configure", action="store_true", help="Configure the selected environment and credentials.")
    parser.add_argument("--show-config", action="store_true", help="Show configured URLs without printing credentials.")
    return parser.parse_args()


def main():
    args = parse_args()
    set_request_timeout(args.timeout)
    if args.show_config:
        print(json.dumps(get_config_summary(), indent=2))
        return
    if args.configure:
        configure((args.env,))
        return
    client = ArcGISTokenClient.from_prompt((args.env,), expiration=args.expiration)
    print(client.get_token(args.env, mode=args.mode))


if __name__ == "__main__":
    main()
