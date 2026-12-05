"""TLS connections between apps sharing a board (Qt Network, event driven on the UI thread).

``Channel`` wraps one ``QSslSocket``: it frames messages (``protocol``) and, on the joiner's
side, accepts the manager's self-signed certificate only if its SHA-256 fingerprint is the one
the lock file or share code gave. ``Listener`` is the manager's ``QSslServer``.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import (QAbstractSocket, QHostAddress, QNetworkInterface, QSsl, QSslCertificate,
                               QSslConfiguration, QSslKey, QSslServer, QSslSocket)

from .protocol import Decoder, ProtocolError, encode
from .tls import Credentials, fingerprint_of_der

CONNECT_TIMEOUT_MS = 4000


def local_addresses() -> list[str]:
    """This computer's IPv4 addresses others on the LAN can use (loopback last)."""
    found = []
    for address in QNetworkInterface.allAddresses():
        if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
            continue
        text = address.toString()
        if not address.isLoopback() and not text.startswith("169.254."):
            found.append(text)
    found.append("127.0.0.1")
    return found


class Channel(QObject):
    message = Signal(dict, bytes)
    opened = Signal()
    closed = Signal(str)

    def __init__(self, socket: QSslSocket | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.socket = socket if socket is not None else QSslSocket(self)
        self.socket.setParent(self)
        self._decoder = Decoder()
        self._expected: str | None = None
        self._open = socket is not None
        self._closing = False
        self.reason = ""
        self.peer_fingerprint = ""
        self.info: dict[str, Any] = {}  # owner's bookkeeping (peer id, identity…)
        self.socket.readyRead.connect(self._read)
        self.socket.disconnected.connect(lambda: self._finish(self.reason or "disconnected"))
        self.socket.errorOccurred.connect(self._error)
        self._timer: QTimer | None = None

    # ---- Joining ---------------------------------------------------------------------------

    def connect_to(self, host: str, port: int, fingerprint: str) -> None:
        """Connect and accept only the certificate whose fingerprint starts with ``fingerprint``."""
        self._expected = fingerprint.lower()
        config = QSslConfiguration.defaultConfiguration()
        config.setPeerVerifyMode(QSslSocket.PeerVerifyMode.VerifyNone)  # pinned below instead
        config.setProtocol(QSsl.SslProtocol.TlsV1_2OrLater)
        self.socket.setSslConfiguration(config)
        self.socket.encrypted.connect(self._check_peer)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.abort("timed out"))
        self._timer.start(CONNECT_TIMEOUT_MS)
        self.socket.connectToHostEncrypted(host, int(port))

    def _check_peer(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        der = bytes(self.socket.peerCertificate().toDer())
        self.peer_fingerprint = fingerprint_of_der(der)
        if not self._expected or not self.peer_fingerprint.startswith(self._expected):
            self.abort("the other computer's certificate does not match (not the expected app)")
            return
        self._open = True
        self.opened.emit()

    # ---- Messages ---------------------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open and not self._closing

    def send(self, message: dict[str, Any], blob: bytes = b"") -> None:
        if not self.is_open:
            return
        self.socket.write(encode(message, blob))

    def _read(self) -> None:
        try:
            frames = self._decoder.feed(bytes(self.socket.readAll()))
        except ProtocolError as exc:
            self.abort(f"bad data: {exc}")
            return
        for message, blob in frames:
            if self._closing:
                break
            self.message.emit(message, blob)

    def _error(self, _error: Any) -> None:
        if not self._open:
            self._finish(self.socket.errorString() or "could not connect")

    def abort(self, reason: str) -> None:
        self.reason = reason
        self._finish(reason)

    def close(self, reason: str = "closed") -> None:
        if self.is_open:
            self.socket.flush()
        self.abort(reason)

    def _finish(self, reason: str) -> None:
        if self._closing:
            return
        self._closing = True
        if self._timer is not None:
            self._timer.stop()
        try:
            self.socket.disconnectFromHost()
            if self.socket.state() != QAbstractSocket.SocketState.UnconnectedState:
                self.socket.abort()
        except RuntimeError:
            pass
        try:
            self.closed.emit(reason)
        except RuntimeError:  # the channel itself is being deleted (app shutting down)
            pass


class Listener(QObject):
    """The manager's server: hands out a ``Channel`` per joiner after the TLS handshake."""

    joined = Signal(object)
    failed = Signal(str)  # a joiner's secure connection failed (why)

    def __init__(self, credentials: Credentials, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.server = QSslServer(self)
        config = QSslConfiguration.defaultConfiguration()
        config.setLocalCertificate(QSslCertificate(credentials.certificate_pem))
        key = QSslKey(credentials.key_pem, QSsl.KeyAlgorithm.Rsa)
        if key.isNull():
            raise OSError("Can't share the board: this computer's TLS library can't load the key")
        config.setPrivateKey(key)
        config.setPeerVerifyMode(QSslSocket.PeerVerifyMode.VerifyNone)
        config.setProtocol(QSsl.SslProtocol.TlsV1_2OrLater)
        self.server.setSslConfiguration(config)
        self.server.setHandshakeTimeout(CONNECT_TIMEOUT_MS)
        self.server.pendingConnectionAvailable.connect(self._accept)
        # Joiners whose secure connection fails never become a Channel: say why on this side.
        self.server.sslErrors.connect(lambda _s, errors: self.failed.emit(
            "; ".join(e.errorString() for e in errors)))
        self.server.peerVerifyError.connect(lambda _s, error: self.failed.emit(error.errorString()))
        self.server.errorOccurred.connect(lambda socket, _e: self.failed.emit(socket.errorString()))

    def listen(self, port: int = 0) -> int:
        """Start listening on every interface; returns the port (another one if ``port`` is busy)."""
        if not self.server.listen(QHostAddress.SpecialAddress.AnyIPv4, int(port)):
            if not port or not self.server.listen(QHostAddress.SpecialAddress.AnyIPv4, 0):
                raise OSError(f"Can't share the board: {self.server.errorString()}")
        return int(self.server.serverPort())

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                break
            self.joined.emit(Channel(socket, self))

    def close(self) -> None:
        self.server.close()
