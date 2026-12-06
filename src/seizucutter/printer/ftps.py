"""Upload of the job files to the SD card of the printer via implicit FTPS."""
import ftplib
import io
import ssl

FTPS_PORT = 990
FTPS_USER = "bblp"


class UploadError(Exception):
    """The upload failed after all attempts or the size does not match."""

    key = "job.upload_failed"


class ImplicitFTPS(ftplib.FTP_TLS):
    """FTP_TLS with implicit TLS: the control socket is wrapped right when connecting."""

    def __init__(self, *args, timeout: float = 30.0, **kwargs):
        self._raw_sock = None
        kwargs["timeout"] = timeout
        if "context" not in kwargs:
            # The printer uses a self-signed certificate.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            kwargs["context"] = context
        super().__init__(*args, **kwargs)

    @property
    def sock(self):
        return self._raw_sock

    @sock.setter
    def sock(self, value):
        # Set in FTP.connect. Wrap raw sockets in TLS at once.
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host or None)
        self._raw_sock = value

    def connect(self, host="", port=FTPS_PORT, *args, **kwargs):
        return super().connect(host, port, *args, **kwargs)

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            # The data connection reuses the TLS session of the control connection.
            conn = self.context.wrap_socket(
                conn, server_hostname=self.host or None, session=self.sock.session
            )
        return conn, size

    def storbinary(self, cmd, fp, blocksize=8192, callback=None, rest=None):
        # Like ftplib.FTP.storbinary, but without conn.unwrap(). The FTP server of the
        # Bambu printer does not answer the TLS shutdown (close_notify),
        # unwrap() would run until the timeout and put the control connection out of
        # step. The data connection is therefore only closed.
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
                if callback:
                    callback(buf)
        return self.voidresp()


class BambuFtp:
    def __init__(self, host: str, access_code: str, ftp_factory=ImplicitFTPS,
                 timeout: float = 30.0):
        self._timeout = timeout
        self._host = host
        self._access_code = access_code
        self._factory = ftp_factory

    def _open(self):
        ftp = self._factory(timeout=self._timeout)
        try:
            ftp.connect(self._host, FTPS_PORT)
            ftp.login(FTPS_USER, self._access_code)
            ftp.prot_p()
        except Exception:
            # On errors there may be no connection at all, so only close.
            try:
                ftp.close()
            except (*ftplib.all_errors, OSError):
                pass
            raise
        return ftp

    @staticmethod
    def _close(ftp) -> None:
        try:
            if getattr(ftp, "sock", True) is not None:
                ftp.quit()
            else:
                ftp.close()
        except (*ftplib.all_errors, OSError):
            try:
                ftp.close()
            except (*ftplib.all_errors, OSError):
                pass

    def upload(self, name: str, data: bytes, retries: int = 3) -> None:
        """Uploads a file: 1 attempt plus up to `retries` repetitions."""
        last_error: BaseException | None = None
        for _ in range(retries + 1):
            try:
                self._upload_once(name, data)
                return
            except (*ftplib.all_errors, OSError) as exc:
                last_error = exc
        raise UploadError(
            f"upload of {name} failed after {retries + 1} attempts: {last_error}"
        ) from last_error

    def _upload_once(self, name: str, data: bytes) -> None:
        ftp = self._open()
        try:
            ftp.storbinary(f"STOR {name}", io.BytesIO(data))
            remote = ftp.size(name)
            if remote != len(data):
                raise OSError(f"size on the printer {remote} instead of {len(data)} bytes")
        finally:
            self._close(ftp)

    def list_files(self) -> list[str]:
        return self._single(lambda ftp: ftp.nlst())

    def delete(self, name: str) -> None:
        self._single(lambda ftp: ftp.delete(name))

    def size(self, name: str) -> int:
        return self._single(lambda ftp: ftp.size(name))

    def _single(self, action):
        ftp = self._open()
        try:
            return action(ftp)
        finally:
            self._close(ftp)
