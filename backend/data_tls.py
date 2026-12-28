"""Explicit CA configuration for the reference deployment. Never retry a failed TLS link in plaintext."""
import os
import ssl
from urllib.parse import urlsplit

from sqlalchemy import event


def enforce_database_tls(engine):
    ca = os.getenv("IA_MYSQL_CA")
    if not ca:
        return
    from pymysql.constants import CLIENT
    from pymysql.connections import Connection
    from pymysql.err import OperationalError

    url = engine.url
    if (url.drivername != "mysql+pymysql" or not url.host or set(url.query)-{"charset"}):
        raise ValueError("启用数据库 TLS 时仅接受 mysql+pymysql 的 TCP 地址和字符集参数。")
    context = ssl.create_default_context(cafile=ca)

    class SecureConnection(Connection):
        # Pinned PyMySQL provides this hook immediately after greeting and before authentication.
        def _request_authentication(self):
            if not self.ssl or self.ctx is not context or not self.server_capabilities & CLIENT.SSL:
                raise OperationalError(2026, "MySQL requires a verified TLS connection")
            return super()._request_authentication()

    @event.listens_for(engine, "do_connect")
    def connect(dialect, record, args, params):
        return SecureConnection(*args, **params, ssl=context)


def redis_options(url):
    ca = os.getenv("IA_REDIS_CA")
    if not ca:
        return {}
    parsed = urlsplit(url)
    if parsed.scheme != "rediss" or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("Redis TLS 需要无额外参数的 rediss:// 地址。")
    return dict(ssl_ca_certs=ca, ssl_cert_reqs="required", ssl_check_hostname=True)


def broker_options():
    ca = os.getenv("IA_KAFKA_CA")
    cert, key = os.getenv("IA_KAFKA_CERT"), os.getenv("IA_KAFKA_KEY")
    if not (ca or cert or key):
        return {}
    if not ca or bool(key) != bool(cert):
        raise ValueError("请核对 Kafka CA 和成对的客户端证书与密钥。")
    context = ssl.create_default_context(cafile=ca)
    if cert:
        context.load_cert_chain(cert, key)
    return dict(security_protocol="SSL", ssl_context=context)
