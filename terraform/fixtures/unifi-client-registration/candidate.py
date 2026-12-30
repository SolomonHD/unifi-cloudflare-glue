"""Exercise a locally built UniFi provider against a synthetic Network controller."""

import argparse
import json
import os
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from regression import MAC, SITE, local_tls

DYNAMIC_MAC = "02:00:00:00:00:ab"
DNS_PATH = "/proxy/network/v2/api/site/default/static-dns"
SERVER_ERROR_MARKER = "fixture-private-diagnostic"
MODULE_PATH = Path(__file__).resolve().parents[2] / "modules" / "unifi-dns"


def client(client_id, mac, ip, name="", **settings):
    return {
        "_id": client_id,
        "site_id": "fixture-site",
        "mac": mac,
        "name": name,
        "ip": ip,
        **settings,
    }


class Controller(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Requests)
        self.reset()

    def reset(self):
        self.clients = {
            "fixture-fixed": client(
                "fixture-fixed",
                MAC,
                "192.0.2.10",
                "old-controller-name",
                use_fixedip=True,
                fixed_ip="192.0.2.10",
                network_id="initial-fixture-network",
            )
        }
        self.active = {DYNAMIC_MAC: "192.0.2.40"}
        self.dns = {}
        self.events = []
        self.lookup_failure = None
        self.next_record = 1


class Requests(BaseHTTPRequestHandler):
    server: Controller

    def log_message(self, *_args):
        pass

    def json_response(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self):
        fixture = self.server
        if self.path == "/":
            self.json_response({})
        elif self.path == f"{SITE}/stat/sysinfo":
            self.reply({"version": "10.0.0"})
        elif self.path == f"{SITE}/rest/user":
            if fixture.lookup_failure == "failed":
                self.json_response(
                    {"meta": {"rc": "error", "msg": SERVER_ERROR_MARKER}}, status=500
                )
            elif fixture.lookup_failure == "missing-list":
                self.json_response({"meta": {"rc": "ok"}})
            else:
                self.reply(*fixture.clients.values())
        elif self.path.startswith(f"{SITE}/rest/user/"):
            record = fixture.clients.get(self.path.rsplit("/", 1)[1])
            self.reply(*([record] if record else []))
        elif self.path.startswith(f"{SITE}/stat/user/"):
            mac = self.path.rsplit("/", 1)[1]
            fixture.events.append(("lookup", mac))
            records = [entry for entry in fixture.clients.values() if entry.get("mac") == mac]
            if not records and mac in fixture.active:
                self.json_response({"meta": {"rc": "error", "msg": "api.err.UnknownUser"}})
            else:
                self.reply(*records)
        elif self.path == DNS_PATH:
            self.json_response(list(fixture.dns.values()))
        else:
            self.send_error(404)

    def reply(self, *records):
        self.json_response({"meta": {"rc": "ok"}, "data": records})

    def do_POST(self):
        fixture = self.server
        body = self.body()
        if self.path == f"{SITE}/group/user":
            fixture.events.append(("register", body))
            attributes = body["objects"][0]["data"]
            mac = attributes["mac"]
            if mac not in fixture.active:
                self.send_error(404)
                return
            entry = client(
                "fixture-dynamic",
                mac,
                fixture.active[mac],
                attributes["name"],
                use_fixedip=False,
            )
            fixture.clients[entry["_id"]] = entry
            self.reply({"meta": {"rc": "ok"}, "data": [entry]})
        elif self.path == DNS_PATH:
            record_id = f"dns-{fixture.next_record}"
            fixture.next_record += 1
            body["_id"] = record_id
            fixture.dns[record_id] = body
            self.json_response(body)
        else:
            fixture.events.append(("unexpected-write", self.path))
            self.send_error(404)

    def do_PUT(self):
        fixture = self.server
        body = self.body()
        record_id = self.path.rsplit("/", 1)[1]
        if self.path.startswith(f"{SITE}/rest/user/") and record_id in fixture.clients:
            fixture.events.append(("rename", body))
            entry = fixture.clients[record_id]
            entry.update(body)
            self.reply(entry)
        elif self.path.startswith(f"{DNS_PATH}/") and record_id in fixture.dns:
            fixture.dns[record_id].update(body)
            self.json_response(fixture.dns[record_id])
        else:
            fixture.events.append(("unexpected-write", self.path))
            self.send_error(404)

    def do_DELETE(self):
        fixture = self.server
        record_id = self.path.rsplit("/", 1)[1]
        if self.path.startswith(f"{DNS_PATH}/") and record_id in fixture.dns:
            del fixture.dns[record_id]
            self.json_response({})
        else:
            fixture.events.append(("unexpected-write", self.path))
            self.send_error(404)


class Terraform:
    def __init__(self, directory, config, url):
        self.directory = directory
        directory.mkdir()
        self.environment = {"PATH": os.environ["PATH"], "TF_CLI_CONFIG_FILE": str(config)}
        self.provider = {
            "terraform": {
                "required_providers": {"unifi": {"source": "filipowm/unifi"}},
            },
            "provider": {
                "unifi": {"api_url": url, "api_key": "fixture-only", "allow_insecure": True},
            },
        }

    def config(self, **config):
        (self.directory / "main.tf.json").write_text(json.dumps(self.provider | config))

    def run(self, *args, status=0, json_output=False):
        command = ["terraform", *args]
        if not json_output:
            command.append("-no-color")
        result = subprocess.run(
            command,
            cwd=self.directory,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if result.returncode != status:
            raise RuntimeError(f"terraform {args[0]} returned {result.returncode}: {result.stderr}")
        return result

    def apply(self, *args):
        self.run("apply", "-input=false", "-auto-approve", *args)

    def state(self):
        return json.loads(self.run("show", "-json", json_output=True).stdout)["values"]


def client_writes(fixture):
    return [event for event in fixture.events if event[0] != "lookup"]


def named_client(tf, name, *, legacy=False):
    attributes = {
        "mac": MAC,
        "name": name,
        "site": "default",
        "allow_existing": True,
        "skip_forget_on_destroy": True,
    }
    if not legacy:
        attributes["dns_registration_only"] = True
    tf.config(resource={"unifi_user": {"fixture": attributes}})


def fixed_lifecycle(tf, fixture):
    fixed = fixture.clients["fixture-fixed"]

    def reservation():
        return fixed["use_fixedip"], fixed["fixed_ip"], fixed["network_id"]

    starting = reservation()
    named_client(tf, "first-dns-name")
    tf.apply()
    assert reservation() == starting
    tf.apply("-refresh-only")
    assert reservation() == starting
    assert client_writes(fixture) == [("rename", {"name": "first-dns-name"})]

    named_client(tf, "second-dns-name")
    tf.apply()
    assert reservation() == starting

    fixed.update(fixed_ip="192.0.2.20", network_id="revised-fixture-network")
    tf.apply("-refresh-only")
    assert reservation() == (True, "192.0.2.20", "revised-fixture-network")

    named_client(tf, "third-dns-name")
    tf.run("plan", "-input=false", "-out=rename.tfplan")
    fixed.update(fixed_ip="192.0.2.30", network_id="latest-fixture-network")
    latest = reservation()
    tf.apply("rename.tfplan")
    assert reservation() == latest
    tf.run("plan", "-input=false", "-detailed-exitcode")
    assert reservation() == latest

    tf.run("destroy", "-input=false", "-auto-approve")
    assert reservation() == latest
    assert fixture.clients["fixture-fixed"] is fixed
    assert client_writes(fixture) == [
        ("rename", {"name": "first-dns-name"}),
        ("rename", {"name": "second-dns-name"}),
        ("rename", {"name": "third-dns-name"}),
    ]


def existing_state(tf, fixture):
    fixed = fixture.clients["fixture-fixed"]
    named_client(tf, fixed["name"], legacy=True)
    tf.run("import", "-input=false", "unifi_user.fixture", "default:fixture-fixed")
    assert not client_writes(fixture)
    prior = tf.state()["root_module"]["resources"][0]
    assert prior["values"]["fixed_ip"] == "192.0.2.10"

    named_client(tf, "opted-in")
    tf.run("plan", "-input=false", "-out=opt-in.tfplan")
    plan_json = tf.run("show", "-json", "opt-in.tfplan", json_output=True).stdout
    changes = json.loads(plan_json)["resource_changes"]
    assert [(obj["address"], obj["change"]["actions"]) for obj in changes] == [
        ("unifi_user.fixture", ["update"]),
    ]
    tf.apply("opt-in.tfplan")
    current = tf.state()["root_module"]["resources"][0]
    assert current["values"]["id"] == prior["values"]["id"]
    assert (fixed["use_fixedip"], fixed["fixed_ip"], fixed["network_id"]) == (
        True,
        "192.0.2.10",
        "initial-fixture-network",
    )
    tf.run("plan", "-input=false", "-detailed-exitcode")
    tf.run("destroy", "-input=false", "-auto-approve")
    assert client_writes(fixture) == [("rename", {"name": "opted-in"})]


def module_config(tf, primary_mac, secondary_mac):
    tf.config(
        module={
            "dns": {
                "source": str(MODULE_PATH),
                "unifi_url": tf.provider["provider"]["unifi"]["api_url"],
                "config": {
                    "site": "default",
                    "default_domain": "fixture.test",
                    "devices": [
                        {
                            "friendly_hostname": "fixture",
                            "domain": "fixture.test",
                            "service_cnames": ["device.fixture.test"],
                            "nics": [
                                {
                                    "mac_address": primary_mac,
                                    "nic_name": "primary",
                                    "service_cnames": [],
                                },
                                {
                                    "mac_address": secondary_mac,
                                    "nic_name": "secondary",
                                    "service_cnames": ["nic.fixture.test"],
                                },
                            ],
                        },
                    ],
                },
            },
        },
        output={"device_ips": {"value": "${module.dns.device_ips}"}},
    )


def dynamic_lifecycle(tf, fixture):
    module_config(tf, DYNAMIC_MAC, MAC)
    tf.run("get")
    tf.apply()

    registration = ("register", {"objects": [{"data": {"mac": DYNAMIC_MAC, "name": "fixture"}}]})
    assert fixture.events.index(registration) < fixture.events.index(("lookup", DYNAMIC_MAC))
    dynamic = fixture.clients["fixture-dynamic"]
    assert dynamic["use_fixedip"] is False
    assert "fixed_ip" not in dynamic and "network_id" not in dynamic
    state = tf.state()
    resources = state["root_module"]["child_modules"][0]["resources"]
    managed_clients = {
        resource["address"]: resource["values"]["mac"]
        for resource in resources
        if resource["mode"] == "managed" and resource["type"] == "unifi_user"
    }
    assert managed_clients == {
        'module.dns.unifi_user.device["fixture-0"]': DYNAMIC_MAC,
        'module.dns.unifi_user.device["fixture-1"]': MAC,
    }
    assert state["outputs"]["device_ips"]["value"] == {DYNAMIC_MAC: "192.0.2.40", MAC: "192.0.2.10"}
    assert {r["key"]: (r["record_type"], r["value"]) for r in fixture.dns.values()} == {
        "fixture.fixture.test": ("A", "192.0.2.40"),
        "device.fixture.test": ("CNAME", "fixture.fixture.test"),
        "nic.fixture.test": ("CNAME", "fixture.fixture.test"),
    }

    module_config(tf, "0200000000AB", "02-00-00-00-00-01")
    tf.run("plan", "-input=false", "-detailed-exitcode")
    dynamic["ip"] = "192.0.2.41"
    tf.apply()
    assert tf.state()["outputs"]["device_ips"]["value"][DYNAMIC_MAC] == "192.0.2.41"
    assert {r["key"]: r["value"] for r in fixture.dns.values()}[
        "fixture.fixture.test"
    ] == "192.0.2.41"
    assert dynamic["use_fixedip"] is False and "fixed_ip" not in dynamic
    tf.run("plan", "-input=false", "-detailed-exitcode")

    tf.run("destroy", "-input=false", "-auto-approve")
    assert not fixture.dns
    assert fixture.clients["fixture-dynamic"] is dynamic
    assert sorted(client_writes(fixture), key=lambda event: event[0]) == [
        registration,
        ("rename", {"name": "fixture"}),
    ]


def assert_safe_error(result, fixture, existing_writes):
    diagnostic = result.stdout + result.stderr
    assert MAC in diagnostic, diagnostic
    assert SERVER_ERROR_MARKER not in diagnostic, diagnostic
    assert client_writes(fixture) == existing_writes, client_writes(fixture)


def unsafe_adoption(tf, fixture, scenario):
    if scenario == "ambiguous":
        fixture.clients["another-fixed"] = client("another-fixed", MAC, "192.0.2.99")
    elif scenario == "missing-identity":
        del fixture.clients["fixture-fixed"]["_id"]
    else:
        fixture.lookup_failure = scenario
    named_client(tf, "must-not-write")
    result = tf.run("apply", "-input=false", "-auto-approve", status=1)
    assert_safe_error(result, fixture, [])


def unsafe_update(tf, fixture):
    named_client(tf, "first-name")
    tf.apply()
    baseline = client_writes(fixture)
    named_client(tf, "must-not-write")
    tf.run("plan", "-input=false", "-out=rename.tfplan")
    fixture.lookup_failure = "failed"
    result = tf.run("apply", "-input=false", "-auto-approve", "rename.tfplan", status=1)
    assert_safe_error(result, fixture, baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_dir", type=Path, help="directory containing the UniFi binary")
    parser.add_argument("null_provider_dir", type=Path, help="directory containing the null binary")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="unifi-client-candidate-") as tmp:
        directory = Path(tmp)
        config = directory / "terraform.rc"
        config.write_text(
            "provider_installation {\n  dev_overrides {\n"
            f'    "registry.terraform.io/filipowm/unifi" = {json.dumps(str(args.candidate_dir.resolve(strict=True)))}\n'
            f'    "registry.terraform.io/hashicorp/null" = {json.dumps(str(args.null_provider_dir.resolve(strict=True)))}\n'
            "  }\n}\n"
        )
        with Controller() as fixture:
            fixture.socket = local_tls(directory).wrap_socket(fixture.socket, server_side=True)
            server_thread = Thread(target=fixture.serve_forever, daemon=True)
            server_thread.start()
            url = f"https://127.0.0.1:{fixture.server_port}"
            try:
                fixed_lifecycle(Terraform(directory / "fixed", config, url), fixture)
                fixture.reset()
                existing_state(Terraform(directory / "existing", config, url), fixture)
                fixture.reset()
                dynamic_lifecycle(Terraform(directory / "dynamic", config, url), fixture)
                for scenario in ("ambiguous", "missing-identity", "failed", "missing-list"):
                    fixture.reset()
                    unsafe_adoption(Terraform(directory / scenario, config, url), fixture, scenario)
                fixture.reset()
                unsafe_update(Terraform(directory / "unsafe-update", config, url), fixture)
            finally:
                fixture.shutdown()
                server_thread.join()
    print("Candidate passed fixed and dynamic lifecycle, DNS graph, and unsafe-read checks.")


if __name__ == "__main__":
    main()
