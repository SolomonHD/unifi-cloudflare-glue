"""Test DNS-only client writes with the patched community provider on loopback."""

import argparse
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

PROVIDER = "ubiquiti-community/unifi"
VERSION = "0.70.2-dns-registration.1"
PACKAGE_DIGEST = "2061a0ef980609717c7e662443aea119dd0ec59b5855562e551bc404d247351f"
MODULE = Path(__file__).resolve().parents[2] / "modules" / "unifi-dns"
SITE_ID = "fixture-site"
FIXED_ID = "fixture-fixed"
FIXED_MAC = "02:00:00:00:00:01"
DYNAMIC_ID = "fixture-dynamic"
DYNAMIC_MAC = "02:00:00:00:00:02"
MISSING_MAC = "02:00:00:00:00:03"
USER_PATH = "/api/s/default/rest/user"
RECORD_PATH = "/v2/api/site/default/static-dns"
PRIVATE_ERROR = "fixture-private-diagnostic"


class Controller(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Requests)
        self.reset()

    def reset(self):
        self.clients = {
            FIXED_ID: {
                "_id": FIXED_ID,
                "site_id": SITE_ID,
                "mac": FIXED_MAC,
                "name": "operator-name",
                "last_ip": "192.0.2.10",
                "use_fixedip": True,
                "fixed_ip": "192.0.2.10",
                "network_id": "initial-fixture-network",
            }
        }
        self.active = {DYNAMIC_MAC: "192.0.2.40"}
        self.records = {}
        self.client_writes = []
        self.lookup_failure = None
        self.password_auth = False
        self.auth_observed = False


class Requests(BaseHTTPRequestHandler):
    server: Controller

    @property
    def endpoint(self):
        return urlsplit(self.path).path.removeprefix("/proxy/network")

    def log_message(self, *_args):
        pass

    def send_json(self, value, status=200, **headers):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, header_value in headers.items():
            self.send_header(key, header_value)
        self.end_headers()
        self.wfile.write(body)

    def legacy(self, *records):
        self.send_json({"meta": {"rc": "ok"}, "data": records})

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def authenticated(self):
        if self.server.password_auth:
            valid = self.headers.get("X-CSRF-Token") == "fixture-session"
        else:
            valid = self.headers.get("X-API-Key") == "fixture-only"
        if valid:
            self.server.auth_observed = True
        else:
            self.send_json({}, status=401)
        return valid

    def active_clients(self):
        return [
            {"id": DYNAMIC_ID, "_id": DYNAMIC_ID, "site_id": SITE_ID, "mac": mac, "ip": ip}
            for mac, ip in self.server.active.items()
        ]

    def do_GET(self):
        fixture = self.server
        path = self.endpoint
        if path == "/":
            self.send_json({})
            return
        if not self.authenticated():
            return
        if path == "/status":
            self.send_json({"meta": {"server_version": "10.0.0"}})
        elif path == "/api/s/default/stat/sysinfo":
            self.legacy({"version": "10.0.0"})
        elif path == "/api/self/sites":
            self.legacy({"_id": SITE_ID, "name": "default"})
        elif path == USER_PATH:
            if fixture.lookup_failure == "unavailable":
                self.send_json({"meta": {"rc": "error", "msg": PRIVATE_ERROR}}, status=500)
            elif fixture.lookup_failure == "incomplete-list":
                self.send_json({"meta": {"rc": "ok"}})
            else:
                self.legacy(*fixture.clients.values())
        elif path.startswith(f"{USER_PATH}/"):
            entry = fixture.clients.get(path.rsplit("/", 1)[1])
            self.legacy(*([entry] if entry is not None else []))
        elif path == "/v2/api/site/default/clients/active":
            self.send_json(self.active_clients())
        elif path == RECORD_PATH:
            self.send_json(list(fixture.records.values()))
        else:
            self.send_error(404)

    def do_POST(self):
        fixture = self.server
        path = self.endpoint
        body = self.body()
        if path == "/api/auth/login" and fixture.password_auth:
            if body == {"username": "fixture-user", "password": "fixture-password"}:
                self.send_json({}, **{"X-CSRF-Token": "fixture-session"})
            else:
                self.send_json({}, status=401)
            return
        if not self.authenticated():
            return
        if path == RECORD_PATH:
            record = body | {
                "_id": f"fixture-dns-{len(fixture.records) + 1}",
                "site_id": SITE_ID,
            }
            fixture.records[record["_id"]] = record
            self.send_json(record)
            return

        if path == "/api/s/default/group/user":
            body = body["objects"][0]["data"]
            fixture.client_writes.append(("register", body))
        else:
            fixture.client_writes.append((path, body))
            self.send_error(404)
            return
        mac = body.get("mac")
        if any(entry["mac"] == mac for entry in fixture.clients.values()):
            self.send_json({"meta": {"rc": "error", "msg": "api.err.MacUsed"}, "data": []})
            return
        if mac not in fixture.active:
            self.send_error(404)
            return
        entry = {
            "_id": DYNAMIC_ID,
            "site_id": SITE_ID,
            "last_ip": fixture.active[mac],
            "use_fixedip": False,
        } | body
        fixture.clients[DYNAMIC_ID] = entry
        self.legacy({"meta": {"rc": "ok"}, "data": [entry]})

    def do_PUT(self):
        if not self.authenticated():
            return
        fixture = self.server
        path = self.endpoint
        body = self.body()
        object_id = path.rsplit("/", 1)[1]
        if path.startswith(f"{RECORD_PATH}/") and object_id in fixture.records:
            fixture.records[object_id].update(body)
            self.send_json(fixture.records[object_id])
        elif path.startswith(f"{USER_PATH}/") and object_id in fixture.clients:
            fixture.client_writes.append(("rename", body))
            fixture.clients[object_id].update(body)
            self.legacy(fixture.clients[object_id])
        else:
            fixture.client_writes.append((path, body))
            self.send_error(404)

    def do_DELETE(self):
        if not self.authenticated():
            return
        path = self.endpoint
        if path.startswith(f"{RECORD_PATH}/"):
            self.server.records.pop(path.rsplit("/", 1)[1], None)
            self.send_json({})
        else:
            self.server.client_writes.append(("delete", path))
            self.send_error(404)


class Terraform:
    def __init__(self, directory, cli_config, url, provider_lock=None):
        self.directory = directory
        self.provider_lock = provider_lock
        directory.mkdir()
        self.environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "TF_CLI_CONFIG_FILE": str(cli_config),
        }
        self.provider = {
            "terraform": {
                "required_providers": {"unifi": {"source": PROVIDER, "version": "= " + VERSION}}
            },
            "provider": {
                "unifi": {
                    "api_url": url,
                    "api_key": "fixture-only",
                    "allow_insecure": True,
                    "site": "default",
                }
            },
        }

    def config(self, name, mac=FIXED_MAC, *, dns_record=False, **client_options):
        resources = {
            "unifi_client": {
                "fixture": {
                    "mac": mac,
                    "name": name,
                    "site": "default",
                    "dns_registration_only": True,
                    "allow_existing": True,
                    "skip_forget_on_destroy": True,
                    **client_options,
                }
            },
        }
        if dns_record:
            resources["unifi_dns_record"] = {
                "fixture": {
                    "site": "default",
                    "name": "dynamic.fixture.test",
                    "record_type": "A",
                    "value": "${unifi_client.fixture.last_ip}",
                }
            }
        self.write_config(self.provider | {"resource": resources})

    def write_config(self, configuration):
        (self.directory / "main.tf.json").write_text(json.dumps(configuration))
        if self.provider_lock is not None and not (self.directory / ".terraform").exists():
            shutil.copyfile(self.provider_lock, self.directory / ".terraform.lock.hcl")
            self.run("init", "-backend=false", "-input=false", "-lockfile=readonly")

    def run(self, *args, status=0):
        cmd = ["terraform", *args]
        if "-json" not in args:
            cmd.append("-no-color")
        result = subprocess.run(
            cmd,
            cwd=self.directory,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if result.returncode != status:
            raise AssertionError(
                f"terraform {args[0]} returned {result.returncode}, expected {status}"
                f"\n{result.stdout}\n{result.stderr}"
            )
        return result

    def apply(self, *args, status=0):
        return self.run("apply", "-input=false", "-auto-approve", *args, status=status)

    def destroy(self):
        self.run("destroy", "-input=false", "-auto-approve")

    def no_drift(self):
        self.run("plan", "-input=false", "-detailed-exitcode")

    def plan_rename(self, name):
        self.config(name)
        self.run("plan", "-input=false", "-out=rename.tfplan")
        return "rename.tfplan"

    def client(self):
        resources = self.state()["root_module"]["resources"]
        return next(row["values"] for row in resources if row["address"] == "unifi_client.fixture")

    def state(self):
        return json.loads(self.run("show", "-json").stdout)["values"]


def reservation(client):
    return client["use_fixedip"], client["fixed_ip"], client["network_id"]


def fixed_lifecycle(tf, controller):
    fixed = controller.clients[FIXED_ID]
    initial = reservation(fixed)
    tf.config("dns-name")
    tf.apply()
    assert tf.client()["id"] == FIXED_ID
    assert reservation(fixed) == initial
    assert controller.client_writes == [("rename", {"name": "dns-name"})]

    saved_plan = tf.plan_rename("revised-dns-name")
    fixed.update(fixed_ip="192.0.2.30", network_id="revised-fixture-network")
    revised = reservation(fixed)
    tf.apply(saved_plan)
    assert reservation(fixed) == revised
    tf.no_drift()
    tf.destroy()
    assert controller.clients[FIXED_ID] is fixed
    assert reservation(fixed) == revised
    assert controller.client_writes == [
        ("rename", {"name": "dns-name"}),
        ("rename", {"name": "revised-dns-name"}),
    ]


def dynamic_lifecycle(tf, controller):
    tf.config("dynamic-dns-name", DYNAMIC_MAC, dns_record=True)
    tf.apply()
    assert tf.client()["last_ip"] == "192.0.2.40"
    assert controller.records["fixture-dns-1"]["value"] == "192.0.2.40"
    dynamic = controller.clients[DYNAMIC_ID]
    assert controller.client_writes == [
        ("register", {"mac": DYNAMIC_MAC, "name": "dynamic-dns-name"}),
    ]
    assert dynamic["use_fixedip"] is False and "fixed_ip" not in dynamic

    controller.active[DYNAMIC_MAC] = "192.0.2.45"
    dynamic["last_ip"] = "192.0.2.45"
    tf.apply()
    assert tf.client()["last_ip"] == "192.0.2.45"
    assert controller.records["fixture-dns-1"]["value"] == "192.0.2.45"
    tf.no_drift()
    tf.destroy()
    assert not controller.records
    assert controller.clients[DYNAMIC_ID] is dynamic
    assert len(controller.client_writes) == 1


def import_lifecycle(tf, controller):
    fixed = controller.clients[FIXED_ID]
    before = reservation(fixed)
    tf.config(fixed["name"])
    tf.run("import", "-input=false", "unifi_client.fixture", f"dns-registration:{FIXED_MAC}")
    assert tf.client()["id"] == FIXED_ID
    assert tf.client()["dns_registration_only"] is True
    assert reservation(fixed) == before
    tf.no_drift()
    assert not controller.client_writes


def assert_failed_identity(result, controller, previous_writes=(), *, mac=FIXED_MAC):
    diagnostic = result.stdout + result.stderr
    assert mac in diagnostic, diagnostic
    assert PRIVATE_ERROR not in diagnostic, diagnostic
    assert controller.client_writes == list(previous_writes), controller.client_writes


def invalid_adoption(tf, controller, failure):
    fixed = controller.clients[FIXED_ID]
    if failure == "ambiguous":
        controller.clients["another-fixture"] = fixed | {"_id": "another-fixture"}
    elif failure == "incomplete-identity":
        del fixed["_id"]
    elif failure == "wrong-site":
        fixed["site_id"] = "unexpected-fixture-site"
    else:
        controller.lookup_failure = failure
    tf.config("must-not-write")
    assert_failed_identity(tf.apply(status=1), controller)


def invalid_rename(tf, controller):
    tf.config("dns-name")
    tf.apply()
    previous_writes = controller.client_writes.copy()
    saved_plan = tf.plan_rename("must-not-write")
    controller.lookup_failure = "unavailable"
    assert_failed_identity(tf.apply(saved_plan, status=1), controller, previous_writes)


def missing_client(tf, controller):
    tf.config("must-not-write", MISSING_MAC)
    result = tf.run(
        "import",
        "-input=false",
        "unifi_client.fixture",
        f"dns-registration:{MISSING_MAC}",
        status=1,
    )
    assert_failed_identity(result, controller, mac=MISSING_MAC)
    assert_failed_identity(tf.apply(status=1), controller, mac=MISSING_MAC)


def reject_controller_owned_setting(tf, controller):
    tf.config("must-not-write", fixed_ip="192.0.2.90")
    result = tf.apply(status=1)
    assert "Controller-owned client setting" in result.stderr, result.stderr
    assert not controller.client_writes


def module_config(tf, devices, *, strict=False, ttls=None, password=False):
    tf.environment.update(
        UNIFI_API=tf.provider["provider"]["unifi"]["api_url"],
        UNIFI_SITE="default",
        UNIFI_INSECURE="true",
    )
    if password:
        tf.environment.update(UNIFI_USERNAME="fixture-user", UNIFI_PASSWORD="fixture-password")
    else:
        tf.environment["UNIFI_API_KEY"] = "fixture-only"

    tf.write_config(
        {
            "module": {
                "dns": {
                    "source": str(MODULE),
                    "unifi_url": tf.environment["UNIFI_API"],
                    "config": {
                        "site": "default",
                        "default_domain": "fixture.test",
                        "devices": devices,
                    },
                    "strict_mode": strict,
                    "dns_ttl_seconds": ttls or {},
                }
            },
            "output": {
                name: {"value": "${module.dns." + name + "}"}
                for name in (
                    "device_ips",
                    "dns_records",
                    "cname_records",
                    "missing_devices",
                    "duplicate_macs",
                )
            },
        }
    )


def module_lifecycle(tf, controller):
    devices = [
        {
            "friendly_hostname": "nas",
            "service_cnames": ["files.fixture.test"],
            "nics": [
                {"mac_address": DYNAMIC_MAC},
                {
                    "mac_address": FIXED_MAC,
                    "nic_name": "backup",
                    "service_cnames": ["backup.fixture.test"],
                },
            ],
        },
        {"friendly_hostname": "archive", "nics": [{"mac_address": FIXED_MAC}]},
    ]
    ttls = {
        "nas.fixture.test": 300,
        "files.fixture.test": 0,
        "backup.fixture.test": 120,
    }
    module_config(tf, devices, strict=True, ttls=ttls)
    tf.apply()
    assert controller.auth_observed
    state = tf.state()
    resources = state["root_module"]["child_modules"][0]["resources"]
    clients = {
        row["address"]: row["values"]["mac"] for row in resources if row["type"] == "unifi_client"
    }
    assert clients == {
        'module.dns.unifi_client.device["nas-0"]': DYNAMIC_MAC,
        'module.dns.unifi_client.device["nas-1"]': FIXED_MAC,
    }
    assert state["outputs"]["duplicate_macs"]["value"] == [FIXED_MAC]
    assert state["outputs"]["device_ips"]["value"] == {
        FIXED_MAC: "192.0.2.10",
        DYNAMIC_MAC: "192.0.2.40",
    }
    assert state["outputs"]["cname_records"]["value"]["nas-files.fixture.test"] == {
        "name": "files.fixture.test",
        "type": "CNAME",
        "target": "nas.fixture.test",
    }
    assert {
        row["key"]: (row["record_type"], row["value"], row.get("ttl", 0))
        for row in controller.records.values()
    } == {
        "nas.fixture.test": ("A", "192.0.2.40", 300),
        "archive.fixture.test": ("A", "192.0.2.10", 0),
        "files.fixture.test": ("CNAME", "nas.fixture.test", 0),
        "backup.fixture.test": ("CNAME", "nas.fixture.test", 120),
    }
    assert all(row["enabled"] for row in controller.records.values())

    # Recover the client and DNS bindings while other instances are absent.
    records = {row["key"]: row for row in controller.records.values()}
    records["files.fixture.test"]["ttl"] = 0
    before_import = json.dumps(controller.records, sort_keys=True), controller.client_writes.copy()
    nas_client = 'module.dns.unifi_client.device["nas-0"]'
    archive_client = 'module.dns.unifi_client.device["nas-1"]'
    nas_record = 'module.dns.unifi_dns_record.dns_record["nas"]'
    files_record = 'module.dns.unifi_dns_record.cname_record["nas-files.fixture.test"]'
    tf.run("state", "rm", nas_client, archive_client, nas_record, files_record)
    tf.run("import", "-input=false", nas_client, f"dns-registration:{DYNAMIC_MAC}")
    tf.run("import", "-input=false", archive_client, f"dns-registration:{FIXED_MAC}")

    # Exercise a controller-default alias TTL before the positive-TTL target
    # is present in state. Both records retain their original addresses.
    for key, address in (
        ("files.fixture.test", files_record),
        ("nas.fixture.test", nas_record),
    ):
        tf.run("import", "-input=false", address, "default:" + records[key]["_id"])
    assert (json.dumps(controller.records, sort_keys=True), controller.client_writes) == before_import

    # Equivalent caller MAC spellings preserve every resource address.
    devices[0]["nics"][0]["mac_address"] = DYNAMIC_MAC.replace(":", "").upper()
    devices[0]["nics"][1]["mac_address"] = FIXED_MAC.replace(":", "-").upper()
    module_config(tf, devices, strict=True, ttls=ttls)
    tf.no_drift()
    controller.active[DYNAMIC_MAC] = "192.0.2.45"
    controller.clients[DYNAMIC_ID]["last_ip"] = "192.0.2.45"
    tf.apply()
    assert records["nas.fixture.test"]["value"] == "192.0.2.45"
    assert records["archive.fixture.test"]["value"] == "192.0.2.10"
    tf.no_drift()
    tf.destroy()
    assert not controller.records
    assert set(controller.clients) == {FIXED_ID, DYNAMIC_ID}


def module_last_ip(tf, controller):
    controller.password_auth = True
    controller.clients[FIXED_ID].pop("last_ip")
    devices = [
        {
            "friendly_hostname": "nas",
            "nics": [{"mac_address": DYNAMIC_MAC}, {"mac_address": FIXED_MAC}],
        },
    ]
    module_config(tf, devices, password=True)
    tf.apply()
    assert controller.auth_observed
    assert tf.state()["outputs"]["missing_devices"]["value"] == [FIXED_MAC]
    baseline_writes = controller.client_writes.copy()

    module_config(tf, devices, strict=True, password=True)
    result = tf.run("plan", "-input=false", status=1)
    assert "Strict mode requires a usable UniFi last_ip" in result.stderr
    assert FIXED_MAC in result.stderr and controller.client_writes == baseline_writes

    module_config(tf, devices, password=True)
    controller.clients[DYNAMIC_ID]["last_ip"] = "0.0.0.0"
    result = tf.run("plan", "-input=false", status=1)
    assert "has no usable last_ip" in result.stderr and DYNAMIC_MAC in result.stderr
    assert controller.client_writes == baseline_writes

    controller.clients[DYNAMIC_ID]["last_ip"] = "192.0.2.40"
    tf.destroy()


def local_tls(directory):
    key = directory / "fixture.key"
    cert = directory / "fixture.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-noenc",
            "-subj",
            "/CN=localhost",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "candidate_dir", nargs="?", type=Path, help="directory containing terraform-provider-unifi"
    )
    parser.add_argument(
        "--published-bundle", type=Path, help="directory containing the verified GHCR bundle"
    )
    args = parser.parse_args()
    if (args.candidate_dir is None) == (args.published_bundle is None):
        parser.error("choose either candidate_dir or --published-bundle")

    with tempfile.TemporaryDirectory(prefix="unifi-community-registration-") as tmp:
        directory = Path(tmp)
        cli_config = directory / "terraform.rc"
        provider_lock = None
        if args.published_bundle is not None:
            bundle = args.published_bundle.resolve(strict=True)
            archive = bundle / f"terraform-provider-unifi_{VERSION}_linux_amd64.zip"
            if hashlib.sha256(archive.read_bytes()).hexdigest() != PACKAGE_DIGEST:
                parser.error("provider archive did not match the published package digest")
            mirror = directory / "mirror"
            destination = mirror / "registry.terraform.io" / PROVIDER / archive.name
            destination.parent.mkdir(parents=True)
            shutil.copyfile(archive, destination)
            provider_lock = bundle / "provider.terraform.lock.hcl"
            cli_config.write_text(
                "provider_installation {\n  filesystem_mirror {\n"
                f"    path = {json.dumps(str(mirror))}\n"
                f'    include = ["registry.terraform.io/{PROVIDER}"]\n'
                "  }\n}\n"
            )
        else:
            candidate_dir = args.candidate_dir.resolve(strict=True)
            if not (candidate_dir / "terraform-provider-unifi").is_file():
                parser.error("candidate_dir must contain terraform-provider-unifi")
            cli_config.write_text(
                "provider_installation {\n  dev_overrides {\n"
                f'    "registry.terraform.io/{PROVIDER}" = {json.dumps(str(candidate_dir))}\n'
                "  }\n}\n"
            )
        with Controller() as controller:
            controller.socket = local_tls(directory).wrap_socket(
                controller.socket, server_side=True
            )
            thread = Thread(target=controller.serve_forever, daemon=True)
            thread.start()

            def fixture(name):
                controller.reset()
                return Terraform(
                    directory / name,
                    cli_config,
                    f"https://127.0.0.1:{controller.server_port}",
                    provider_lock=provider_lock,
                )

            try:
                fixed_lifecycle(fixture("fixed"), controller)
                dynamic_lifecycle(fixture("dynamic"), controller)
                import_lifecycle(fixture("import"), controller)
                missing_client(fixture("missing"), controller)
                reject_controller_owned_setting(fixture("controller-owned-setting"), controller)
                for failure in (
                    "ambiguous",
                    "incomplete-identity",
                    "wrong-site",
                    "unavailable",
                    "incomplete-list",
                ):
                    invalid_adoption(fixture(failure), controller, failure)
                invalid_rename(fixture("invalid-rename"), controller)
                if provider_lock is not None:
                    module_lifecycle(fixture("module"), controller)
                    module_last_ip(fixture("module-last-ip"), controller)
            finally:
                controller.shutdown()
                thread.join()
    print(
        "DNS-only client lifecycle, fixed reservation, dynamic DNS and fail-closed checks passed."
    )


if __name__ == "__main__":
    main()
