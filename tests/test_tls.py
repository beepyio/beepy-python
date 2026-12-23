# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""HTTPS: the kit's mock speaks plain HTTP, so this is seen here only."""

import shutil
import signal
import socket
import ssl
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from beepyio import Beepy, BeepyNetworkError
from tests.conftest import Serve

KEY = "bpy_test_example"
OPENSSL = shutil.which("openssl")


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """A certificate for 127.0.0.1 that is made now and thrown away after the tests."""
    if OPENSSL is None:
        pytest.skip("needs the openssl command")
    folder = tmp_path_factory.mktemp("tls")
    certificate, key = folder / "certificate.pem", folder / "key.pem"
    options = "req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 -addext subjectAltName=IP:127.0.0.1"
    subprocess.run(  # noqa: S603
        [OPENSSL, *options.split(), "-keyout", key, "-out", certificate], check=True, capture_output=True
    )
    return certificate, key


@pytest.fixture
def tls_address(certificate: tuple[Path, Path]) -> str:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    listener = socket.create_server(("127.0.0.1", 0))

    def answer_once() -> None:
        with listener:
            connection, _ = listener.accept()
            try:
                with context.wrap_socket(connection, server_side=True) as secure:
                    secure.recv(65_536)
                    secure.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 13\r\n\r\n{"id": "key"}')
            except OSError:
                connection.close()  # the client refused the certificate

    threading.Thread(target=answer_once, daemon=True).start()
    return f"https://127.0.0.1:{listener.getsockname()[1]}"


def test_a_trusted_certificate(
    tls_address: str, certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    assert Beepy(KEY, base_url=tls_address, max_tries=1).key.get().id == "key"


def test_a_certificate_nobody_knows(tls_address: str) -> None:
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=tls_address, max_tries=1).key.get()
    assert caught.value.reason == "CERTIFICATE_VERIFY_FAILED"


def test_a_certificate_of_another_host(
    tls_address: str, certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=tls_address.replace("127.0.0.1", "localhost"), max_tries=1).key.get()
    assert caught.value.reason == "CERTIFICATE_VERIFY_FAILED"


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="this platform has no alarm")
def test_a_signal_handler_that_raises_leaves_no_connection_open(
    tls_address: str, certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    interrupted: list[socket.socket] = []
    real = ssl.SSLSocket.close

    def handler(*_: object) -> None:
        raise ValueError("mine")

    def ring(sock: ssl.SSLSocket) -> None:
        if not interrupted and threading.current_thread() is threading.main_thread():
            interrupted.append(sock)
            signal.raise_signal(signal.SIGALRM)
        real(sock)

    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    monkeypatch.setattr(ssl.SSLSocket, "close", ring, raising=False)
    before: Any = signal.signal(signal.SIGALRM, handler)
    try:
        with pytest.raises(ValueError, match="mine"):
            Beepy(KEY, base_url=tls_address, max_tries=1).key.get()
    finally:
        signal.signal(signal.SIGALRM, before)
    assert [sock.fileno() for sock in interrupted] == [-1]


def test_a_proxy_never_sees_the_key(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bytes] = []

    def refuse(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(b"HTTP/1.1 407 Who are you\r\nContent-Length: 0\r\n\r\n")

    for name in ("https_proxy", "NO_PROXY", "no_proxy"):  # first: on Windows both ways to write it are one name
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", serve(refuse))
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url="https://api.example.invalid", max_tries=1).key.get()
    assert caught.value.reason == "Tunnel connection failed"
    assert caught.value.url == "https://api.example.invalid"
    assert len(seen) == 1
    assert seen[0].startswith(b"CONNECT api.example.invalid:443")
    assert KEY.encode() not in seen[0]
