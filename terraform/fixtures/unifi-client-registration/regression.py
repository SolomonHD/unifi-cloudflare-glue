"""Reproduce the locked provider's DHCP write behavior against a loopback fixture."""

import json
import os
import shutil
import ssl
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

MAC = "02:00:00:00:00:01"
SITE = "/proxy/network/api/s/default"
CLIENT_PATH = f"{SITE}/rest/user/fixture-client"
BASELINE_LOCK = (
    Path(__file__).resolve().parent.parent / "unifi-provider-baseline" / ".terraform.lock.hcl"
)


class Controller(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ClientRequests)
        self.client = {
            "_id": "fixture-client",
            "site_id": "fixture-site",
            "mac": MAC,
            "name": "controller-name",
            "ip": "192.0.2.10",
            "use_fixedip": True,
            "fixed_ip": "192.0.2.10",
            "network_id": "fixture-network",
        }
        self.writes = []


class ClientRequests(BaseHTTPRequestHandler):
    server: Controller

    def log_message(self, *_args):
        pass

    def reply(self, *data):
        body = json.dumps({"meta": {"rc": "ok"}, "data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.reply()
        elif self.path == f"{SITE}/stat/sysinfo":
            self.reply({"version": "10.0.0"})
        elif self.path in (CLIENT_PATH, f"{SITE}/stat/user/{MAC}"):
            self.reply(self.server.client)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != f"{SITE}/group/user":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.writes.append(("create", body["objects"][0]["data"]))
        self.reply({"meta": {"rc": "error", "msg": "api.err.MacUsed"}, "data": []})

    def do_PUT(self):
        if self.path != CLIENT_PATH:
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.writes.append(("update", body))
        self.server.client.update(body)
        if not body["use_fixedip"]:
            self.server.client.pop("fixed_ip", None)
        self.reply(self.server.client)


def reproduce(directory, controller):
    shutil.copyfile(BASELINE_LOCK, directory / ".terraform.lock.hcl")
    (directory / "main.tf").write_text(f"""
terraform {{
  required_providers {{
    unifi = {{
      source  = "filipowm/unifi"
      version = "= 1.1.0"
    }}
  }}
}}
provider "unifi" {{
  api_url        = "https://127.0.0.1:{controller.server_port}"
  api_key        = "loopback-fixture"
  allow_insecure = true
}}
variable "name" {{
  type = string
}}
resource "unifi_user" "device" {{
  mac                    = "{MAC}"
  name                   = var.name
  site                   = "default"
  allow_existing         = true
  skip_forget_on_destroy = true
}}
""")
    # Exclude ambient credentials, Terraform overrides and backend settings.
    env = {"PATH": os.environ["PATH"], "TF_CLI_CONFIG_FILE": "/dev/null"}

    def terraform(*args):
        subprocess.run(
            ["terraform", *args, "-no-color"],
            cwd=directory,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=90,
        )

    terraform("init", "-backend=false", "-input=false", "-lockfile=readonly")
    terraform("apply", "-input=false", "-auto-approve", "-var=name=dns-name")

    controller.client.update(
        use_fixedip=True, fixed_ip="192.0.2.20", network_id="other-fixture-network"
    )
    terraform("apply", "-refresh-only", "-input=false", "-auto-approve", "-var=name=dns-name")
    assert [action for action, _ in controller.writes] == ["create", "update"]
    assert controller.client["fixed_ip"] == "192.0.2.20"

    terraform("apply", "-input=false", "-auto-approve", "-var=name=new-dns-name")
    terraform("destroy", "-input=false", "-auto-approve", "-var=name=new-dns-name")
    assert [action for action, _ in controller.writes] == ["create", "update", "update"]
    for action, body in controller.writes:
        assert body.get("use_fixedip") is False, action
        assert body.get("network_id") == "", action
        assert "fixed_ip" not in body, action
    assert controller.client["name"] == "new-dns-name"


def local_tls(directory):
    cert = directory / "fixture.pem"
    key = directory / "fixture.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


def main():
    with tempfile.TemporaryDirectory(prefix="unifi-client-regression-") as tmp:
        directory = Path(tmp)
        with Controller() as fixture:
            fixture.socket = local_tls(directory).wrap_socket(fixture.socket, server_side=True)
            thread = Thread(target=fixture.serve_forever, daemon=True)
            thread.start()
            try:
                reproduce(directory, fixture)
            finally:
                fixture.shutdown()
                thread.join()
    print("UniFi 1.1.0 sends fixed mode off and an empty network on adoption and rename.")


if __name__ == "__main__":
    main()
