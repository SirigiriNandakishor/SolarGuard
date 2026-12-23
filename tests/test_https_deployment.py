import re
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class HttpsDeploymentConfigurationTests(unittest.TestCase):
    def test_tls_proxy_targets_the_gunicorn_port_from_procfile(self):
        procfile = (PROJECT_ROOT / "Procfile").read_text(encoding="utf-8")
        match = re.search(r"--bind\s+0\.0\.0\.0:(\d+)", procfile)
        self.assertIsNotNone(match, "Procfile must define the Gunicorn port")
        gunicorn_port = match.group(1)

        nginx = (
            PROJECT_ROOT / ".platform" / "nginx" / "conf.d" / "https.conf"
        ).read_text(encoding="utf-8")
        self.assertIn("listen 443 ssl;", nginx)
        self.assertIn(f"proxy_pass http://127.0.0.1:{gunicorn_port};", nginx)
        self.assertIn("proxy_set_header X-Forwarded-Proto https;", nginx)

    def test_tls_proxy_does_not_replace_existing_http_startup(self):
        procfile = (PROJECT_ROOT / "Procfile").read_text(encoding="utf-8")
        nginx = (
            PROJECT_ROOT / ".platform" / "nginx" / "conf.d" / "https.conf"
        ).read_text(encoding="utf-8")
        self.assertIn("0.0.0.0:8000", procfile)
        self.assertNotIn("listen 80", nginx)

    def test_deployment_generates_certificate_without_committing_key_material(self):
        config = (
            PROJECT_ROOT / ".ebextensions" / "02-https.config"
        ).read_text(encoding="utf-8")
        self.assertIn("commands:", config)
        self.assertIn("openssl req -x509", config)
        self.assertIn("chmod 0600", config)
        self.assertIn("latest/meta-data/public-hostname", config)
        self.assertIn("*[!A-Za-z0-9.-]*", config)
        self.assertIn('-addext "subjectAltName=${ALT_NAMES}"', config)
        self.assertIn('KEY_DIR="/etc/pki/tls/private"', config)
        self.assertIn('KEY_PATH="${KEY_DIR}/solarguard-self-signed.key"', config)
        self.assertNotIn("-----BEGIN PRIVATE KEY-----", config)
        self.assertNotIn("-----BEGIN CERTIFICATE-----", config)

    def test_single_instance_security_group_allows_tcp_443(self):
        config = (
            PROJECT_ROOT / ".ebextensions" / "02-https.config"
        ).read_text(encoding="utf-8")
        self.assertIn("AWS::EC2::SecurityGroupIngress", config)
        self.assertIn("AWSEBSecurityGroup", config)
        self.assertRegex(config, r"(?m)^      IpProtocol: tcp$")
        self.assertRegex(config, r"(?m)^      FromPort: 443$")
        self.assertRegex(config, r"(?m)^      ToPort: 443$")


if __name__ == "__main__":
    unittest.main()
