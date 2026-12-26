"""The image's git check makes its own certificate and key when it runs."""

# System Imports
import importlib.util
import ipaddress
import ssl
from datetime import timedelta
from pathlib import Path
from types import ModuleType

# Package Imports
from cryptography import x509

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "image-check-git.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("image_check_git", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_holds_no_private_key_or_certificate() -> None:
    text = SCRIPT.read_text()
    assert "PRIVATE" + " KEY" not in text
    assert "BEGIN " + "CERTIFICATE" not in text


def test_it_makes_a_one_hour_certificate_for_localhost_when_it_runs(tmp_path: Path) -> None:
    module = load_script()
    cert = tmp_path / "git-check.crt"
    key = tmp_path / "git-check.key"
    module.make_certificate(cert, key)

    loaded = x509.load_pem_x509_certificate(cert.read_bytes())
    assert loaded.not_valid_after_utc - loaded.not_valid_before_utc == timedelta(hours=1)
    names = loaded.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.IPv4Address("127.0.0.1") in names.get_values_for_type(x509.IPAddress)
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    assert key.stat().st_mode & 0o777 == 0o600
