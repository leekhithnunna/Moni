"""Make a self-signed TLS setup for LAN testing: a tiny local CA + a server cert.

    python scripts/make_dev_cert.py                         # localhost + this PC's name/IPs
    python scripts/make_dev_cert.py --host 192.168.1.20 --host mypc.lan

Writes to server/data/tls/ (git-ignored):
    ca.pem           give this to each agent (MONITOR_CA_FILE) - public, not secret
    server.pem       SSL_CERTFILE
    server-key.pem   SSL_KEYFILE  - private, never share or commit
    ca-key.pem       signs server certs; keep private (needed only to re-issue)

For friends over the internet use a real certificate (Caddy or Cloudflare
Tunnel, see README) instead of this.
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

SERVER_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = SERVER_ROOT / "data" / "tls"
CA_DAYS = 3650
SERVER_DAYS = 397  # browsers reject longer-lived server certs


def default_hosts() -> list[str]:
    hosts = ["localhost", "127.0.0.1", "::1", socket.gethostname()]
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            hosts.append(str(info[4][0]))
    except OSError:
        pass
    return list(dict.fromkeys(hosts))  # de-duplicate, keep order


def _san(hosts: list[str]) -> x509.SubjectAlternativeName:
    names: list[x509.GeneralName] = []
    for host in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    return x509.SubjectAlternativeName(names)


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def _write_cert(path: Path, cert: x509.Certificate) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def make_ca(now: datetime) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Monitor dev CA")])
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ski, critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def make_server_cert(
    hosts: list[str],
    ca_key: ec.EllipticCurvePrivateKey,
    ca_cert: x509.Certificate,
    now: datetime,
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=SERVER_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_san(hosts), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return key, cert


def generate(out_dir: Path, hosts: list[str]) -> dict[str, Path]:
    """Write ca.pem, ca-key.pem, server.pem, server-key.pem; return their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    ca_key, ca_cert = make_ca(now)
    key, cert = make_server_cert(hosts, ca_key, ca_cert, now)
    paths = {
        "ca": out_dir / "ca.pem",
        "ca_key": out_dir / "ca-key.pem",
        "cert": out_dir / "server.pem",
        "key": out_dir / "server-key.pem",
    }
    _write_cert(paths["ca"], ca_cert)
    _write_key(paths["ca_key"], ca_key)
    _write_cert(paths["cert"], cert)
    _write_key(paths["key"], key)
    return paths


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python scripts/make_dev_cert.py")
    parser.add_argument(
        "--host",
        action="append",
        default=[],
        help="extra hostname or IP the agents will use (repeatable)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    hosts = list(dict.fromkeys(default_hosts() + args.host))
    paths = generate(args.out, hosts)
    print(f"Certificate valid for: {', '.join(hosts)}")
    print("Add to server/.env:")
    print(f"  SSL_CERTFILE={paths['cert']}")
    print(f"  SSL_KEYFILE={paths['key']}")
    print("Give each agent a copy of the CA (public) and set in agent/.env:")
    print(f"  MONITOR_CA_FILE=<path to a copy of {paths['ca']}>")
    print(f"Keep {paths['key'].name} and {paths['ca_key'].name} private.")


if __name__ == "__main__":
    main()
