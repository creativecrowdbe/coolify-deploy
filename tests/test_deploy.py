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

DIGEST = "0123456789abcdef" * 4


class DeployTest(unittest.TestCase):
    def setUp(self):
        test = self
        self.calls, self.statuses, self.list_status, self.deploy_status = [], {}, 200, 200
        self.apps = {a["uuid"]: a | {"build_pack": "dockerimage", "docker_registry_image_name": f"acme/{a['uuid']}",
                                     "docker_registry_image_tag": "latest"} for a in APPS}  # fmt: skip
        self.patches, self.patch_status, self.running, self.on_deploy = [], 200, None, lambda uuid: None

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
                    return self.reply(test.list_status, list(test.apps.values()) if test.list_status == 200 else {"message": "Missing required permissions: read"})
                if path.startswith("applications/"):
                    return self.reply(200, test.apps[path.split("/")[1]])
                steps = test.statuses.setdefault(path.split("/")[1], ["queued", "in_progress", "finished"])
                step = steps.pop(0) if len(steps) > 1 else steps[0]
                return self.reply(step, {"message": "x"}) if isinstance(step, int) else self.reply(200, {"status": step})

            def do_PATCH(self):
                uuid = urlparse(self.path).path.split("/")[-1]
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if test.patch_status != 200:
                    return self.reply(test.patch_status, {"message": "Missing required permissions: write"})
                test.patches.append((uuid, body))
                test.apps[uuid] |= body
                self.reply(200, {"uuid": uuid})

            def do_POST(self):
                query = parse_qs(urlparse(self.path).query)
                uuid = query["uuid"][0]
                test.calls.append((uuid, query["force"][0]))
                if test.deploy_status != 200:
                    return self.reply(test.deploy_status, {"message": "No resources found."})
                test.on_deploy(uuid)
                # Like Coolify: without force, a deployment that is already running is returned instead of a new one.
                if test.running and query["force"][0] == "false":
                    return self.reply(200, {"deployments": [{"resource_uuid": uuid, "deployment_uuid": test.running}]})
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

    def tag(self, uuid):
        return self.apps[uuid]["docker_registry_image_tag"]

    def test_without_image_tag_nothing_is_changed(self):
        self.assertEqual(self.run_plugin(applications="api").returncode, 0)
        self.assertEqual(self.patches, [])

    def test_image_tag_is_set_before_each_deploy(self):
        seen = []
        self.on_deploy = lambda uuid: seen.append((uuid, self.tag("u1"), self.tag("u2")))
        r = self.run_plugin(applications="api,web", image_tag="2e91cde")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(seen, [("u1", "2e91cde", "latest"), ("u2", "2e91cde", "2e91cde")])
        self.assertEqual(self.patches, [("u1", {"docker_registry_image_tag": "2e91cde"}), ("u2", {"docker_registry_image_tag": "2e91cde"})])
        self.assertIn("api: image tag latest -> 2e91cde", r.stdout)

    def test_image_tag_does_not_wait_for_an_older_deployment(self):
        self.running = "d-old"
        r = self.run_plugin(applications="api", image_tag="2e91cde", force="false")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("deployment d-u1 started", r.stdout)

    def test_image_tag_with_a_digest(self):
        for value in (f"sha256:{DIGEST}", f"sha256-{DIGEST}"):
            self.assertEqual(self.run_plugin(applications="api", image_tag=value).returncode, 0)
            self.assertEqual(self.tag("u1"), f"sha256-{DIGEST}")

    def test_image_tag_that_is_already_set_needs_no_write(self):
        self.apps["u1"]["docker_registry_image_tag"] = "2e91cde"
        self.patch_status = 403
        self.assertEqual(self.run_plugin(applications="api", image_tag="2e91cde").returncode, 0)
        self.assertEqual(self.calls, [("u1", "true")])

    def test_failed_deploy_restores_the_tag(self):
        for status in ("failed", "cancelled-by-user", "skipped"):
            self.statuses["d-u2"] = ["in_progress", status]
            self.apps["u1"]["docker_registry_image_tag"] = self.apps["u2"]["docker_registry_image_tag"] = "old"
            r = self.run_plugin(applications="api,web", image_tag="new")
            self.assertEqual(r.returncode, 1)
            self.assertIn("web: image tag restored to old", r.stdout)
            self.assertEqual((self.tag("u1"), self.tag("u2")), ("new", "old"))

    def test_failed_deploy_restores_an_empty_tag(self):
        self.statuses["d-u1"] = ["failed"]
        self.apps["u1"]["docker_registry_image_tag"] = None
        self.assertEqual(self.run_plugin(applications="api", image_tag="new").returncode, 1)
        self.assertIsNone(self.tag("u1"))

    def test_refused_deploy_restores_the_tag(self):
        self.deploy_status = 429
        r = self.run_plugin(applications="api", image_tag="new")
        self.assertEqual((r.returncode, self.tag("u1")), (1, "latest"))
        self.assertIn("HTTP 429", r.stderr)

    def test_a_tag_set_by_another_pipeline_is_not_restored(self):
        self.statuses["d-u1"] = ["failed"]
        self.on_deploy = lambda uuid: self.apps[uuid].update(docker_registry_image_tag="newer")
        r = self.run_plugin(applications="api", image_tag="new")
        self.assertEqual((r.returncode, self.tag("u1")), (1, "newer"))

    def test_unclear_result_keeps_the_new_tag(self):
        self.statuses["d-u1"] = ["in_progress"]
        self.assertEqual(self.run_plugin(applications="api", image_tag="new", timeout="1").returncode, 1)
        self.assertEqual(self.tag("u1"), "new")
        self.deploy_status = 502
        self.assertEqual(self.run_plugin(applications="web", image_tag="new").returncode, 1)
        self.assertEqual(self.tag("u2"), "new")

    def test_image_tag_without_write_deploys_nothing(self):
        self.patch_status = 403
        r = self.run_plugin(applications="api", image_tag="new")
        self.assertEqual((r.returncode, self.calls), (1, []))
        self.assertIn('the permission "write"', r.stderr)

    def test_image_tag_only_for_docker_image_applications(self):
        self.apps["u2"]["build_pack"] = "dockerfile"
        self.apps["u5"]["docker_registry_image_name"] = "acme/x@sha256"
        for name in ("web", "nextjs frontend"):
            r = self.run_plugin(applications=f"api,{name}", image_tag="new")
            self.assertEqual((r.returncode, self.calls, self.patches), (1, [], []))
            self.assertIn("only works for a Docker image application", r.stderr)

    def test_invalid_image_tag(self):
        for value in ("a:b", "-x", ".x", "$TAG", "a b", "a\nb", "x" * 129, "sha256:abc", "sha256:" + "G" * 64):
            r = self.run_plugin(applications="api", image_tag=value)
            self.assertEqual((r.returncode, self.calls, self.patches), (1, [], []), value)
            self.assertIn("image_tag is", r.stderr)
        self.assertIn("only works with applications", self.run_plugin(project_uuid="u1", image_tag="new").stderr)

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
