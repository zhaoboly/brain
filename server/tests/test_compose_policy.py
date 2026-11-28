import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agents.deployments.compose_policy import ComposePolicyError, check_compose
from agents.isolation.safe_environment import safe_environment


class ComposePolicyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve() / "prj001"
        (self.project / "app").mkdir(parents=True)

    def check(self, service=None, raw_service=None, **top_level):
        """check_compose on a config with one service, web, shaped like `docker compose config` output."""
        config = {"services": {"web": {"image": "nginx", **(service or {})}}, **top_level}
        raw_config = {"services": {"web": raw_service or {}}}
        check_compose(config, raw_config, self.project)

    def assertRejected(self, words, **arguments):
        with self.assertRaisesRegex(ComposePolicyError, words):
            self.check(**arguments)

    def test_a_normal_project_is_allowed(self):
        self.check(
            service={
                "build": {"context": str(self.project / "app"), "dockerfile": "Dockerfile"},
                "volumes": [
                    {"type": "bind", "source": str(self.project / "app"), "target": "/app"},
                    {"type": "volume", "source": "data", "target": "/data"},
                    {"type": "tmpfs", "target": "/tmp"},
                ],
                "ports": [{"target": 80, "published": "8080"}],
                "networks": {"default": None},
                "depends_on": {"db": {"condition": "service_started"}},
            },
            raw_service={"env_file": [{"path": str(self.project / ".env"), "required": False}]},
            volumes={"data": {"name": "prj001_data"}},
            networks={"default": {"name": "prj001_default"}},
            secrets={"s1": {"file": str(self.project / "secret.txt")}},
        )

    def test_extra_privileges_and_host_namespaces_are_rejected(self):
        for service, words in [
            ({"privileged": True}, "privileged"),
            ({"cap_add": ["SYS_ADMIN"]}, "cap_add"),
            ({"devices": [{"source": "/dev/sda", "target": "/dev/sda"}]}, "devices"),
            ({"security_opt": ["apparmor=unconfined"]}, "security_opt"),
            ({"pid": "host"}, "pid: host"),
            ({"ipc": "container:server"}, "ipc: container:server"),
            ({"network_mode": "host"}, "network_mode: host"),
            ({"volumes_from": ["container:server"]}, "volumes_from"),
        ]:
            with self.subTest(service=service):
                self.assertRejected(words, service=service)

    def test_mounts_outside_the_project_are_rejected(self):
        (self.project / "rootlink").symlink_to("/")
        for source in ["/", "/var/run/docker.sock", str(self.project.parent), str(self.project / "rootlink"),
                       str(self.project / ".." / "other")]:
            with self.subTest(source=source):
                self.assertRejected("outside the project folder",
                                    service={"volumes": [{"type": "bind", "source": source, "target": "/x"}]})
        self.assertRejected("npipe mount",
                            service={"volumes": [{"type": "npipe", "source": "x", "target": "/x"}]})

    def test_volumes_networks_and_files_outside_the_project_are_rejected(self):
        self.assertRejected("device /etc", volumes={"v": {"driver_opts": {"type": "none", "o": "bind", "device": "/etc"}}})
        self.assertRejected("external volumes", volumes={"v": {"external": True, "name": "other_data"}})
        self.assertRejected("external networks", networks={"n": {"external": True, "name": "other_net"}})
        self.assertRejected("secret s1", secrets={"s1": {"file": "/etc/hostname"}})
        self.assertRejected("config c1", configs={"c1": {"file": "/etc/passwd"}})
        self.assertRejected("env_file /proc/1/environ", raw_service={"env_file": [{"path": "/proc/1/environ"}]})
        self.assertRejected("env_file", raw_service={"env_file": ["${HOME}/.env"]})

    def test_builds_stay_in_the_project(self):
        for build, words in [
            ({"context": "/etc"}, "build context /etc"),
            ({"context": str(self.project), "additional_contexts": {"extra": "/etc"}}, "build context /etc"),
            ({"context": str(self.project), "ssh": ["default"]}, "build ssh"),
            ({"context": str(self.project), "network": "host"}, "build network: host"),
            ({"context": str(self.project), "secrets": [{"file": "/etc/shadow"}]}, "build secret"),
        ]:
            with self.subTest(build=build):
                self.assertRejected(words, service={"build": build})
        # Remote contexts and images are not local paths.
        self.check(service={"build": {"context": "https://github.com/org/repo.git",
                                      "additional_contexts": {"base": "docker-image://alpine", "web": "service:web"}}})

    def test_every_problem_is_listed(self):
        with self.assertRaises(ComposePolicyError) as caught:
            self.check(service={"privileged": True, "pid": "host"})
        self.assertIn("privileged", str(caught.exception))
        self.assertIn("pid: host", str(caught.exception))


class SafeEnvironmentTests(unittest.TestCase):
    def test_api_keys_are_left_out(self):
        secrets = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o", "GITHUB_TOKEN": "g", "GITHUB_USERNAME": "u"}
        with patch.dict(os.environ, {**secrets, "PATH": "/usr/bin", "HOME": "/root", "DOCKER_HOST": "unix:///x"}):
            environment = safe_environment()
        self.assertFalse(set(secrets) & set(environment))
        self.assertEqual(environment["PATH"], "/usr/bin")
        self.assertEqual(environment["HOME"], "/root")
        self.assertEqual(environment["DOCKER_HOST"], "unix:///x")
