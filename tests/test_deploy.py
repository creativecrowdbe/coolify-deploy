"""Runs deploy.sh against a fake Coolify. python3 -m unittest discover tests  (needs curl and jq; SH_UNDER_TEST picks the shell)"""

import json
import os
import shlex
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT = Path(__file__).parent.parent / "deploy.sh"
SHELL = shlex.split(os.environ.get("SH_UNDER_TEST", "sh"))
TOKEN = "test|token"
APPS = [{"name": "api", "uuid": "u1"}, {"name": "web", "uuid": "u2"}, {"name": "frontend", "uuid": "u3"},
        {"name": "frontend", "uuid": "u4"}, {"name": "nextjs frontend", "uuid": "u5"}]  # fmt: skip


class DeployTest(unittest.TestCase):
    def setUp(self):
        test = self
        self.calls, self.statuses, self.list_status, self.deploy_status = [], {}, 200, 200

        class Coolify(BaseHTTPRequestHandler):
            def reply(self, code, body):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                path = urlparse(self.path).path.removeprefix("/api/v1/")
                if self.headers["Authorization"] != f"Bearer {TOKEN}":
                    return self.reply(401, {"message": "Unauthenticated."})
                if path == "applications":
                    return self.reply(test.list_status, APPS if test.list_status == 200 else {"message": "Missing required permissions: read"})
                steps = test.statuses.setdefault(path.split("/")[1], ["queued", "in_progress", "finished"])
                step = steps.pop(0) if len(steps) > 1 else steps[0]
                return self.reply(step, {"message": "x"}) if isinstance(step, int) else self.reply(200, {"status": step})

            def do_POST(self):
                query = parse_qs(urlparse(self.path).query)
                uuid = query["uuid"][0]
                test.calls.append((uuid, query["force"][0]))
                if test.deploy_status != 200:
                    return self.reply(test.deploy_status, {"message": "No resources found."})
                self.reply(200, {"deployments": [{"resource_uuid": uuid, "deployment_uuid": f"d-{uuid}"}]})

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Coolify)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_plugin(self, allow=True, **settings):
        script = SCRIPT.read_text()
        if allow:
            script = script.replace('ALLOWED_SERVERS="https://clfy0.creativecrowd.be"', f'ALLOWED_SERVERS="{self.url}"')
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
            f.write(script)
            f.flush()
            env = {"PATH": os.environ["PATH"], "PLUGIN_COOLIFY_SERVER": self.url, "PLUGIN_API_TOKEN": TOKEN, "PLUGIN_POLL": "1"}
            env |= {f"PLUGIN_{k.upper()}": v for k, v in settings.items()}
            result = subprocess.run([*SHELL, f.name], env=env, capture_output=True, text=True, timeout=40)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        return result

    def test_deploys_in_order_and_waits(self):
        r = self.run_plugin(applications="api, web")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls, [("u1", "false"), ("u2", "false")])
        self.assertLess(r.stdout.index("api: deployed"), r.stdout.index("web: deployment"))

    def test_a_failed_deploy_stops_the_rest(self):
        self.statuses["d-u1"] = ["failed"]
        r = self.run_plugin(applications="api,web")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ended as 'failed'", r.stderr)
        self.assertEqual(self.calls, [("u1", "false")])

    def test_unknown_name_deploys_nothing(self):
        r = self.run_plugin(applications="api,wbe")
        self.assertEqual((r.returncode, self.calls), (1, []))
        self.assertIn("no Coolify application named wbe", r.stderr)

    def test_duplicate_name_needs_the_uuid(self):
        r = self.run_plugin(applications="frontend")
        self.assertEqual((r.returncode, self.calls), (1, []))
        self.assertIn("u3 u4", r.stderr)
        self.assertEqual(self.run_plugin(applications="u4").returncode, 0)
        self.assertEqual(self.calls, [("u4", "false")])

    def test_name_with_a_space(self):
        r = self.run_plugin(applications="nextjs frontend", force="True")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls, [("u5", "true")])

    def test_short_outage_while_waiting(self):
        self.statuses["d-u1"] = ["queued", 502, 502, "finished"]
        self.assertEqual(self.run_plugin(applications="api").returncode, 0)

    def test_timeout(self):
        self.statuses["d-u1"] = ["in_progress"]
        r = self.run_plugin(applications="api", timeout="2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not finished after 2 seconds", r.stderr)

    def test_token_without_read(self):
        self.list_status = 403
        r = self.run_plugin(applications="api")
        self.assertEqual((r.returncode, self.calls), (1, []))
        self.assertIn('needs the permissions "read" and "deploy"', r.stderr)

    def test_version_1_settings_still_work(self):
        r = self.run_plugin(project_uuid="u1", force="false", image="ignored:tag", coolify_server=self.url + "/")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls, [("u1", "false")])

    def test_version_1_refusal_is_an_error_now(self):
        self.deploy_status = 404
        r = self.run_plugin(project_uuid="nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("HTTP 404: No resources found.", r.stderr)

    def test_token_is_not_sent_to_another_server(self):
        r = self.run_plugin(allow=False, applications="api")
        self.assertEqual((r.returncode, self.calls), (1, []))
        self.assertIn("is not allowed", r.stderr)

    def test_missing_settings(self):
        self.assertIn("api_token is empty", self.run_plugin(applications="api", api_token="").stderr)
        self.assertIn("set applications", self.run_plugin().stderr)


if __name__ == "__main__":
    unittest.main()
